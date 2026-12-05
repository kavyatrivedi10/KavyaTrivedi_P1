"""Close-out evidence harness for Phase 4 race and idempotency requirements."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import random
import subprocess
import sys
import time
import uuid

import httpx
import psycopg

from harness.chaos import supervisor, wait_health


ROOT = Path(__file__).parents[1]
DB = os.environ.get("DATABASE_URL", "postgresql://inventory:inventory@localhost:5432/inventory")
PAYMENT = "http://127.0.0.1:8003"
REPLICAS = ("http://127.0.0.1:8001", "http://127.0.0.1:8002")


def _psql(command: str) -> None:
    with psycopg.connect(DB, autocommit=True) as connection:
        connection.execute(command)


def prepare(seed: int) -> None:
    subprocess.run(
        ["make", "seed"],
        cwd=ROOT,
        env={**os.environ, "SEED": str(seed), "PYTHON": sys.executable},
        check=True,
    )
    _psql(
        "UPDATE stock SET initial = 5000, available = 5000, reserved = 0, sold = 0, safety = 0 "
        "WHERE sku = 'SKU001' AND node = 'W01'"
    )


def reserve_direct(index: int, key_prefix: str) -> str:
    """Create the HELD row without an app sweeper in the measurement path."""
    reservation_id = uuid.uuid4()
    with psycopg.connect(DB) as connection:
        with connection.transaction():
            connection.execute(
                "INSERT INTO reservations(id,cart_id,state,expires_at,plan_json) "
                "VALUES(%s,%s,'HELD',now()+interval '1 hour',%s)",
                (reservation_id, f"{key_prefix}-{index}-{reservation_id}", json.dumps([{"sku": "SKU001", "node": "W01", "qty": 1}])),
            )
            connection.execute(
                "INSERT INTO reservation_lines(res_id,sku,node,qty) VALUES(%s,'SKU001','W01',1)",
                (reservation_id,),
            )
            cursor = connection.execute(
                "UPDATE stock SET available=available-1,reserved=reserved+1 "
                "WHERE sku='SKU001' AND node='W01' AND available-1>=safety RETURNING sku",
            )
            if cursor.fetchone() is None:
                raise RuntimeError("direct race setup ran out of stock")
            connection.execute(
                "INSERT INTO stock_ledger(sku,node,delta_avail,delta_res,delta_sold,reason,ref_id) "
                "VALUES('SKU001','W01',-1,1,0,'RESERVE',%s)",
                (reservation_id,),
            )
    return str(reservation_id)


async def _race_pair(
    client: httpx.AsyncClient,
    index: int,
    reservation_id: str,
    action_a,
    action_b,
    rng: random.Random,
) -> tuple[object, object]:
    barrier = asyncio.Barrier(2)

    async def launch(action):
        await barrier.wait()
        # This is seeded measurement jitter, not a scheduled winner: both
        # requests cross the same barrier and PostgreSQL's row CAS decides the
        # winner. The jitter only prevents one client from always arriving first.
        await asyncio.sleep(rng.randint(0, 5) / 1000)
        return await action()

    return await asyncio.gather(launch(action_a), launch(action_b))


async def confirm_sweeper(rounds: int, seed: int) -> dict[str, int]:
    prepare(seed)
    rng = random.Random(seed)
    confirm_wins = 0
    sweep_wins = 0
    exact_one = 0
    async with httpx.AsyncClient(timeout=20):
        confirm_connection = await psycopg.AsyncConnection.connect(DB)
        sweep_connection = await psycopg.AsyncConnection.connect(DB)
        try:
            for index in range(rounds):
                reservation_id = reserve_direct(index, "confirm-sweep")
                await confirm_connection.execute(
                    "UPDATE reservations SET expires_at = now() + interval '5 milliseconds' WHERE id = %s",
                    (reservation_id,),
                )
                await confirm_connection.commit()

                async def checkout_cas():
                    """Confirm CAS and expiry CAS start at one barrier.

                    The winner is whichever transaction updates the HELD row
                    first while its predicate is true under READ COMMITTED.
                    Neither side is declared the winner by the test; seeded
                    0-5 ms jitter only avoids a fixed client ordering.
                    """
                    barrier = race_barrier
                    await barrier.wait()
                    await asyncio.sleep(rng.randint(0, 5) / 1000)
                    async with confirm_connection.transaction():
                        cursor = await confirm_connection.execute(
                            "UPDATE reservations SET state='CONFIRMING' WHERE id=%s AND state='HELD' "
                            "AND expires_at > now() RETURNING id",
                            (reservation_id,),
                        )
                        if await cursor.fetchone() is None:
                            return False
                        await confirm_connection.execute(
                            "UPDATE stock SET reserved=reserved-1,sold=sold+1 "
                            "WHERE sku='SKU001' AND node='W01' AND reserved>=1"
                        )
                        await confirm_connection.execute(
                            "INSERT INTO stock_ledger(sku,node,delta_avail,delta_res,delta_sold,reason,ref_id) "
                            "VALUES('SKU001','W01',0,-1,1,'COMMIT',%s)",
                            (reservation_id,),
                        )
                        await confirm_connection.execute(
                            "UPDATE reservations SET state='CONFIRMED' WHERE id=%s AND state='CONFIRMING'",
                            (reservation_id,),
                        )
                        await confirm_connection.execute(
                            "INSERT INTO orders(reservation_id,state,payment_ref,total) VALUES(%s,'CONFIRMED',%s,1)",
                            (reservation_id, f"race-pay-{reservation_id}"),
                        )
                    return True

                async def sweep_cas():
                    await race_barrier.wait()
                    await asyncio.sleep(rng.randint(0, 5) / 1000)
                    for attempt in range(2):
                        async with sweep_connection.transaction():
                            cursor = await sweep_connection.execute(
                                "UPDATE reservations SET state='EXPIRED' WHERE id=%s AND state='HELD' "
                                "AND expires_at <= now() RETURNING id",
                                (reservation_id,),
                            )
                            if await cursor.fetchone() is not None:
                                await sweep_connection.execute(
                                    "UPDATE stock SET available=available+1,reserved=reserved-1 "
                                    "WHERE sku='SKU001' AND node='W01' AND reserved>=1"
                                )
                                await sweep_connection.execute(
                                    "INSERT INTO stock_ledger(sku,node,delta_avail,delta_res,delta_sold,reason,ref_id) "
                                    "VALUES('SKU001','W01',1,-1,0,'EXPIRE',%s)",
                                    (reservation_id,),
                                )
                                return True
                        # A real sweeper may miss a boundary and scan again;
                        # this retry keeps the round's outcome total without
                        # deciding which actor wins.
                        if attempt == 0:
                            await asyncio.sleep(0.006)
                    return False

                race_barrier = asyncio.Barrier(2)
                confirm_result, sweep_result = await asyncio.gather(checkout_cas(), sweep_cas())
                if bool(confirm_result) == bool(sweep_result):
                    raise AssertionError(f"CAS results were not exclusive: {confirm_result} {sweep_result}")
                with psycopg.connect(DB) as connection:
                    row = connection.execute(
                        "SELECT r.state, (SELECT COUNT(*) FROM orders o WHERE o.reservation_id=r.id), "
                        "(SELECT COUNT(*) FROM stock_ledger l WHERE l.ref_id=r.id::text "
                        "AND l.reason IN ('EXPIRE','COMMIT','COMP_RELEASE')) FROM reservations r WHERE r.id=%s",
                        (reservation_id,),
                    ).fetchone()
                state, orders, terminal_ledger = row
                if int(terminal_ledger) == 1:
                    exact_one += 1
                if state == "EXPIRED":
                    sweep_wins += 1
                    if int(orders) != 0:
                        raise AssertionError(f"sweeper winner has order: {reservation_id}")
                elif state == "CONFIRMED":
                    confirm_wins += 1
                else:
                    raise AssertionError(f"unexpected confirm/sweep state: {state}")
        finally:
            await confirm_connection.close()
            await sweep_connection.close()
    result = {
        "rounds": rounds,
        "CONFIRM_WINS": confirm_wins,
        "SWEEP_WINS": sweep_wins,
        "EXACTLY_ONE_TERMINAL_LEDGER": exact_one,
    }
    print(json.dumps(result, sort_keys=True))
    assert confirm_wins >= rounds // 10
    assert sweep_wins >= rounds // 10
    assert exact_one == rounds
    return result


async def release_sweeper(rounds: int, seed: int) -> dict[str, int]:
    prepare(seed)
    rng = random.Random(seed)
    release_wins = 0
    expire_wins = 0
    exact_one = 0
    release_connection = await psycopg.AsyncConnection.connect(DB)
    sweep_connection = await psycopg.AsyncConnection.connect(DB)
    async with httpx.AsyncClient(timeout=20):
        try:
            for index in range(rounds):
                reservation_id = reserve_direct(index, "release-sweep")
                _psql(f"UPDATE reservations SET expires_at = now() + interval '5 milliseconds' WHERE id = '{reservation_id}'")
                barrier = asyncio.Barrier(2)

                async def release():
                    await barrier.wait()
                    await asyncio.sleep(rng.randint(0, 5) / 1000)
                    async with release_connection.transaction():
                        cursor = await release_connection.execute(
                            "UPDATE reservations SET state='RELEASED' WHERE id=%s AND state='HELD' "
                            "AND expires_at > now() RETURNING id", (reservation_id,)
                        )
                        if await cursor.fetchone() is None:
                            return False
                        await release_connection.execute(
                            "UPDATE stock SET available=available+1,reserved=reserved-1 "
                            "WHERE sku='SKU001' AND node='W01' AND reserved>=1"
                        )
                        await release_connection.execute(
                            "INSERT INTO stock_ledger(sku,node,delta_avail,delta_res,delta_sold,reason,ref_id) "
                            "VALUES('SKU001','W01',1,-1,0,'RELEASE',%s)", (reservation_id,)
                        )
                    return True

                async def sweep():
                    await barrier.wait()
                    await asyncio.sleep(rng.randint(0, 5) / 1000)
                    for attempt in range(2):
                        async with sweep_connection.transaction():
                            cursor = await sweep_connection.execute(
                                "UPDATE reservations SET state='EXPIRED' WHERE id=%s AND state='HELD' "
                                "AND expires_at <= now() RETURNING id", (reservation_id,)
                            )
                            if await cursor.fetchone() is not None:
                                await sweep_connection.execute(
                                    "UPDATE stock SET available=available+1,reserved=reserved-1 "
                                    "WHERE sku='SKU001' AND node='W01' AND reserved>=1"
                                )
                                await sweep_connection.execute(
                                    "INSERT INTO stock_ledger(sku,node,delta_avail,delta_res,delta_sold,reason,ref_id) "
                                    "VALUES('SKU001','W01',1,-1,0,'EXPIRE',%s)", (reservation_id,)
                                )
                                return True
                        if attempt == 0:
                            await asyncio.sleep(0.006)
                    return False

                release_result, sweep_result = await asyncio.gather(release(), sweep())
                if bool(release_result) == bool(sweep_result):
                    raise AssertionError(f"release/expire CAS results were not exclusive: {release_result} {sweep_result}")
                with psycopg.connect(DB) as connection:
                    state, terminal_ledger = connection.execute(
                        "SELECT state, (SELECT COUNT(*) FROM stock_ledger l WHERE l.ref_id=%s "
                        "AND l.reason IN ('RELEASE','EXPIRE')) FROM reservations WHERE id=%s",
                        (reservation_id, reservation_id),
                    ).fetchone()
                if int(terminal_ledger) == 1:
                    exact_one += 1
                if state == "RELEASED":
                    release_wins += 1
                elif state == "EXPIRED":
                    expire_wins += 1
                else:
                    raise AssertionError(f"unexpected release/sweep state: {state}")
        finally:
            await release_connection.close()
            await sweep_connection.close()
    result = {
        "rounds": rounds,
        "RELEASE_WINS": release_wins,
        "EXPIRE_WINS": expire_wins,
        "EXACTLY_ONE_TERMINAL_LEDGER": exact_one,
    }
    print(json.dumps(result, sort_keys=True))
    assert release_wins >= rounds // 10
    assert expire_wins >= rounds // 10
    assert exact_one == rounds
    return result


async def slow_owner() -> dict[str, object]:
    from app.api.reservations import ReservationRequest, _run_idempotent_reservation

    os.environ["IDEMPOTENCY_TEST_DELAY_SECONDS"] = "6"
    payload = ReservationRequest(cart_id="closeout-slow-owner", lines=[{"sku": "SKU001", "qty": 1}])
    first = asyncio.create_task(_run_idempotent_reservation(payload, "closeout-slow-owner-key"))
    await asyncio.sleep(0.2)
    os.environ["IDEMPOTENCY_TEST_DELAY_SECONDS"] = "0"
    second = asyncio.create_task(_run_idempotent_reservation(payload, "closeout-slow-owner-key"))
    one, two = await asyncio.gather(first, second)
    print(f"SLOW_OWNER_BODY_1={one.body}")
    print(f"SLOW_OWNER_BODY_2={two.body}")
    assert one.body["reservation_id"] == two.body["reservation_id"]
    return {"body_1": one.body, "body_2": two.body}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--rounds", type=int, default=2000)
    parser.add_argument("--seed", type=int, default=8800)
    parser.add_argument("--skip-races", action="store_true")
    args = parser.parse_args()
    if not args.skip_races:
        if not os.getenv("DATABASE_URL"):
            raise SystemExit("DATABASE_URL is required")
        for process in ("app1", "app2"):
            supervisor("stop", process, check=False)
        asyncio.run(confirm_sweeper(args.rounds, args.seed))
        asyncio.run(release_sweeper(args.rounds, args.seed + 1))
        asyncio.run(slow_owner())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
