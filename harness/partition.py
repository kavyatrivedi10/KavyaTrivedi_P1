"""Exercise a DB blackhole against one replica and verify takeover."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import httpx
import psycopg

from harness.chaos import app_env, command, seed, supervisor, wait_health


ROOT = Path(__file__).parents[1]
DB = os.environ["DATABASE_URL"]
PROXY_DB = DB.replace(":5432/", ":15432/")


async def control(port: int, value: str) -> str:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write((value + "\n").encode())
    await writer.drain()
    result = (await reader.readline()).decode().strip()
    writer.close()
    await writer.wait_closed()
    return result


async def run(seed_value: int) -> dict[str, object]:
    seed(seed_value)
    for process in ("app1", "app2", "payment"):
        supervisor("stop", process, check=False)
    proxy = subprocess.Popen(
        [sys.executable, "-m", "harness.tcp_proxy", "--listen-port", "15432", "--control-port", "15433"],
        cwd=ROOT,
        env=os.environ.copy(),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        supervisor("start", "payment")
        supervisor("start", "app2", *app_env())
        supervisor("start", "app1", *app_env(), "--env", f"DATABASE_URL={PROXY_DB}", "--env", "CHECKOUT_TEST_DELAY_SECONDS=4")
        wait_health()
        with httpx.Client(timeout=5) as client:
            client.post("http://127.0.0.1:8003/admin/mode", json={"mode": "always_approved"}, headers={"Idempotency-Key": "partition-mode"}).raise_for_status()
            reservation = client.post(
                "http://127.0.0.1:8001/reservations",
                json={"cart_id": f"partition-{seed_value}", "lines": [{"sku": "SKU001", "qty": 1}]},
                headers={"Idempotency-Key": f"partition-res-{seed_value}"},
            )
            reservation.raise_for_status()
            reservation_id = reservation.json()["reservation_id"]
        async with httpx.AsyncClient(timeout=20) as client:
            checkout = asyncio.create_task(
                client.post(
                    "http://127.0.0.1:8001/checkout",
                    json={"reservation_id": reservation_id, "payment_method": "card", "amount": "1.00"},
                    headers={"Idempotency-Key": f"partition-check-{seed_value}"},
                )
            )
            await asyncio.sleep(0.6)
            blackhole_result = await control(15433, "blackhole")
            await asyncio.sleep(4)
            heal_result = await control(15433, "heal")
            response = await checkout
        deadline = time.monotonic() + 10
        row = None
        while time.monotonic() < deadline:
            with psycopg.connect(DB) as connection:
                row = connection.execute(
                    "SELECT o.state,s.step,s.epoch,r.state FROM orders o JOIN sagas s ON s.order_id=o.id "
                    "JOIN reservations r ON r.id=o.reservation_id WHERE o.reservation_id=%s",
                    (reservation_id,),
                ).fetchone()
            if row and row[0] in {"CONFIRMED", "PAYMENT_DECLINED", "FAILED"} and row[1] in {"CONFIRMED", "DONE"}:
                break
            await asyncio.sleep(0.2)
        checker = command([sys.executable, "-m", "harness.invariants"], check=False)
        return {
            "seed": seed_value,
            "proxy_blackhole": blackhole_result,
            "proxy_heal": heal_result,
            "checkout_status": response.status_code,
            "checkout_body": response.json(),
            "final_row": row,
            "checker_exit": checker.returncode,
            "checker_output": checker.stdout,
        }
    finally:
        for process in ("app1", "app2", "payment"):
            supervisor("stop", process, check=False)
        proxy.terminate()
        try:
            proxy.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proxy.kill()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--seed", type=int, default=8900)
    args = parser.parse_args()
    result = asyncio.run(run(args.seed))
    print(json.dumps(result, default=str, sort_keys=True))
    print(result["checker_output"], end="")
    return int(result["checker_exit"])


if __name__ == "__main__":
    raise SystemExit(main())
