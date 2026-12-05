import pytest

psycopg = pytest.importorskip("psycopg")
from psycopg.errors import CheckViolation, RaiseException  # noqa: E402

from harness.invariants import run_checks  # noqa: E402


def test_identity_check_constraint_rejects_update(db_connection) -> None:
    with pytest.raises(CheckViolation):
        db_connection.execute(
            "UPDATE stock SET available = available + 1 "
            "WHERE sku = 'sku-1' AND node = 'node-a'"
        )


@pytest.mark.parametrize("column", ["available", "reserved", "sold"])
def test_counter_check_constraint_rejects_negative_update(db_connection, column: str) -> None:
    with pytest.raises(CheckViolation):
        db_connection.execute(
            f"UPDATE stock SET {column} = -1 "
            "WHERE sku = 'sku-1' AND node = 'node-a'"
        )


@pytest.mark.parametrize("column", ["initial", "safety"])
def test_stock_domain_check_constraint_rejects_update(db_connection, column: str) -> None:
    with pytest.raises(CheckViolation):
        db_connection.execute(
            f"UPDATE stock SET {column} = -1 "
            "WHERE sku = 'sku-1' AND node = 'node-a'"
        )


def test_ledger_trigger_rejects_update_and_delete(db_connection) -> None:
    db_connection.execute(
        "INSERT INTO stock_ledger "
        "(sku, node, delta_avail, delta_res, delta_sold, reason, ref_id) "
        "VALUES ('sku-1', 'node-a', 0, 0, 0, 'test', 'test-ref')"
    )
    with pytest.raises(RaiseException):
        db_connection.execute("UPDATE stock_ledger SET reason = 'mutated' WHERE id = 1")
    with pytest.raises(RaiseException):
        db_connection.execute("DELETE FROM stock_ledger WHERE id = 1")


def test_checker_passes_on_fresh_seed(db_connection) -> None:
    results = run_checks(db_connection)

    assert all(result.passed for result in results), results


def test_checker_fails_after_manual_row_corruption(db_connection) -> None:
    # Preserve the row identity but bypass the ledger: this is the corruption
    # the append-only replay check is intended to expose.
    db_connection.execute(
        "UPDATE stock SET available = 9, reserved = 1 "
        "WHERE sku = 'sku-1' AND node = 'node-a'"
    )

    results = run_checks(db_connection)

    assert not all(result.passed for result in results)
    assert not next(result for result in results if result.name == "I3 ledger replay").passed
