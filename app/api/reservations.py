"""Reservation HTTP endpoints and their small SQL transaction helpers."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import hashlib
import json
import os
import socket
from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from psycopg.errors import UniqueViolation
from psycopg.types.json import Jsonb

from app.domain.allocator import CartLine, Node, StockSnapshot, plan
from app.infra.db import transaction
from app.infra.failpoints import fp
from app.infra.mutants import mutant


router = APIRouter()
MAX_RESERVATION_ATTEMPTS = 10
IDEMPOTENCY_WAIT_SECONDS = 10.0
IDEMPOTENCY_STALE_SECONDS = 5


class RequestLine(BaseModel):
    sku: str = Field(min_length=1)
    qty: int = Field(ge=1)


class ReservationRequest(BaseModel):
    cart_id: str = Field(min_length=1)
    lines: list[RequestLine] = Field(min_length=1)
    customer_x: float = 0.0
    customer_y: float = 0.0


@dataclass(frozen=True)
class StoredResponse:
    status_code: int
    body: dict[str, Any]


class ContentionFailure(Exception):
    pass


class LostIdempotencyOwnership(Exception):
    pass


def _replica_id() -> str:
    return os.getenv("REPLICA_ID", socket.gethostname())


def _owner_token() -> str:
    return f"{_replica_id()}:{uuid4()}"


def _normalized_lines(payload: ReservationRequest) -> list[CartLine]:
    quantities: dict[str, int] = {}
    order: list[str] = []
    for line in payload.lines:
        if line.sku not in quantities:
            order.append(line.sku)
        quantities[line.sku] = quantities.get(line.sku, 0) + line.qty
    return [CartLine(sku=sku, qty=quantities[sku]) for sku in order]


def _request_hash(payload: ReservationRequest) -> str:
    lines = sorted(_normalized_lines(payload), key=lambda line: line.sku)
    body = {
        "cart_id": payload.cart_id,
        "lines": [{"sku": line.sku, "qty": line.qty} for line in lines],
        "customer_x": payload.customer_x,
        "customer_y": payload.customer_y,
    }
    encoded = json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


async def _snapshot(connection, skus: list[str]):
    async with connection.cursor() as cursor:
        await cursor.execute(
            """
            SELECT s.sku, s.node, s.available, s.safety, n.x, n.y
                 , (SELECT COALESCE(MAX(id), 0) FROM stock_ledger) AS ledger_watermark
                 , now() AS decision_at
                 , pg_current_snapshot()::text AS ledger_snapshot
                 , pg_current_xact_id() AS decision_xid
            FROM stock AS s
            JOIN nodes AS n ON n.node = s.node
            WHERE s.sku = ANY(%s)
            ORDER BY s.sku, s.node
            """,
            (skus,),
        )
        rows = await cursor.fetchall()
    stocks = [
        StockSnapshot(sku=row[0], node=row[1], available=row[2], safety=0 if mutant("PLAN_IGNORES_SAFETY") else row[3])
        for row in rows
    ]
    nodes = [Node(node=row[1], x=float(row[4]), y=float(row[5])) for row in rows]
    unique_nodes = {node.node: node for node in nodes}
    watermark = int(rows[0][6]) if rows else 0
    decision_at = rows[0][7].isoformat() if rows else None
    ledger_snapshot = rows[0][8] if rows else None
    decision_xid = int(rows[0][9]) if rows else None
    return (
        stocks,
        list(unique_nodes.values()),
        {sku for sku, *_ in rows},
        watermark,
        decision_at,
        ledger_snapshot,
        decision_xid,
    )


async def _decision_metadata(connection) -> tuple[int, str, str, int]:
    async with connection.cursor() as cursor:
        await cursor.execute(
            "SELECT COALESCE(MAX(id), 0), now(), pg_current_snapshot()::text, pg_current_xact_id() "
            "FROM stock_ledger"
        )
        watermark, decision_at, ledger_snapshot, decision_xid = await cursor.fetchone()
    return int(watermark), decision_at.isoformat(), ledger_snapshot, int(decision_xid)


def _decision_response(
    status_code: int,
    body: dict[str, Any],
    watermark: int,
    decision_at: str,
    ledger_snapshot: str,
    decision_xid: int,
) -> StoredResponse:
    return StoredResponse(
        status_code,
        {
            **body,
            "ledger_watermark": watermark,
            "decision_at": decision_at,
            "ledger_snapshot": ledger_snapshot,
            "decision_xid": decision_xid,
        },
    )


async def _reserve_transaction(
    connection,
    payload: ReservationRequest,
    idempotency_key: str,
) -> StoredResponse:
    lines = _normalized_lines(payload)
    (
        stocks,
        nodes,
        known_skus,
        decision_watermark,
        decision_at,
        ledger_snapshot,
        decision_xid,
    ) = await _snapshot(
        connection, [line.sku for line in lines]
    )
    missing = [line.sku for line in lines if line.sku not in known_skus]
    if missing:
        return StoredResponse(422, {"error": "UNKNOWN_SKU", "skus": missing})
    selected = plan(
        lines,
        stocks,
        nodes,
        customer_x=payload.customer_x,
        customer_y=payload.customer_y,
    )
    if selected is None:
        return _decision_response(
            409,
            {"error": "OUT_OF_STOCK"},
            decision_watermark,
            decision_at,
            ledger_snapshot,
            decision_xid,
        )

    delay = float(os.getenv("RESERVE_TEST_DELAY_SECONDS", "0"))
    if delay:
        await asyncio.sleep(delay)

    reservation_id = uuid4()
    ttl = int(os.getenv("RESERVATION_TTL_SECONDS", "300"))
    async with connection.cursor() as cursor:
        await cursor.execute(
            """
            INSERT INTO reservations
                (id, cart_id, idempotency_key, state, expires_at, plan_json)
            VALUES (%s, %s, %s, 'HELD', now() + (%s * interval '1 second'), %s)
            RETURNING expires_at
            """,
            (
                reservation_id,
                payload.cart_id,
                idempotency_key,
                ttl,
                Jsonb(selected.as_record(stocks)),
            ),
        )
        expires_at = (await cursor.fetchone())[0]
        for line in selected.lines:
            await cursor.execute(
                "INSERT INTO reservation_lines (res_id, sku, node, qty) VALUES (%s, %s, %s, %s)",
                (reservation_id, line.sku, line.node, line.qty),
            )

        lock_lines = list(selected.lines)
        if not mutant("UNSORTED_LOCK_ORDER"):
            lock_lines.sort(key=lambda line: (line.sku, line.node))
        for line in lock_lines:
            if mutant("NON_ATOMIC_RESERVE"):
                await cursor.execute(
                    "SELECT available FROM stock WHERE sku = %s AND node = %s",
                    (line.sku, line.node),
                )
                await cursor.fetchone()
                await cursor.execute(
                    "UPDATE stock SET available = available - %s, reserved = reserved + %s "
                    "WHERE sku = %s AND node = %s",
                    (line.qty, line.qty, line.sku, line.node),
                )
            else:
                safety_predicate = "" if mutant("SKIP_SAFETY_PREDICATE") else "AND available - %s >= safety"
                params = (line.qty, line.qty, line.sku, line.node)
                if safety_predicate:
                    params += (line.qty,)
                await cursor.execute(
                    "UPDATE stock SET available = available - %s, reserved = reserved + %s "
                    "WHERE sku = %s AND node = %s " + safety_predicate,
                    params,
                )
            if cursor.rowcount != 1:
                raise ContentionFailure
            if not mutant("SKIP_LEDGER_WRITE"):
                await cursor.execute(
                    """
                    INSERT INTO stock_ledger
                        (sku, node, delta_avail, delta_res, delta_sold, reason, ref_id)
                    VALUES (%s, %s, %s, %s, 0, 'RESERVE', %s)
                    """,
                    (line.sku, line.node, -line.qty, line.qty, str(reservation_id)),
                )
    fp("after_reservation_stock")
    watermark, decision_at, ledger_snapshot, decision_xid = await _decision_metadata(connection)
    return _decision_response(
        201,
        {
            "reservation_id": str(reservation_id),
            "expires_at": expires_at.isoformat(),
            "plan": selected.as_json(),
            "explanation": selected.explanation.as_json(),
            "split": selected.split,
            "proven_optimal": selected.proven_optimal,
        },
        watermark,
        decision_at,
        ledger_snapshot,
        decision_xid,
    )


async def _claim_idempotency(key: str, request_hash: str):
    owner_token = _owner_token()
    async with transaction() as connection:
        async with connection.cursor() as cursor:
            await cursor.execute(
                """
                INSERT INTO idempotency
                    (key, request_hash, status, response_code, response_body, owner, updated_at)
                VALUES (%s, %s, 'IN_PROGRESS', 0, '{}'::jsonb, %s, now())
                ON CONFLICT (key) DO NOTHING
                RETURNING key
                """,
                (key, request_hash, owner_token),
            )
            if await cursor.fetchone():
                return "OWNER", owner_token
            await cursor.execute(
                "SELECT request_hash, status, response_code, response_body, updated_at "
                "FROM idempotency WHERE key = %s",
                (key,),
            )
            row = await cursor.fetchone()
            if row is None:
                return "RETRY", None
            stored_hash, status, _response_code, _response_body, updated_at = row
            if status == "FAILED_RETRYABLE":
                await cursor.execute(
                    "DELETE FROM idempotency WHERE key = %s AND status = 'FAILED_RETRYABLE' RETURNING key",
                    (key,),
                )
                return "RETRY", None
            if (mutant("IDEMPOTENCY_SKIP_HASH_CHECK") or stored_hash == request_hash) and status == "IN_PROGRESS":
                await cursor.execute(
                    """
                    UPDATE idempotency
                    SET owner = %s, updated_at = now()
                    WHERE key = %s
                      AND request_hash = %s
                      AND status = 'IN_PROGRESS'
                      AND updated_at < now() - (%s * interval '1 second')
                      AND updated_at = %s
                    RETURNING key
                    """,
                    (owner_token, key, stored_hash if mutant("IDEMPOTENCY_SKIP_HASH_CHECK") else request_hash, IDEMPOTENCY_STALE_SECONDS, updated_at),
                )
                if await cursor.fetchone():
                    return "OWNER", owner_token
            return "EXISTING", row


async def _mark_idempotency_done(key: str, owner_token: str, response: StoredResponse) -> bool:
    async with transaction() as connection:
        cursor = await connection.execute(
            "UPDATE idempotency SET status = 'DONE', response_code = %s, response_body = %s, updated_at = now() "
            "WHERE key = %s AND status = 'IN_PROGRESS' AND owner = %s",
            (response.status_code, Jsonb(response.body), key, owner_token),
        )
        return cursor.rowcount == 1


async def _delete_retryable_idempotency(key: str, owner_token: str) -> None:
    async with transaction() as connection:
        await connection.execute(
            "DELETE FROM idempotency WHERE key = %s AND status = 'IN_PROGRESS' AND owner = %s",
            (key, owner_token),
        )


async def _existing_reservation_response(key: str) -> StoredResponse | None:
    async with transaction() as connection:
        async with connection.cursor() as cursor:
            await cursor.execute(
                "SELECT id, expires_at, plan_json FROM reservations WHERE idempotency_key = %s",
                (key,),
            )
            row = await cursor.fetchone()
            if row is None:
                return None
            if mutant("REPLAY_EXTENDS_HOLD"):
                await cursor.execute(
                    "UPDATE reservations SET expires_at = now() + (%s * interval '1 second') WHERE id = %s",
                    (int(os.getenv("RESERVATION_TTL_SECONDS", "300")), row[0]),
                )
                await cursor.execute("SELECT expires_at FROM reservations WHERE id=%s", (row[0],))
                row = (row[0], (await cursor.fetchone())[0], row[2])
            await cursor.execute(
                "SELECT COALESCE(MAX(id), 0), COALESCE(MAX(ts), now()), pg_current_snapshot()::text, pg_current_xact_id() "
                "FROM stock_ledger WHERE ref_id = %s",
                (str(row[0]),),
            )
            watermark, decision_at, ledger_snapshot, decision_xid = await cursor.fetchone()
    record = row[2] if isinstance(row[2], dict) else {"plan": row[2]}
    return _decision_response(
        201,
        {
            "reservation_id": str(row[0]),
            "expires_at": row[1].isoformat(),
            "plan": record.get("plan", []),
            "explanation": record.get("explanation", {}),
            "split": record.get("split", False),
            "proven_optimal": record.get("proven_optimal", True),
        },
        int(watermark),
        decision_at.isoformat(),
        ledger_snapshot,
        int(decision_xid),
    )


async def _run_idempotent_reservation(payload: ReservationRequest, key: str) -> StoredResponse:
    request_hash = _request_hash(payload)
    deadline = asyncio.get_running_loop().time() + IDEMPOTENCY_WAIT_SECONDS
    while True:
        ownership, row = await _claim_idempotency(key, request_hash)
        if ownership == "OWNER":
            owner_token = row
            try:
                delay = float(os.getenv("IDEMPOTENCY_TEST_DELAY_SECONDS", "0"))
                if delay:
                    await asyncio.sleep(delay)
                for _ in range(MAX_RESERVATION_ATTEMPTS):
                    try:
                        async with transaction() as connection:
                            response = await _reserve_transaction(connection, payload, key)
                            cursor = await connection.execute(
                                "UPDATE idempotency SET status = 'DONE', response_code = %s, response_body = %s, updated_at = now() "
                                "WHERE key = %s AND status = 'IN_PROGRESS' AND owner = %s",
                                (response.status_code, Jsonb(response.body), key, owner_token),
                            )
                            if cursor.rowcount != 1:
                                raise LostIdempotencyOwnership
                            return response
                    except ContentionFailure:
                        continue
                try:
                    async with transaction() as connection:
                        response = await _reserve_transaction(connection, payload, key)
                except ContentionFailure:
                    response = None
                if response is None:
                    async with transaction() as connection:
                        watermark, decision_at, ledger_snapshot, decision_xid = await _decision_metadata(connection)
                    response = _decision_response(
                        409,
                        {"error": "OUT_OF_STOCK"},
                        watermark,
                        decision_at,
                        ledger_snapshot,
                        decision_xid,
                    )
                if not await _mark_idempotency_done(key, owner_token, response):
                    raise LostIdempotencyOwnership
                return response
            except LostIdempotencyOwnership:
                deadline = asyncio.get_running_loop().time() + IDEMPOTENCY_WAIT_SECONDS
                continue
            except UniqueViolation:
                response = await _existing_reservation_response(key)
                if response is not None:
                    if not await _mark_idempotency_done(key, owner_token, response):
                        continue
                    return response
                await _delete_retryable_idempotency(key, owner_token)
                continue
            except Exception:
                await _delete_retryable_idempotency(key, owner_token)
                raise
        if ownership == "RETRY":
            continue
        stored_hash, status, response_code, response_body, _updated_at = row
        if stored_hash != request_hash and not mutant("IDEMPOTENCY_SKIP_HASH_CHECK"):
            return StoredResponse(422, {"error": "IDEMPOTENCY_KEY_REUSED"})
        if status == "DONE":
            if mutant("REPLAY_EXTENDS_HOLD"):
                replay = await _existing_reservation_response(key)
                if replay is not None:
                    return replay
            return StoredResponse(response_code, response_body)
        if asyncio.get_running_loop().time() >= deadline:
            return StoredResponse(202, {"status": "IN_PROGRESS"})
        await asyncio.sleep(0.05)


@router.post("/reservations")
async def create_reservation(
    payload: ReservationRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    if not idempotency_key:
        raise HTTPException(status_code=400, detail="Idempotency-Key is required")
    response = await _run_idempotent_reservation(payload, idempotency_key)
    return JSONResponse(status_code=response.status_code, content=response.body)


@router.get("/reservations/{reservation_id}")
async def get_reservation(reservation_id: UUID):
    async with transaction() as connection:
        async with connection.cursor() as cursor:
            await cursor.execute(
                "SELECT id, cart_id, state, expires_at, plan_json, created_at FROM reservations WHERE id = %s",
                (reservation_id,),
            )
            reservation = await cursor.fetchone()
            if reservation is None:
                raise HTTPException(status_code=404, detail="reservation not found")
            await cursor.execute(
                "SELECT sku, node, qty FROM reservation_lines WHERE res_id = %s ORDER BY sku, node",
                (reservation_id,),
            )
            lines = [
                {"sku": row[0], "node": row[1], "qty": row[2]}
                for row in await cursor.fetchall()
            ]
    return {
        "reservation_id": str(reservation[0]),
        "cart_id": reservation[1],
        "state": reservation[2],
        "expires_at": reservation[3].isoformat(),
        "plan": reservation[4],
        "lines": lines,
        "created_at": reservation[5].isoformat(),
    }


@router.delete("/reservations/{reservation_id}")
async def release_reservation(
    reservation_id: UUID,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    if not idempotency_key:
        raise HTTPException(status_code=400, detail="Idempotency-Key is required")
    async with transaction() as connection:
        async with connection.cursor() as cursor:
            state_predicate = "" if mutant("DELETE_NO_STATE_CAS") else " AND state = 'HELD'"
            await cursor.execute(
                "UPDATE reservations SET state = 'RELEASED' WHERE id = %s" + state_predicate + " RETURNING id",
                (reservation_id,),
            )
            won = await cursor.fetchone() is not None
            if not won:
                await cursor.execute("SELECT state FROM reservations WHERE id = %s", (reservation_id,))
                row = await cursor.fetchone()
                if row is None:
                    raise HTTPException(status_code=404, detail="reservation not found")
                if row[0] in {"CONFIRMING", "CONFIRMED"}:
                    raise HTTPException(status_code=409, detail={"state": row[0]})
                return {"reservation_id": str(reservation_id), "state": row[0]}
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
                    raise ContentionFailure
                if not mutant("SKIP_LEDGER_WRITE"):
                    await cursor.execute(
                        "INSERT INTO stock_ledger (sku, node, delta_avail, delta_res, delta_sold, reason, ref_id) VALUES (%s, %s, %s, %s, 0, 'RELEASE', %s)",
                        (sku, node, qty, -qty, str(reservation_id)),
                    )
    return {"reservation_id": str(reservation_id), "state": "RELEASED"}
