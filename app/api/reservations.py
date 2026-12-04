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

from fastapi import APIRouter, Header, HTTPException, Path
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from psycopg.types.json import Jsonb

from app.domain.allocator import CartLine, Node, Plan, StockSnapshot, plan
from app.infra.db import transaction
from app.infra.failpoints import fp
from app.infra.mutants import mutant


router = APIRouter()
MAX_RESERVATION_ATTEMPTS = 3
IDEMPOTENCY_WAIT_SECONDS = 10.0
IDEMPOTENCY_STALE_SECONDS = 15


class RequestLine(BaseModel):
    sku: str = Field(min_length=1)
    qty: int = Field(ge=1)


class ReservationRequest(BaseModel):
    cart_id: str = Field(min_length=1)
    lines: list[RequestLine] = Field(min_length=1)


@dataclass(frozen=True)
class StoredResponse:
    status_code: int
    body: dict[str, Any]


class ContentionFailure(Exception):
    pass


def _replica_id() -> str:
    return os.getenv("REPLICA_ID", socket.gethostname())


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
    }
    encoded = json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


async def _snapshot(connection, skus: list[str]):
    async with connection.cursor() as cursor:
        await cursor.execute(
            """
            SELECT s.sku, s.node, s.available, s.safety, n.x, n.y
            FROM stock AS s
            JOIN nodes AS n ON n.node = s.node
            WHERE s.sku = ANY(%s)
            ORDER BY s.sku, s.node
            """,
            (skus,),
        )
        rows = await cursor.fetchall()
    stocks = [
        StockSnapshot(sku=row[0], node=row[1], available=row[2], safety=row[3])
        for row in rows
    ]
    nodes = [Node(node=row[1], x=float(row[4]), y=float(row[5])) for row in rows]
    unique_nodes = {node.node: node for node in nodes}
    return stocks, list(unique_nodes.values()), {sku for sku, *_ in rows}


async def _reserve_transaction(connection, payload: ReservationRequest) -> StoredResponse:
    lines = _normalized_lines(payload)
    stocks, nodes, known_skus = await _snapshot(connection, [line.sku for line in lines])
    missing = [line.sku for line in lines if line.sku not in known_skus]
    if missing:
        return StoredResponse(422, {"error": "UNKNOWN_SKU", "skus": missing})
    selected = plan(lines, stocks, nodes)
    if selected is None:
        return StoredResponse(409, {"error": "OUT_OF_STOCK"})

    delay = float(os.getenv("RESERVE_TEST_DELAY_SECONDS", "0"))
    if delay:
        await asyncio.sleep(delay)

    reservation_id = uuid4()
    ttl = int(os.getenv("RESERVATION_TTL_SECONDS", "300"))
    async with connection.cursor() as cursor:
        await cursor.execute(
            """
            INSERT INTO reservations (id, cart_id, state, expires_at, plan_json)
            VALUES (%s, %s, 'HELD', now() + (%s * interval '1 second'), %s)
            RETURNING expires_at
            """,
            (reservation_id, payload.cart_id, ttl, Jsonb(selected.as_json())),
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
    return StoredResponse(
        201,
        {
            "reservation_id": str(reservation_id),
            "expires_at": expires_at.isoformat(),
            "plan": selected.as_json(),
        },
    )


async def _claim_idempotency(key: str, request_hash: str):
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
                (key, request_hash, _replica_id()),
            )
            if await cursor.fetchone():
                return "OWNER", None
            await cursor.execute(
                "SELECT request_hash, status, response_code, response_body, updated_at "
                "FROM idempotency WHERE key = %s",
                (key,),
            )
            row = await cursor.fetchone()
            if row is None:
                return "RETRY", None
            stored_hash, status, _response_code, _response_body, updated_at = row
            if stored_hash == request_hash and status == "IN_PROGRESS":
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
                    (_replica_id(), key, request_hash, IDEMPOTENCY_STALE_SECONDS, updated_at),
                )
                if await cursor.fetchone():
                    return "OWNER", None
            return "EXISTING", row


async def _mark_idempotency_done(key: str, response: StoredResponse) -> None:
    async with transaction() as connection:
        await connection.execute(
            "UPDATE idempotency SET status = 'DONE', response_code = %s, response_body = %s, updated_at = now() WHERE key = %s",
            (response.status_code, Jsonb(response.body), key),
        )


async def _delete_retryable_idempotency(key: str) -> None:
    async with transaction() as connection:
        await connection.execute(
            "DELETE FROM idempotency WHERE key = %s AND status = 'IN_PROGRESS'",
            (key,),
        )


async def _run_idempotent_reservation(payload: ReservationRequest, key: str) -> StoredResponse:
    request_hash = _request_hash(payload)
    deadline = asyncio.get_running_loop().time() + IDEMPOTENCY_WAIT_SECONDS
    while True:
        ownership, row = await _claim_idempotency(key, request_hash)
        if ownership == "OWNER":
            try:
                delay = float(os.getenv("IDEMPOTENCY_TEST_DELAY_SECONDS", "0"))
                if delay:
                    await asyncio.sleep(delay)
                for _ in range(MAX_RESERVATION_ATTEMPTS):
                    try:
                        async with transaction() as connection:
                            response = await _reserve_transaction(connection, payload)
                            await connection.execute(
                                "UPDATE idempotency SET status = 'DONE', response_code = %s, response_body = %s, updated_at = now() WHERE key = %s",
                                (response.status_code, Jsonb(response.body), key),
                            )
                            return response
                    except ContentionFailure:
                        continue
                response = StoredResponse(409, {"error": "OUT_OF_STOCK"})
                await _mark_idempotency_done(key, response)
                return response
            except Exception:
                await _delete_retryable_idempotency(key)
                raise
        if ownership == "RETRY":
            continue
        stored_hash, status, response_code, response_body, _updated_at = row
        if stored_hash != request_hash:
            return StoredResponse(422, {"error": "IDEMPOTENCY_KEY_REUSED"})
        if status == "DONE":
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
async def release_reservation(reservation_id: UUID):
    async with transaction() as connection:
        async with connection.cursor() as cursor:
            await cursor.execute(
                "UPDATE reservations SET state = 'RELEASED' WHERE id = %s AND state = 'HELD' RETURNING id",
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
