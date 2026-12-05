from __future__ import annotations

import asyncio
import json
import os
import uuid

import httpx
import pytest


REPLICAS = ("http://127.0.0.1:8001", "http://127.0.0.1:8002")
PAYMENT = "http://127.0.0.1:8003"


@pytest.fixture(scope="session", autouse=True)
def phase3_processes_are_running() -> None:
    if not os.getenv("DATABASE_URL"):
        pytest.skip("DATABASE_URL is unset")
    with httpx.Client(timeout=2) as client:
        for url in (*REPLICAS, PAYMENT):
            response = client.get(f"{url}/healthz")
            assert response.status_code == 200, response.text


def _reserve(client: httpx.Client, index: int = 0) -> dict:
    response = client.post(
        f"{REPLICAS[index % 2]}/reservations",
        json={"cart_id": f"phase3-cart-{uuid.uuid4()}", "lines": [{"sku": "sku-1", "qty": 1}]},
        headers={"Idempotency-Key": f"phase3-res-{uuid.uuid4()}"},
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_checkout_happy_path_timeline_and_explanation(db_connection) -> None:
    db_connection.execute(
        "UPDATE stock SET initial = 100, available = 100, reserved = 0, sold = 0 "
        "WHERE sku = 'sku-1' AND node = 'node-a'"
    )
    with httpx.Client(timeout=10) as client:
        for index in range(20):
            reservation = _reserve(client, index)
            response = client.post(
                f"{REPLICAS[index % 2]}/checkout",
                json={"reservation_id": reservation["reservation_id"], "payment_method": "card", "amount": "10.00"},
                headers={"Idempotency-Key": f"phase3-checkout-{uuid.uuid4()}"},
            )
            if response.status_code == 200 and response.json().get("status") == "CONFIRMED":
                order_id = response.json()["order_id"]
                assert client.get(f"{REPLICAS[1]}/orders/{order_id}").json()["state"] == "CONFIRMED"
                timeline = client.get(f"{REPLICAS[0]}/orders/{order_id}/timeline").json()["events"]
                assert [event["step"] for event in timeline] == ["START", "PAYMENT_PENDING", "PAID", "ALLOCATING", "ALLOCATED", "CONFIRMED"]
                explanation = client.get(f"{REPLICAS[1]}/orders/{order_id}/allocation-explanation").json()
                assert "rejected_alternatives" in explanation
                assert "optimality_certificate" in explanation
                return
        pytest.fail("deterministic provider sample did not produce an approved checkout")


def test_checkout_decline_compensates_stock(db_connection) -> None:
    db_connection.execute(
        "UPDATE stock SET initial = 100, available = 100, reserved = 0, sold = 0 "
        "WHERE sku = 'sku-1' AND node = 'node-a'"
    )
    with httpx.Client(timeout=10) as client:
        for index in range(40):
            before = db_connection.execute("SELECT available, reserved FROM stock WHERE sku = 'sku-1' AND node = 'node-a'").fetchone()
            reservation = _reserve(client, index)
            response = client.post(
                f"{REPLICAS[index % 2]}/checkout",
                json={"reservation_id": reservation["reservation_id"], "payment_method": "card", "amount": "11.00"},
                headers={"Idempotency-Key": f"phase3-decline-{uuid.uuid4()}"},
            )
            if response.status_code == 200 and response.json().get("status") == "PAYMENT_DECLINED":
                assert db_connection.execute("SELECT state FROM reservations WHERE id = %s", (reservation["reservation_id"],)).fetchone()[0] == "RELEASED"
                assert db_connection.execute("SELECT available, reserved FROM stock WHERE sku = 'sku-1' AND node = 'node-a'").fetchone() == before
                second = client.post(
                    f"{REPLICAS[(index + 1) % 2]}/checkout",
                    json={"reservation_id": reservation["reservation_id"], "payment_method": "card", "amount": "11.00"},
                    headers={"Idempotency-Key": f"phase3-decline-retry-{index}"},
                )
                assert second.status_code == 409
                assert db_connection.execute(
                    "SELECT COUNT(*) FROM stock_ledger WHERE ref_id = %s AND reason = 'COMP_RELEASE'",
                    (reservation["reservation_id"],),
                ).fetchone()[0] == 1
                return
        pytest.fail("deterministic provider sample did not produce a decline")


def test_payment_charge_is_idempotent_in_its_witness_log(db_connection) -> None:
    import psycopg

    with httpx.Client(timeout=10) as client:
        first = client.post(f"{PAYMENT}/charge", json={"ref": "phase3-witness-idempotent", "amount": "2.00"})
        second = client.post(f"{PAYMENT}/charge", json={"ref": "phase3-witness-idempotent", "amount": "2.00"})
    assert first.status_code == second.status_code
    with psycopg.connect(os.environ.get("PAYMENT_DATABASE_URL", "postgresql://inventory:inventory@localhost:5432/inventory_payments")) as payment:
        with payment.cursor() as cursor:
            cursor.execute("SELECT COUNT(*) FROM payment_charges WHERE ref = 'phase3-witness-idempotent'")
            assert cursor.fetchone()[0] == 1


@pytest.mark.asyncio
async def test_checkout_same_key_500_replays_identical_response(db_connection) -> None:
    async with httpx.AsyncClient(timeout=30) as client:
        reservation = await client.post(
            f"{REPLICAS[0]}/reservations",
            json={"cart_id": "phase3-replay", "lines": [{"sku": "sku-1", "qty": 1}]},
            headers={"Idempotency-Key": "phase3-replay-res"},
        )
        assert reservation.status_code == 201
        payload = {"reservation_id": reservation.json()["reservation_id"], "payment_method": "card", "amount": "12.00"}
        responses = await asyncio.gather(
            *(client.post(f"{REPLICAS[index % 2]}/checkout", json=payload, headers={"Idempotency-Key": "phase3-replay-check"}) for index in range(500))
        )
    assert {response.status_code for response in responses} <= {200, 202}
    bodies = {json.dumps(response.json(), sort_keys=True) for response in responses}
    assert len(bodies) == 1
    order_id = responses[0].json()["order_id"]
    assert db_connection.execute("SELECT COUNT(*) FROM orders WHERE id = %s", (order_id,)).fetchone()[0] == 1
    payment_ref = db_connection.execute("SELECT payment_ref FROM orders WHERE id = %s", (order_id,)).fetchone()[0]
    import psycopg
    with psycopg.connect(os.environ.get("PAYMENT_DATABASE_URL", "postgresql://inventory:inventory@localhost:5432/inventory_payments")) as payment:
        with payment.cursor() as cursor:
            cursor.execute("SELECT COUNT(*) FROM payment_charges WHERE ref = %s", (payment_ref,))
            assert cursor.fetchone()[0] == 1


@pytest.mark.asyncio
async def test_checkout_replay_during_in_progress_returns_same_order_id(db_connection) -> None:
    async with httpx.AsyncClient(timeout=30) as client:
        reservation = await client.post(
            f"{REPLICAS[0]}/reservations",
            json={"cart_id": "phase3-slow-checkout", "lines": [{"sku": "sku-1", "qty": 1}]},
            headers={"Idempotency-Key": "phase3-slow-checkout-res"},
        )
        assert reservation.status_code == 201
        payload = {"reservation_id": reservation.json()["reservation_id"], "payment_method": "card", "amount": "15.00"}
        first = asyncio.create_task(
            client.post(
                f"{REPLICAS[0]}/checkout",
                json=payload,
                headers={"Idempotency-Key": "phase3-slow-checkout-key", "X-Test-Checkout-Delay": "2"},
            )
        )
        await asyncio.sleep(0.2)
        second = await client.post(
            f"{REPLICAS[1]}/checkout", json=payload, headers={"Idempotency-Key": "phase3-slow-checkout-key"}
        )
        first_response = await first
    assert second.status_code == first_response.status_code
    assert second.json()["order_id"] == first_response.json()["order_id"]


@pytest.mark.asyncio
async def test_two_checkouts_same_reservation_one_order(db_connection) -> None:
    async with httpx.AsyncClient(timeout=20) as client:
        reservation = await client.post(
            f"{REPLICAS[0]}/reservations",
            json={"cart_id": "phase3-double", "lines": [{"sku": "sku-1", "qty": 1}]},
            headers={"Idempotency-Key": "phase3-double-res"},
        )
        assert reservation.status_code == 201
        body = {"reservation_id": reservation.json()["reservation_id"], "payment_method": "card", "amount": "13.00"}
        responses = await asyncio.gather(
            *(client.post(f"{REPLICAS[index]}/checkout", json=body, headers={"Idempotency-Key": f"phase3-double-{index}"}) for index in range(2))
        )
    assert sum(response.status_code == 200 and response.json().get("status") in {"CONFIRMED", "PAYMENT_DECLINED"} for response in responses) <= 1
    assert db_connection.execute("SELECT COUNT(*) FROM orders WHERE reservation_id = %s", (reservation.json()["reservation_id"],)).fetchone()[0] == 1


@pytest.mark.asyncio
async def test_unknown_keeps_confirming_past_original_ttl(db_connection) -> None:
    db_connection.execute(
        "UPDATE stock SET initial = 100, available = 100, reserved = 0, sold = 0 "
        "WHERE sku = 'sku-1' AND node = 'node-a'"
    )
    async with httpx.AsyncClient(timeout=10) as client:
        await client.post(f"{PAYMENT}/admin/mode", json={"mode": "always_unknown"}, headers={"Idempotency-Key": "phase3-unknown-mode"})
        try:
            reservation = await client.post(
                f"{REPLICAS[0]}/reservations",
                json={"cart_id": "phase3-unknown", "lines": [{"sku": "sku-1", "qty": 1}]},
                headers={"Idempotency-Key": "phase3-unknown-res"},
            )
            assert reservation.status_code == 201
            response = await client.post(
                f"{REPLICAS[1]}/checkout",
                json={"reservation_id": reservation.json()["reservation_id"], "payment_method": "card", "amount": "14.00"},
                headers={"Idempotency-Key": "phase3-unknown-check"},
            )
            assert response.status_code == 202
            state = db_connection.execute("SELECT state FROM reservations WHERE id = %s", (reservation.json()["reservation_id"],)).fetchone()[0]
            assert state == "CONFIRMING"
            replay = await client.post(
                f"{REPLICAS[0]}/checkout",
                json={"reservation_id": reservation.json()["reservation_id"], "payment_method": "card", "amount": "14.00"},
                headers={"Idempotency-Key": "phase3-unknown-check"},
            )
            assert replay.status_code == 202
        finally:
            await client.post(f"{PAYMENT}/admin/mode", json={"mode": "normal"}, headers={"Idempotency-Key": "phase3-normal-mode"})
