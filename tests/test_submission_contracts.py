from __future__ import annotations

import os
import uuid

import httpx
import pytest


REPLICAS = ("http://127.0.0.1:8001", "http://127.0.0.1:8002")
PAYMENT = "http://127.0.0.1:8003"


def _require_live() -> None:
    if not os.getenv("DATABASE_URL"):
        pytest.skip("DATABASE_URL is unset")
    with httpx.Client(timeout=3) as client:
        for url in (*REPLICAS, PAYMENT):
            response = client.get(f"{url}/healthz")
            assert response.status_code == 200, response.text


def test_every_mutating_route_requires_idempotency_key(db_connection) -> None:
    _require_live()
    with httpx.Client(timeout=10) as client:
        payload = {"cart_id": f"key-contract-{uuid.uuid4()}", "lines": [{"sku": "sku-1", "qty": 1}]}
        assert client.post(f"{REPLICAS[0]}/reservations", json=payload).status_code == 400
        reservation = client.post(
            f"{REPLICAS[0]}/reservations", json=payload,
            headers={"Idempotency-Key": f"key-contract-res-{uuid.uuid4()}"},
        )
        assert reservation.status_code == 201, reservation.text
        reservation_id = reservation.json()["reservation_id"]
        assert client.delete(f"{REPLICAS[0]}/reservations/{reservation_id}").status_code == 400
        checkout = {"reservation_id": reservation_id, "payment_method": "card", "amount": "1.00"}
        assert client.post(f"{REPLICAS[0]}/checkout", json=checkout).status_code == 400
        assert client.post(f"{PAYMENT}/admin/mode", json={"mode": "normal"}).status_code == 400
        assert client.post(f"{REPLICAS[0]}/internal/sweep-once").status_code == 400


def test_test_only_routes_are_gated_by_test_mode_source() -> None:
    main = open("app/main.py", encoding="utf-8").read()
    payment = open("harness/mock_payment/server.py", encoding="utf-8").read()
    assert 'os.getenv("TEST_MODE", "0") != "1"' in main
    assert 'os.getenv("TEST_MODE", "0") != "1"' in payment
