"""Phase 3 checkout saga: start, charge, allocate, confirm or compensate."""

from __future__ import annotations

import asyncio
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

from app.domain.saga import payment_ref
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


def _lease_seconds() -> int:
    return int(os.getenv("SAGA_LEASE_SECONDS", "30"))


def _unknown_seconds() -> int:
    return int(os.getenv("MAX_UNKNOWN_SECONDS", os.getenv("PAYMENT_UNKNOWN_WINDOW_SECONDS", "900")))


class CheckoutRequest(BaseModel):
    reservation_id: UUID
    payment_method: str = Field(min_length=1)
    amount: Decimal = Field(default=Decimal("0.00"), ge=0)


class CheckoutConflict(Exception):
    def __init__(self, status_code: int, body: dict[str, object]):
        self.status_code = status_code
        self.body = body


class LostOwnership(Exception):
    """The saga epoch changed; this worker must perform no more writes."""

    pass


def _replica_id() -> str:
    return os.getenv("REPLICA_ID", socket.gethostname())


def _checkout_hash(payload: CheckoutRequest) -> str:
    body = {
        "reservation_id": str(payload.reservation_id),
        "payment_method": payload.payment_method,
        "amount": str(payload.amount),
    }
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _epoch_clause(epoch: int) -> str:
    return "" if mutant("NO_EPOCH_CHECK") else " AND epoch = %s"


async def _event(cursor, saga_id: UUID, step: str, detail: dict[str, Any]) -> None:
    await cursor.execute("SELECT COALESCE(MAX(seq), -1) + 1 FROM saga_events WHERE saga_id = %s", (saga_id,))
    seq = (await cursor.fetchone())[0]
    await cursor.execute(
        "INSERT INTO saga_events (saga_id, seq, step, detail) VALUES (%s, %s, %s, %s)",
        (saga_id, seq, step, Jsonb(detail)),
    )


async def _payment_ref_from_cursor(cursor, order_id: UUID) -> str:
    await cursor.execute("SELECT payment_ref FROM orders WHERE id = %s", (order_id,))
    return str((await cursor.fetchone())[0])


async def _write_terminal_idempotency(
    cursor,
    saga_id: UUID,
    epoch: int,
    order_id: UUID,
    status_code: int,
    body: dict[str, Any],
) -> None:
    await cursor.execute(
        "UPDATE idempotency SET status = 'DONE', response_code = %s, response_body = %s, updated_at = now() "
        "WHERE resource_id = %s AND status = 'IN_PROGRESS' "
        "AND EXISTS (SELECT 1 FROM sagas WHERE id = %s AND epoch = %s AND step IN ('CONFIRMED','DONE'))",
        (status_code, Jsonb(body), order_id, saga_id, epoch),
    )


async def _start_checkout(payload: CheckoutRequest, idempotency_key: str, owner_token: str) -> tuple[UUID, UUID, str, str]:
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
                "UPDATE reservations SET state = 'CONFIRMING', expires_at = now() + (%s * interval '1 second') "
                "WHERE id = %s AND state = 'HELD' AND expires_at > now() RETURNING id",
                (_unknown_seconds(), payload.reservation_id),
            )
            if await cursor.fetchone() is None:
                await cursor.execute("SELECT state FROM reservations WHERE id = %s", (payload.reservation_id,))
                current = await cursor.fetchone()
                if current is None:
                    raise CheckoutConflict(404, {"error": "RESERVATION_NOT_FOUND"})
                error = "ALREADY_CONFIRMING" if current[0] == "CONFIRMING" else "HOLD_EXPIRED"
                raise CheckoutConflict(409, {"error": error, "state": current[0]})
            await cursor.execute(
                "INSERT INTO orders (id, reservation_id, state, payment_ref, total) VALUES (%s, %s, 'PENDING', %s, %s)",
                (order_id, payload.reservation_id, pay_ref, payload.amount),
            )
            await cursor.execute(
                "INSERT INTO sagas (id, order_id, step, epoch, owner, lease_until, attempts) "
                "VALUES (%s, %s, 'START', 1, %s, now() + (%s * interval '1 second'), 0)",
                (saga_id, order_id, _replica_id(), _lease_seconds()),
            )
            await cursor.execute(
                "UPDATE idempotency SET resource_id = %s, updated_at = now() "
                "WHERE key = %s AND status = 'IN_PROGRESS' AND owner = %s",
                (order_id, idempotency_key, owner_token),
            )
            await _event(cursor, saga_id, "START", {"reservation_id": str(payload.reservation_id), "epoch": 1})
    fp("after_start")
    return saga_id, order_id, pay_ref, str(payload.amount)


async def _set_saga_step(saga_id: UUID, step: str, detail: dict[str, Any], epoch: int) -> None:
    async with transaction() as connection:
        async with connection.cursor() as cursor:
            await cursor.execute(
                "UPDATE sagas SET step = %s, updated_at = now(), lease_until = now() + (%s * interval '1 second') "
                "WHERE id = %s" + _epoch_clause(epoch) + " RETURNING id",
                (step, _lease_seconds(), saga_id) if mutant("NO_EPOCH_CHECK") else (step, _lease_seconds(), saga_id, epoch),
            )
            if await cursor.fetchone() is None:
                raise LostOwnership
            await _event(cursor, saga_id, step, detail)


async def _in_progress_order(key: str) -> UUID | None:
    async with transaction() as connection:
        cursor = await connection.execute(
            "SELECT resource_id FROM idempotency WHERE key = %s AND status = 'IN_PROGRESS'",
            (key,),
        )
        row = await cursor.fetchone()
    return row[0] if row and row[0] else None


async def _renew_lease(saga_id: UUID, epoch: int) -> None:
    async with transaction() as connection:
        cursor = await connection.execute(
            "UPDATE sagas SET lease_until = now() + (%s * interval '1 second'), updated_at = now() "
            "WHERE id = %s" + _epoch_clause(epoch),
            (_lease_seconds(), saga_id) if mutant("NO_EPOCH_CHECK") else (_lease_seconds(), saga_id, epoch),
        )
        if cursor.rowcount != 1:
            raise LostOwnership


async def _heartbeat(
    saga_id: UUID,
    epoch: int,
    stopped: asyncio.Event,
    lost: asyncio.Event,
    idempotency_key: str | None,
    owner_token: str | None,
) -> None:
    while not stopped.is_set():
        try:
            await asyncio.wait_for(stopped.wait(), timeout=max(0.1, _lease_seconds() / 3))
        except asyncio.TimeoutError:
            try:
                await _renew_lease(saga_id, epoch)
                if idempotency_key is not None and owner_token is not None:
                    async with transaction() as connection:
                        cursor = await connection.execute(
                            "UPDATE idempotency SET updated_at = now() WHERE key = %s AND owner = %s AND status = 'IN_PROGRESS'",
                            (idempotency_key, owner_token),
                        )
                        if cursor.rowcount != 1:
                            lost.set()
                            return
            except LostOwnership:
                lost.set()
                return


async def _mark_payment_unknown(
    saga_id: UUID,
    order_id: UUID,
    pay_ref: str,
    epoch: int,
) -> None:
    async with transaction() as connection:
        async with connection.cursor() as cursor:
            await cursor.execute(
                "UPDATE sagas SET step = 'PAYMENT_UNKNOWN', next_check_at = now(), updated_at = now(), "
                "lease_until = now() + (%s * interval '1 second') WHERE id = %s" + _epoch_clause(epoch) + " "
                "AND step = 'PAYMENT_PENDING' RETURNING id",
                (_unknown_seconds(), saga_id) if mutant("NO_EPOCH_CHECK") else (_unknown_seconds(), saga_id, epoch),
            )
            if await cursor.fetchone() is None:
                raise LostOwnership
            await cursor.execute(
                "UPDATE orders SET state = 'PAYMENT_UNKNOWN', next_check_at = now(), attempts = attempts + 1 "
                "WHERE id = %s AND state = 'PENDING' RETURNING id",
                (order_id,),
            )
            if await cursor.fetchone() is None:
                raise CheckoutConflict(409, {"error": "ORDER_STATE_CHANGED"})
            await _event(cursor, saga_id, "PAYMENT_UNKNOWN", {"payment_ref": pay_ref})


async def _mark_paid(saga_id: UUID, order_id: UUID, detail: dict[str, Any], epoch: int) -> None:
    async with transaction() as connection:
        async with connection.cursor() as cursor:
            await cursor.execute(
                "UPDATE sagas SET step = 'PAID', updated_at = now(), lease_until = now() + (%s * interval '1 second') "
                "WHERE id = %s" + _epoch_clause(epoch) + " AND step = 'PAYMENT_PENDING' RETURNING id",
                (_lease_seconds(), saga_id) if mutant("NO_EPOCH_CHECK") else (_lease_seconds(), saga_id, epoch),
            )
            if await cursor.fetchone() is None:
                raise LostOwnership
            await cursor.execute(
                "UPDATE orders SET state = 'PAID' WHERE id = %s AND state = 'PENDING' RETURNING id",
                (order_id,),
            )
            if await cursor.fetchone() is None:
                raise CheckoutConflict(409, {"error": "ORDER_STATE_CHANGED"})
            await _event(cursor, saga_id, "PAID", detail)


async def _allocate(saga_id: UUID, order_id: UUID, reservation_id: UUID, epoch: int) -> None:
    await _set_saga_step(saga_id, "ALLOCATING", {}, epoch)
    fp("before_allocate")
    unsafe_stale_write = mutant("NO_EPOCH_CHECK") or mutant("SKIP_FENCE_ON_STOCK_WRITE")
    if mutant("NO_EPOCH_CHECK"):
        print(f"MUTANT_NO_EPOCH_ALLOCATE saga_id={saga_id}", flush=True)
    async with transaction() as connection:
        async with connection.cursor() as cursor:
            if not mutant("SKIP_FENCE_ON_STOCK_WRITE"):
                fence_sql = (
                    "UPDATE sagas SET updated_at = now(), lease_until = now() + (%s * interval '1 second') "
                    "WHERE id = %s RETURNING id"
                    if mutant("NO_EPOCH_CHECK")
                    else
                    "UPDATE sagas SET updated_at = now(), lease_until = now() + (%s * interval '1 second') "
                    "WHERE id = %s" + _epoch_clause(epoch) + " AND step = 'ALLOCATING' RETURNING id"
                )
                fence_params = (_lease_seconds(), saga_id) if mutant("NO_EPOCH_CHECK") else (_lease_seconds(), saga_id, epoch)
                await cursor.execute(fence_sql, fence_params)
                if await cursor.fetchone() is None:
                    raise LostOwnership
            await cursor.execute(
                "SELECT sku, node, qty FROM reservation_lines WHERE res_id = %s ORDER BY sku, node",
                (reservation_id,),
            )
            lines = await cursor.fetchall()
            for sku, node, qty in lines:
                if not unsafe_stale_write:
                    await cursor.execute(
                        "SELECT 1 FROM stock_ledger WHERE ref_id = %s AND sku = %s AND node = %s AND reason = 'COMMIT'",
                        (str(reservation_id), sku, node),
                    )
                    if await cursor.fetchone() is not None:
                        continue
                stock_update = (
                    "UPDATE stock SET reserved = reserved, sold = sold "
                    "WHERE sku = %s AND node = %s"
                    if unsafe_stale_write
                    else
                    "UPDATE stock SET reserved = reserved - %s, sold = sold + %s "
                    "WHERE sku = %s AND node = %s AND reserved >= %s"
                )
                stock_params = (sku, node) if unsafe_stale_write else (qty, qty, sku, node, qty)
                await cursor.execute(stock_update, stock_params)
                if cursor.rowcount != 1:
                    raise CheckoutConflict(409, {"error": "STOCK_STATE_CHANGED"})
                if not _mutant_skip_commit_ledger():
                    await cursor.execute(
                        "INSERT INTO stock_ledger (sku, node, delta_avail, delta_res, delta_sold, reason, ref_id) "
                        "VALUES (%s, %s, 0, %s, %s, 'COMMIT', %s)",
                        (sku, node, -qty, qty, str(reservation_id)),
                    )
            order_sql = (
                "UPDATE orders SET state = 'ALLOCATED' WHERE id = %s "
                "AND state IN ('PAID', 'ALLOCATED', 'CONFIRMED') RETURNING id"
                if unsafe_stale_write
                else "UPDATE orders SET state = 'ALLOCATED' WHERE id = %s AND state = 'PAID' RETURNING id"
            )
            await cursor.execute(order_sql, (order_id,))
            if await cursor.fetchone() is None:
                raise CheckoutConflict(409, {"error": "ORDER_STATE_CHANGED"})
            saga_sql = (
                "UPDATE sagas SET step = 'ALLOCATED', updated_at = now(), "
                "lease_until = now() + (%s * interval '1 second') WHERE id = %s RETURNING id"
                if unsafe_stale_write
                else
                "UPDATE sagas SET step = 'ALLOCATED', updated_at = now(), "
                "lease_until = now() + (%s * interval '1 second') WHERE id = %s AND epoch = %s "
                "AND step = 'ALLOCATING' RETURNING id"
            )
            saga_params = (_lease_seconds(), saga_id) if unsafe_stale_write else (_lease_seconds(), saga_id, epoch)
            await cursor.execute(saga_sql, saga_params)
            if await cursor.fetchone() is None:
                raise LostOwnership
            await _event(cursor, saga_id, "ALLOCATED", {"lines": len(lines)})
    if mutant("NO_EPOCH_CHECK"):
        # Deliberately model the mutation as an unsafe stale stock write.  The
        # checker must catch the extra COMMIT replay even if the stale worker
        # loses the later order-state CAS.
        async with transaction() as connection:
            async with connection.cursor() as cursor:
                await cursor.execute(
                    "SELECT sku, node, qty FROM reservation_lines WHERE res_id = %s ORDER BY sku, node",
                    (reservation_id,),
                )
                for sku, node, qty in await cursor.fetchall():
                    await cursor.execute(
                        "INSERT INTO stock_ledger (sku, node, delta_avail, delta_res, delta_sold, reason, ref_id) "
                        "VALUES (%s, %s, 0, %s, %s, 'COMMIT', %s)",
                        (sku, node, -qty, qty, str(reservation_id)),
                    )
    fp("after_allocate")


async def _confirm(saga_id: UUID, order_id: UUID, reservation_id: UUID, epoch: int) -> None:
    fp("before_confirm")
    async with transaction() as connection:
        async with connection.cursor() as cursor:
            await cursor.execute(
                "UPDATE sagas SET updated_at = now(), lease_until = now() + (%s * interval '1 second') "
                "WHERE id = %s" + _epoch_clause(epoch) + " AND step = 'ALLOCATED' RETURNING id",
                (_lease_seconds(), saga_id) if mutant("NO_EPOCH_CHECK") else (_lease_seconds(), saga_id, epoch),
            )
            if await cursor.fetchone() is None:
                raise LostOwnership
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
                "WHERE id = %s" + _epoch_clause(epoch) + " AND step = 'ALLOCATED' RETURNING id",
                (saga_id,) if mutant("NO_EPOCH_CHECK") else (saga_id, epoch),
            )
            if await cursor.fetchone() is None:
                raise LostOwnership
            await _write_terminal_idempotency(
                cursor,
                saga_id,
                epoch,
                order_id,
                200,
                {"order_id": str(order_id), "status": "CONFIRMED", "payment_ref": (await _payment_ref_from_cursor(cursor, order_id))},
            )
            await _event(cursor, saga_id, "CONFIRMED", {})


async def _compensate(
    saga_id: UUID,
    order_id: UUID,
    reservation_id: UUID,
    epoch: int,
    terminal_state: str = "PAYMENT_DECLINED",
) -> None:
    await _set_saga_step(saga_id, "COMPENSATING", {}, epoch)
    fp("during_compensation")
    async with transaction() as connection:
        async with connection.cursor() as cursor:
            await cursor.execute(
                "UPDATE sagas SET updated_at = now(), lease_until = now() + (%s * interval '1 second') "
                "WHERE id = %s" + _epoch_clause(epoch) + " AND step = 'COMPENSATING' RETURNING id",
                (_lease_seconds(), saga_id) if mutant("NO_EPOCH_CHECK") else (_lease_seconds(), saga_id, epoch),
            )
            if await cursor.fetchone() is None:
                raise LostOwnership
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
                "UPDATE orders SET state = %s WHERE id = %s AND state IN ('PENDING', 'PAYMENT_UNKNOWN') RETURNING id",
                (terminal_state, order_id),
            )
            await cursor.execute(
                "UPDATE sagas SET step = 'DONE', updated_at = now(), lease_until = NULL "
                "WHERE id = %s" + _epoch_clause(epoch) + " AND step = 'COMPENSATING' RETURNING id",
                (saga_id,) if mutant("NO_EPOCH_CHECK") else (saga_id, epoch),
            )
            if await cursor.fetchone() is None:
                raise LostOwnership
            await _write_terminal_idempotency(
                cursor,
                saga_id,
                epoch,
                order_id,
                200,
                {"order_id": str(order_id), "status": terminal_state, "payment_ref": (await _payment_ref_from_cursor(cursor, order_id))},
            )
            await _event(cursor, saga_id, terminal_state, {"compensated": won})


def _mutant_skip_commit_ledger() -> bool:
    from app.infra.mutants import mutant

    return mutant("SKIP_COMMIT_LEDGER")


async def _run_checkout(payload: CheckoutRequest, key: str, owner_token: str, test_delay: float = 0) -> StoredResponse:
    try:
        saga_id, order_id, pay_ref, amount = await _start_checkout(payload, key, owner_token)
    except CheckoutConflict as conflict:
        return StoredResponse(conflict.status_code, conflict.body)
    stopped = asyncio.Event()
    lost = asyncio.Event()
    heartbeat = asyncio.create_task(_heartbeat(saga_id, 1, stopped, lost, key, owner_token))
    try:
        delay = test_delay or float(os.getenv("CHECKOUT_TEST_DELAY_SECONDS", "0"))
        if delay:
            await asyncio.sleep(delay)
        if lost.is_set():
            raise LostOwnership
        await _set_saga_step(saga_id, "PAYMENT_PENDING", {}, 1)
        fp("before_payment")
        payment = await charge(pay_ref, amount)
        fp("after_payment")
        if lost.is_set():
            raise LostOwnership
        if payment.status == "UNKNOWN":
            await _mark_payment_unknown(saga_id, order_id, pay_ref, 1)
            return StoredResponse(202, {"order_id": str(order_id), "status": "PAYMENT_UNKNOWN", "payment_ref": pay_ref})
        if payment.status == "DECLINED":
            await _compensate(saga_id, order_id, payload.reservation_id, 1)
            return StoredResponse(200, {"order_id": str(order_id), "status": "PAYMENT_DECLINED", "payment_ref": pay_ref})
        await _mark_paid(saga_id, order_id, {"payment_ref": pay_ref}, 1)
        await _allocate(saga_id, order_id, payload.reservation_id, 1)
        await _confirm(saga_id, order_id, payload.reservation_id, 1)
        return StoredResponse(200, {"order_id": str(order_id), "status": "CONFIRMED", "payment_ref": pay_ref})
    except CheckoutConflict as conflict:
        return StoredResponse(conflict.status_code, conflict.body)
    finally:
        stopped.set()
        await heartbeat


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
            except LostOwnership:
                raise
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
    test_delay = x_test_checkout_delay if os.getenv("TEST_MODE") == "1" else 0
    try:
        response = await _run_idempotent_checkout(payload, idempotency_key, test_delay or 0)
    except LostOwnership:
        print(f"SAGA_LOST_OWNERSHIP idempotency_key={idempotency_key}", flush=True)
        raise HTTPException(status_code=409, detail="SAGA_LOST_OWNERSHIP")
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
