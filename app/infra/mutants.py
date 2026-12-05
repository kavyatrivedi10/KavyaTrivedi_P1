"""Opt-in mutation switches used only by invariant-checker tests."""

import os


ALL_MUTANTS = (
    "SKIP_SAFETY_PREDICATE",
    "NON_ATOMIC_RESERVE",
    "SKIP_LEDGER_WRITE",
    "SWEEPER_SPLIT_TXN",
    "APP_CLOCK_EXPIRY",
    "UNSORTED_LOCK_ORDER",
    "NO_EPOCH_CHECK",
    "SKIP_FENCE_ON_STOCK_WRITE",
    "RANDOM_PAYMENT_REF",
    "SWEEP_CONFIRMING",
    "DOUBLE_COMPENSATE",
    "SKIP_COMMIT_LEDGER",
    "CANCEL_SKIPPED",
    "RESUME_RECALLS_NEW_REF",
    "RECOVERY_NO_SKIP_LOCKED",
    "SWEEPER_NO_CAS",
    "DELETE_NO_STATE_CAS",
    "REPLAY_EXTENDS_HOLD",
    "PLAN_IGNORES_SAFETY",
    "IDEMPOTENCY_SKIP_HASH_CHECK",
)


def mutant(name: str) -> bool:
    if os.getenv("TEST_MODE", "0") != "1":
        return False
    configured = os.getenv("MUTANTS", "")
    return name in {item.strip() for item in configured.split(",") if item.strip()}
