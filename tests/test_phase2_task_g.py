from __future__ import annotations

import asyncio
import json
import uuid

import httpx
import pytest

from app.api.reservations import ReservationRequest, _run_idempotent_reservation, _reserve_transaction
from app.infra.db import transaction
from harness.invariants import run_checks
from app.workers.sweeper import sweep_once


REPLICAS = ("http://127.0.0.1:8001", "http://127.0.0.1:8002")


@pytest.mark.asyncio
async def test_task_g2_hot_sku_2000_requests_preserve_invariants(db_connection) -> None:
    print("TASK_G2_REQUESTS=2000")
    semaphore = asyncio.Semaphore(100)

    async def send(index: int, client: httpx.AsyncClient):
        async with semaphore:
            return await client.post(
                f"{REPLICAS[index % 2]}/reservations",
                json={"cart_id": f"task-g2-{index}", "lines": [{"sku": "sku-1", "qty": 1}]},
                headers={"Idempotency-Key": f"task-g2-{index}-{uuid.uuid4()}"},
            )

    async with httpx.AsyncClient(timeout=30.0) as client:
        responses = await asyncio.gather(
            *(send(index, client) for index in range(2000))
        )
    print(json.dumps({"TASK_G2_STATUSES": {str(code): sum(r.status_code == code for r in responses) for code in sorted({r.status_code for r in responses})}}))
    assert all(response.status_code in {201, 409} for response in responses)
    checks = {result.name: result for result in run_checks(db_connection)}
    assert all(checks[name].passed for name in ("I1 identity", "I2 nonnegative counters", "I3 ledger replay", "I4 active reserved lines", "I5 confirmed sold lines", "I8 safety stock")), checks


@pytest.mark.asyncio
async def test_task_g5_two_sweepers_release_expired_hold_once(db_connection) -> None:
    reservation_id = str(uuid.uuid4())
    db_connection.execute(
        "INSERT INTO reservations (id, cart_id, state, expires_at, plan_json) VALUES (%s, %s, 'HELD', now(), '{}'::jsonb)",
        (reservation_id, "task-g5"),
    )
    db_connection.execute(
        "INSERT INTO reservation_lines (res_id, sku, node, qty) VALUES (%s, 'sku-1', 'node-a', 1)",
        (reservation_id,),
    )
    db_connection.execute("UPDATE stock SET available = 9, reserved = 1 WHERE sku = 'sku-1' AND node = 'node-a'")
    db_connection.execute(
        "INSERT INTO stock_ledger (sku, node, delta_avail, delta_res, delta_sold, reason, ref_id) VALUES ('sku-1', 'node-a', -1, 1, 0, 'RESERVE', %s)",
        (reservation_id,),
    )
    results = await asyncio.gather(sweep_once(), sweep_once())
    print(f"TASK_G5_SWEEPER_RESULTS={results}")
    assert sum(results) == 1
    assert db_connection.execute("SELECT state FROM reservations WHERE id = %s", (reservation_id,)).fetchone()[0] == "EXPIRED"
    assert db_connection.execute("SELECT COUNT(*) FROM stock_ledger WHERE ref_id = %s AND reason = 'EXPIRE'", (reservation_id,)).fetchone()[0] == 1


@pytest.mark.asyncio
async def test_task_g7_sorted_lock_order_has_no_deadlock(db_connection) -> None:
    db_connection.execute(
        "INSERT INTO stock (sku, node, initial, available, reserved, sold, safety) VALUES "
        "('sku-3', 'node-a', 20, 20, 0, 0, 0), ('sku-4', 'node-a', 20, 20, 0, 0, 0)"
    )

    async def reserve(first: str, second: str):
        payload = ReservationRequest(
            cart_id=f"task-g7-{first}-{second}-{uuid.uuid4()}",
            lines=[{"sku": first, "qty": 1}, {"sku": second, "qty": 1}],
        )
        async with transaction() as connection:
            return await _reserve_transaction(connection, payload, f"task-g7-{uuid.uuid4()}")

    results = await asyncio.wait_for(asyncio.gather(reserve("sku-3", "sku-4"), reserve("sku-4", "sku-3")), timeout=5)
    print(f"TASK_G7_RESULTS={[result.status_code for result in results]}")
    assert [result.status_code for result in results] == [201, 201]


@pytest.mark.asyncio
async def test_task_g8_idempotency_state_machine_replay_and_hash_mismatch(db_connection) -> None:
    payload = ReservationRequest(cart_id="task-g8", lines=[{"sku": "sku-1", "qty": 1}])
    first = await _run_idempotent_reservation(payload, "task-g8-key")
    replay = await _run_idempotent_reservation(payload, "task-g8-key")
    mismatch = await _run_idempotent_reservation(
        ReservationRequest(cart_id="task-g8-other", lines=[{"sku": "sku-1", "qty": 1}]),
        "task-g8-key",
    )
    print(f"TASK_G8_STATUSES={[first.status_code, replay.status_code, mismatch.status_code]}")
    assert first.status_code == replay.status_code == 201
    assert first.body == replay.body
    assert mismatch.status_code == 422
