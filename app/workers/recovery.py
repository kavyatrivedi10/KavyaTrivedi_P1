"""Lease-based saga recovery shared by both replicas."""

from __future__ import annotations

import asyncio
import logging
import os
from uuid import UUID
from uuid import uuid4

from app.api.checkout import (
    LostOwnership,
    _allocate,
    _compensate,
    _confirm,
    _event,
    _mark_paid,
    _mark_payment_unknown,
    _set_saga_step,
    _heartbeat,
    _lease_seconds,
)
from app.infra.db import transaction
from app.infra.failpoints import fp
from app.infra.payment import charge
from app.infra.mutants import mutant


logger = logging.getLogger(__name__)
TERMINAL = ("CONFIRMED", "DONE")


async def _claim_expired(limit: int = 10) -> list[tuple[UUID, UUID, int]]:
    owner = os.getenv("REPLICA_ID", "recovery")
    claimed: list[tuple[UUID, UUID, int]] = []
    async with transaction() as connection:
        async with connection.cursor() as cursor:
            await cursor.execute(
                "SELECT id, order_id, epoch, owner FROM sagas "
                "WHERE lease_until < now() AND step <> ALL(%s) AND step <> 'PAYMENT_UNKNOWN' "
                "ORDER BY lease_until LIMIT %s "
                + ("" if mutant("RECOVERY_NO_SKIP_LOCKED") else "FOR UPDATE SKIP LOCKED"),
                (list(TERMINAL), limit),
            )
            rows = await cursor.fetchall()
            for saga_id, order_id, old_epoch, old_owner in rows:
                new_epoch = old_epoch + 1
                await cursor.execute(
                    "UPDATE sagas SET epoch = %s, owner = %s, lease_until = now() + (%s * interval '1 second'), "
                    "attempts = attempts + 1, updated_at = now() WHERE id = %s "
                    + ("RETURNING id" if mutant("RECOVERY_NO_SKIP_LOCKED") else "AND epoch = %s RETURNING id"),
                    (new_epoch, owner, _lease_seconds(), saga_id)
                    if mutant("RECOVERY_NO_SKIP_LOCKED")
                    else (new_epoch, owner, _lease_seconds(), saga_id, old_epoch),
                )
                if cursor.rowcount == 1:
                    await _event(cursor, saga_id, "TAKEN_OVER", {"old_epoch": old_epoch, "old_owner": old_owner})
                    claimed.append((saga_id, order_id, new_epoch))
    return claimed


async def _reap_orphaned_idempotency() -> int:
    threshold = int(os.getenv("IDEMPOTENCY_ORPHAN_SECONDS", "30"))
    async with transaction() as connection:
        cursor = await connection.execute(
            "UPDATE idempotency SET status = 'FAILED_RETRYABLE', response_code = 409, "
            "response_body = '{\"status\":\"FAILED_RETRYABLE\"}'::jsonb, updated_at = now() "
            "WHERE status = 'IN_PROGRESS' AND resource_id IS NULL "
            "AND updated_at < now() - (%s * interval '1 second')",
            (threshold,),
        )
        return cursor.rowcount


async def resume_saga(saga_id: UUID, epoch: int) -> None:
    async with transaction() as connection:
        async with connection.cursor() as cursor:
            await cursor.execute(
                "SELECT s.step, s.order_id, o.reservation_id, o.payment_ref, o.total::text, o.state "
                "FROM sagas s JOIN orders o ON o.id = s.order_id WHERE s.id = %s AND s.epoch = %s",
                (saga_id, epoch),
            )
            row = await cursor.fetchone()
    if row is None:
        raise LostOwnership
    step, order_id, reservation_id, pay_ref, amount, order_state = row
    stopped = asyncio.Event()
    lost = asyncio.Event()
    heartbeat = asyncio.create_task(_heartbeat(saga_id, epoch, stopped, lost, None, None))
    try:
        fp("during_recovery_resume")
        if lost.is_set():
            raise LostOwnership
        if step in {"START", "PAYMENT_PENDING"}:
            await _set_saga_step(saga_id, "PAYMENT_PENDING", {"recovered": True}, epoch)
            payment = await charge(
                f"pay-{uuid4()}" if mutant("RESUME_RECALLS_NEW_REF") else pay_ref,
                amount,
            )
            if payment.status == "UNKNOWN":
                await _mark_payment_unknown(saga_id, order_id, pay_ref, epoch)
                return
            if payment.status == "DECLINED":
                await _compensate(saga_id, order_id, reservation_id, epoch)
                return
            await _mark_paid(saga_id, order_id, {"payment_ref": pay_ref, "recovered": True}, epoch)
            await _allocate(saga_id, order_id, reservation_id, epoch)
            await _confirm(saga_id, order_id, reservation_id, epoch)
            return
        if step == "PAID":
            await _allocate(saga_id, order_id, reservation_id, epoch)
            await _confirm(saga_id, order_id, reservation_id, epoch)
            return
        if step == "ALLOCATING":
            await _allocate(saga_id, order_id, reservation_id, epoch)
            await _confirm(saga_id, order_id, reservation_id, epoch)
            return
        if step == "ALLOCATED":
            await _confirm(saga_id, order_id, reservation_id, epoch)
            return
        if step == "COMPENSATING":
            await _compensate(saga_id, order_id, reservation_id, epoch)
    finally:
        stopped.set()
        await heartbeat


async def recover_once(limit: int = 10) -> int:
    await _reap_orphaned_idempotency()
    claimed = await _claim_expired(limit)
    for saga_id, _order_id, epoch in claimed:
        try:
            await resume_saga(saga_id, epoch)
        except LostOwnership:
            logger.info("recovery_lost_ownership saga_id=%s epoch=%s", saga_id, epoch)
        except Exception:
            logger.exception("recovery_resume_failed saga_id=%s epoch=%s", saga_id, epoch)
    return len(claimed)


async def run_recovery() -> None:
    while True:
        try:
            await recover_once()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("recovery_worker_failed replica_id=%s", os.getenv("REPLICA_ID", "unknown"))
        interval = max(50, int(os.getenv("RECOVERY_INTERVAL_MS", "500"))) / 1000
        await asyncio.sleep(interval)
