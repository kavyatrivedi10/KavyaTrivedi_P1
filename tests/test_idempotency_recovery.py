from __future__ import annotations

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
