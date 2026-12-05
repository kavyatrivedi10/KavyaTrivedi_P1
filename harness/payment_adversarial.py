"""Run the provider fault modes through the real checkout HTTP path."""

from __future__ import annotations

import argparse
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
MODES = ("normal", "charge_then_timeout", "late_answer", "flapping", "lost_reply")


def run_mode(
    mode: str,
    seed_value: int,
    requests: int,
    concurrency: int,
    mutation: str | None = None,
    kill_midway: bool = False,
) -> dict[str, object]:
    for process in ("app1", "app2", "payment"):
        supervisor("stop", process, check=False)
    seed(seed_value)
    try:
        supervisor("start", "payment")
        mutant_args = (("--env", f"MUTANTS={mutation}") if mutation else ())
        supervisor("start", "app1", *app_env(), "--env", "MAX_UNKNOWN_SECONDS=2", *mutant_args)
        supervisor("start", "app2", *app_env(), "--env", "MAX_UNKNOWN_SECONDS=2", *mutant_args)
        wait_health()
        with httpx.Client(timeout=5) as client:
            response = client.post("http://127.0.0.1:8003/admin/mode", json={"mode": mode}, headers={"Idempotency-Key": f"adversarial-mode-{mode}"})
            response.raise_for_status()
        load_args = [
            sys.executable,
            "-m",
            "harness.load",
            "--seed",
            str(seed_value),
            "--requests",
            str(requests),
            "--concurrency",
            str(concurrency),
            "--replicas",
            "8001,8002",
            "--mode",
            "checkout",
            "--output",
            f"logs/payment-{mode}-{seed_value}.jsonl",
        ]
        if kill_midway:
            load_process = subprocess.Popen(load_args, cwd=ROOT, env=os.environ.copy(), text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            time.sleep(1)
            supervisor("kill", "app1", check=False)
            time.sleep(0.5)
            supervisor("start", "app1", *app_env(), check=False)
            wait_health((8001,))
            stdout, _ = load_process.communicate(timeout=120)
            load = subprocess.CompletedProcess(load_args, load_process.returncode, stdout, "")
            if load.returncode != 0:
                raise RuntimeError(f"killed load failed: {load.stdout}")
        else:
            load = command(load_args, check=True)
        settle_seconds = int(os.getenv("ADVERSARIAL_SETTLE_SECONDS", "15"))
        time.sleep(settle_seconds)
        checker = command([sys.executable, "-m", "harness.invariants"], check=False)
        with psycopg.connect(os.environ["DATABASE_URL"]) as connection:
            rows = connection.execute(
                "SELECT state, count(*) FROM orders GROUP BY state ORDER BY state"
            ).fetchall()
        order_state_counts = {state: 0 for state in ("CONFIRMED", "FAILED", "PAYMENT_UNKNOWN", "PAYMENT_DECLINED")}
        order_state_counts.update({str(state): int(count) for state, count in rows})
        return {
            "mode": mode,
            "seed": seed_value,
            "requests": requests,
            "settle_seconds": settle_seconds,
            "killed_midway": kill_midway,
            "load": json.loads(load.stdout.splitlines()[-1]),
            "checker_exit": checker.returncode,
            "checker_output": checker.stdout,
            "order_state_counts": order_state_counts,
        }
    finally:
        for process in ("app1", "app2", "payment"):
            supervisor("stop", process, check=False)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--requests", type=int, default=1000)
    parser.add_argument("--concurrency", type=int, default=100)
    parser.add_argument("--seed", type=int, default=7600)
    parser.add_argument("--kill-mode", choices=MODES)
    args = parser.parse_args()
    results = [
        run_mode(
            mode,
            args.seed + index,
            args.requests,
            args.concurrency,
            kill_midway=(mode == args.kill_mode),
        )
        for index, mode in enumerate(MODES)
    ]
    for result in results:
        print(json.dumps(result, sort_keys=True))
    return 0 if all(result["checker_exit"] == 0 for result in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
