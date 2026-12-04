"""Small async PostgreSQL helpers used by the application boundary."""

from contextlib import asynccontextmanager
import os
from collections.abc import AsyncIterator

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool


DATABASE_URL = os.getenv(
    "DATABASE_URL", "postgresql://inventory:inventory@localhost:5432/inventory"
)
_pool: AsyncConnectionPool | None = None


async def open_pool() -> AsyncConnectionPool:
    """Open and return the process pool; PostgreSQL remains the coordinator."""

    global _pool
    if _pool is None:
        _pool = AsyncConnectionPool(
            conninfo=DATABASE_URL,
            min_size=1,
            max_size=int(os.getenv("DB_POOL_MAX", "10")),
            open=False,
        )
        await _pool.open()
    return _pool


async def close_pool() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


@asynccontextmanager
async def transaction() -> AsyncIterator[AsyncConnection]:
    """Yield a READ COMMITTED transaction with commit/rollback semantics."""

    pool = await open_pool()
    async with pool.connection() as connection:
        async with connection.transaction():
            await connection.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
            lock_timeout_ms = os.getenv("DB_LOCK_TIMEOUT_MS")
            if lock_timeout_ms:
                await connection.execute(
                    "SELECT set_config('lock_timeout', %s, true)",
                    (f"{lock_timeout_ms}ms",),
                )
            yield connection


async def database_now(connection: AsyncConnection):
    """Return PostgreSQL's clock value; callers must not use the app clock."""

    async with connection.cursor() as cursor:
        await cursor.execute("SELECT now()")
        row = await cursor.fetchone()
    return row[0]
