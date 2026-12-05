"""Scenario-driven native crash/failpoint runner for Phase 4."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import httpx


ROOT = Path(__file__).parents[1]
SUPERVISOR = [sys.executable, "-m", "harness.supervisor"]
FAILPOINTS = (
    "after_start",
    "before_payment",
    "after_payment",
    "before_allocate",
    "after_allocate",
    "before_confirm",
    "during_compensation",
    "during_recovery_resume",
    "during_reconcile",
)


def command(args: list[str], env: dict[str, str] | None = None, check: bool = True) -> subprocess.CompletedProcess[str]:
    merged = os.environ.copy()
    merged.update(env or {})
    return subprocess.run(args, cwd=ROOT, env=merged, text=True, capture_output=True, check=check)


def supervisor(action: str, name: str, *extra: str, check: bool = True) -> str:
    result = command(SUPERVISOR + [action, name, *extra], check=check)
    return result.stdout.strip()


def app_env() -> tuple[str, ...]:
    return (
        "--env", "TEST_MODE=1",
        "--env", "SAGA_LEASE_SECONDS=2",
        "--env", "RECOVERY_INTERVAL_MS=100",
        "--env", "RECONCILE_INTERVAL_MS=100",
        "--env", "MAX_UNKNOWN_SECONDS=1",
    )


def seed(seed: int) -> None:
    command(["make", "seed"], {"SEED": str(seed)})


def wait_health(ports: tuple[int, ...] = (8001, 8002, 8003)) -> None:
    with httpx.Client(timeout=2) as client:
        for port in ports:
            for _ in range(60):
                try:
                    if client.get(f"http://127.0.0.1:{port}/healthz").status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(0.1)
            else:
                raise RuntimeError(f"port {port} did not become healthy")


def drive_checkout(failpoint: str) -> None:
    target = "PAYMENT_UNKNOWN" if failpoint == "during_reconcile" else "PAYMENT_DECLINED" if failpoint == "during_compensation" else None
    with httpx.Client(timeout=8) as client:
        for index in range(100):
            try:
                reservation = client.post(
                    "http://127.0.0.1:8001/reservations",
                    json={"cart_id": f"chaos-{failpoint}-{index}", "lines": [{"sku": "SKU001", "qty": 1}]},
                    headers={"Idempotency-Key": f"chaos-res-{failpoint}-{index}"},
                )
                if reservation.status_code != 201:
                    continue
                checkout = client.post(
                    "http://127.0.0.1:8001/checkout",
                    json={"reservation_id": reservation.json()["reservation_id"], "payment_method": "card", "amount": "1.00"},
                    headers={"Idempotency-Key": f"chaos-check-{failpoint}-{index}"},
                )
                body = checkout.json() if checkout.content else {}
                if target is None or body.get("status") == target:
                    return
            except httpx.HTTPError:
                return


def run_failpoint(name: str, seed_value: int, mutation: str | None = None) -> dict[str, object]:
    # A previous crash can leave a stopped/stale process and pid file behind.
    # Reap every port before reseeding so a failed scenario cannot contaminate
    # the next matrix row.
    for process in ("app1", "app2", "payment"):
        supervisor("stop", process, check=False)
    seed(seed_value)
    started = time.monotonic()
    try:
        for log_name in ("supervisor-app1.log", "supervisor-app2.log"):
            (ROOT / "logs" / log_name).write_text("")
        supervisor("start", "payment")
        app2_args = app_env() + (("--env", "RECONCILE_INTERVAL_MS=60000") if name == "during_reconcile" else ())
        mutant_args = (("--env", f"MUTANTS={mutation}") if mutation else ())
        if name == "during_recovery_resume":
            supervisor("start", "app2", *app_env(), *mutant_args, "--env", "FAILPOINT=during_recovery_resume")
            supervisor("start", "app1", *app_env(), "--env", "FAILPOINT=after_payment")
        elif name == "during_reconcile":
            supervisor("start", "app2", *app2_args)
            supervisor("start", "app1", *app_env(), "--env", "FAILPOINT=during_reconcile")
        else:
            supervisor("start", "app2", *app2_args)
            supervisor("start", "app1", *app_env(), *mutant_args, "--env", f"FAILPOINT={name}")
        wait_health()
        payment_mode = {
            "during_reconcile": "always_unknown",
            "during_compensation": "always_declined",
            "before_allocate": "always_approved",
            "after_allocate": "always_approved",
            "before_confirm": "always_approved",
            "during_recovery_resume": "always_approved",
        }.get(name, "normal")
        with httpx.Client(timeout=5) as client:
            response = client.post("http://127.0.0.1:8003/admin/mode", json={"mode": payment_mode}, headers={"Idempotency-Key": f"chaos-mode-{name}"})
            response.raise_for_status()
        drive_checkout(name)
        if name == "during_recovery_resume":
            time.sleep(3)
            supervisor("stop", "app2", check=False)
            supervisor("start", "app2", *app_env(), *mutant_args)
            wait_health((8002, 8003))
        time.sleep(4)
        checker = command([sys.executable, "-m", "harness.invariants"], check=False)
        logs = []
        for path in (ROOT / "logs" / "supervisor-app1.log", ROOT / "logs" / "supervisor-app2.log"):
            if path.exists():
                logs.extend(path.read_text(errors="replace").splitlines())
        hit = any(f"FAILPOINT_HIT {name}" in line for line in logs)
        return {
            "failpoint": name,
            "seed": seed_value,
            "hit": hit,
            "checker_exit": checker.returncode,
            "checker_tail": checker.stdout.splitlines()[-5:],
            "checker_failures": [line for line in checker.stdout.splitlines() if line.startswith("FAIL ")],
            "seconds": round(time.monotonic() - started, 2),
        }
    except Exception as exc:
        return {
            "failpoint": name,
            "seed": seed_value,
            "hit": False,
            "checker_exit": 99,
            "error": repr(exc),
            "seconds": round(time.monotonic() - started, 2),
        }
    finally:
        for process in ("app1", "app2", "payment"):
            supervisor("stop", process, check=False)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--matrix", action="store_true")
    parser.add_argument("--scenario", type=Path)
    args = parser.parse_args()
    if args.scenario:
        scenario = json.loads(args.scenario.read_text())
        results = [run_failpoint(item["failpoint"], int(item.get("seed", 5000))) for item in scenario["faults"]]
    elif args.matrix:
        results = [run_failpoint(name, 5000 + index) for index, name in enumerate(FAILPOINTS)]
    else:
        parser.error("choose --matrix or --scenario")
    for result in results:
        print(json.dumps(result, sort_keys=True))
    return 0 if all(item["hit"] and item["checker_exit"] == 0 for item in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
