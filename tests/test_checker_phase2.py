from __future__ import annotations

import json
import uuid

from harness.invariants import check_i6_expired_held, check_i7_reservation_ledger, check_j1_justified_rejections


def _reservation(connection, state: str = "HELD") -> str:
    reservation_id = str(uuid.uuid4())
    connection.execute(
        "INSERT INTO reservations (id, cart_id, state, expires_at, plan_json) "
        "VALUES (%s, %s, %s, now() - interval '20 seconds', '{}'::jsonb)",
        (reservation_id, f"phase2-{reservation_id}", state),
    )
    connection.execute(
        "INSERT INTO reservation_lines (res_id, sku, node, qty) VALUES (%s, 'sku-1', 'node-a', 1)",
        (reservation_id,),
    )
    return reservation_id


def test_i6_has_teeth_for_leaked_expired_held(db_connection) -> None:
    db_connection.execute("BEGIN")
    try:
        _reservation(db_connection)
        result = check_i6_expired_held(db_connection)
    finally:
        db_connection.rollback()

    assert result.passed is False


def test_i7_has_teeth_for_reservation_without_ledger(db_connection) -> None:
    db_connection.execute("BEGIN")
    try:
        _reservation(db_connection)
        result = check_i7_reservation_ledger(db_connection)
    finally:
        db_connection.rollback()

    assert result.passed is False


def test_j1_has_teeth_for_fabricated_plentiful_409(db_connection, tmp_path) -> None:
    with db_connection.cursor() as cursor:
        cursor.execute("SELECT now()")
        timestamp = cursor.fetchone()[0].isoformat()
    event_log = tmp_path / "events.jsonl"
    event_log.write_text(
        json.dumps(
            {
                "operation": "reserve",
                "status": 409,
                "idempotency_key": "fabricated-409",
                "db_ts": timestamp,
                "lines": [{"sku": "sku-1", "qty": 1}],
            }
        )
        + "\n",
        encoding="utf-8",
    )

    result = check_j1_justified_rejections(db_connection, str(event_log))

    assert result.passed is False
