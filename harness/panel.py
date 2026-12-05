"""One-command Phase 5 panel rehearsal and scoreboard."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import uuid

import httpx
import psycopg


ROOT = Path(__file__).parents[1]


def _run(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, cwd=ROOT, text=True, check=check, capture_output=True)


def _docker_available() -> bool:
    return subprocess.run(["sh", "-c", "command -v docker >/dev/null 2>&1"], check=False).returncode == 0


async def _load(base_url: str, requests: int, concurrency: int, kill_after: float, docker: bool) -> tuple[list[dict], dict]:
    semaphore = asyncio.Semaphore(concurrency)
    records: list[dict] = []
    async with httpx.AsyncClient(timeout=30) as client:
        async def one(index: int) -> None:
            async with semaphore:
                key = f"panel-{index}-{uuid.uuid4()}"
                reserve = await client.post(
                    f"{base_url}/reservations",
                    json={"cart_id": key, "lines": [{"sku": "SKU001", "qty": 1}]},
                    headers={"Idempotency-Key": key},
                )
                record = {"key": key, "reserve_status": reserve.status_code}
                if reserve.status_code == 201:
                    rid = reserve.json()["reservation_id"]
                    checkout_key = f"{key}-checkout"
                    checkout = await client.post(
                        f"{base_url}/checkout",
                        json={"reservation_id": rid, "payment_method": "card", "amount": "1.00"},
                        headers={"Idempotency-Key": checkout_key},
                    )
                    record.update({"checkout_key": checkout_key, "reservation_id": rid, "checkout_status": checkout.status_code, "checkout_body": checkout.json()})
                records.append(record)

        tasks = [asyncio.create_task(one(index)) for index in range(requests)]
        await asyncio.sleep(kill_after)
        if docker:
            _run("docker", "compose", "kill", "app1", check=False)
            _run("docker", "compose", "start", "app1", check=False)
            _run("docker", "compose", "restart", "nginx", check=False)
        else:
            pid_path = ROOT / ".run" / "replica-8001.pid"
            if pid_path.exists():
                os.kill(int(pid_path.read_text()), signal.SIGKILL)
            _run("./scripts/run_replicas.sh", "start", check=False)
        await asyncio.gather(*tasks, return_exceptions=True)
    by_key = {
        row["checkout_key"]: row
        for row in records
        if row.get("checkout_key") and row.get("checkout_status") == 200
    }
    return records, by_key


async def _replay(base_url: str, records: dict, count: int) -> int:
    chosen = list(records.values())[:count]
    identical = 0
    async with httpx.AsyncClient(timeout=30) as client:
        for row in chosen:
            response = await client.post(
                f"{base_url}/checkout",
                json={"reservation_id": row["reservation_id"], "payment_method": "card", "amount": "1.00"},
                headers={"Idempotency-Key": row["checkout_key"]},
            )
            if response.status_code == row["checkout_status"] and response.json() == row["checkout_body"]:
                identical += 1
    return identical


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--fast", action="store_true", help="scaled rehearsal; not the full DoD")
    parser.add_argument("--requests", type=int, default=None)
    parser.add_argument("--replays", type=int, default=500)
    parser.add_argument("--concurrency", type=int, default=200)
    parser.add_argument("--kill-after", type=float, default=2.0)
    args = parser.parse_args()
    requests = args.requests or (500 if args.fast else 5000)
    wait_seconds = 20 if args.fast else 360
    docker = _docker_available()
    base_url = os.getenv("PANEL_BASE_URL", "http://localhost:8080" if docker else "http://127.0.0.1:8001")
    print(f"PANEL_MODE={'FAST_REHEARSAL' if args.fast else 'FULL_DOD'} REQUESTS={requests} REPLAYS={args.replays} WAIT_SECONDS={wait_seconds} DOCKER={docker}")
    if docker:
        _run("docker", "compose", "up", "--build", "-d")
    else:
        if not os.getenv("DATABASE_URL"):
            print("NOT RUN: Docker unavailable and DATABASE_URL is unset")
            return 2
        _run("make", "seed")
        os.environ.setdefault("TEST_MODE", "1")
        _run("./scripts/run_replicas.sh", "start", check=False)
    try:
        records, replay_map = asyncio.run(_load(base_url, requests, args.concurrency, args.kill_after, docker))
        print(f"WAITING_REAL_TTL_SECONDS={wait_seconds}")
        time.sleep(wait_seconds)
        replayed = asyncio.run(_replay(base_url, replay_map, args.replays))
        print(f"CHECKOUT_ATTEMPTS={requests} RECORDED={len(records)} REPLAY_IDENTICAL={replayed}/{min(args.replays, len(replay_map))}")
        checker = _run(sys.executable, "-m", "harness.invariants", check=False)
        print(checker.stdout, end="")
        with psycopg.connect(os.environ["DATABASE_URL"]) as connection:
            rows = connection.execute("SELECT state, COUNT(*) FROM orders GROUP BY state ORDER BY state").fetchall()
        print("ORDER_SCOREBOARD=" + json.dumps({state: count for state, count in rows}, sort_keys=True))
        print(f"CHECKER_EXIT={checker.returncode}")
        return checker.returncode if replayed == min(args.replays, len(replay_map)) else 1
    finally:
        if not docker:
            _run("./scripts/run_replicas.sh", "stop", check=False)


if __name__ == "__main__":
    raise SystemExit(main())
