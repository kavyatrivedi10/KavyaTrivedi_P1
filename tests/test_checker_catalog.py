from pathlib import Path

from harness.invariants import CHECK_IDS


def test_every_checker_has_a_named_teeth_entry() -> None:
    text = (Path(__file__).parents[1] / "docs" / "checker_teeth.md").read_text(encoding="utf-8")
    missing = [check_id for check_id in CHECK_IDS.values() if f"| {check_id} |" not in text]
    assert not missing, f"checker IDs without teeth mapping: {missing}"
