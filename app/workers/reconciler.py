"""Payment UNKNOWN reconciler. It never releases stock before provider cancel."""

from __future__ import annotations

import asyncio
import logging
import os
from datetime import timedelta
from uuid import UUID

from psycopg.types.json import Jsonb

from app.api.checkout import LostOwnership, _allocate, _compensate, _confirm, _event, _lease_seconds
from app.infra.db import transaction
from app.infra.failpoints import fp
from app.infra.payment import cancel, status
from app.infra.mutants import mutant


logger = logging.getLogger(__name__)


async def _due_orders(limit: int = 10) -> list[tuple[UUID, UUID, UUID, str, str, int, object]]:
    due: list[tuple[UUID, UUID, UUID, str, str, int, object]] = []
    async with transaction() as connection:
        async with connection.cursor() as cursor:
            await cursor.execute(
                "SELECT o.id, o.reservation_id, s.id, o.payment_ref, o.total::text, s.epoch, s.updated_at "
                "FROM orders o JOIN sagas s ON s.order_id = o.id "
                "WHERE o.state = 'PAYMENT_UNKNOWN' AND (o.next_check_at IS NULL OR o.next_check_at <= now()) "
                "ORDER BY o.next_check_at NULLS FIRST LIMIT %s FOR UPDATE OF o SKIP LOCKED",
                (limit,),
            )
            rows = await cursor.fetchall()
            for row in rows:
                await cursor.execute(
                    "UPDATE orders SET attempts = attempts + 1, next_check_at = now() + "
                    "(LEAST(60, power(2, attempts + 1)) * interval '1 second') WHERE id = %s",
                    (row[0],),
                )
                due.append(row)
    return due


async def _mark_paid(saga_id: UUID, order_id: UUID, epoch: int) -> None:
    async with transaction() as connection:
        async with connection.cursor() as cursor:
            await cursor.execute(
                "UPDATE sagas SET step = 'PAID', next_check_at = NULL, updated_at = now(), "
                "lease_until = now() + (%s * interval '1 second') WHERE id = %s AND epoch = %s "
                "AND step = 'PAYMENT_UNKNOWN' RETURNING id",
                (_lease_seconds(), saga_id, epoch),
            )
            if await cursor.fetchone() is None:
                raise LostOwnership
            await cursor.execute(
                "UPDATE orders SET state = 'PAID', next_check_at = NULL WHERE id = %s AND state = 'PAYMENT_UNKNOWN' RETURNING id",
                (order_id,),
            )
            if await cursor.fetchone() is None:
                raise LostOwnership
            await _event(cursor, saga_id, "PAID", {"reconciled": True})


async def _mark_cancelled(saga_id: UUID, order_id: UUID, epoch: int) -> None:
    async with transaction() as connection:
        async with connection.cursor() as cursor:
            await cursor.execute(
                "UPDATE sagas SET step = 'COMPENSATING', next_check_at = NULL, updated_at = now(), "
                "lease_until = now() + (%s * interval '1 second') WHERE id = %s AND epoch = %s "
                "AND step = 'PAYMENT_UNKNOWN' RETURNING id",
                (_lease_seconds(), saga_id, epoch),
            )
            if await cursor.fetchone() is None:
                raise LostOwnership
            await _event(cursor, saga_id, "COMPENSATING", {"reconciled": True})


async def reconcile_once(limit: int = 10) -> int:
    rows = await _due_orders(limit)
    max_unknown = int(os.getenv("MAX_UNKNOWN_SECONDS", "900"))
    for order_id, reservation_id, saga_id, pay_ref, _amount, epoch, unknown_since in rows:
        fp("during_reconcile")
        provider_state = await status(pay_ref)
        if provider_state == "charged":
            await _mark_paid(saga_id, order_id, epoch)
            await _allocate(saga_id, order_id, reservation_id, epoch)
            await _confirm(saga_id, order_id, reservation_id, epoch)
            continue
        if provider_state is None:
            continue
        if provider_state == "not_found" and unknown_since is not None:
            async with transaction() as connection:
                async with connection.cursor() as cursor:
                    await cursor.execute("SELECT now() - %s > (%s * interval '1 second')", (unknown_since, max_unknown))
                    past_window = bool((await cursor.fetchone())[0])
            if not past_window:
                continue
        cancel_state = "CANCELLED" if mutant("CANCEL_SKIPPED") else await cancel(pay_ref)
        if cancel_state == "ALREADY_CHARGED":
            await _mark_paid(saga_id, order_id, epoch)
            await _allocate(saga_id, order_id, reservation_id, epoch)
            await _confirm(saga_id, order_id, reservation_id, epoch)
            continue
        if cancel_state == "CANCELLED":
            await _mark_cancelled(saga_id, order_id, epoch)
            await _compensate(saga_id, order_id, reservation_id, epoch, terminal_state="FAILED")
    return len(rows)


async def run_reconciler() -> None:
    while True:
        try:
            await reconcile_once()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("reconciler_failed replica_id=%s", os.getenv("REPLICA_ID", "unknown"))
        interval = max(50, int(os.getenv("RECONCILE_INTERVAL_MS", "500"))) / 1000
        await asyncio.sleep(interval)
