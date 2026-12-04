from __future__ import annotations

import uuid

import pytest
from psycopg.errors import CheckViolation, RaiseException, UniqueViolation

from harness.invariants import run_checks


def _reservation(connection) -> str:
    reservation_id = str(uuid.uuid4())
    connection.execute(
        "INSERT INTO reservations (id, cart_id, state, expires_at, plan_json) "
        "VALUES (%s, %s, 'HELD', now() + interval '10 minutes', '{}'::jsonb)",
        (reservation_id, f"cart-{reservation_id}"),
    )
    return reservation_id


def test_negative_available_is_rejected(db_connection) -> None:
    with pytest.raises(CheckViolation):
        db_connection.execute(
            "UPDATE stock SET available = -1 "
            "WHERE sku = 'sku-1' AND node = 'node-a'"
        )


def test_identity_break_is_rejected(db_connection) -> None:
    with pytest.raises(CheckViolation):
        db_connection.execute(
            "UPDATE stock SET available = available - 1 "
            "WHERE sku = 'sku-1' AND node = 'node-a'"
        )


def test_ledger_update_and_delete_are_rejected(db_connection) -> None:
    db_connection.execute(
        "INSERT INTO stock_ledger "
        "(sku, node, delta_avail, delta_res, delta_sold, reason, ref_id) "
        "VALUES ('sku-1', 'node-a', 0, 0, 0, 'test', 'trigger')"
    )
    with pytest.raises(RaiseException):
        db_connection.execute("UPDATE stock_ledger SET reason = 'x' WHERE id = 1")
    with pytest.raises(RaiseException):
        db_connection.execute("DELETE FROM stock_ledger WHERE id = 1")


def test_orders_reservation_id_is_unique(db_connection) -> None:
    reservation_id = _reservation(db_connection)
    db_connection.execute(
        "INSERT INTO orders (reservation_id, state, payment_ref, total) "
        "VALUES (%s, 'PENDING', 'ref-1', 1.00)",
        (reservation_id,),
    )
    with pytest.raises(UniqueViolation):
        db_connection.execute(
            "INSERT INTO orders (reservation_id, state, payment_ref, total) "
            "VALUES (%s, 'PENDING', 'ref-2', 1.00)",
            (reservation_id,),
        )


def test_sagas_order_id_is_unique(db_connection) -> None:
    reservation_id = _reservation(db_connection)
    order_id = str(uuid.uuid4())
    db_connection.execute(
        "INSERT INTO orders (id, reservation_id, state, payment_ref, total) "
        "VALUES (%s, %s, 'PENDING', 'ref-1', 1.00)",
        (order_id, reservation_id),
    )
    db_connection.execute(
        "INSERT INTO sagas (order_id, step) VALUES (%s, 'CLAIM_RESERVATION')",
        (order_id,),
    )
    with pytest.raises(UniqueViolation):
        db_connection.execute(
            "INSERT INTO sagas (order_id, step) VALUES (%s, 'CLAIM_RESERVATION')",
            (order_id,),
        )


def test_reservation_and_order_state_checks_reject_invalid_values(db_connection) -> None:
    with pytest.raises(CheckViolation):
        db_connection.execute(
            "INSERT INTO reservations (cart_id, state, expires_at, plan_json) "
            "VALUES ('cart-invalid', 'INVALID', now(), '{}'::jsonb)"
        )
    reservation_id = _reservation(db_connection)
    with pytest.raises(CheckViolation):
        db_connection.execute(
            "INSERT INTO orders (reservation_id, state, payment_ref, total) "
            "VALUES (%s, 'INVALID', 'bad-state', 1.00)",
            (reservation_id,),
        )


def test_legal_reserved_move_and_ledger_are_accepted(db_connection) -> None:
    with db_connection.transaction():
        reservation_id = _reservation(db_connection)
        db_connection.execute(
            "INSERT INTO reservation_lines (res_id, sku, node, qty) "
            "VALUES (%s, 'sku-1', 'node-a', 1)",
            (reservation_id,),
        )
        db_connection.execute(
            "UPDATE stock SET available = available - 1, reserved = reserved + 1 "
            "WHERE sku = 'sku-1' AND node = 'node-a'"
        )
        db_connection.execute(
            "INSERT INTO stock_ledger "
            "(sku, node, delta_avail, delta_res, delta_sold, reason, ref_id) "
            "VALUES ('sku-1', 'node-a', -1, 1, 0, 'HOLD', %s)",
            (reservation_id,),
        )

    checks = {result.name: result for result in run_checks(db_connection)}
    assert all(result.passed for result in checks.values()), checks
