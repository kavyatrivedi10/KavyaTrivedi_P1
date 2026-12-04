from __future__ import annotations

import asyncio

import pytest

from app.api.reservations import ReservationRequest, _request_hash, _run_idempotent_reservation


@pytest.mark.asyncio
async def test_stale_committed_idempotency_claim_is_reclaimed(db_connection) -> None:
    payload = ReservationRequest(
        cart_id="stale-claim-cart",
        lines=[{"sku": "sku-1", "qty": 1}],
    )
    db_connection.execute(
        "INSERT INTO idempotency "
        "(key, request_hash, status, response_code, response_body, owner, updated_at) "
        "VALUES ('stale-key', %s, 'IN_PROGRESS', 0, '{}'::jsonb, 'dead-replica', "
        "now() - interval '1 hour')",
        (_request_hash(payload),),
    )
    response = await _run_idempotent_reservation(payload, "stale-key")
    assert response.status_code == 201
    row = db_connection.execute(
        "SELECT status, owner, response_code FROM idempotency WHERE key = 'stale-key'"
    ).fetchone()
    assert row[0] == "DONE"
    assert row[2] == 201


@pytest.mark.asyncio
async def test_slow_owner_takeover_still_creates_one_reservation(db_connection, monkeypatch) -> None:
    monkeypatch.setenv("IDEMPOTENCY_TEST_DELAY_SECONDS", "6")
    payload = ReservationRequest(
        cart_id="slow-owner-cart",
        lines=[{"sku": "sku-1", "qty": 1}],
    )
    first = asyncio.create_task(_run_idempotent_reservation(payload, "slow-owner-key"))
    await asyncio.sleep(0.2)
    monkeypatch.setenv("IDEMPOTENCY_TEST_DELAY_SECONDS", "0")
    second = asyncio.create_task(_run_idempotent_reservation(payload, "slow-owner-key"))
    responses = await asyncio.gather(first, second)

    assert [response.status_code for response in responses] == [201, 201]
    assert db_connection.execute(
        "SELECT COUNT(*) FROM reservations WHERE idempotency_key = 'slow-owner-key'"
    ).fetchone()[0] == 1
    assert db_connection.execute(
        "SELECT COUNT(*) FROM stock_ledger WHERE reason = 'RESERVE'"
    ).fetchone()[0] == 1
    assert responses[0].body == responses[1].body
