from __future__ import annotations

import json
import uuid

from harness.invariants import (
    check_i6_expired_held,
    check_i7_reservation_ledger,
    check_j1_justified_rejections,
    check_j2_runtime_errors,
    check_i8_safety_stock,
)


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


def test_i8_has_teeth_for_safety_stock_violation(db_connection) -> None:
    db_connection.execute("BEGIN")
    try:
        db_connection.execute(
            "UPDATE stock SET available = 0, reserved = 10 "
            "WHERE sku = 'sku-1' AND node = 'node-a'"
        )
        result = check_i8_safety_stock(db_connection)
    finally:
        db_connection.rollback()

    assert result.passed is False


def test_j1_has_teeth_for_fabricated_plentiful_409(db_connection, tmp_path) -> None:
    with db_connection.cursor() as cursor:
        cursor.execute("SELECT COALESCE(MAX(id), 0), now(), pg_current_snapshot()::text, pg_current_xact_id() FROM stock_ledger")
        watermark, decision_at, ledger_snapshot, decision_xid = cursor.fetchone()
    event_log = tmp_path / "events.jsonl"
    event_log.write_text(
        json.dumps(
            {
                "operation": "reserve",
                "status": 409,
                "idempotency_key": "fabricated-409",
                "ledger_watermark": watermark,
                "decision_at": decision_at.isoformat(),
                "ledger_snapshot": ledger_snapshot,
                "decision_xid": int(decision_xid),
                "lines": [{"sku": "sku-1", "qty": 1}],
            }
        )
        + "\n",
        encoding="utf-8",
    )

    result = check_j1_justified_rejections(db_connection, str(event_log))

    assert result.passed is False


def test_j1_rejects_old_watermark_after_large_release(db_connection, tmp_path) -> None:
    reservation_id = str(uuid.uuid4())
    db_connection.execute(
        "INSERT INTO reservations (id, cart_id, state, expires_at, plan_json) "
        "VALUES (%s, 'watermark-release', 'HELD', now() + interval '10 minutes', '{}'::jsonb)",
        (reservation_id,),
    )
    db_connection.execute(
        "INSERT INTO reservation_lines (res_id, sku, node, qty) VALUES (%s, 'sku-1', 'node-a', 8)",
        (reservation_id,),
    )
    db_connection.execute(
        "UPDATE stock SET available = 2, reserved = 8 WHERE sku = 'sku-1' AND node = 'node-a'"
    )
    db_connection.execute(
        "INSERT INTO stock_ledger (sku, node, delta_avail, delta_res, delta_sold, reason, ref_id) "
        "VALUES ('sku-1', 'node-a', -8, 8, 0, 'RESERVE', %s)",
        (reservation_id,),
    )
    old_watermark, old_snapshot, old_xid = db_connection.execute(
        "SELECT MAX(id), pg_current_snapshot()::text, pg_current_xact_id() FROM stock_ledger"
    ).fetchone()
    db_connection.execute("UPDATE reservations SET state = 'RELEASED' WHERE id = %s", (reservation_id,))
    db_connection.execute(
        "UPDATE stock SET available = 10, reserved = 0 WHERE sku = 'sku-1' AND node = 'node-a'"
    )
    db_connection.execute(
        "INSERT INTO stock_ledger (sku, node, delta_avail, delta_res, delta_sold, reason, ref_id) "
        "VALUES ('sku-1', 'node-a', 8, -8, 0, 'RELEASE', %s)",
        (reservation_id,),
    )
    decision_at = db_connection.execute("SELECT now() + interval '1 second'").fetchone()[0]
    event_log = tmp_path / "old-watermark.jsonl"
    event_log.write_text(
        json.dumps(
            {
                "operation": "reserve",
                "status": 409,
                "idempotency_key": "old-watermark-409",
                "ledger_watermark": old_watermark,
                "decision_at": decision_at.isoformat(),
                "ledger_snapshot": old_snapshot,
                "decision_xid": int(old_xid),
                "lines": [{"sku": "sku-1", "qty": 1}],
            }
        )
        + "\n",
        encoding="utf-8",
    )

    result = check_j1_justified_rejections(db_connection, str(event_log))

    assert result.passed is False


def test_j2_has_teeth_for_runtime_error_event(db_connection, tmp_path) -> None:
    event_log = tmp_path / "runtime-error.jsonl"
    event_log.write_text(
        json.dumps({"status": 500, "idempotency_key": "runtime-error", "response": {"error": "boom"}}) + "\n",
        encoding="utf-8",
    )
    result = check_j2_runtime_errors(db_connection, str(event_log))
    assert result.passed is False
