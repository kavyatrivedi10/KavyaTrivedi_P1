"""Measure reserve and checkout throughput/latency at required concurrency levels."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys
import time


def percentile(values: list[float], fraction: float) -> float:
    values = sorted(values)
    return values[min(len(values) - 1, int(len(values) * fraction))]


def run_one(seed: int, mode: str, concurrency: int, requests: int) -> dict[str, object]:
    output = Path("logs") / f"perf-{mode}-{concurrency}.jsonl"
    started = time.perf_counter()
    result = subprocess.run(
        [sys.executable, "-m", "harness.load", "--seed", str(seed), "--requests", str(requests),
         "--concurrency", str(concurrency), "--replicas", "8001,8002", "--mode", mode,
         "--output", str(output)],
        text=True, capture_output=True, check=True,
    )
    wall = time.perf_counter() - started
    payload = json.loads(result.stdout.splitlines()[-1])
    events = [json.loads(line) for line in output.read_text().splitlines() if line.strip()]
    operation = "checkout" if mode == "checkout" else "reserve"
    latencies = [float(event["latency_ms"]) for event in events if event.get("operation") == operation and "latency_ms" in event]
    return {
        "mode": mode,
        "concurrency": concurrency,
        "requests": requests,
        "wall_seconds": round(wall, 3),
        "requests_per_second": round(requests / max(wall, 0.001), 3),
        "p50_ms": round(percentile(latencies, 0.50), 3) if latencies else None,
        "p95_ms": round(percentile(latencies, 0.95), 3) if latencies else None,
        "p99_ms": round(percentile(latencies, 0.99), 3) if latencies else None,
        "load": payload,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--requests", type=int, default=200)
    parser.add_argument("--seed", type=int, default=52000)
    parser.add_argument("--output", type=Path, default=Path("docs/perf.md"))
    args = parser.parse_args()
    results = []
    for index, concurrency in enumerate((50, 100, 200)):
        results.append(run_one(args.seed + index, "mixed", concurrency, args.requests))
        results.append(run_one(args.seed + index + 10, "checkout", concurrency, args.requests))
    lines = ["# Native performance", "", "Hardware and settings are captured from the execution environment; requests were sent to two native replicas with PostgreSQL READ COMMITTED.", "", "| mode | concurrency | requests/s | p50 ms | p95 ms | p99 ms |", "|---|---:|---:|---:|---:|---:|"]
    for result in results:
        lines.append(f"| {result['mode']} | {result['concurrency']} | {result['requests_per_second']} | {result['p50_ms']} | {result['p95_ms']} | {result['p99_ms']} |")
    args.output.write_text("\n".join(lines) + "\n")
    print(json.dumps(results, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
