from app.infra.mutants import mutant
from app.infra.failpoints import fp


def test_failpoints_are_noops_by_default(monkeypatch) -> None:
    monkeypatch.delenv("FAILPOINT", raising=False)
    monkeypatch.delenv("FAILPOINT_MODE", raising=False)

    assert fp("CRASH_BEFORE_COMMIT") is None


def test_mutants_are_disabled_by_default(monkeypatch) -> None:
    monkeypatch.delenv("MUTANTS", raising=False)

    assert mutant("BREAK_LEDGER") is False


def test_mutants_are_explicit_and_comma_separated(monkeypatch) -> None:
    monkeypatch.setenv("TEST_MODE", "1")
    monkeypatch.setenv("MUTANTS", "BREAK_LEDGER, OTHER")

    assert mutant("BREAK_LEDGER") is True
    assert mutant("OTHER") is True
    assert mutant("UNLISTED") is False
