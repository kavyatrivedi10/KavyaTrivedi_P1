"""Small real-HTTP scenarios used by the Phase 3 mutation runner."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import uuid

import httpx
import psycopg


async def run(mode: str) -> None:
    database_url = os.environ["DATABASE_URL"]
    async with httpx.AsyncClient(timeout=15) as client:
        outcomes: list[str] = []
        target = "PAYMENT_DECLINED" if mode == "double-compensate" else "CONFIRMED" if mode in {"random-payment-ref", "skip-commit-ledger"} else "PAYMENT_UNKNOWN"
        found_reservation = None
        for index in range(200):
            reservation = await client.post(
                f"http://127.0.0.1:{8001 + index % 2}/reservations",
                json={"cart_id": f"mutation-{mode}-{index}-{uuid.uuid4()}", "lines": [{"sku": "SKU001", "qty": 1}]},
                headers={"Idempotency-Key": f"mutation-res-{mode}-{index}-{uuid.uuid4()}"},
            )
            if reservation.status_code != 201:
                continue
            found_reservation = reservation.json()["reservation_id"]
            checkout = await client.post(
                f"http://127.0.0.1:{8001 + (index + 1) % 2}/checkout",
                json={"reservation_id": found_reservation, "payment_method": "card", "amount": "1.00"},
                headers={"Idempotency-Key": f"mutation-check-{mode}-{index}-{uuid.uuid4()}"},
            )
            body = checkout.json()
            status = body.get("status", str(checkout.status_code))
            outcomes.append(status)
            if status == target:
                break

        if mode == "sweep-confirming":
            if "PAYMENT_UNKNOWN" not in outcomes or found_reservation is None:
                raise RuntimeError(f"did not create PAYMENT_UNKNOWN: {outcomes}")
            with psycopg.connect(database_url, autocommit=True) as connection:
                connection.execute("UPDATE reservations SET expires_at = now() WHERE id = %s", (found_reservation,))
            sweep = await client.post("http://127.0.0.1:8001/internal/sweep-once", headers={"Idempotency-Key": "mutation-sweep"})
            outcomes.append(f"SWEEP:{sweep.status_code}:{sweep.text}")

    print(json.dumps({"mode": mode, "outcomes": outcomes, "last_reservation": found_reservation}, sort_keys=True))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("random-payment-ref", "double-compensate", "skip-commit-ledger", "sweep-confirming"), required=True)
    args = parser.parse_args()
    asyncio.run(run(args.mode))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
