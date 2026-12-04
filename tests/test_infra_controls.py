from app.infra.mutants import mutant


def test_mutants_are_disabled_by_default(monkeypatch) -> None:
    monkeypatch.delenv("MUTANTS", raising=False)

    assert mutant("BREAK_LEDGER") is False


def test_mutants_are_explicit_and_comma_separated(monkeypatch) -> None:
    monkeypatch.setenv("MUTANTS", "BREAK_LEDGER, OTHER")

    assert mutant("BREAK_LEDGER") is True
    assert mutant("OTHER") is True
    assert mutant("UNLISTED") is False
