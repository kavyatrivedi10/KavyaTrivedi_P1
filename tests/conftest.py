from pathlib import Path
import os

import pytest


@pytest.fixture()
def db_connection():
    dsn = os.getenv("DATABASE_URL")
    if not dsn:
        pytest.skip("DATABASE_URL is unset")

    try:
        import psycopg
    except ImportError:
        pytest.fail("psycopg is required when DATABASE_URL is set")

    try:
        connection = psycopg.connect(dsn, autocommit=True)
    except psycopg.OperationalError as exc:
        pytest.fail(f"PostgreSQL unavailable while DATABASE_URL is set: {exc}")

    migrations_dir = Path(__file__).parents[1] / "app" / "migrations"
    for migration in sorted(migrations_dir.glob("*.sql")):
        connection.execute(migration.read_text(encoding="utf-8"))
    connection.execute(
        "TRUNCATE saga_events, stock_ledger, idempotency, sagas, orders, "
        "reservation_lines, reservations, stock, nodes RESTART IDENTITY CASCADE"
    )
    connection.execute(
        "INSERT INTO nodes (node, kind, x, y) VALUES "
        "('node-a', 'warehouse', 0, 0), ('node-b', 'store', 1, 1)"
    )
    connection.execute(
        "INSERT INTO stock "
        "(sku, node, initial, available, reserved, sold, safety) VALUES "
        "('sku-1', 'node-a', 10, 10, 0, 0, 1), "
        "('sku-2', 'node-b', 5, 5, 0, 0, 0)"
    )
    payment_connection = None
    payment_dsn = os.getenv("PAYMENT_DATABASE_URL")
    if payment_dsn:
        try:
            payment_connection = psycopg.connect(payment_dsn, autocommit=True)
            payment_connection.execute("TRUNCATE payment_charges, payment_cancellations, payment_charge_attempts")
        except psycopg.OperationalError:
            payment_connection = None
    try:
        yield connection
    finally:
        connection.execute(
            "TRUNCATE saga_events, stock_ledger, idempotency, sagas, orders, "
            "reservation_lines, reservations, stock, nodes RESTART IDENTITY CASCADE"
        )
        if payment_connection is not None:
            payment_connection.execute("TRUNCATE payment_charges, payment_cancellations, payment_charge_attempts")
            payment_connection.close()
        connection.close()
