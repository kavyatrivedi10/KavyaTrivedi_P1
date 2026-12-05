"""Phase 4 close-out Task H evidence runner."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid

import httpx
import psycopg

from harness.chaos import app_env, command, seed, supervisor, wait_health


ROOT = Path(__file__).parents[1]
DB = os.environ["DATABASE_URL"]
PAYMENT = "http://127.0.0.1:8003"


def insert_saga(step: str, suffix: str) -> tuple[str, str, str]:
    saga_id, order_id, reservation_id = (str(uuid.uuid4()) for _ in range(3))
    ref = f"pay-{saga_id}"
    with psycopg.connect(DB, autocommit=True) as connection:
        connection.execute(
            "INSERT INTO reservations(id,cart_id,state,expires_at,plan_json) "
            "VALUES(%s,%s,'CONFIRMING',now()+interval '1 hour','{}')",
            (reservation_id, f"phase4-{suffix}"),
        )
        connection.execute(
            "INSERT INTO reservation_lines(res_id,sku,node,qty) VALUES(%s,'SKU001','W01',1)",
            (reservation_id,),
        )
        connection.execute(
            "UPDATE stock SET available=available-1,reserved=reserved+1 WHERE sku='SKU001' AND node='W01'"
        )
        connection.execute(
            "INSERT INTO stock_ledger(sku,node,delta_avail,delta_res,delta_sold,reason,ref_id) "
            "VALUES('SKU001','W01',-1,1,0,'RESERVE',%s)",
            (reservation_id,),
        )
        connection.execute(
            "INSERT INTO orders(id,reservation_id,state,payment_ref,total,next_check_at,attempts) "
            "VALUES(%s,%s,'PENDING',%s,1,now(),0)",
            (order_id, reservation_id, ref),
        )
        connection.execute(
            "INSERT INTO sagas(id,order_id,step,epoch,owner,lease_until,attempts,next_check_at) "
            "VALUES(%s,%s,%s,1,'dead',now()-interval '1 second',0,now())",
            (saga_id, order_id, step),
        )
        connection.execute(
            "INSERT INTO idempotency(key,request_hash,status,response_code,response_body,resource_id,owner,updated_at) "
            "VALUES(%s,'h','IN_PROGRESS',0,'{}',%s,'dead',now())",
            (f"phase4-{suffix}-{saga_id}", order_id),
        )
    return saga_id, order_id, reservation_id


def terminal(order_id: str) -> tuple:
    with psycopg.connect(DB) as connection:
        return connection.execute(
            "SELECT o.state,s.step,s.epoch,r.state FROM orders o JOIN sagas s ON s.order_id=o.id "
            "JOIN reservations r ON r.id=o.reservation_id WHERE o.id=%s",
            (order_id,),
        ).fetchone()


def run_recovery_process(failpoint: str | None = None) -> int:
    env = os.environ.copy()
    if failpoint:
        env["FAILPOINT"] = failpoint
    result = subprocess.run(
        [sys.executable, "-c", "import asyncio; from app.workers.recovery import recover_once; asyncio.run(recover_once())"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
    )
    print(result.stdout, end="")
    print(result.stderr, end="")
    return result.returncode


def h1(iterations: int) -> dict[str, int]:
    for process in ("app1", "app2", "payment"):
        supervisor("stop", process, check=False)
    seed(9100)
    with psycopg.connect(DB, autocommit=True) as connection:
        connection.execute("UPDATE stock SET initial=5000,available=5000,reserved=0,sold=0,safety=0 WHERE sku='SKU001' AND node='W01'")
    supervisor("start", "payment")
    wait_health((8003,))
    with httpx.Client(timeout=5) as client:
        client.post(f"{PAYMENT}/admin/mode", json={"mode": "always_approved"}, headers={"Idempotency-Key": "h1-mode"}).raise_for_status()
    converged = 0
    crash_exit_137 = 0
    for index in range(iterations):
        _saga, order_id, _reservation = insert_saga("PAYMENT_PENDING", f"h1-{index}")
        code = run_recovery_process("during_recovery_resume")
        if code == 137:
            crash_exit_137 += 1
        with psycopg.connect(DB, autocommit=True) as connection:
            connection.execute(
                "UPDATE sagas SET lease_until = now() - interval '1 second' WHERE order_id=%s",
                (order_id,),
            )
        run_recovery_process()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and terminal(order_id)[0] not in {"CONFIRMED", "PAYMENT_DECLINED", "FAILED"}:
            time.sleep(0.05)
        if terminal(order_id)[0] in {"CONFIRMED", "PAYMENT_DECLINED", "FAILED"}:
            converged += 1
    supervisor("stop", "payment", check=False)
    result = {"H1_ITERATIONS": iterations, "RECOVERY_CRASH_EXIT_137": crash_exit_137, "H1_CONVERGED": converged}
    print(json.dumps(result, sort_keys=True))
    assert crash_exit_137 == iterations
    assert converged == iterations
    return result


async def h3(rounds: int) -> dict[str, int]:
    seed(9200)
    with psycopg.connect(DB, autocommit=True) as connection:
        connection.execute("UPDATE stock SET initial=5000,available=5000,reserved=0,sold=0,safety=0 WHERE sku='SKU001' AND node='W01'")
    one_takeover = 0
    for index in range(rounds):
        saga_id, _order_id, _reservation = insert_saga("COMPENSATING", f"h3-{index}")
        results = await asyncio.gather(
            __import__("app.workers.recovery", fromlist=["recover_once"]).recover_once(),
            __import__("app.workers.recovery", fromlist=["recover_once"]).recover_once(),
        )
        with psycopg.connect(DB) as connection:
            count = connection.execute(
                "SELECT COUNT(*) FROM saga_events WHERE saga_id=%s AND step='TAKEN_OVER' AND detail->>'old_epoch'='1'",
                (saga_id,),
            ).fetchone()[0]
        if sum(results) == 1 and count == 1:
            one_takeover += 1
        else:
            raise AssertionError(f"H3 failed round {index}: results={results} takeover_count={count}")
    result = {"H3_ROUNDS": rounds, "H3_EXACTLY_ONE_TAKEN_OVER": one_takeover}
    print(json.dumps(result, sort_keys=True))
    assert one_takeover == rounds
    return result


def start_apps(*app1_extra: str, app2_extra: tuple[str, ...] = ()) -> None:
    for process in ("app1", "app2", "payment"):
        supervisor("stop", process, check=False)
    supervisor("start", "payment")
    supervisor("start", "app2", *app_env(), *app2_extra)
    supervisor("start", "app1", *app_env(), *app1_extra)
    wait_health()


def h4(seed_value: int) -> dict[str, object]:
    seed(seed_value)
    start_apps("--env", "FAILPOINT=after_payment")
    with httpx.Client(timeout=10) as client:
        client.post(f"{PAYMENT}/admin/mode", json={"mode": "always_approved"}, headers={"Idempotency-Key": "h4-mode"}).raise_for_status()
        reservation = client.post(
            "http://127.0.0.1:8001/reservations",
            json={"cart_id": f"h4-{seed_value}", "lines": [{"sku": "SKU001", "qty": 1}]},
            headers={"Idempotency-Key": f"h4-res-{seed_value}"},
        )
        reservation.raise_for_status()
        payload = {"reservation_id": reservation.json()["reservation_id"], "payment_method": "card", "amount": "1.00"}
        key = f"h4-check-{seed_value}"
        try:
            client.post("http://127.0.0.1:8001/checkout", json=payload, headers={"Idempotency-Key": key})
        except httpx.HTTPError:
            pass
    time.sleep(3)
    with httpx.Client(timeout=20) as client:
        survivor = client.post("http://127.0.0.1:8002/checkout", json=payload, headers={"Idempotency-Key": key})
    supervisor("stop", "app2", check=False)
    supervisor("start", "app2", *app_env())
    wait_health((8002, 8003))
    with httpx.Client(timeout=20) as client:
        restarted = client.post("http://127.0.0.1:8002/checkout", json=payload, headers={"Idempotency-Key": key})
    result = {"H4_SURVIVOR_STATUS": survivor.status_code, "H4_SURVIVOR_BODY": survivor.json(), "H4_RESTARTED_STATUS": restarted.status_code, "H4_RESTARTED_BODY": restarted.json()}
    print(json.dumps(result, sort_keys=True))
    assert survivor.json()["order_id"] == restarted.json()["order_id"]
    for process in ("app1", "app2", "payment"):
        supervisor("stop", process, check=False)
    return result


def h7(seed_value: int) -> dict[str, object]:
    seed(seed_value)
    start_apps()
    with httpx.Client(timeout=5) as client:
        client.post(f"{PAYMENT}/admin/mode", json={"mode": "always_unknown"}, headers={"Idempotency-Key": "h7-mode"}).raise_for_status()
        reservation = client.post(
            "http://127.0.0.1:8001/reservations",
            json={"cart_id": f"h7-{seed_value}", "lines": [{"sku": "SKU001", "qty": 1}]},
            headers={"Idempotency-Key": f"h7-res-{seed_value}"},
        )
        reservation.raise_for_status()
        checkout = client.post(
            "http://127.0.0.1:8001/checkout",
            json={"reservation_id": reservation.json()["reservation_id"], "payment_method": "card", "amount": "1.00"},
            headers={"Idempotency-Key": f"h7-check-{seed_value}"},
        )
        reservation_id = reservation.json()["reservation_id"]
    with psycopg.connect(DB, autocommit=True) as connection:
        connection.execute("UPDATE orders SET next_check_at=now() WHERE reservation_id=%s", (reservation_id,))
    os.environ["MAX_UNKNOWN_SECONDS"] = "0"
    from app.workers.reconciler import reconcile_once

    asyncio.run(reconcile_once())
    with psycopg.connect(DB) as connection:
        order = connection.execute(
            "SELECT o.state,r.state,s.step FROM orders o JOIN reservations r ON r.id=o.reservation_id JOIN sagas s ON s.order_id=o.id WHERE r.id=%s",
            (reservation_id,),
        ).fetchone()
        ref = connection.execute("SELECT payment_ref FROM orders WHERE reservation_id=%s", (reservation_id,)).fetchone()[0]
    with httpx.Client(timeout=5) as client:
        late = client.post(f"{PAYMENT}/charge", json={"ref": ref, "amount": "1.00"})
    result = {"H7_INITIAL_STATUS": checkout.status_code, "H7_FINAL_STATE": order, "H7_LATE_CHARGE": late.json()}
    print(json.dumps(result, sort_keys=True))
    assert order == ("FAILED", "RELEASED", "DONE")
    assert late.json()["status"] == "DECLINED"
    for process in ("app1", "app2", "payment"):
        supervisor("stop", process, check=False)
    return result


def h8(seed_value: int) -> dict[str, object]:
    results = []
    for offset in (120, -120):
        seed(seed_value + offset)
        start_apps("--env", f"APP_CLOCK_OFFSET_SECONDS={offset}")
        with httpx.Client(timeout=5) as client:
            reservation = client.post(
                "http://127.0.0.1:8001/reservations",
                json={"cart_id": f"h8-{offset}", "lines": [{"sku": "SKU001", "qty": 1}]},
                headers={"Idempotency-Key": f"h8-{offset}"},
            )
            reservation.raise_for_status()
        time.sleep(4)
        with psycopg.connect(DB) as connection:
            state = connection.execute("SELECT state FROM reservations WHERE id=%s", (reservation.json()["reservation_id"],)).fetchone()[0]
        results.append((offset, state))
        for process in ("app1", "app2", "payment"):
            supervisor("stop", process, check=False)
    seed(seed_value + 300)
    start_apps(
        "--env", "MUTANTS=APP_CLOCK_EXPIRY", "--env", "APP_CLOCK_OFFSET_SECONDS=-120",
        app2_extra=("--env", "MUTANTS=APP_CLOCK_EXPIRY", "--env", "APP_CLOCK_OFFSET_SECONDS=-120"),
    )
    with httpx.Client(timeout=5) as client:
        reservation = client.post(
            "http://127.0.0.1:8001/reservations",
            json={"cart_id": "h8-mutant", "lines": [{"sku": "SKU001", "qty": 1}]},
            headers={"Idempotency-Key": "h8-mutant"},
        )
        reservation.raise_for_status()
    time.sleep(4)
    mutant_checker = command([sys.executable, "-m", "harness.invariants"], {"INVARIANTS_EXPIRY_GRACE_SECONDS": "0"}, check=False)
    for process in ("app1", "app2", "payment"):
        supervisor("stop", process, check=False)
    result = {"H8_HEALTHY_OFFSETS": results, "H8_MUTANT_CHECKER_EXIT": mutant_checker.returncode, "H8_MUTANT_OUTPUT": mutant_checker.stdout}
    print(json.dumps(result, sort_keys=True))
    assert results[0][1] == results[1][1]
    assert mutant_checker.returncode == 1
    assert "FAIL I6" in mutant_checker.stdout
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--task", choices=("h1", "h3", "h4", "h7", "h8"), required=True)
    parser.add_argument("--count", type=int, default=200)
    parser.add_argument("--seed", type=int, default=9100)
    args = parser.parse_args()
    if args.task == "h1":
        h1(args.count)
    elif args.task == "h3":
        asyncio.run(h3(args.count))
    elif args.task == "h4":
        h4(args.seed)
    elif args.task == "h7":
        h7(args.seed)
    else:
        h8(args.seed)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
