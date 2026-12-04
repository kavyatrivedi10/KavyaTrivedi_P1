from __future__ import annotations

import uuid

from harness.invariants import run_checks


def _checks(connection):
    return {result.name: result for result in run_checks(connection)}


def _drop_stock_constraints(connection, *names: str) -> None:
    for name in names:
        connection.execute(f'ALTER TABLE stock DROP CONSTRAINT "{name}"')


def _rolled_back(connection, operation):
    connection.execute("BEGIN")
    try:
        return operation()
    finally:
        connection.rollback()


def test_i1_fails_on_identity_corruption(db_connection) -> None:
    def operation():
        _drop_stock_constraints(db_connection, "stock_check")
        db_connection.execute(
            "UPDATE stock SET available = available + 1 "
            "WHERE sku = 'sku-1' AND node = 'node-a'"
        )
        return _checks(db_connection)

    checks = _rolled_back(db_connection, operation)
    assert checks["I1 identity"].passed is False
    assert checks["I2 nonnegative counters"].passed is True
    assert checks["I4 active reserved lines"].passed is True
    assert checks["I5 confirmed sold lines"].passed is True


def test_i2_fails_on_negative_counter(db_connection) -> None:
    def operation():
        _drop_stock_constraints(db_connection, "stock_check", "stock_available_check")
        db_connection.execute(
            "UPDATE stock SET available = -1 "
            "WHERE sku = 'sku-1' AND node = 'node-a'"
        )
        return _checks(db_connection)

    checks = _rolled_back(db_connection, operation)
    assert checks["I2 nonnegative counters"].passed is False


def test_i3_fails_for_ledger_without_counter_and_passes_when_fixed(db_connection) -> None:
    def operation():
        db_connection.execute(
            "INSERT INTO stock_ledger "
            "(sku, node, delta_avail, delta_res, delta_sold, reason, ref_id) "
            "VALUES ('sku-1', 'node-a', -1, 1, 0, 'test', 'i3-ledger')"
        )
        checks = _checks(db_connection)
        assert checks["I3 ledger replay"].passed is False

        db_connection.execute(
            "UPDATE stock SET available = 9, reserved = 1 "
            "WHERE sku = 'sku-1' AND node = 'node-a'"
        )
        return _checks(db_connection)

    checks = _rolled_back(db_connection, operation)
    assert checks["I3 ledger replay"].passed is True


def test_i3_reverse_catches_move_missed_by_i1(db_connection) -> None:
    def operation():
        db_connection.execute(
            "UPDATE stock SET available = 9, sold = 1 "
            "WHERE sku = 'sku-1' AND node = 'node-a'"
        )
        return _checks(db_connection)

    checks = _rolled_back(db_connection, operation)
    assert checks["I1 identity"].passed is True
    assert checks["I3 ledger replay"].passed is False


def _insert_reservation(connection, state: str = "HELD") -> str:
    reservation_id = str(uuid.uuid4())
    connection.execute(
        "INSERT INTO reservations (id, cart_id, state, expires_at, plan_json) "
        "VALUES (%s, %s, %s, now() + interval '10 minutes', %s::jsonb)",
        (reservation_id, f"cart-{reservation_id}", state, "{}"),
    )
    return reservation_id


def test_i4_fails_for_active_line_without_reserved_stock(db_connection) -> None:
    def operation():
        reservation_id = _insert_reservation(db_connection)
        db_connection.execute(
            "INSERT INTO reservation_lines (res_id, sku, node, qty) "
            "VALUES (%s, 'sku-1', 'node-a', 1)",
            (reservation_id,),
        )
        return _checks(db_connection)

    checks = _rolled_back(db_connection, operation)
    assert checks["I4 active reserved lines"].passed is False
    assert checks["I5 confirmed sold lines"].passed is True


def test_i4_fails_for_reserved_stock_without_active_line(db_connection) -> None:
    def operation():
        db_connection.execute(
            "UPDATE stock SET available = 9, reserved = 1 "
            "WHERE sku = 'sku-1' AND node = 'node-a'"
        )
        return _checks(db_connection)

    checks = _rolled_back(db_connection, operation)
    assert checks["I1 identity"].passed is True
    assert checks["I4 active reserved lines"].passed is False


def test_i5_fails_for_confirmed_line_without_sold_stock(db_connection) -> None:
    def operation():
        reservation_id = _insert_reservation(db_connection, state="CONFIRMED")
        db_connection.execute(
            "INSERT INTO reservation_lines (res_id, sku, node, qty) "
            "VALUES (%s, 'sku-1', 'node-a', 1)",
            (reservation_id,),
        )
        return _checks(db_connection)

    checks = _rolled_back(db_connection, operation)
    assert checks["I5 confirmed sold lines"].passed is False
