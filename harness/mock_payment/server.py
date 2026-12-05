"""Deterministic HTTP payment witness used by the Phase 3 saga."""

from __future__ import annotations

from contextlib import asynccontextmanager
from decimal import Decimal
import hashlib
import os
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from psycopg_pool import ConnectionPool


def _payment_dsn() -> str:
    value = os.getenv("PAYMENT_DATABASE_URL")
    if value:
        return value
    inventory = os.getenv("DATABASE_URL", "postgresql://inventory:inventory@localhost:5432/inventory")
    return inventory.rsplit("/", 1)[0] + "/inventory_payments"


def determine_outcome(ref: str, seed: str) -> tuple[str, bool]:
    digest = hashlib.sha256((ref + seed).encode()).digest()
    bucket = int.from_bytes(digest[:4], "big") % 100
    if bucket < 15:
        return "DECLINED", False
    if bucket < 20:
        return "UNKNOWN", bool(digest[4] & 1)
    return "APPROVED", True


class ChargeRequest(BaseModel):
    ref: str = Field(min_length=1)
    amount: Decimal = Field(ge=0)


class ModeRequest(BaseModel):
    mode: str


pool: ConnectionPool | None = None
mode = os.getenv("PAYMENT_MODE", "normal")
attempts: dict[str, int] = {}


def _ensure_schema() -> None:
    assert pool is not None
    if os.getenv("PAYMENT_SCHEMA_READY") == "1":
        return
    with pool.connection() as connection:
        with connection.transaction():
            for path in sorted(Path(__file__).parent.glob("*_init.sql")):
                connection.execute(path.read_text(encoding="utf-8"))
            for path in sorted(Path(__file__).parent.glob("*_amount_attempts.sql")):
                connection.execute(path.read_text(encoding="utf-8"))


def _record_charge(request: ChargeRequest) -> tuple[str, bool]:
    assert pool is not None
    if mode == "always_approved":
        outcome, charged = "APPROVED", True
    elif mode == "always_declined":
        outcome, charged = "DECLINED", False
    elif mode == "always_unknown":
        outcome, charged = "UNKNOWN", False
    else:
        outcome, charged = determine_outcome(request.ref, os.getenv("PAYMENT_SEED", "phase3"))
    with pool.connection() as connection:
        with connection.transaction():
            connection.execute(
                "INSERT INTO payment_charge_attempts (ref, amount) VALUES (%s, %s)",
                (request.ref, request.amount),
            )
            cancelled = connection.execute(
                "SELECT 1 FROM payment_cancellations WHERE ref = %s",
                (request.ref,),
            ).fetchone()
            if cancelled is not None:
                return "DECLINED", False
            connection.execute(
                "INSERT INTO payment_charges (ref, amount, outcome, charged) VALUES (%s, %s, %s, %s) ON CONFLICT (ref) DO NOTHING",
                (request.ref, request.amount, outcome, charged),
            )
            row = connection.execute(
                "SELECT outcome, charged FROM payment_charges WHERE ref = %s",
                (request.ref,),
            ).fetchone()
    return str(row[0]), bool(row[1])


def _cancel(ref: str) -> str:
    assert pool is not None
    with pool.connection() as connection:
        with connection.transaction():
            row = connection.execute(
                "SELECT charged FROM payment_charges WHERE ref = %s",
                (ref,),
            ).fetchone()
            status = "ALREADY_CHARGED" if row is not None and row[0] else "CANCELLED"
            connection.execute(
                "INSERT INTO payment_cancellations (ref, status) VALUES (%s, %s) ON CONFLICT (ref) DO NOTHING",
                (ref, status),
            )
            return str(connection.execute(
                "SELECT status FROM payment_cancellations WHERE ref = %s", (ref,)
            ).fetchone()[0])


async def _delayed_response(outcome: str, charged: bool, ref: str):
    import asyncio

    delay = int(os.getenv("PAYMENT_DELAY_MS", os.getenv("PAYMENT_TIMEOUT_MS", "500")))
    await asyncio.sleep(max(0, delay) / 1000)
    return JSONResponse(status_code=504, content={"status": "UNKNOWN", "ref": ref, "charged": charged})


@asynccontextmanager
async def lifespan(_: FastAPI):
    global pool
    pool = ConnectionPool(conninfo=_payment_dsn(), min_size=1, max_size=20, open=True)
    _ensure_schema()
    try:
        yield
    finally:
        pool.close()
        pool = None


app = FastAPI(title="Independent mock payment witness", lifespan=lifespan)


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/admin/mode")
async def set_mode(
    request: ModeRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> dict[str, str]:
    if os.getenv("TEST_MODE", "0") != "1":
        raise HTTPException(status_code=404, detail="not found")
    if not idempotency_key:
        raise HTTPException(status_code=400, detail="Idempotency-Key is required")
    global mode
    allowed = {"normal", "always_approved", "always_declined", "always_unknown", "charge_then_timeout", "late_answer", "flapping", "lost_reply"}
    if request.mode not in allowed:
        raise HTTPException(status_code=422, detail="invalid payment mode")
    mode = request.mode
    attempts.clear()
    return {"mode": mode}


@app.post("/charge")
async def charge(request: ChargeRequest):
    outcome, charged = _record_charge(request)
    attempts[request.ref] = attempts.get(request.ref, 0) + 1
    current_mode = mode
    if current_mode == "flapping" and attempts[request.ref] % 2 == 1:
        return await _delayed_response(outcome, charged, request.ref)
    if current_mode in {"charge_then_timeout", "lost_reply"}:
        return await _delayed_response(outcome, charged, request.ref)
    if outcome == "UNKNOWN":
        if current_mode in {"normal", "late_answer"}:
            return await _delayed_response(outcome, charged, request.ref)
        return JSONResponse(status_code=504, content={"status": "UNKNOWN", "ref": request.ref, "charged": charged})
    if outcome == "DECLINED":
        return JSONResponse(status_code=402, content={"status": outcome, "ref": request.ref, "charged": False})
    return {"status": outcome, "ref": request.ref, "charged": charged}


@app.get("/charge/{ref}")
async def charge_status(ref: str):
    assert pool is not None
    with pool.connection() as connection:
        row = connection.execute("SELECT charged FROM payment_charges WHERE ref = %s", (ref,)).fetchone()
    if row is None:
        return {"status": "not_found", "ref": ref}
    return {"status": "charged" if row[0] else "not_charged", "ref": ref}


@app.post("/cancel/{ref}")
async def cancel(ref: str):
    status = _cancel(ref)
    return {"status": status, "ref": ref}
