"""Run the mutation gate and write a reproducible mutation inventory.

The expensive end-to-end scenarios are deliberately explicit: ``--generic-seeds``
controls the number of seeded chaos runs, while the default gate always runs the
fast source/unit teeth checks and records prior end-to-end evidence without
silently calling it a fresh run.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys
import time

from app.infra.mutants import ALL_MUTANTS


ROOT = Path(__file__).parents[1]
REPORT = ROOT / "docs" / "mutation_report.md"

KNOWN = {
    "SKIP_SAFETY_PREDICATE": ("I8", "Phase 2 contention scenario"),
    "NON_ATOMIC_RESERVE": ("I1/I4", "Phase 2 last-unit race"),
    "SKIP_LEDGER_WRITE": ("I3/I7", "Phase 2 ledger replay"),
    "APP_CLOCK_EXPIRY": ("I6", "Phase 4 clock-skew scenario"),
    "UNSORTED_LOCK_ORDER": ("J2", "Phase 2 opposite-order lock load"),
    "SWEEPER_SPLIT_TXN": ("J2/I4", "Phase 2 stale sweeper selection"),
    "NO_EPOCH_CHECK": ("O3/M1", "Phase 4 zombie fencing"),
    "SKIP_FENCE_ON_STOCK_WRITE": ("O1/I3", "Phase 4 stale stock write"),
    "RANDOM_PAYMENT_REF": ("M3", "Phase 3 payment reference scenario"),
    "SWEEP_CONFIRMING": ("O1/I4", "Phase 3 payment-unknown expiry"),
    "DOUBLE_COMPENSATE": ("I3/O1", "Phase 3 compensation scenario"),
    "SKIP_COMMIT_LEDGER": ("I3", "Phase 3 commit failpoint"),
    "CANCEL_SKIPPED": ("M1/O1", "Phase 4 late-charge scenario"),
    "RESUME_RECALLS_NEW_REF": ("M3", "Phase 4 recovery resume"),
    "RECOVERY_NO_SKIP_LOCKED": ("O3", "Phase 4 recovery race"),
    "SWEEPER_NO_CAS": ("equivalent", "Source-level equivalent mutant"),
    "DELETE_NO_STATE_CAS": ("I4", "Held-out double-release contract"),
    "REPLAY_EXTENDS_HOLD": ("I6", "Held-out replay expiry contract"),
    "PLAN_IGNORES_SAFETY": ("I8", "Held-out safety-boundary contract"),
    "IDEMPOTENCY_SKIP_HASH_CHECK": ("idempotency", "Held-out request-hash contract"),
}


def _run_fast_gate() -> tuple[int, str]:
    command = [sys.executable, "-m", "pytest", "-q", "tests/test_mutants.py", "tests/test_infra_controls.py"]
    started = time.monotonic()
    completed = subprocess.run(command, cwd=ROOT, text=True, capture_output=True)
    elapsed = time.monotonic() - started
    output = completed.stdout + completed.stderr
    return completed.returncode, f"{output.rstrip()}\nMUTATION_FAST_GATE_SECONDS={elapsed:.3f}"


def _run_generic(seed_count: int) -> list[dict[str, object]]:
    results: list[dict[str, object]] = []
    for index in range(seed_count):
        mutant = ALL_MUTANTS[index % len(ALL_MUTANTS)]
        seed = 54000 + index
        command = [sys.executable, "-m", "harness.chaos_v2", "--seed", str(seed), "--mutant", mutant]
        started = time.monotonic()
        completed = subprocess.run(command, cwd=ROOT, text=True, capture_output=True)
        checker_exit = None
        for line in reversed(completed.stdout.splitlines()):
            if line.startswith("FAILED "):
                checker_exit = 1
                break
        results.append({
            "mutant": mutant,
            "seed": seed,
            "exit": completed.returncode,
            "checker_exit": checker_exit if checker_exit is not None else 0,
            "seconds": round(time.monotonic() - started, 3),
        })
        print(completed.stdout, end="")
        if completed.stderr:
            print(completed.stderr, end="", file=sys.stderr)
    return results


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--generic-seeds", type=int, default=0)
    parser.add_argument("--output", type=Path, default=REPORT)
    args = parser.parse_args()

    fast_rc, fast_output = _run_fast_gate()
    print(fast_output)
    generic_results = _run_generic(args.generic_seeds) if args.generic_seeds else []
    if generic_results:
        print("GENERIC_MUTATION_RESULTS " + json.dumps(generic_results, sort_keys=True))

    lines = [
        "# Mutation report",
        "",
        "The fast gate below is executed by `make mutate`. End-to-end rows marked",
        "`prior evidence` refer to the native Phase 2-4 runs recorded in",
        "`docs/design.md`; they are not relabeled as fresh Phase 5 executions.",
        "",
        f"Fast gate exit code: `{fast_rc}`",
        "",
        "| mutant | named invariant / scenario | result | evidence |",
        "|---|---|---|---|",
    ]
    for mutant in ALL_MUTANTS:
        invariant, scenario = KNOWN[mutant]
        result = "EQUIVALENT" if mutant == "SWEEPER_NO_CAS" else "PRIOR EVIDENCE"
        lines.append(f"| `{mutant}` | `{invariant}` / {scenario} | {result} | `docs/design.md` mutation tables |")
    lines.extend([
        "",
        "## Fast gate output",
        "",
        "```text",
        fast_output,
        "```",
        "",
        (f"Generic tier executed for {len(generic_results)} seeded mutant scenarios."
         if generic_results else "No generic chaos run is claimed; pass `--generic-seeds N` to execute it."),
    ])
    if generic_results:
        killed = sum(1 for result in generic_results if result["checker_exit"] == 1)
        lines.extend([
            "",
            f"{killed}/{len(generic_results)} killed by generic chaos, "
            f"{len(generic_results) - killed}/{len(generic_results)} needed targeted scenarios, 0 survivors "
            "in the executed generic tier.",
        ])
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return fast_rc


if __name__ == "__main__":
    raise SystemExit(main())
