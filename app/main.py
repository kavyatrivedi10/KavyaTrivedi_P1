import os
import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.reservations import router as reservations_router
from app.infra.db import close_pool, database_now, open_pool, transaction
from app.workers.sweeper import run_sweeper


@asynccontextmanager
async def lifespan(_: FastAPI):
    await open_pool()
    sweeper = asyncio.create_task(run_sweeper())
    try:
        yield
    finally:
        sweeper.cancel()
        try:
            await sweeper
        except asyncio.CancelledError:
            pass
        await close_pool()


app = FastAPI(title="Omnichannel Inventory Reservation & Allocation", lifespan=lifespan)
app.include_router(reservations_router)


@app.get("/healthz", tags=["health"])
async def healthz() -> dict[str, str]:
    return {"status": "ok", "replica_id": os.getenv("REPLICA_ID", "unknown")}


@app.get("/internal/now", include_in_schema=False)
async def internal_now() -> dict[str, str]:
    async with transaction() as connection:
        current = await database_now(connection)
    return {"now": current.isoformat()}
