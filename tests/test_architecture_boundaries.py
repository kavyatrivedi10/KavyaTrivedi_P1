from __future__ import annotations

from pathlib import Path
import re


ROOT = Path(__file__).parents[1]


def test_app_does_not_import_harness() -> None:
    offenders = []
    for path in (ROOT / "app").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if re.search(r"(?:from|import) harness", text):
            offenders.append(str(path))
    assert not offenders, offenders


def test_expiry_code_has_no_application_clock() -> None:
    offenders = []
    for path in (ROOT / "app").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if "datetime.now" in text or "time.time" in text:
            offenders.append(str(path))
    assert not offenders, offenders
