"""Kill/restart leak checker for scaled native environments."""

from __future__ import annotations

import argparse
import asyncio
import os
import random
import subprocess
import sys
import time

import httpx


SUPERVISOR = [sys.executable, "-m", "harness.supervisor"]


def sup(action: str, name: str) -> None:
    subprocess.run(SUPERVISOR + [action, name], check=False, capture_output=True, text=True)


async def run(duration: int, seed: int) -> None:
    subprocess.run(["make", "seed"], env={**os.environ, "SEED": str(seed)}, check=True)
    for name in ("payment", "app1", "app2"):
        sup("start", name)
    randomizer = random.Random(seed)
    requests = 0
    restarts = 0
    end = time.monotonic() + duration
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            while time.monotonic() < end:
                try:
                    index = requests % 2
                    response = await client.post(
                        f"http://127.0.0.1:{8001 + index}/reservations",
                        json={"cart_id": f"leak-{seed}-{requests}", "lines": [{"sku": "SKU001", "qty": 1}]},
                        headers={"Idempotency-Key": f"leak-key-{seed}-{requests}"},
                    )
                    requests += 1
                    if response.status_code == 201 and randomizer.random() < 0.35:
                        rid = response.json()["reservation_id"]
                        await client.delete(f"http://127.0.0.1:{8001 + index}/reservations/{rid}", headers={"Idempotency-Key": f"leak-release-{seed}-{requests}"})
                except httpx.HTTPError:
                    pass
                if requests and requests % 10 == 0:
                    victim = "app1" if randomizer.random() < 0.5 else "app2"
                    sup("kill", victim)
                    time.sleep(0.2)
                    sup("start", victim)
                    restarts += 1
    finally:
        for name in ("app1", "app2", "payment"):
            sup("stop", name)
    wait_seconds = int(os.getenv("RESERVATION_TTL_SECONDS", "3")) + int(os.getenv("MAX_UNKNOWN_SECONDS", "10")) + 2 * max(1, int(os.getenv("SWEEP_INTERVAL_MS", "200")) / 1000)
    await asyncio.sleep(wait_seconds)
    # Traffic is stopped, but workers must be alive to perform the final
    # database-time expiry pass before the checker runs.
    for name in ("payment", "app1", "app2"):
        sup("start", name)
    with httpx.Client(timeout=5) as client:
        for port in (8001, 8002, 8003):
            for _ in range(60):
                try:
                    if client.get(f"http://127.0.0.1:{port}/healthz").status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(0.1)
    checker = subprocess.run([sys.executable, "-m", "harness.invariants"], capture_output=True, text=True, check=False)
    print(f"LEAKCHECK_REQUESTS={requests} RESTARTS={restarts} WAIT_SECONDS={wait_seconds}")
    print(checker.stdout)
    for name in ("app1", "app2", "payment"):
        sup("stop", name)
    raise SystemExit(checker.returncode)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--duration", type=int, default=int(os.getenv("LEAKCHECK_SECONDS", "60")))
    parser.add_argument("--seed", type=int, default=4801)
    args = parser.parse_args()
    asyncio.run(run(args.duration, args.seed))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
