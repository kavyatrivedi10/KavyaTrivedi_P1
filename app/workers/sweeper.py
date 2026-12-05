"""Database-time reservation sweeper shared by every replica."""

from __future__ import annotations

import asyncio
import logging
import os
import random

from app.infra.db import transaction
from app.infra.mutants import mutant


logger = logging.getLogger(__name__)


async def _select_expired_ids(connection, limit: int) -> list:
    async with connection.cursor() as cursor:
        if mutant("APP_CLOCK_EXPIRY"):
            offset = float(os.getenv("APP_CLOCK_OFFSET_SECONDS", "0"))
            # Mutation-only skew is expressed in SQL so even the bad build
            # never consults the application process clock.
            time_predicate = "expires_at <= now() + (%s * interval '1 second')"
            time_params = (offset,)
        else:
            time_predicate = "expires_at <= now()"
            time_params = ()
        states = "('HELD', 'CONFIRMING')" if mutant("SWEEP_CONFIRMING") else "('HELD')"
        await cursor.execute(
            "SELECT id FROM reservations WHERE state IN " + states + " AND " + time_predicate +
            " ORDER BY expires_at LIMIT %s FOR UPDATE SKIP LOCKED",
            time_params + (limit,),
        )
        return [row[0] for row in await cursor.fetchall()]


async def _expire_ids(connection, reservation_ids: list) -> int:
    async with connection.cursor() as cursor:
        delay = float(os.getenv("SWEEPER_TEST_DELAY_SECONDS", "0"))
        if delay and reservation_ids:
            await asyncio.sleep(delay)
        expired_ids = []
        for reservation_id in reservation_ids:
            state_predicate = "" if (
                mutant("SWEEPER_NO_CAS")
                or mutant("SWEEPER_SPLIT_TXN")
                or mutant("SWEEP_CONFIRMING")
            ) else "AND state = 'HELD'"
            await cursor.execute(
                "UPDATE reservations SET state = 'EXPIRED' WHERE id = %s " + state_predicate + " RETURNING id",
                (reservation_id,),
            )
            if await cursor.fetchone() is not None:
                expired_ids.append(reservation_id)

        lines = []
        for reservation_id in expired_ids:
            await cursor.execute(
                "SELECT sku, node, qty FROM reservation_lines WHERE res_id = %s ORDER BY sku, node",
                (reservation_id,),
            )
            lines.extend((sku, node, qty, reservation_id) for sku, node, qty in await cursor.fetchall())

        lines.sort(key=lambda line: (line[0], line[1], str(line[3])))
        released_by_reservation = {reservation_id: 0 for reservation_id in expired_ids}
        for sku, node, qty, reservation_id in lines:
            await cursor.execute(
                "UPDATE stock SET available = available + %s, reserved = reserved - %s "
                "WHERE sku = %s AND node = %s AND reserved >= %s",
                (qty, qty, sku, node, qty),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("stock release failed during expiry")
            if not mutant("SKIP_LEDGER_WRITE"):
                await cursor.execute(
                    "INSERT INTO stock_ledger (sku, node, delta_avail, delta_res, delta_sold, reason, ref_id) VALUES (%s, %s, %s, %s, 0, 'EXPIRE', %s)",
                    (sku, node, qty, -qty, str(reservation_id)),
                )
            released_by_reservation[reservation_id] += qty

        for reservation_id, reservation_released in released_by_reservation.items():
            logger.info(
                "reservation_expired replica_id=%s reservation_id=%s units_released=%s",
                os.getenv("REPLICA_ID", "unknown"), reservation_id, reservation_released,
            )
        return len(expired_ids)


async def sweep_once(limit: int = 50) -> int:
    if mutant("SWEEPER_SPLIT_TXN"):
        async with transaction() as connection:
            reservation_ids = await _select_expired_ids(connection, limit)
        async with transaction() as connection:
            return await _expire_ids(connection, reservation_ids)
    async with transaction() as connection:
        reservation_ids = await _select_expired_ids(connection, limit)
        return await _expire_ids(connection, reservation_ids)


async def run_sweeper() -> None:
    interval = max(50, int(os.getenv("SWEEP_INTERVAL_MS", "500"))) / 1000
    while True:
        try:
            await sweep_once()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("reservation_sweeper_failed replica_id=%s", os.getenv("REPLICA_ID", "unknown"))
        await asyncio.sleep(interval * random.uniform(0.8, 1.2))
