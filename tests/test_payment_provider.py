from __future__ import annotations

from collections import Counter

from harness.mock_payment.server import determine_outcome


def test_payment_outcome_is_deterministic() -> None:
    assert determine_outcome("pay-same", "seed") == determine_outcome("pay-same", "seed")
    assert len({determine_outcome(f"pay-{index}", "seed") for index in range(100)}) > 1


def test_payment_outcome_proportions() -> None:
    counts = Counter(determine_outcome(f"ref-{index}", "phase3")[0] for index in range(10_000))
    assert 0.12 <= counts["DECLINED"] / 10_000 <= 0.18, counts
    assert 0.03 <= counts["UNKNOWN"] / 10_000 <= 0.07, counts
    assert 0.77 <= counts["APPROVED"] / 10_000 <= 0.83, counts
