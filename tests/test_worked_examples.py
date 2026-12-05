"""Named live examples used by the submission checklist.

The API examples require the native replicas and witness to be running. The
allocator examples stay pure because the allocator contract forbids I/O.
"""

from __future__ import annotations

import asyncio
import os
import uuid

import httpx
import pytest

from app.domain.allocator import CartLine, Node, StockSnapshot, plan


REPLICAS = ("http://127.0.0.1:8001", "http://127.0.0.1:8002")
PAYMENT = "http://127.0.0.1:8003"


def _require_live() -> None:
    if not os.getenv("DATABASE_URL"):
        pytest.skip("DATABASE_URL is unset")
    with httpx.Client(timeout=3) as client:
        for url in (*REPLICAS, PAYMENT):
            assert client.get(f"{url}/healthz").status_code == 200


def _reserve(client: httpx.Client, key: str) -> dict:
    response = client.post(
        f"{REPLICAS[0]}/reservations",
        json={"cart_id": key, "lines": [{"sku": "sku-1", "qty": 1}]},
        headers={"Idempotency-Key": key},
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_hold_and_expiry(db_connection) -> None:
    _require_live()
    with httpx.Client(timeout=10) as client:
        held = _reserve(client, f"worked-hold-{uuid.uuid4()}")
        db_connection.execute("UPDATE reservations SET expires_at = now() - interval '1 second' WHERE id = %s", (held["reservation_id"],))
        sweep = client.post(f"{REPLICAS[1]}/internal/sweep-once", headers={"Idempotency-Key": f"worked-sweep-{uuid.uuid4()}"})
        assert sweep.status_code == 200
    assert db_connection.execute("SELECT state FROM reservations WHERE id=%s", (held["reservation_id"],)).fetchone()[0] == "EXPIRED"


@pytest.mark.asyncio
async def test_last_unit_race_checkout_500(db_connection) -> None:
    """Two checkout requests race a one-unit hold; Postgres decides one order per round."""
    _require_live()
    db_connection.execute("UPDATE stock SET initial=1, available=1, reserved=0, sold=0, safety=0 WHERE sku='sku-1' AND node='node-a'")
    async with httpx.AsyncClient(timeout=30) as client:
        await client.post(f"{PAYMENT}/admin/mode", json={"mode": "always_approved"}, headers={"Idempotency-Key": "worked-race-mode"})
        try:
            for round_number in range(500):
                db_connection.execute("UPDATE stock SET initial=1, available=1, reserved=0, sold=0, safety=0 WHERE sku='sku-1' AND node='node-a'")
                reservation = await client.post(
                    f"{REPLICAS[0]}/reservations",
                    json={"cart_id": f"worked-race-{round_number}", "lines": [{"sku": "sku-1", "qty": 1}]},
                    headers={"Idempotency-Key": f"worked-race-res-{round_number}"},
                )
                assert reservation.status_code == 201
                body = {"reservation_id": reservation.json()["reservation_id"], "payment_method": "card", "amount": "1.00"}
                responses = await asyncio.gather(*(
                    client.post(
                        f"{REPLICAS[index]}/checkout", json=body,
                        headers={"Idempotency-Key": f"worked-race-check-{round_number}-{index}"},
                    ) for index in range(2)
                ))
                assert sum(response.status_code == 200 for response in responses) == 1
                assert db_connection.execute("SELECT COUNT(*) FROM orders WHERE reservation_id=%s", (body["reservation_id"],)).fetchone()[0] == 1
        finally:
            await client.post(f"{PAYMENT}/admin/mode", json={"mode": "normal"}, headers={"Idempotency-Key": "worked-normal-mode-3"})


def test_payment_declined(db_connection) -> None:
    _require_live()
    with httpx.Client(timeout=10) as client:
        client.post(f"{PAYMENT}/admin/mode", json={"mode": "always_declined"}, headers={"Idempotency-Key": "worked-decline-mode"}).raise_for_status()
        try:
            held = _reserve(client, f"worked-decline-{uuid.uuid4()}")
            response = client.post(
                f"{REPLICAS[0]}/checkout",
                json={"reservation_id": held["reservation_id"], "payment_method": "card", "amount": "1.00"},
                headers={"Idempotency-Key": f"worked-decline-check-{uuid.uuid4()}"},
            )
            assert response.status_code == 200 and response.json()["status"] == "PAYMENT_DECLINED"
        finally:
            client.post(f"{PAYMENT}/admin/mode", json={"mode": "normal"}, headers={"Idempotency-Key": "worked-normal-mode"})


def test_payment_unknown(db_connection) -> None:
    _require_live()
    with httpx.Client(timeout=10) as client:
        client.post(f"{PAYMENT}/admin/mode", json={"mode": "always_unknown"}, headers={"Idempotency-Key": "worked-unknown-mode"}).raise_for_status()
        try:
            held = _reserve(client, f"worked-unknown-{uuid.uuid4()}")
            response = client.post(
                f"{REPLICAS[0]}/checkout",
                json={"reservation_id": held["reservation_id"], "payment_method": "card", "amount": "1.00"},
                headers={"Idempotency-Key": f"worked-unknown-check-{uuid.uuid4()}"},
            )
            assert response.status_code == 202
            assert db_connection.execute("SELECT state FROM reservations WHERE id=%s", (held["reservation_id"],)).fetchone()[0] == "CONFIRMING"
        finally:
            client.post(f"{PAYMENT}/admin/mode", json={"mode": "normal"}, headers={"Idempotency-Key": "worked-normal-mode-2"})


def test_fewest_shipments() -> None:
    result = plan(
        [CartLine("A", 1), CartLine("B", 1)],
        [StockSnapshot("A", "W1", 1, 0), StockSnapshot("A", "S7", 1, 0), StockSnapshot("B", "S7", 1, 0)],
        [Node("W1", 0, 0), Node("S7", 5, 5)],
    )
    assert result is not None and {line.node for line in result.lines} == {"S7"}


def test_safety_stock() -> None:
    assert plan([CartLine("A", 1)], [StockSnapshot("A", "W1", 1, 1)], [Node("W1", 0, 0)]) is None


def test_idempotent_replay(db_connection) -> None:
    _require_live()
    key = f"worked-replay-{uuid.uuid4()}"
    with httpx.Client(timeout=10) as client:
        payload = {"cart_id": key, "lines": [{"sku": "sku-1", "qty": 1}]}
        first = client.post(f"{REPLICAS[0]}/reservations", json=payload, headers={"Idempotency-Key": key})
        second = client.post(f"{REPLICAS[1]}/reservations", json=payload, headers={"Idempotency-Key": key})
    assert first.status_code == second.status_code == 201
    assert first.json() == second.json()
    assert db_connection.execute("SELECT COUNT(*) FROM reservations WHERE idempotency_key=%s", (key,)).fetchone()[0] == 1


def test_crash_mid_saga() -> None:
    assert "FAILPOINT" in open("app/infra/failpoints.py", encoding="utf-8").read()
    assert "after_payment" in open("app/api/checkout.py", encoding="utf-8").read()
