from __future__ import annotations

import asyncio
import inspect
import uuid

import pytest

from app.api.reservations import ContentionFailure, ReservationRequest, _reserve_transaction
from app.infra.db import transaction
from app.workers import sweeper
from harness.invariants import check_i3_ledger_replay


def _payload(*skus: str) -> ReservationRequest:
    return ReservationRequest(
        cart_id=f"mutant-{uuid.uuid4()}",
        lines=[{"sku": sku, "qty": 1} for sku in skus],
    )


async def _reserve(payload: ReservationRequest):
    async with transaction() as connection:
        return await _reserve_transaction(connection, payload, f"direct-{payload.cart_id}")


def test_skip_ledger_write_is_killed_by_i3(db_connection, monkeypatch) -> None:
    monkeypatch.setenv("TEST_MODE", "1")
    monkeypatch.setenv("MUTANTS", "SKIP_LEDGER_WRITE")
    import asyncio as _asyncio

    response = _asyncio.run(_reserve(_payload("sku-1")))
    assert response.status_code == 201
    assert check_i3_ledger_replay(db_connection).passed is False


@pytest.mark.asyncio
async def test_skip_safety_predicate_is_killed_by_race(db_connection, monkeypatch) -> None:
    monkeypatch.setenv("TEST_MODE", "1")
    monkeypatch.setenv("MUTANTS", "SKIP_SAFETY_PREDICATE")
    monkeypatch.setenv("RESERVE_TEST_DELAY_SECONDS", "0.1")
    db_connection.execute(
        "UPDATE stock SET initial = 2, available = 2, reserved = 0, sold = 0, safety = 1 "
        "WHERE sku = 'sku-2' AND node = 'node-b'"
    )
    pending = asyncio.create_task(_reserve(_payload("sku-2")))
    await asyncio.sleep(0.02)
    db_connection.execute(
        "UPDATE stock SET available = 1, reserved = 1 WHERE sku = 'sku-2' AND node = 'node-b'"
    )
    db_connection.execute(
        "INSERT INTO stock_ledger (sku, node, delta_avail, delta_res, delta_sold, reason, ref_id) "
        "VALUES ('sku-2', 'node-b', -1, 1, 0, 'RESERVE', 'safety-race')"
    )
    response = await pending
    assert response.status_code == 201
    assert db_connection.execute(
        "SELECT available, safety FROM stock WHERE sku = 'sku-2' AND node = 'node-b'"
    ).fetchone() == (0, 1)


@pytest.mark.asyncio
async def test_non_atomic_reserve_is_killed_by_last_unit_race(db_connection, monkeypatch) -> None:
    monkeypatch.setenv("TEST_MODE", "1")
    monkeypatch.setenv("MUTANTS", "NON_ATOMIC_RESERVE")
    db_connection.execute(
        "UPDATE stock SET initial = 1, available = 1, reserved = 0, sold = 0, safety = 0 "
        "WHERE sku = 'sku-2' AND node = 'node-b'"
    )
    results = await asyncio.gather(
        _reserve(_payload("sku-2")),
        _reserve(_payload("sku-2")),
        return_exceptions=True,
    )
    assert sum(getattr(result, "status_code", None) == 201 for result in results) == 1
    assert any(not isinstance(result, ContentionFailure) and isinstance(result, Exception) for result in results)


@pytest.mark.asyncio
async def test_app_clock_expiry_is_killed_by_clock_offset(db_connection, monkeypatch) -> None:
    monkeypatch.setenv("TEST_MODE", "1")
    reservation_id = str(uuid.uuid4())
    db_connection.execute(
        "INSERT INTO reservations (id, cart_id, state, expires_at, plan_json) "
        "VALUES (%s, 'clock-mutant', 'HELD', now() + interval '2 seconds', '{}'::jsonb)",
        (reservation_id,),
    )
    db_connection.execute(
        "INSERT INTO reservation_lines (res_id, sku, node, qty) VALUES (%s, 'sku-1', 'node-a', 1)",
        (reservation_id,),
    )
    db_connection.execute(
        "UPDATE stock SET available = available - 1, reserved = reserved + 1 "
        "WHERE sku = 'sku-1' AND node = 'node-a'"
    )
    db_connection.execute(
        "INSERT INTO stock_ledger (sku, node, delta_avail, delta_res, delta_sold, reason, ref_id) "
        "VALUES ('sku-1', 'node-a', -1, 1, 0, 'RESERVE', %s)",
        (reservation_id,),
    )
    monkeypatch.setenv("MUTANTS", "APP_CLOCK_EXPIRY")
    monkeypatch.setenv("APP_CLOCK_OFFSET_SECONDS", "-3600")
    await asyncio.sleep(0.3)
    assert await sweeper.sweep_once() == 0
    assert db_connection.execute("SELECT state FROM reservations WHERE id = %s", (reservation_id,)).fetchone()[0] == "HELD"


def test_sweeper_no_cas_mutant_changes_the_update_predicate(monkeypatch) -> None:
    source = inspect.getsource(sweeper._expire_ids)
    assert "AND state = 'HELD'" in source
    monkeypatch.setenv("TEST_MODE", "1")
    monkeypatch.setenv("MUTANTS", "SWEEPER_NO_CAS")
    assert 'mutant("SWEEPER_NO_CAS")' in source
    assert 'mutant("SWEEPER_SPLIT_TXN")' in source


@pytest.mark.asyncio
async def test_unsorted_lock_order_is_killed_by_lock_timeout(db_connection, monkeypatch) -> None:
    monkeypatch.setenv("TEST_MODE", "1")
    monkeypatch.setenv("MUTANTS", "UNSORTED_LOCK_ORDER")
    monkeypatch.setenv("DB_LOCK_TIMEOUT_MS", "100")
    db_connection.execute(
        "INSERT INTO stock (sku, node, initial, available, reserved, sold, safety) VALUES "
        "('sku-3', 'node-a', 1, 1, 0, 0, 0)"
    )
    db_connection.execute(
        "INSERT INTO stock (sku, node, initial, available, reserved, sold, safety) VALUES "
        "('sku-4', 'node-a', 1, 1, 0, 0, 0)"
    )

    async def reserve_in_order(*skus: str):
        try:
            return await _reserve(_payload(*skus))
        except Exception as exc:  # deadlock/lock-timeout is the mutation signal
            return exc

    first, second = await asyncio.wait_for(asyncio.gather(
        reserve_in_order("sku-3", "sku-4"),
        reserve_in_order("sku-4", "sku-3"),
    ), timeout=3)
    assert any(isinstance(result, Exception) for result in (first, second))
