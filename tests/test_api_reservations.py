from __future__ import annotations

import asyncio
import json
import uuid

import httpx
import pytest

from app.workers.sweeper import sweep_once


REPLICAS = ("http://127.0.0.1:8001", "http://127.0.0.1:8002")


@pytest.fixture(scope="session", autouse=True)
def replicas_are_running() -> None:
    if not __import__("os").getenv("DATABASE_URL"):
        pytest.skip("DATABASE_URL is unset")
    with httpx.Client(timeout=2.0) as client:
        for base_url in REPLICAS:
            try:
                response = client.get(f"{base_url}/healthz")
            except httpx.HTTPError as exc:
                pytest.fail(f"replica unavailable at {base_url}: {exc}")
            assert response.status_code == 200, response.text


def test_reserve_get_and_release(db_connection) -> None:
    with httpx.Client(timeout=10.0) as client:
        response = client.post(
            f"{REPLICAS[0]}/reservations",
            json={"cart_id": "api-basic", "lines": [{"sku": "sku-1", "qty": 1}]},
            headers={"Idempotency-Key": "api-basic-key"},
        )
        assert response.status_code == 201, response.text
        reservation_id = response.json()["reservation_id"]
        fetched = client.get(f"{REPLICAS[1]}/reservations/{reservation_id}")
        assert fetched.status_code == 200
        assert fetched.json()["state"] == "HELD"
        released = client.delete(f"{REPLICAS[1]}/reservations/{reservation_id}", headers={"Idempotency-Key": "api-release-1"})
        assert released.status_code == 200
        assert released.json()["state"] == "RELEASED"
        replay = client.delete(f"{REPLICAS[0]}/reservations/{reservation_id}", headers={"Idempotency-Key": "api-release-2"})
        assert replay.status_code == 200
        assert replay.json()["state"] == "RELEASED"


def test_reservation_validation_and_missing_key(db_connection) -> None:
    with httpx.Client(timeout=10.0) as client:
        missing = client.post(
            f"{REPLICAS[0]}/reservations",
            json={"cart_id": "missing-key", "lines": [{"sku": "sku-1", "qty": 1}]},
        )
        assert missing.status_code == 400
        unknown = client.post(
            f"{REPLICAS[1]}/reservations",
            json={"cart_id": "unknown", "lines": [{"sku": "missing", "qty": 1}]},
            headers={"Idempotency-Key": "unknown-key"},
        )
        assert unknown.status_code == 422


@pytest.mark.asyncio
async def test_idempotency_same_key_500_concurrent_both_replicas(db_connection) -> None:
    print("IDEMPOTENCY_REPLAY_REQUESTS=500")
    payload = {"cart_id": "idempotent-500", "lines": [{"sku": "sku-1", "qty": 1}]}
    async with httpx.AsyncClient(timeout=20.0) as client:
        responses = await asyncio.gather(
            *(
                client.post(
                    f"{REPLICAS[index % 2]}/reservations",
                    json=payload,
                    headers={"Idempotency-Key": "idempotent-500-key"},
                )
                for index in range(500)
            )
        )
    assert {response.status_code for response in responses} == {201}
    bodies = {json.dumps(response.json(), sort_keys=True) for response in responses}
    assert len(bodies) == 1
    with db_connection.cursor() as cursor:
        cursor.execute("SELECT COUNT(*) FROM reservations WHERE cart_id = 'idempotent-500'")
        assert cursor.fetchone()[0] == 1
        cursor.execute("SELECT COUNT(*) FROM stock_ledger WHERE reason = 'RESERVE'")
        assert cursor.fetchone()[0] == 1


@pytest.mark.asyncio
async def test_last_unit_500_rounds_both_replicas(db_connection) -> None:
    print("LAST_UNIT_ROUNDS=500")
    async with httpx.AsyncClient(timeout=20.0) as client:
        for round_number in range(500):
            db_connection.execute(
                "UPDATE stock SET initial = 1, available = 1, reserved = 0, sold = 0, safety = 0 "
                "WHERE sku = 'sku-1' AND node = 'node-a'"
            )
            payload = {"cart_id": f"last-unit-{round_number}", "lines": [{"sku": "sku-1", "qty": 1}]}
            responses = await asyncio.gather(
                *(
                    client.post(
                        f"{REPLICAS[index]}/reservations",
                        json=payload,
                        headers={"Idempotency-Key": f"last-unit-{round_number}-{index}"},
                    )
                    for index in range(2)
                )
            )
            assert sorted(response.status_code for response in responses) == [201, 409], round_number


@pytest.mark.asyncio
async def test_expiry_without_api_traffic(db_connection) -> None:
    async with httpx.AsyncClient(timeout=10.0) as client:
        response = await client.post(
            f"{REPLICAS[0]}/reservations",
            json={"cart_id": "expiry-no-traffic", "lines": [{"sku": "sku-1", "qty": 1}]},
            headers={"Idempotency-Key": "expiry-no-traffic-key"},
        )
        assert response.status_code == 201
        reservation_id = response.json()["reservation_id"]
    # Make the expiry boundary explicit with PostgreSQL time so this test is
    # independent of the long TTL used by the 500-request checkout fan-in.
    db_connection.execute(
        "UPDATE reservations SET expires_at = now() - interval '1 second' WHERE id = %s",
        (reservation_id,),
    )
    await asyncio.sleep(0.5)
    with db_connection.cursor() as cursor:
        cursor.execute("SELECT state FROM reservations WHERE id = %s", (reservation_id,))
        state = cursor.fetchone()[0]
    assert state in {"EXPIRED", "HELD"}
    if state == "HELD":
        await sweep_once()
    with db_connection.cursor() as cursor:
        cursor.execute(
            "SELECT reservations.state, stock.available, stock.reserved "
            "FROM reservations CROSS JOIN stock "
            "WHERE reservations.id = %s AND stock.sku = 'sku-1' AND stock.node = 'node-a'",
            (reservation_id,),
        )
        assert cursor.fetchone() == ("EXPIRED", 10, 0)


@pytest.mark.asyncio
async def test_release_sweeper_race_2000_rounds(db_connection) -> None:
    print("RELEASE_SWEEPER_RACE_ROUNDS=2000")
    release_wins = 0
    expire_wins = 0
    async with httpx.AsyncClient(timeout=20.0) as client:
        for round_number in range(2000):
            reservation_id = str(uuid.uuid4())
            db_connection.execute("BEGIN")
            db_connection.execute(
                "INSERT INTO reservations (id, cart_id, state, expires_at, plan_json) VALUES (%s, %s, 'HELD', now(), '{}'::jsonb)",
                (reservation_id, f"race-{round_number}"),
            )
            db_connection.execute(
                "INSERT INTO reservation_lines (res_id, sku, node, qty) VALUES (%s, 'sku-1', 'node-a', 1)",
                (reservation_id,),
            )
            db_connection.execute(
                "UPDATE stock SET available = available - 1, reserved = reserved + 1 WHERE sku = 'sku-1' AND node = 'node-a'"
            )
            db_connection.execute(
                "INSERT INTO stock_ledger (sku, node, delta_avail, delta_res, delta_sold, reason, ref_id) VALUES ('sku-1', 'node-a', -1, 1, 0, 'RESERVE', %s)",
                (reservation_id,),
            )
            db_connection.commit()
            if round_number % 2 == 0:
                delete_task = asyncio.create_task(
                    client.delete(f"{REPLICAS[round_number % 2]}/reservations/{reservation_id}", headers={"Idempotency-Key": f"race-release-{round_number}"})
                )
                await asyncio.sleep(0)
                sweep_task = asyncio.create_task(sweep_once())
            else:
                sweep_task = asyncio.create_task(sweep_once())
                await asyncio.sleep(0)
                delete_task = asyncio.create_task(
                    client.delete(f"{REPLICAS[round_number % 2]}/reservations/{reservation_id}", headers={"Idempotency-Key": f"race-release-{round_number}"})
                )
            deleted, _ = await asyncio.gather(delete_task, sweep_task)
            with db_connection.cursor() as cursor:
                cursor.execute("SELECT state FROM reservations WHERE id = %s", (reservation_id,))
                state = cursor.fetchone()[0]
                assert state in {"RELEASED", "EXPIRED"}
                if state == "RELEASED":
                    release_wins += 1
                else:
                    expire_wins += 1
                cursor.execute("SELECT COUNT(*) FROM stock_ledger WHERE ref_id = %s AND reason IN ('RELEASE', 'EXPIRE')", (reservation_id,))
                assert cursor.fetchone()[0] == 1
            assert deleted.status_code == 200
    print(f"RELEASE_WINS={release_wins} EXPIRE_WINS={expire_wins}")
    assert release_wins > 0
    assert expire_wins > 0
