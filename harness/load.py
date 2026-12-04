"""Deterministic async HTTP load generator for both native replicas."""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import random
from typing import Any

import httpx

from harness.generator import build_world


async def _db_now(client: httpx.AsyncClient, base_url: str) -> str | None:
    response = await client.get(f"{base_url}/internal/now")
    if response.is_success:
        return response.json()["now"]
    return None


async def run_load(
    *,
    seed: int,
    requests: int,
    concurrency: int,
    replicas: list[str],
    mode: str,
    output: Path,
) -> None:
    world = build_world(seed, cart_count=max(requests, 100))
    semaphore = asyncio.Semaphore(concurrency)
    events: list[dict[str, Any]] = []
    events_lock = asyncio.Lock()

    async with httpx.AsyncClient(timeout=15.0) as client:
        async def send_one(index: int) -> None:
            async with semaphore:
                cart = world["carts"][index % len(world["carts"])]
                key = f"load-{seed}-{index}"
                if mode == "contention":
                    cart = {
                        **cart,
                        "lines": [{"sku": world["skus"][index % 5], "qty": 1}],
                    }
                request_rng = random.Random(seed + index)
                behavior = "keep" if mode == "contention" else request_rng.choice(("keep", "release", "retry"))
                base_url = f"http://127.0.0.1:{replicas[index % len(replicas)]}"
                payload = {"cart_id": cart["cart_id"], "lines": cart["lines"]}
                retry_count = request_rng.randint(1, 3) if behavior == "retry" else 1
                responses = await asyncio.gather(
                    *(
                        client.post(
                            f"{base_url}/reservations",
                            json=payload,
                            headers={"Idempotency-Key": key},
                        )
                        for _ in range(retry_count)
                    )
                )
                for response in responses:
                    db_timestamp = await _db_now(client, base_url)
                    event = {
                        "event": "request",
                        "operation": "reserve",
                        "cart_id": cart["cart_id"],
                        "lines": cart["lines"],
                        "idempotency_key": key,
                        "replica": base_url,
                        "status": response.status_code,
                        "response": response.json(),
                        "db_ts": db_timestamp,
                    }
                    async with events_lock:
                        events.append(event)
                    if behavior == "release" and response.status_code == 201:
                        reservation_id = response.json()["reservation_id"]
                        deleted = await client.delete(f"{base_url}/reservations/{reservation_id}")
                        delete_timestamp = await _db_now(client, base_url)
                        async with events_lock:
                            events.append(
                                {
                                    "event": "request",
                                    "operation": "release",
                                    "cart_id": cart["cart_id"],
                                    "lines": cart["lines"],
                                    "idempotency_key": key,
                                    "replica": base_url,
                                    "status": deleted.status_code,
                                    "response": deleted.json(),
                                    "db_ts": delete_timestamp,
                                }
                            )

        await asyncio.gather(*(send_one(index) for index in range(requests)))

    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", encoding="utf-8") as handle:
        for event in sorted(events, key=lambda item: (item.get("db_ts") or "", item["idempotency_key"])):
            handle.write(json.dumps(event, sort_keys=True) + "\n")
    counts: dict[str, int] = {}
    for event in events:
        status = str(event["status"])
        counts[status] = counts.get(status, 0) + 1
    print(json.dumps({"events": len(events), "statuses": counts, "output": str(output)}, sort_keys=True))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--requests", type=int, required=True)
    parser.add_argument("--concurrency", type=int, required=True)
    parser.add_argument("--replicas", default="8001,8002")
    parser.add_argument("--mode", choices=("mixed", "contention"), default="mixed")
    parser.add_argument("--output", type=Path, default=Path("logs/load-events.jsonl"))
    args = parser.parse_args()
    asyncio.run(
        run_load(
            seed=args.seed,
            requests=args.requests,
            concurrency=args.concurrency,
            replicas=[port.strip() for port in args.replicas.split(",")],
            mode=args.mode,
            output=args.output,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
