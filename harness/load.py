"""Deterministic async HTTP load generator for both native replicas."""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import random
import time
from typing import Any

import httpx

from harness.generator import build_world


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
                elif mode == "lock-order":
                    lock_lines = [
                        {"sku": world["skus"][0], "qty": 1},
                        {"sku": world["skus"][1], "qty": 1},
                    ]
                    cart = {**cart, "lines": lock_lines if index % 2 == 0 else list(reversed(lock_lines))}
                elif mode == "stock-sized":
                    request_rng = random.Random(seed + index)
                    sku = request_rng.choice(world["skus"])
                    cart = {**cart, "lines": [{"sku": sku, "qty": 1}]}
                elif mode == "checkout":
                    request_rng = random.Random(seed + index)
                    sku = request_rng.choice(world["skus"])
                    cart = {**cart, "lines": [{"sku": sku, "qty": 1}]}
                request_rng = random.Random(seed + index)
                behavior = "keep" if mode in {"contention", "lock-order", "stock-sized", "checkout"} else request_rng.choice(("keep", "release", "retry"))
                base_url = f"http://127.0.0.1:{replicas[index % len(replicas)]}"
                payload = {"cart_id": cart["cart_id"], "lines": cart["lines"]}
                retry_count = request_rng.randint(1, 3) if behavior == "retry" else 1
                reserve_started = time.perf_counter()
                responses = await asyncio.gather(
                    *(
                        client.post(
                            f"{base_url}/reservations",
                            json=payload,
                            headers={"Idempotency-Key": key},
                        )
                        for _ in range(retry_count)
                    ),
                    return_exceptions=True,
                )
                reserve_latency_ms = (time.perf_counter() - reserve_started) * 1000
                for response in responses:
                    if isinstance(response, Exception):
                        response_status = 599
                        response_body = {"error": type(response).__name__, "detail": str(response)}
                    else:
                        response_status = response.status_code
                        try:
                            response_body = response.json()
                        except ValueError:
                            response_body = {"error": "NON_JSON_RESPONSE", "detail": response.text[:500]}
                    event = {
                        "event": "request",
                        "operation": "reserve",
                        "cart_id": cart["cart_id"],
                        "lines": cart["lines"],
                        "idempotency_key": key,
                        "replica": base_url,
                        "status": response_status,
                        "response": response_body,
                        "ledger_watermark": response_body.get("ledger_watermark"),
                        "decision_at": response_body.get("decision_at"),
                        "ledger_snapshot": response_body.get("ledger_snapshot"),
                        "decision_xid": response_body.get("decision_xid"),
                        "latency_ms": round(reserve_latency_ms, 3),
                    }
                    async with events_lock:
                        events.append(event)
                    if mode == "checkout" and response_status == 201:
                        reservation_id = response_body["reservation_id"]
                        try:
                            checkout_started = time.perf_counter()
                            checked = await client.post(
                                f"{base_url}/checkout",
                                json={"reservation_id": reservation_id, "payment_method": "card", "amount": "1.00"},
                                headers={"Idempotency-Key": f"{key}-checkout"},
                            )
                            checkout_status = checked.status_code
                            checkout_body = checked.json()
                            checkout_latency_ms = (time.perf_counter() - checkout_started) * 1000
                        except Exception as exc:
                            checkout_status = 599
                            checkout_body = {"error": type(exc).__name__, "detail": str(exc)}
                            checkout_latency_ms = (time.perf_counter() - checkout_started) * 1000
                        async with events_lock:
                            events.append(
                                {
                                    "event": "request",
                                    "operation": "checkout",
                                    "cart_id": cart["cart_id"],
                                    "lines": cart["lines"],
                                    "idempotency_key": f"{key}-checkout",
                                    "replica": base_url,
                                    "status": checkout_status,
                                    "response": checkout_body,
                                    "latency_ms": round(checkout_latency_ms, 3),
                                }
                            )
                    if behavior == "release" and response_status == 201:
                        reservation_id = response.json()["reservation_id"]
                        try:
                            deleted = await client.delete(f"{base_url}/reservations/{reservation_id}", headers={"Idempotency-Key": f"{key}-release"})
                            delete_status = deleted.status_code
                            try:
                                delete_body = deleted.json()
                            except ValueError:
                                delete_body = {"error": "NON_JSON_RESPONSE", "detail": deleted.text[:500]}
                        except Exception as exc:
                            delete_status = 599
                            delete_body = {"error": type(exc).__name__, "detail": str(exc)}
                        async with events_lock:
                            events.append(
                                {
                                    "event": "request",
                                    "operation": "release",
                                    "cart_id": cart["cart_id"],
                                    "lines": cart["lines"],
                                    "idempotency_key": key,
                                    "replica": base_url,
                                    "status": delete_status,
                                    "response": delete_body,
                                }
                            )

        await asyncio.gather(*(send_one(index) for index in range(requests)))

    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", encoding="utf-8") as handle:
        for event in sorted(events, key=lambda item: (item.get("decision_at") or "", item["idempotency_key"])):
            handle.write(json.dumps(event, sort_keys=True) + "\n")
    counts: dict[str, int] = {}
    for event in events:
        status = str(event["status"])
        counts[status] = counts.get(status, 0) + 1
    elapsed_seconds = max(0.000001, sum(float(event.get("latency_ms", 0)) for event in events) / 1000)
    result = {"events": len(events), "statuses": counts, "output": str(output), "elapsed_request_seconds": elapsed_seconds}
    if mode == "stock-sized":
        demand_by_key = {
            event["idempotency_key"]: sum(int(line["qty"]) for line in event["lines"])
            for event in events
            if event.get("operation") == "reserve"
        }
        demand_units = sum(demand_by_key.values())
        successful_units = sum(
            sum(int(line["qty"]) for line in event["lines"])
            for event in events
            if event.get("operation") == "reserve" and event.get("status") == 201
        )
        result.update({"demand_units": demand_units, "successful_units": successful_units, "fill_rate": successful_units / max(1, demand_units)})
    if mode == "checkout":
        checkout_events = [event for event in events if event.get("operation") == "checkout"]
        result["checkout_statuses"] = {
            status: sum(1 for event in checkout_events if str(event["status"]) == status)
            for status in sorted({str(event["status"]) for event in checkout_events})
        }
        latencies = sorted(float(event["latency_ms"]) for event in checkout_events if "latency_ms" in event)
        if latencies:
            result["checkout_latency_ms"] = {
                "p50": latencies[len(latencies) // 2],
                "p95": latencies[min(len(latencies) - 1, int(len(latencies) * 0.95))],
                "p99": latencies[min(len(latencies) - 1, int(len(latencies) * 0.99))],
            }
    print(json.dumps(result, sort_keys=True))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--requests", type=int, required=True)
    parser.add_argument("--concurrency", type=int, required=True)
    parser.add_argument("--replicas", default="8001,8002")
    parser.add_argument("--mode", choices=("mixed", "contention", "lock-order", "stock-sized", "checkout"), default="mixed")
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
