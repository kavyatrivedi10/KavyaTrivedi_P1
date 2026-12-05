from __future__ import annotations

import asyncio
import os
import uuid

import httpx
import pytest


REPLICAS = ("http://127.0.0.1:8001", "http://127.0.0.1:8002")


@pytest.fixture(scope="session", autouse=True)
def race_processes_are_running() -> None:
    if not os.getenv("DATABASE_URL"):
        pytest.skip("DATABASE_URL is unset")
    with httpx.Client(timeout=2) as client:
        for url in (*REPLICAS,):
            assert client.get(f"{url}/healthz").status_code == 200


async def _reserve(client: httpx.AsyncClient, index: int) -> str:
    response = await client.post(
        f"{REPLICAS[index % 2]}/reservations",
        json={"cart_id": f"race3-{uuid.uuid4()}", "lines": [{"sku": "sku-1", "qty": 1}]},
        headers={"Idempotency-Key": f"race3-res-{uuid.uuid4()}"},
    )
    assert response.status_code == 201, response.text
    return response.json()["reservation_id"]


async def _expire_now(db_connection, reservation_id: str) -> None:
    db_connection.execute("UPDATE reservations SET expires_at = now() WHERE id = %s", (reservation_id,))


async def _expire_soon(db_connection, reservation_id: str) -> None:
    db_connection.execute(
        "UPDATE reservations SET expires_at = now() + interval '30 milliseconds' WHERE id = %s",
        (reservation_id,),
    )


@pytest.mark.asyncio
async def test_release_vs_sweeper_fair_barrier_2000_rounds(db_connection) -> None:
    print("RELEASE_SWEEPER_FAIR_ROUNDS=2000")
    release_wins = 0
    expire_wins = 0
    async with httpx.AsyncClient(timeout=20) as client:
        for index in range(2000):
            reservation_id = await _reserve(client, index)
            await _expire_now(db_connection, reservation_id)
            barrier = asyncio.Barrier(2)

            async def release():
                await barrier.wait()
                if index % 2:
                    await asyncio.sleep(0.001)
                return await client.delete(f"{REPLICAS[index % 2]}/reservations/{reservation_id}", headers={"Idempotency-Key": f"race-release-{index}"})

            async def sweep():
                await barrier.wait()
                if index % 2 == 0:
                    await asyncio.sleep(0.001)
                return await client.post(f"{REPLICAS[(index + 1) % 2]}/internal/sweep-once", headers={"Idempotency-Key": f"race-sweep-{index}"})

            await asyncio.gather(release(), sweep())
            state = db_connection.execute("SELECT state FROM reservations WHERE id = %s", (reservation_id,)).fetchone()[0]
            terminal_rows = db_connection.execute(
                "SELECT COUNT(*) FROM stock_ledger WHERE ref_id = %s AND reason IN ('RELEASE', 'EXPIRE')",
                (reservation_id,),
            ).fetchone()[0]
            assert state in {"RELEASED", "EXPIRED"}
            assert terminal_rows == 1
            if state == "RELEASED":
                release_wins += 1
            else:
                expire_wins += 1
    print(f"RELEASE_WINS={release_wins} EXPIRE_WINS={expire_wins}")
    assert release_wins >= 400
    assert expire_wins >= 400


@pytest.mark.asyncio
async def test_confirm_vs_sweeper_fair_barrier_2000_rounds(db_connection) -> None:
    print("CONFIRM_SWEEPER_FAIR_ROUNDS=2000")
    db_connection.execute(
        "UPDATE stock SET initial = 2500, available = 2500, reserved = 0, sold = 0 "
        "WHERE sku = 'sku-1' AND node = 'node-a'"
    )
    confirm_wins = 0
    sweep_wins = 0
    async with httpx.AsyncClient(timeout=20) as client:
        for index in range(2000):
            reservation_id = await _reserve(client, index)
            await _expire_soon(db_connection, reservation_id)
            barrier = asyncio.Barrier(2)

            async def checkout():
                await barrier.wait()
                if index % 2 == 0:
                    await asyncio.sleep(0.06)
                return await client.post(
                    f"{REPLICAS[index % 2]}/checkout",
                    json={"reservation_id": reservation_id, "payment_method": "card", "amount": "1.00"},
                    headers={"Idempotency-Key": f"race3-check-{uuid.uuid4()}"},
                )

            async def sweep():
                await barrier.wait()
                await asyncio.sleep(0.05)
                return await client.post(f"{REPLICAS[(index + 1) % 2]}/internal/sweep-once", headers={"Idempotency-Key": f"race-sweep-{index}"})

            checkout_response, _ = await asyncio.gather(checkout(), sweep())
            state = db_connection.execute("SELECT state FROM reservations WHERE id = %s", (reservation_id,)).fetchone()[0]
            terminal_rows = db_connection.execute(
                "SELECT COUNT(*) FROM stock_ledger WHERE ref_id = %s AND reason IN ('RELEASE', 'EXPIRE', 'COMP_RELEASE', 'COMMIT')",
                (reservation_id,),
            ).fetchone()[0]
            assert terminal_rows in {0, 1}
            if state == "EXPIRED":
                sweep_wins += 1
                assert db_connection.execute("SELECT COUNT(*) FROM orders WHERE reservation_id = %s", (reservation_id,)).fetchone()[0] == 0
            else:
                confirm_wins += 1
                assert state in {"CONFIRMING", "CONFIRMED", "RELEASED"}
                assert checkout_response.status_code in {200, 202, 409}
    print(f"CONFIRM_WINS={confirm_wins} SWEEP_WINS={sweep_wins}")
    assert confirm_wins >= 400
    assert sweep_wins >= 400
