from __future__ import annotations

import asyncio
import os

import pytest
from psycopg import AsyncConnection


pytestmark = pytest.mark.asyncio


async def _claim(connection: AsyncConnection, barrier: asyncio.Barrier) -> int:
    async with connection.transaction():
        await connection.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
        await barrier.wait()
        cursor = await connection.execute(
            """
            UPDATE stock
            SET available = available - 1,
                reserved = reserved + 1
            WHERE sku = 'sku-1'
              AND node = 'node-a'
              AND available - 1 >= safety
            """
        )
        return cursor.rowcount


async def _round(connection_a: AsyncConnection, connection_b: AsyncConnection) -> list[int]:
    barrier = asyncio.Barrier(2)
    return await asyncio.gather(
        _claim(connection_a, barrier),
        _claim(connection_b, barrier),
    )


async def test_two_async_cas_claimers_have_one_winner_per_round(db_connection) -> None:
    dsn = os.environ["DATABASE_URL"]
    async with await AsyncConnection.connect(dsn) as connection_a:
        async with await AsyncConnection.connect(dsn) as connection_b:
            for _ in range(200):
                db_connection.execute(
                    "UPDATE stock SET available = 1, reserved = 0, sold = 9, initial = 10, safety = 0 "
                    "WHERE sku = 'sku-1' AND node = 'node-a'"
                )
                assert sorted(await _round(connection_a, connection_b)) == [0, 1]
