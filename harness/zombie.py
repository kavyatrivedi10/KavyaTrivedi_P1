"""Native zombie-replica test for lease expiry and epoch fencing."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import sys
import time

import httpx
import psycopg

from harness.chaos import app_env, command, seed, supervisor, wait_health


ROOT = Path(__file__).parents[1]


async def _paused_checkout(reservation_id: str, key: str) -> str:
    async with httpx.AsyncClient(timeout=30) as client:
        request = asyncio.create_task(
            client.post(
                "http://127.0.0.1:8001/checkout",
                json={"reservation_id": reservation_id, "payment_method": "card", "amount": "1.00"},
                headers={"Idempotency-Key": key},
            )
        )
        await asyncio.sleep(3.5)
        # Keep the client request alive while the resumed zombie reaches its
        # epoch guard; cancelling it would hide the stale worker's response.
        supervisor("resume", "app1")
        try:
            response = await asyncio.wait_for(request, timeout=10)
            return f"response:{response.status_code}:{response.text}"
        except (asyncio.TimeoutError, httpx.HTTPError) as exc:
            return f"interrupted:{type(exc).__name__}"


def _wait_for_terminal(order_id: str, timeout: float = 12) -> tuple[str, str, str]:
    deadline = time.monotonic() + timeout
    dsn = os.environ["DATABASE_URL"]
    while time.monotonic() < deadline:
        with psycopg.connect(dsn) as connection:
            row = connection.execute(
                "SELECT o.state, s.step, o.payment_ref FROM orders o JOIN sagas s ON s.order_id=o.id WHERE o.id=%s",
                (order_id,),
            ).fetchone()
        if row and row[0] in {"CONFIRMED", "PAYMENT_DECLINED", "FAILED"} and row[1] in {"CONFIRMED", "DONE"}:
            return tuple(str(item) for item in row)
        time.sleep(0.1)
    raise RuntimeError(f"order {order_id} did not converge")


def run(
    point: str,
    mutation: str | None = None,
    seed_value: int = 7400,
    payment_mode: str = "always_approved",
) -> dict[str, object]:
    if not os.getenv("DATABASE_URL"):
        raise RuntimeError("DATABASE_URL is required")
    for process in ("app1", "app2", "payment"):
        supervisor("stop", process, check=False)
    seed(seed_value)
    for process in ("supervisor-app1.log", "supervisor-app2.log", "supervisor-payment.log"):
        (ROOT / "logs" / process).write_text("")
    try:
        supervisor("start", "payment")
        app2_env = list(app_env())
        supervisor("start", "app2", *app2_env)
        app1_env = list(app_env()) + ["--env", f"FAILPOINT={point}", "--env", "FAILPOINT_MODE=pause"]
        if mutation:
            app1_env += ["--env", f"MUTANTS={mutation}"]
        supervisor("start", "app1", *app1_env)
        wait_health()
        with httpx.Client(timeout=5) as client:
            payment_response = client.post("http://127.0.0.1:8003/admin/mode", json={"mode": payment_mode}, headers={"Idempotency-Key": f"zombie-mode-{seed_value}"})
            payment_response.raise_for_status()
        checkout_result = ""
        checkout_key = ""
        order_id = ""
        for attempt in range(1, 51):
            with httpx.Client(timeout=8) as client:
                reservation = client.post(
                    "http://127.0.0.1:8001/reservations",
                    json={"cart_id": f"zombie-{seed_value}-{attempt}", "lines": [{"sku": "SKU001", "qty": 1}]},
                    headers={"Idempotency-Key": f"zombie-res-{seed_value}-{attempt}"},
                )
                reservation.raise_for_status()
                reservation_id = reservation.json()["reservation_id"]
            checkout_key = f"zombie-check-{seed_value}-{attempt}"
            checkout_result = asyncio.run(_paused_checkout(reservation_id, checkout_key))
            log_text = (ROOT / "logs" / "supervisor-app1.log").read_text(errors="replace")
            if f"FAILPOINT_HIT {point}" in log_text:
                break
        else:
            raise RuntimeError(f"failpoint {point} was not reached")
        time.sleep(2)
        with psycopg.connect(os.environ["DATABASE_URL"]) as connection:
            order_row = connection.execute(
                "SELECT resource_id FROM idempotency WHERE key=%s", (checkout_key,)
            ).fetchone()
        if not order_row or order_row[0] is None:
            raise RuntimeError("paused checkout did not commit its order identity")
        order_id = str(order_row[0])
        takeover_converged = True
        try:
            takeover_state = _wait_for_terminal(order_id)
        except RuntimeError:
            takeover_converged = False
            with psycopg.connect(os.environ["DATABASE_URL"]) as connection:
                current = connection.execute(
                    "SELECT o.state, s.step, o.payment_ref FROM orders o JOIN sagas s ON s.order_id=o.id WHERE o.id=%s",
                    (order_id,),
                ).fetchone()
            if current is None:
                raise
            takeover_state = tuple(str(item) for item in current)
        checker = command([sys.executable, "-m", "harness.invariants"], check=False)
        with psycopg.connect(os.environ["PAYMENT_DATABASE_URL"]) as payment:
            payment_row = payment.execute(
                "SELECT COUNT(*), COUNT(DISTINCT ref) FROM payment_charges WHERE ref=%s", (takeover_state[2],)
            ).fetchone()
        logs = "\n".join(
            (ROOT / "logs" / name).read_text(errors="replace")
            for name in ("supervisor-app1.log", "supervisor-app2.log")
        )
        return {
            "point": point,
            "mutation": mutation or "healthy",
            "seed": seed_value,
            "checkout": checkout_result,
            "order_id": order_id,
            "takeover_state": takeover_state,
            "takeover_converged": takeover_converged,
            "provider_rows_for_ref": payment_row,
            "stale_lost_ownership_logged": "SAGA_LOST_OWNERSHIP" in logs,
            "checker_exit": checker.returncode,
            "checker_output": checker.stdout,
        }
    finally:
        for process in ("app1", "app2", "payment"):
            supervisor("stop", process, check=False)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--point", default="after_payment", choices=("after_payment", "before_allocate", "before_confirm"))
    parser.add_argument("--mutation")
    parser.add_argument("--payment-mode", default="always_approved")
    parser.add_argument("--seed", type=int, default=7400)
    args = parser.parse_args()
    result = run(args.point, args.mutation, args.seed, args.payment_mode)
    print(json.dumps(result, default=str, sort_keys=True))
    healthy = result["mutation"] == "healthy"
    expected_exit = 0 if healthy else 1
    return 0 if result["checker_exit"] == expected_exit and result["stale_lost_ownership_logged"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
