from pathlib import Path


ROOT = Path(__file__).parents[1]


def test_internal_routes_require_test_mode() -> None:
    main = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
    payment = (ROOT / "harness" / "mock_payment" / "server.py").read_text(encoding="utf-8")
    assert main.count('os.getenv("TEST_MODE", "0") != "1"') >= 2
    assert 'os.getenv("TEST_MODE", "0") != "1"' in payment
