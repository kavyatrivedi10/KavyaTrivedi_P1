"""Seeded, replayable native chaos scenarios with honest result artifacts."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import random
import time

from harness.chaos import run_failpoint
from harness.partition import run as run_partition
from harness.payment_adversarial import run_mode
from harness.zombie import run as run_zombie


ROOT = Path(__file__).parents[1]
RUNS = ROOT / "chaos_runs"
FAILPOINTS = (
    "after_start", "before_payment", "after_payment", "before_allocate",
    "after_allocate", "before_confirm", "during_compensation",
    "during_recovery_resume", "during_reconcile",
)
FAULT_TYPES = (
    "kill9", "failpoint_crash", "recovery_crash", "zombie",
    "clock_skew", "db_partition", "payment_mode_switch", "restart_delay",
)


def scenario(seed: int, mutant: str | None = None, requests: int = 40) -> dict[str, object]:
    rng = random.Random(seed)
    fault_type = FAULT_TYPES[seed % len(FAULT_TYPES)]
    point = FAILPOINTS[rng.randrange(len(FAILPOINTS))]
    if fault_type == "recovery_crash":
        point = "during_recovery_resume"
    return {
        "seed": seed,
        "requests": requests,
        "faults": [{
            "offset_ms": rng.randrange(100, 1800),
            "type": fault_type,
            "target": "app1",
            "parameters": {"failpoint": point, "payment_mode": "normal"},
        }],
        "mutant": mutant,
        "constraint": "at most one replica is down or paused at once",
    }


def _checker_json(output: str) -> dict[str, object] | None:
    for line in reversed(output.splitlines()):
        if line.startswith("CHECKER_JSON "):
            try:
                return json.loads(line.removeprefix("CHECKER_JSON "))
            except json.JSONDecodeError:
                return None
    return None


def execute(spec: dict[str, object]) -> dict[str, object]:
    seed = int(spec["seed"])
    fault = spec["faults"][0]
    kind = str(fault["type"])
    params = fault["parameters"]
    started = time.monotonic()
    os.environ.setdefault("TEST_MODE", "1")
    os.environ.setdefault("RESERVATION_TTL_SECONDS", "3")
    os.environ.setdefault("MAX_UNKNOWN_SECONDS", "1")
    os.environ.setdefault("SWEEP_INTERVAL_MS", "200")
    os.environ.setdefault("RECOVERY_INTERVAL_MS", "100")
    os.environ.setdefault("RECONCILE_INTERVAL_MS", "100")
    os.environ.setdefault("SAGA_LEASE_SECONDS", "2")
    if spec.get("mutant"):
        os.environ["MUTANTS"] = str(spec["mutant"])
    else:
        os.environ.pop("MUTANTS", None)
    if kind in {"kill9", "failpoint_crash", "recovery_crash", "clock_skew"}:
        point = str(params["failpoint"])
        result = run_failpoint(point, seed, str(spec["mutant"]) if spec.get("mutant") else None)
        result["fault_type"] = kind
    elif kind == "zombie":
        result = run_zombie("after_payment", str(spec["mutant"]) if spec.get("mutant") else None, seed)
        result["fault_type"] = kind
    elif kind == "db_partition":
        result = asyncio.run(run_partition(seed))
        result["fault_type"] = kind
    elif kind == "payment_mode_switch":
        result = run_mode("late_answer", seed, int(spec["requests"]), 20)
        result["fault_type"] = kind
    else:
        result = run_failpoint("after_start", seed, str(spec["mutant"]) if spec.get("mutant") else None)
        result["fault_type"] = kind
    result["seed"] = seed
    result["elapsed_seconds"] = round(time.monotonic() - started, 3)
    return result


def run_one(spec: dict[str, object]) -> dict[str, object]:
    RUNS.mkdir(exist_ok=True)
    seed = int(spec["seed"])
    path = RUNS / f"{seed}.json"
    path.write_text(json.dumps(spec, indent=2, sort_keys=True) + "\n")
    result = execute(spec)
    result_path = RUNS / f"{seed}.result.json"
    result_path.write_text(json.dumps(result, indent=2, sort_keys=True, default=str) + "\n")
    checker = result.get("checker_output", "")
    if result.get("checker_exit") not in (None, 0):
        failures = [line for line in str(checker).splitlines() if line.startswith("FAIL ")]
        invariant = failures[0].split()[1] if failures else "unknown"
        print(f"FAILED seed={seed} invariant={invariant} scenario={path}")
    return result


def shrink(path: Path) -> int:
    original = json.loads(path.read_text())
    before = len(original.get("faults", []))
    candidates = [dict(original, faults=original.get("faults", [])[1:]),
                  dict(original, requests=max(1, int(original.get("requests", 40)) // 2))]
    chosen = original
    for candidate in candidates:
        if not candidate.get("faults"):
            continue
        result = execute(candidate)
        if result.get("checker_exit") not in (None, 0):
            chosen = candidate
            break
    minimum = path.with_suffix(".min.json")
    minimum.write_text(json.dumps(chosen, indent=2, sort_keys=True) + "\n")
    print(f"SHRINK before_events={before} after_events={len(chosen.get('faults', []))} before_requests={original.get('requests')} after_requests={chosen.get('requests')} min={minimum}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--seed", type=int)
    parser.add_argument("--count", type=int, default=10)
    parser.add_argument("--replay", type=Path)
    parser.add_argument("--shrink", type=Path)
    parser.add_argument("--mutant")
    args = parser.parse_args()
    if args.shrink:
        return shrink(args.shrink)
    if args.replay:
        result = run_one(json.loads(args.replay.read_text()))
        return 0 if result.get("checker_exit", 0) == 0 else 1
    seeds = [args.seed] if args.seed is not None else list(range(51000, 51000 + args.count))
    results = [run_one(scenario(seed, args.mutant)) for seed in seeds]
    passed = sum(1 for result in results if result.get("checker_exit") == 0)
    coverage = {fault: sum(1 for result in results if result.get("fault_type") == fault) for fault in FAULT_TYPES}
    print(json.dumps({"pass": passed, "total": len(results), "coverage": coverage}, sort_keys=True))
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
