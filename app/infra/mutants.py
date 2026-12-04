"""Opt-in mutation switches used only by invariant-checker tests."""

import os


def mutant(name: str) -> bool:
    configured = os.getenv("MUTANTS", "")
    return name in {item.strip() for item in configured.split(",") if item.strip()}
