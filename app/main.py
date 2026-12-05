import os
import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException

from app.api.reservations import router as reservations_router
from app.api.checkout import router as checkout_router
from app.infra.db import close_pool, database_now, open_pool, transaction
from app.workers.sweeper import run_sweeper, sweep_once
from app.workers.recovery import run_recovery
from app.workers.reconciler import run_reconciler


@asynccontextmanager
async def lifespan(_: FastAPI):
    await open_pool()
    sweeper = asyncio.create_task(run_sweeper())
    recovery = asyncio.create_task(run_recovery())
    reconciler = asyncio.create_task(run_reconciler())
    try:
        yield
    finally:
        sweeper.cancel()
        recovery.cancel()
        reconciler.cancel()
        try:
            await sweeper
        except asyncio.CancelledError:
            pass
        for worker in (recovery, reconciler):
            try:
                await worker
            except asyncio.CancelledError:
                pass
        await close_pool()


app = FastAPI(title="Omnichannel Inventory Reservation & Allocation", lifespan=lifespan)
app.include_router(reservations_router)
app.include_router(checkout_router)


@app.get("/healthz", tags=["health"])
async def healthz() -> dict[str, str]:
    return {"status": "ok", "replica_id": os.getenv("REPLICA_ID", "unknown")}


@app.get("/internal/now", include_in_schema=False)
async def internal_now() -> dict[str, str]:
    if os.getenv("TEST_MODE", "0") != "1":
        raise HTTPException(status_code=404, detail="not found")
    async with transaction() as connection:
        current = await database_now(connection)
    return {"now": current.isoformat()}


@app.post("/internal/sweep-once", include_in_schema=False)
async def internal_sweep_once(idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")) -> dict[str, int]:
    if os.getenv("TEST_MODE", "0") != "1":
        raise HTTPException(status_code=404, detail="not found")
    if not idempotency_key:
        raise HTTPException(status_code=400, detail="Idempotency-Key is required")
    return {"expired": await sweep_once()}
