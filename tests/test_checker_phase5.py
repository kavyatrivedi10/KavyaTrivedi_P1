from decimal import Decimal
from uuid import uuid4

import psycopg

from harness.invariants import check_i8_safety_stock, check_m4_payment_amount


def test_i8_fails_when_available_is_below_safety(db_connection) -> None:
    db_connection.execute("BEGIN")
    try:
        db_connection.execute('ALTER TABLE stock DROP CONSTRAINT "stock_check"')
        db_connection.execute("UPDATE stock SET available = safety - 1 WHERE sku='sku-1' AND node='node-a'")
        result = check_i8_safety_stock(db_connection)
        assert result.passed is False
    finally:
        db_connection.rollback()


def test_m4_rejects_witness_amount_corruption(db_connection) -> None:
    import psycopg

    reservation_id = uuid4()
    order_id = uuid4()
    ref = f"pay-{uuid4()}"
    db_connection.execute(
        "INSERT INTO reservations(id,cart_id,state,expires_at,plan_json) "
        "VALUES(%s,'m4','CONFIRMED',now()+interval '1 hour','{}')",
        (reservation_id,),
    )
    db_connection.execute(
        "INSERT INTO orders(id,reservation_id,state,payment_ref,total) "
        "VALUES(%s,%s,'CONFIRMED',%s,12.00)",
        (order_id, reservation_id, ref),
    )
    with psycopg.connect(__import__("os").environ["PAYMENT_DATABASE_URL"], autocommit=True) as payment:
        payment.execute(
            "INSERT INTO payment_charges(ref,amount,outcome,charged) VALUES(%s,10.00,'APPROVED',true)",
            (ref,),
        )
        payment.execute(
            "INSERT INTO payment_charge_attempts(ref,amount) VALUES(%s,10.00)",
            (ref,),
        )
    result = check_m4_payment_amount(db_connection)
    assert result.passed is False


def test_m4_rejects_charge_amount_different_from_requested(db_connection) -> None:
    reservation_id = str(uuid4())
    order_id = str(uuid4())
    db_connection.execute(
        "INSERT INTO reservations (id, cart_id, state, expires_at, plan_json) "
        "VALUES (%s, 'm4-ref-mismatch', 'CONFIRMED', now(), '{}'::jsonb)",
        (reservation_id,),
    )
    db_connection.execute(
        "INSERT INTO orders (id, reservation_id, state, payment_ref, total) "
        "VALUES (%s, %s, 'CONFIRMED', 'm4-ref-mismatch', 10.00)",
        (order_id, reservation_id),
    )
    with psycopg.connect(__import__("os").environ["PAYMENT_DATABASE_URL"], autocommit=True) as payment:
        payment.execute(
            "INSERT INTO payment_charge_attempts(ref, amount) VALUES('m4-ref-mismatch', 10.00)"
        )
        payment.execute(
            "INSERT INTO payment_charges(ref, amount, outcome, charged) "
            "VALUES ('m4-ref-mismatch', 11.00, 'APPROVED', true)"
        )
    result = check_m4_payment_amount(db_connection)
    assert result.passed is False
