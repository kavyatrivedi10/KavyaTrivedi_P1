from __future__ import annotations

import json
import uuid

import pytest

from harness.invariants import (
    check_a1_allocation_plans,
    check_m1_payment_witness,
    check_m2_unique_payment_refs,
    check_m3_deterministic_payment_ref,
    check_o1_order_stock,
    check_o2_saga_quiescence,
)


def _reservation(connection, state: str = "CONFIRMED") -> str:
    reservation_id = str(uuid.uuid4())
    connection.execute(
        "INSERT INTO reservations (id, cart_id, state, expires_at, plan_json) VALUES (%s, %s, %s, now() + interval '10 minutes', %s::jsonb)",
        (reservation_id, f"phase3-{reservation_id}", state, json.dumps({"plan": [{"sku": "sku-1", "node": "node-a", "qty": 1}], "snapshot": [{"sku": "sku-1", "node": "node-a", "available": 10, "safety": 1}]})),
    )
    connection.execute("INSERT INTO reservation_lines (res_id, sku, node, qty) VALUES (%s, 'sku-1', 'node-a', 1)", (reservation_id,))
    return reservation_id


def test_m1_fails_for_provider_charge_without_order(db_connection):
    payment_dsn = __import__("harness.invariants", fromlist=["PAYMENT_DATABASE_URL"]).PAYMENT_DATABASE_URL
    import psycopg

    with psycopg.connect(payment_dsn, autocommit=True) as payment:
        payment.execute("INSERT INTO payment_charges (ref, amount, outcome, charged) VALUES ('orphan-ref', 1, 'APPROVED', true)")
    try:
        assert check_m1_payment_witness(db_connection).passed is False
    finally:
        with psycopg.connect(payment_dsn, autocommit=True) as payment:
            payment.execute("ALTER TABLE payment_charges DISABLE TRIGGER payment_charges_append_only")
            payment.execute("DELETE FROM payment_charges WHERE ref = 'orphan-ref'")
            payment.execute("ALTER TABLE payment_charges ENABLE TRIGGER payment_charges_append_only")


def test_m1_fails_for_paid_order_without_charge(db_connection):
    reservation_id = _reservation(db_connection, "CONFIRMED")
    db_connection.execute(
        "INSERT INTO orders (reservation_id, state, payment_ref, total) VALUES (%s, 'PAID', 'missing-charge', 1)",
        (reservation_id,),
    )
    assert check_m1_payment_witness(db_connection).passed is False


def test_m2_fails_for_duplicate_provider_ref(db_connection):
    payment_dsn = __import__("harness.invariants", fromlist=["PAYMENT_DATABASE_URL"]).PAYMENT_DATABASE_URL
    import psycopg

    with psycopg.connect(payment_dsn, autocommit=True) as payment:
        payment.execute("ALTER TABLE payment_charges DROP CONSTRAINT payment_charges_pkey")
        payment.execute("INSERT INTO payment_charges (ref, amount, outcome, charged) VALUES ('duplicate-ref', 1, 'APPROVED', true), ('duplicate-ref', 1, 'APPROVED', true)")
        try:
            assert check_m2_unique_payment_refs(db_connection).passed is False
        finally:
            payment.execute("ALTER TABLE payment_charges DISABLE TRIGGER payment_charges_append_only")
            payment.execute("DELETE FROM payment_charges WHERE ref = 'duplicate-ref'")
            payment.execute("ALTER TABLE payment_charges ENABLE TRIGGER payment_charges_append_only")
            payment.execute("ALTER TABLE payment_charges ADD CONSTRAINT payment_charges_pkey PRIMARY KEY (ref)")


def test_o1_fails_for_confirmed_order_without_commit(db_connection):
    reservation_id = _reservation(db_connection, "CONFIRMED")
    db_connection.execute(
        "INSERT INTO orders (reservation_id, state, payment_ref, total) VALUES (%s, 'CONFIRMED', 'paid-ref', 1)",
        (reservation_id,),
    )
    assert check_o1_order_stock(db_connection).passed is False


def test_m3_fails_for_random_payment_reference(db_connection):
    reservation_id = _reservation(db_connection, "CONFIRMED")
    order_id = str(uuid.uuid4())
    saga_id = str(uuid.uuid4())
    db_connection.execute(
        "INSERT INTO orders (id, reservation_id, state, payment_ref, total) VALUES (%s, %s, 'CONFIRMED', 'random-ref', 1)",
        (order_id, reservation_id),
    )
    db_connection.execute("INSERT INTO sagas (id, order_id, step, epoch) VALUES (%s, %s, 'CONFIRMED', 1)", (saga_id, order_id))
    assert check_m3_deterministic_payment_ref(db_connection).passed is False


def test_o2_fails_for_stuck_saga(db_connection):
    reservation_id = _reservation(db_connection, "CONFIRMING")
    order_id = str(uuid.uuid4())
    db_connection.execute(
        "INSERT INTO orders (id, reservation_id, state, payment_ref, total) VALUES (%s, %s, 'PENDING', 'stuck-ref', 1)",
        (order_id, reservation_id),
    )
    db_connection.execute("INSERT INTO sagas (order_id, step, epoch, updated_at) VALUES (%s, 'PAYMENT_PENDING', 1, now() - interval '1 hour')", (order_id,))
    assert check_o2_saga_quiescence(db_connection).passed is False


def test_a1_fails_for_plan_below_safety(db_connection):
    reservation_id = _reservation(db_connection, "HELD")
    db_connection.execute("UPDATE reservations SET plan_json = %s WHERE id = %s", (json.dumps({"plan": [{"sku": "sku-1", "node": "node-a", "qty": 10}], "snapshot": [{"sku": "sku-1", "node": "node-a", "available": 10, "safety": 1}]}), reservation_id))
    assert check_a1_allocation_plans(db_connection).passed is False
