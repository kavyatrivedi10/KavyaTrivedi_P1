"""Phase 3 checkout saga: start, charge, allocate, confirm or compensate."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import hashlib
import json
import os
import socket
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from psycopg.types.json import Jsonb

from app.domain.saga import SagaResult, payment_ref
from app.infra.db import transaction
from app.infra.failpoints import fp
from app.infra.payment import charge
from app.infra.mutants import mutant
from app.api.reservations import (
    LostIdempotencyOwnership,
    StoredResponse,
    _claim_idempotency,
    _delete_retryable_idempotency,
    _mark_idempotency_done,
)


router = APIRouter()
UNKNOWN_WINDOW_SECONDS = int(os.getenv("PAYMENT_UNKNOWN_WINDOW_SECONDS", "900"))
CHECKOUT_IDEMPOTENCY_WAIT_SECONDS = 10.0


class CheckoutRequest(BaseModel):
    reservation_id: UUID
    payment_method: str = Field(min_length=1)
    amount: Decimal = Field(default=Decimal("0.00"), ge=0)


class CheckoutConflict(Exception):
    def __init__(self, status_code: int, body: dict[str, object]):
        self.status_code = status_code
        self.body = body


def _replica_id() -> str:
    return os.getenv("REPLICA_ID", socket.gethostname())


def _checkout_hash(payload: CheckoutRequest) -> str:
    body = {
        "reservation_id": str(payload.reservation_id),
        "payment_method": payload.payment_method,
        "amount": str(payload.amount),
    }
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _epoch_clause() -> str:
    return "" if mutant("NO_EPOCH_CHECK") else " AND epoch = 1"


async def _event(cursor, saga_id: UUID, step: str, detail: dict[str, Any]) -> None:
    await cursor.execute("SELECT COALESCE(MAX(seq), -1) + 1 FROM saga_events WHERE saga_id = %s", (saga_id,))
    seq = (await cursor.fetchone())[0]
    await cursor.execute(
        "INSERT INTO saga_events (saga_id, seq, step, detail) VALUES (%s, %s, %s, %s)",
        (saga_id, seq, step, Jsonb(detail)),
    )


async def _start_checkout(payload: CheckoutRequest) -> tuple[UUID, UUID, str, str]:
    saga_id = uuid4()
    order_id = uuid4()
    pay_ref = f"pay-{uuid4()}" if mutant("RANDOM_PAYMENT_REF") else payment_ref(saga_id)
    async with transaction() as connection:
        async with connection.cursor() as cursor:
            await cursor.execute(
                "SELECT state, expires_at FROM reservations WHERE id = %s",
                (payload.reservation_id,),
            )
            reservation = await cursor.fetchone()
            if reservation is None:
                raise CheckoutConflict(404, {"error": "RESERVATION_NOT_FOUND"})
            if reservation[0] != "HELD":
                error = "ALREADY_CONFIRMING" if reservation[0] == "CONFIRMING" else "HOLD_EXPIRED"
                raise CheckoutConflict(409, {"error": error, "state": reservation[0]})
            await cursor.execute(
                "INSERT INTO orders (id, reservation_id, state, payment_ref, total) VALUES (%s, %s, 'PENDING', %s, %s)",
                (order_id, payload.reservation_id, pay_ref, payload.amount),
            )
            await cursor.execute(
                "INSERT INTO sagas (id, order_id, step, epoch, owner, lease_until, attempts) "
                "VALUES (%s, %s, 'START', 1, %s, now() + interval '30 seconds', 0)",
                (saga_id, order_id, _replica_id()),
            )
            await cursor.execute(
                "UPDATE reservations SET state = 'CONFIRMING', expires_at = now() + (%s * interval '1 second') "
                "WHERE id = %s AND state = 'HELD' AND expires_at > now() RETURNING id",
                (UNKNOWN_WINDOW_SECONDS, payload.reservation_id),
            )
            if await cursor.fetchone() is None:
                raise CheckoutConflict(409, {"error": "HOLD_EXPIRED"})
            await _event(cursor, saga_id, "START", {"reservation_id": str(payload.reservation_id), "epoch": 1})
    fp("after_start")
    return saga_id, order_id, pay_ref, str(payload.amount)


async def _set_saga_step(saga_id: UUID, step: str, detail: dict[str, Any]) -> None:
    async with transaction() as connection:
        async with connection.cursor() as cursor:
            await cursor.execute(
                "UPDATE sagas SET step = %s, updated_at = now(), lease_until = now() + interval '30 seconds' "
                "WHERE id = %s" + _epoch_clause() + " RETURNING id",
                (step, saga_id),
            )
            if await cursor.fetchone() is None:
                raise CheckoutConflict(409, {"error": "SAGA_FENCED"})
            await _event(cursor, saga_id, step, detail)


async def _set_idempotency_resource(key: str, owner_token: str, order_id: UUID) -> None:
    async with transaction() as connection:
        await connection.execute(
            "UPDATE idempotency SET resource_id = %s, updated_at = now() "
            "WHERE key = %s AND status = 'IN_PROGRESS' AND owner = %s",
            (order_id, key, owner_token),
        )


async def _in_progress_order(key: str) -> UUID | None:
    async with transaction() as connection:
        cursor = await connection.execute(
            "SELECT resource_id FROM idempotency WHERE key = %s AND status = 'IN_PROGRESS'",
            (key,),
        )
        row = await cursor.fetchone()
    return row[0] if row and row[0] else None


async def _mark_paid(saga_id: UUID, order_id: UUID, detail: dict[str, Any]) -> None:
    async with transaction() as connection:
        async with connection.cursor() as cursor:
            await cursor.execute(
                "UPDATE orders SET state = 'PAID' WHERE id = %s AND state = 'PENDING' RETURNING id",
                (order_id,),
            )
            if await cursor.fetchone() is None:
                raise CheckoutConflict(409, {"error": "ORDER_STATE_CHANGED"})
            await cursor.execute(
                "UPDATE sagas SET step = 'PAID', updated_at = now(), lease_until = now() + interval '30 seconds' "
                "WHERE id = %s" + _epoch_clause() + " AND step = 'PAYMENT_PENDING' RETURNING id",
                (saga_id,),
            )
            if await cursor.fetchone() is None:
                raise CheckoutConflict(409, {"error": "SAGA_FENCED"})
            await _event(cursor, saga_id, "PAID", detail)


async def _allocate(saga_id: UUID, order_id: UUID, reservation_id: UUID) -> None:
    await _set_saga_step(saga_id, "ALLOCATING", {})
    fp("before_allocate")
    async with transaction() as connection:
        async with connection.cursor() as cursor:
            await cursor.execute(
                "SELECT sku, node, qty FROM reservation_lines WHERE res_id = %s ORDER BY sku, node",
                (reservation_id,),
            )
            lines = await cursor.fetchall()
            for sku, node, qty in lines:
                await cursor.execute(
                    "UPDATE stock SET reserved = reserved - %s, sold = sold + %s "
                    "WHERE sku = %s AND node = %s AND reserved >= %s",
                    (qty, qty, sku, node, qty),
                )
                if cursor.rowcount != 1:
                    raise CheckoutConflict(409, {"error": "STOCK_STATE_CHANGED"})
                if not _mutant_skip_commit_ledger():
                    await cursor.execute(
                        "INSERT INTO stock_ledger (sku, node, delta_avail, delta_res, delta_sold, reason, ref_id) "
                        "VALUES (%s, %s, 0, %s, %s, 'COMMIT', %s)",
                        (sku, node, -qty, qty, str(reservation_id)),
                    )
            await cursor.execute(
                "UPDATE orders SET state = 'ALLOCATED' WHERE id = %s AND state = 'PAID' RETURNING id",
                (order_id,),
            )
            if await cursor.fetchone() is None:
                raise CheckoutConflict(409, {"error": "ORDER_STATE_CHANGED"})
            await cursor.execute(
                "UPDATE sagas SET step = 'ALLOCATED', updated_at = now(), lease_until = now() + interval '30 seconds' "
                "WHERE id = %s" + _epoch_clause() + " AND step = 'ALLOCATING' RETURNING id",
                (saga_id,),
            )
            if await cursor.fetchone() is None:
                raise CheckoutConflict(409, {"error": "SAGA_FENCED"})
            await _event(cursor, saga_id, "ALLOCATED", {"lines": len(lines)})
    fp("after_allocate")


async def _confirm(saga_id: UUID, order_id: UUID, reservation_id: UUID) -> None:
    fp("before_confirm")
    async with transaction() as connection:
        async with connection.cursor() as cursor:
            await cursor.execute(
                "UPDATE reservations SET state = 'CONFIRMED' WHERE id = %s AND state = 'CONFIRMING' RETURNING id",
                (reservation_id,),
            )
            if await cursor.fetchone() is None:
                raise CheckoutConflict(409, {"error": "RESERVATION_STATE_CHANGED"})
            await cursor.execute(
                "UPDATE orders SET state = 'CONFIRMED' WHERE id = %s AND state = 'ALLOCATED' RETURNING id",
                (order_id,),
            )
            if await cursor.fetchone() is None:
                raise CheckoutConflict(409, {"error": "ORDER_STATE_CHANGED"})
            await cursor.execute(
                "UPDATE sagas SET step = 'CONFIRMED', updated_at = now(), lease_until = NULL "
                "WHERE id = %s" + _epoch_clause() + " AND step = 'ALLOCATED' RETURNING id",
                (saga_id,),
            )
            if await cursor.fetchone() is None:
                raise CheckoutConflict(409, {"error": "SAGA_FENCED"})
            await _event(cursor, saga_id, "CONFIRMED", {})


async def _compensate(saga_id: UUID, order_id: UUID, reservation_id: UUID) -> None:
    await _set_saga_step(saga_id, "COMPENSATING", {})
    fp("during_compensation")
    async with transaction() as connection:
        async with connection.cursor() as cursor:
            if mutant("DOUBLE_COMPENSATE"):
                won = True
            else:
                await cursor.execute(
                    "UPDATE reservations SET state = 'RELEASED' WHERE id = %s AND state = 'CONFIRMING' RETURNING id",
                    (reservation_id,),
                )
                won = await cursor.fetchone() is not None
            if won:
                await cursor.execute(
                    "SELECT sku, node, qty FROM reservation_lines WHERE res_id = %s ORDER BY sku, node",
                    (reservation_id,),
                )
                lines = await cursor.fetchall()
                for sku, node, qty in lines:
                    await cursor.execute(
                        "UPDATE stock SET available = available + %s, reserved = reserved - %s "
                        "WHERE sku = %s AND node = %s AND reserved >= %s",
                        (qty, qty, sku, node, qty),
                    )
                    if cursor.rowcount != 1:
                        raise CheckoutConflict(409, {"error": "STOCK_STATE_CHANGED"})
                    if not _mutant_skip_commit_ledger():
                        await cursor.execute(
                            "INSERT INTO stock_ledger (sku, node, delta_avail, delta_res, delta_sold, reason, ref_id) "
                            "VALUES (%s, %s, %s, %s, 0, 'COMP_RELEASE', %s)",
                            (sku, node, qty, -qty, str(reservation_id)),
                        )
                if mutant("DOUBLE_COMPENSATE"):
                    for sku, node, qty in lines:
                        await cursor.execute(
                            "INSERT INTO stock_ledger (sku, node, delta_avail, delta_res, delta_sold, reason, ref_id) "
                            "VALUES (%s, %s, %s, %s, 0, 'COMP_RELEASE', %s)",
                            (sku, node, qty, -qty, str(reservation_id)),
                        )
            await cursor.execute(
                "UPDATE orders SET state = 'PAYMENT_DECLINED' WHERE id = %s AND state = 'PENDING' RETURNING id",
                (order_id,),
            )
            await cursor.execute(
                "UPDATE sagas SET step = 'DONE', updated_at = now(), lease_until = NULL "
                "WHERE id = %s" + _epoch_clause() + " AND step = 'COMPENSATING' RETURNING id",
                (saga_id,),
            )
            await _event(cursor, saga_id, "PAYMENT_DECLINED", {"compensated": won})


def _mutant_skip_commit_ledger() -> bool:
    from app.infra.mutants import mutant

    return mutant("SKIP_COMMIT_LEDGER")


async def _run_checkout(payload: CheckoutRequest, key: str, owner_token: str, test_delay: float = 0) -> StoredResponse:
    try:
        saga_id, order_id, pay_ref, amount = await _start_checkout(payload)
        await _set_idempotency_resource(key, owner_token, order_id)
        delay = test_delay or float(os.getenv("CHECKOUT_TEST_DELAY_SECONDS", "0"))
        if delay:
            await asyncio.sleep(delay)
        await _set_saga_step(saga_id, "PAYMENT_PENDING", {})
        fp("before_payment")
        payment = await charge(pay_ref, amount)
        fp("after_payment")
        if payment.status == "UNKNOWN":
            async with transaction() as connection:
                async with connection.cursor() as cursor:
                    await cursor.execute(
                        "UPDATE orders SET state = 'PAYMENT_UNKNOWN' WHERE id = %s AND state = 'PENDING' RETURNING id",
                        (order_id,),
                    )
                    await cursor.execute(
                        "UPDATE sagas SET step = 'PAYMENT_UNKNOWN', updated_at = now(), lease_until = now() + interval '30 seconds' "
                        "WHERE id = %s AND epoch = 1 AND step = 'PAYMENT_PENDING' RETURNING id",
                        (saga_id,),
                    )
                    await _event(cursor, saga_id, "PAYMENT_UNKNOWN", {"payment_ref": pay_ref})
            return StoredResponse(202, {"order_id": str(order_id), "status": "PAYMENT_UNKNOWN", "payment_ref": pay_ref})
        if payment.status == "DECLINED":
            await _compensate(saga_id, order_id, payload.reservation_id)
            return StoredResponse(200, {"order_id": str(order_id), "status": "PAYMENT_DECLINED", "payment_ref": pay_ref})
        await _mark_paid(saga_id, order_id, {"payment_ref": pay_ref})
        await _allocate(saga_id, order_id, payload.reservation_id)
        await _confirm(saga_id, order_id, payload.reservation_id)
        return StoredResponse(200, {"order_id": str(order_id), "status": "CONFIRMED", "payment_ref": pay_ref})
    except CheckoutConflict as conflict:
        return StoredResponse(conflict.status_code, conflict.body)


async def _run_idempotent_checkout(payload: CheckoutRequest, key: str, test_delay: float = 0) -> StoredResponse:
    request_hash = _checkout_hash(payload)
    deadline = asyncio.get_running_loop().time() + CHECKOUT_IDEMPOTENCY_WAIT_SECONDS
    while True:
        ownership, row = await _claim_idempotency(key, request_hash)
        if ownership == "OWNER":
            owner_token = row
            try:
                response = await _run_checkout(payload, key, owner_token, test_delay)
                if not await _mark_idempotency_done(key, owner_token, response):
                    raise LostIdempotencyOwnership
                return response
            except LostIdempotencyOwnership:
                continue
            except Exception:
                await _delete_retryable_idempotency(key, owner_token)
                raise
        if ownership == "RETRY":
            continue
        stored_hash, status, response_code, response_body, _updated_at = row
        if stored_hash != request_hash:
            return StoredResponse(422, {"error": "IDEMPOTENCY_KEY_REUSED"})
        if status == "DONE":
            return StoredResponse(response_code, response_body)
        if asyncio.get_running_loop().time() >= deadline:
            order_id = await _in_progress_order(key)
            body = {"status": "IN_PROGRESS"}
            if order_id is not None:
                body["order_id"] = str(order_id)
            return StoredResponse(202, body)
        await asyncio.sleep(0.05)


@router.post("/checkout")
async def checkout(
    payload: CheckoutRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    x_test_checkout_delay: float | None = Header(default=None, alias="X-Test-Checkout-Delay"),
):
    if not idempotency_key:
        raise HTTPException(status_code=400, detail="Idempotency-Key is required")
    test_delay = x_test_checkout_delay if os.getenv("ENABLE_TEST_ENDPOINTS") == "1" else 0
    response = await _run_idempotent_checkout(payload, idempotency_key, test_delay or 0)
    return JSONResponse(status_code=response.status_code, content=response.body)


@router.get("/orders/{order_id}")
async def get_order(order_id: UUID):
    async with transaction() as connection:
        async with connection.cursor() as cursor:
            await cursor.execute(
                "SELECT id, reservation_id, state, payment_ref, total, created_at FROM orders WHERE id = %s",
                (order_id,),
            )
            row = await cursor.fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="order not found")
    return {"order_id": str(row[0]), "reservation_id": str(row[1]), "state": row[2], "payment_ref": row[3], "total": str(row[4]), "created_at": row[5].isoformat()}


@router.get("/orders/{order_id}/timeline")
async def order_timeline(order_id: UUID):
    async with transaction() as connection:
        async with connection.cursor() as cursor:
            await cursor.execute("SELECT id FROM sagas WHERE order_id = %s", (order_id,))
            row = await cursor.fetchone()
            if row is None:
                raise HTTPException(status_code=404, detail="saga not found")
            await cursor.execute("SELECT seq, step, detail, ts FROM saga_events WHERE saga_id = %s ORDER BY seq", (row[0],))
            events = [{"seq": item[0], "step": item[1], "detail": item[2], "ts": item[3].isoformat()} for item in await cursor.fetchall()]
    return {"order_id": str(order_id), "events": events}


@router.get("/orders/{order_id}/allocation-explanation")
async def allocation_explanation(order_id: UUID):
    async with transaction() as connection:
        async with connection.cursor() as cursor:
            await cursor.execute(
                "SELECT r.plan_json FROM orders AS o JOIN reservations AS r ON r.id = o.reservation_id WHERE o.id = %s",
                (order_id,),
            )
            row = await cursor.fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="order not found")
    record = row[0] if isinstance(row[0], dict) else {"plan": row[0]}
    return record.get("explanation", {})
