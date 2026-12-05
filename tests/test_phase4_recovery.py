from __future__ import annotations

import asyncio
import os
import uuid

import httpx
import psycopg
import pytest

from app.workers.recovery import recover_once
from app.workers.reconciler import reconcile_once
from harness.invariants import check_o3_recovery_takeover_uniqueness
from harness.mock_payment.server import determine_outcome


PAYMENT = "http://127.0.0.1:8003"


@pytest.fixture(scope="session", autouse=True)
def phase4_processes_are_running() -> None:
    if not os.getenv("DATABASE_URL"):
        pytest.skip("DATABASE_URL is unset")
    with httpx.Client(timeout=2) as client:
        for url in ("http://127.0.0.1:8001", "http://127.0.0.1:8002", PAYMENT):
            assert client.get(f"{url}/healthz").status_code == 200


def _approved_or_declined_saga() -> tuple[str, str, str]:
    for _ in range(1000):
        saga_id = str(uuid.uuid4())
        outcome, _charged = determine_outcome(f"pay-{saga_id}", os.getenv("PAYMENT_SEED", "phase4"))
        if outcome != "UNKNOWN":
            return saga_id, f"pay-{saga_id}", outcome
    raise AssertionError("could not find deterministic non-UNKNOWN payment sample")


async def _insert_expired_saga(db_connection, *, payment_unknown: bool = False) -> tuple[str, str]:
    saga_id, pay_ref, outcome = _approved_or_declined_saga()
    order_id = str(uuid.uuid4())
    reservation_id = str(uuid.uuid4())
    db_connection.execute(
        "UPDATE stock SET initial = initial + 1, available = available + 1 WHERE sku = 'sku-1' AND node = 'node-a'"
    )
    db_connection.execute(
        "INSERT INTO reservations (id, cart_id, state, expires_at, plan_json) VALUES (%s, %s, %s, now() + interval '1 hour', '{}'::jsonb)",
        (reservation_id, f"phase4-{saga_id}", "CONFIRMING"),
    )
    db_connection.execute(
        "INSERT INTO reservation_lines (res_id, sku, node, qty) VALUES (%s, 'sku-1', 'node-a', 1)",
        (reservation_id,),
    )
    db_connection.execute(
        "UPDATE stock SET available = available - 1, reserved = reserved + 1 WHERE sku = 'sku-1' AND node = 'node-a'"
    )
    db_connection.execute(
        "INSERT INTO stock_ledger (sku,node,delta_avail,delta_res,delta_sold,reason,ref_id) VALUES ('sku-1','node-a',-1,1,0,'RESERVE',%s)",
        (reservation_id,),
    )
    db_connection.execute(
        "INSERT INTO orders (id,reservation_id,state,payment_ref,total,next_check_at,attempts) VALUES (%s,%s,%s,%s,1,now(),0)",
        (order_id, reservation_id, "PAYMENT_UNKNOWN" if payment_unknown else "PENDING", pay_ref),
    )
    db_connection.execute(
        "INSERT INTO sagas (id,order_id,step,epoch,owner,lease_until,attempts,next_check_at) VALUES (%s,%s,%s,1,'dead',now()-interval '1 second',0,now())",
        (saga_id, order_id, "PAYMENT_UNKNOWN" if payment_unknown else "PAYMENT_PENDING"),
    )
    db_connection.execute(
        "INSERT INTO idempotency (key,request_hash,status,response_code,response_body,resource_id,owner,updated_at) VALUES (%s,'hash','IN_PROGRESS',0,'{}'::jsonb,%s,'dead',now())",
        (f"phase4-key-{saga_id}", order_id),
    )
    return saga_id, order_id


@pytest.mark.asyncio
async def test_recovery_takes_over_and_converges(db_connection) -> None:
    saga_id, order_id = await _insert_expired_saga(db_connection)
    claimed = await recover_once()
    row = db_connection.execute(
        "SELECT s.epoch,s.step,o.state,r.state FROM sagas s JOIN orders o ON o.id=s.order_id JOIN reservations r ON r.id=o.reservation_id WHERE s.id=%s",
        (saga_id,),
    ).fetchone()
    assert claimed == 1
    assert row[0] == 2
    assert row[1] in {"CONFIRMED", "DONE"}
    assert row[2] in {"CONFIRMED", "PAYMENT_DECLINED"}
    assert row[3] in {"CONFIRMED", "RELEASED"}
    assert db_connection.execute("SELECT status FROM idempotency WHERE resource_id=%s", (order_id,)).fetchone()[0] == "DONE"


@pytest.mark.asyncio
async def test_two_recoverers_have_one_takeover(db_connection) -> None:
    saga_id, _order_id = await _insert_expired_saga(db_connection)
    results = await asyncio.gather(recover_once(), recover_once())
    assert sum(results) == 1
    assert db_connection.execute(
        "SELECT COUNT(*) FROM saga_events WHERE saga_id=%s AND step='TAKEN_OVER'", (saga_id,)
    ).fetchone()[0] == 1


@pytest.mark.asyncio
async def test_reconciler_cancels_not_found_before_compensation(db_connection, monkeypatch) -> None:
    monkeypatch.setenv("MAX_UNKNOWN_SECONDS", "0")
    saga_id, order_id = await _insert_expired_saga(db_connection, payment_unknown=True)
    assert await reconcile_once() == 1
    row = db_connection.execute(
        "SELECT s.step,o.state,r.state FROM sagas s JOIN orders o ON o.id=s.order_id JOIN reservations r ON r.id=o.reservation_id WHERE s.id=%s",
        (saga_id,),
    ).fetchone()
    assert row == ("DONE", "FAILED", "RELEASED")
    ref = db_connection.execute("SELECT payment_ref FROM orders WHERE id=%s", (order_id,)).fetchone()[0]
    with psycopg.connect(os.environ["PAYMENT_DATABASE_URL"]) as payment:
        assert payment.execute("SELECT status FROM payment_cancellations WHERE ref=%s", (ref,)).fetchone()[0] == "CANCELLED"


def test_payment_cancel_is_a_provider_fence(db_connection) -> None:
    with httpx.Client(timeout=5) as client:
        ref = f"phase4-cancel-{uuid.uuid4()}"
        cancelled = client.post(f"{PAYMENT}/cancel/{ref}")
        late_charge = client.post(f"{PAYMENT}/charge", json={"ref": ref, "amount": "1.00"})
    assert cancelled.json()["status"] == "CANCELLED"
    assert late_charge.json()["status"] == "DECLINED"


def test_checker_has_a_named_duplicate_takeover_invariant(db_connection) -> None:
    saga_id = str(uuid.uuid4())
    order_id = str(uuid.uuid4())
    reservation_id = str(uuid.uuid4())
    db_connection.execute(
        "INSERT INTO reservations(id,cart_id,state,expires_at,plan_json) "
        "VALUES (%s,'o3-test','CONFIRMING',now()+interval '1 hour','{}')",
        (reservation_id,),
    )
    db_connection.execute(
        "INSERT INTO orders(id,reservation_id,state,payment_ref,total) VALUES (%s,%s,'PENDING',%s,1)",
        (order_id, reservation_id, f"pay-{saga_id}"),
    )
    db_connection.execute(
        "INSERT INTO sagas(id,order_id,step,epoch) VALUES (%s,%s,'PAYMENT_PENDING',1)",
        (saga_id, order_id),
    )
    db_connection.execute(
        "INSERT INTO saga_events(saga_id,seq,step,detail) "
        "VALUES (%s,0,'TAKEN_OVER','{\"old_epoch\":1}'),(%s,1,'TAKEN_OVER','{\"old_epoch\":1}')",
        (saga_id, saga_id),
    )
    result = check_o3_recovery_takeover_uniqueness(db_connection)
    assert result.passed is False
    assert "offending rows" in result.details
