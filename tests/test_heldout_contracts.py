import asyncio

import httpx
import pytest


REPLICAS = ("http://127.0.0.1:8001", "http://127.0.0.1:8002")


@pytest.mark.asyncio
async def test_delete_is_idempotent_and_does_not_release_twice(db_connection) -> None:
    async with httpx.AsyncClient(timeout=15) as client:
        response = await client.post(
            f"{REPLICAS[0]}/reservations",
            json={"cart_id": "held-delete", "lines": [{"sku": "sku-1", "qty": 1}]},
            headers={"Idempotency-Key": "held-delete-key"},
        )
        assert response.status_code == 201
        reservation_id = response.json()["reservation_id"]
        assert (await client.delete(f"{REPLICAS[0]}/reservations/{reservation_id}", headers={"Idempotency-Key": "held-delete-1"})).status_code == 200
        second = await client.delete(f"{REPLICAS[1]}/reservations/{reservation_id}", headers={"Idempotency-Key": "held-delete-2"})
        assert second.status_code == 200
        assert second.json()["state"] == "RELEASED"
    assert db_connection.execute("SELECT available,reserved FROM stock WHERE sku='sku-1' AND node='node-a'").fetchone() == (10, 0)


@pytest.mark.asyncio
async def test_idempotent_replay_does_not_extend_hold(db_connection) -> None:
    async with httpx.AsyncClient(timeout=15) as client:
        payload = {"cart_id": "held-replay", "lines": [{"sku": "sku-1", "qty": 1}]}
        headers = {"Idempotency-Key": "held-replay-key"}
        first = await client.post(f"{REPLICAS[0]}/reservations", json=payload, headers=headers)
        assert first.status_code == 201
        reservation_id = first.json()["reservation_id"]
        before = db_connection.execute("SELECT expires_at FROM reservations WHERE id=%s", (reservation_id,)).fetchone()[0]
        await asyncio.sleep(0.05)
        second = await client.post(f"{REPLICAS[1]}/reservations", json=payload, headers=headers)
        assert second.status_code == 201
    after = db_connection.execute("SELECT expires_at FROM reservations WHERE id=%s", (reservation_id,)).fetchone()[0]
    assert after == before


@pytest.mark.asyncio
async def test_plan_respects_safety_stock_at_api_boundary(db_connection) -> None:
    db_connection.execute("UPDATE stock SET available=1, initial=1, safety=1 WHERE sku='sku-1' AND node='node-a'")
    async with httpx.AsyncClient(timeout=15) as client:
        response = await client.post(
            f"{REPLICAS[0]}/reservations",
            json={"cart_id": "held-safety", "lines": [{"sku": "sku-1", "qty": 1}]},
            headers={"Idempotency-Key": "held-safety-key"},
        )
    assert response.status_code == 409


@pytest.mark.asyncio
async def test_same_idempotency_key_with_different_body_is_422(db_connection) -> None:
    async with httpx.AsyncClient(timeout=15) as client:
        first = await client.post(
            f"{REPLICAS[0]}/reservations",
            json={"cart_id": "held-hash-a", "lines": [{"sku": "sku-1", "qty": 1}]},
            headers={"Idempotency-Key": "held-hash-key"},
        )
        assert first.status_code == 201
        second = await client.post(
            f"{REPLICAS[1]}/reservations",
            json={"cart_id": "held-hash-b", "lines": [{"sku": "sku-2", "qty": 1}]},
            headers={"Idempotency-Key": "held-hash-key"},
        )
    assert second.status_code == 422
