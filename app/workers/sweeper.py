"""Database-time reservation sweeper shared by every replica."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from datetime import timedelta
import logging
import os
import random

from app.infra.db import transaction
from app.infra.mutants import mutant


logger = logging.getLogger(__name__)


async def sweep_once(limit: int = 50) -> int:
    async with transaction() as connection:
        async with connection.cursor() as cursor:
            if mutant("APP_CLOCK_EXPIRY"):
                offset = float(os.getenv("APP_CLOCK_OFFSET_SECONDS", "0"))
                cutoff = datetime.now(timezone.utc) + timedelta(seconds=offset)
                time_predicate = "expires_at <= %s"
                time_params = (cutoff,)
            else:
                time_predicate = "expires_at <= now()"
                time_params = ()
            states = "('HELD', 'CONFIRMING')" if mutant("SWEEP_CONFIRMING") else "('HELD')"
            await cursor.execute(
                "SELECT id FROM reservations WHERE state IN " + states + " AND " + time_predicate +
                " ORDER BY expires_at LIMIT %s FOR UPDATE SKIP LOCKED",
                time_params + (limit,),
            )
            reservation_ids = [row[0] for row in await cursor.fetchall()]
            delay = float(os.getenv("SWEEPER_TEST_DELAY_SECONDS", "0"))
            if delay and reservation_ids:
                await asyncio.sleep(delay)
            for reservation_id in reservation_ids:
                reservation_released = 0
                state_predicate = "" if (mutant("SWEEPER_NO_CAS") or mutant("SWEEP_CONFIRMING")) else "AND state = 'HELD'"
                await cursor.execute(
                    "UPDATE reservations SET state = 'EXPIRED' WHERE id = %s " + state_predicate + " RETURNING id",
                    (reservation_id,),
                )
                if await cursor.fetchone() is None:
                    continue
                await cursor.execute(
                    "SELECT sku, node, qty FROM reservation_lines WHERE res_id = %s ORDER BY sku, node",
                    (reservation_id,),
                )
                for sku, node, qty in await cursor.fetchall():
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
                    reservation_released += qty
                logger.info(
                    "reservation_expired replica_id=%s reservation_id=%s units_released=%s",
                    os.getenv("REPLICA_ID", "unknown"), reservation_id, reservation_released,
                )
            return len(reservation_ids)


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
