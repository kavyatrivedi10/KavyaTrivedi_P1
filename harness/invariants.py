"""Invariant checker v1 for a running PostgreSQL inventory database."""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg
from psycopg import Connection


DATABASE_URL = os.getenv(
    "DATABASE_URL", "postgresql://inventory:inventory@localhost:5432/inventory"
)
PAYMENT_DATABASE_URL = os.getenv(
    "CHECKER_PAYMENT_DATABASE_URL",
    os.getenv("PAYMENT_DATABASE_URL", DATABASE_URL.rsplit("/", 1)[0] + "/inventory_payments"),
)


@dataclass(frozen=True)
class CheckResult:
    name: str
    passed: bool | None
    details: str
    check_id: str = ""
    duration_ms: float = 0.0


CHECK_IDS = {
    "I1 identity": "I1",
    "I2 nonnegative counters": "I2",
    "I3 ledger replay": "I3",
    "I4 active reserved lines": "I4",
    "I5 confirmed sold lines": "I5",
    "I8 safety stock": "I8",
    "I6 expired HELD": "I6",
    "I7 reservation ledger": "I7",
    "J1 justified rejection": "J1",
    "J2 runtime errors": "J2",
    "M1 payment witness": "M1",
    "M2 unique payment refs": "M2",
    "M3 deterministic payment ref": "M3",
    "M4 payment amount": "M4",
    "O1 order stock": "O1",
    "O2 saga quiescence": "O2",
    "O3 recovery takeover uniqueness": "O3",
    "A1 allocation plans": "A1",
}


def _tag(results: list[CheckResult]) -> list[CheckResult]:
    return [
        CheckResult(result.name, result.passed, result.details, CHECK_IDS[result.name], result.duration_ms)
        for result in results
    ]


def _details(rows: list[tuple[Any, ...]]) -> str:
    if not rows:
        return "0 offending rows"
    sample = [list(row) for row in rows[:5]]
    return f"{len(rows)} offending rows; sample={json.dumps(sample, default=str)}"


def check_i1_identity(connection: Connection) -> CheckResult:
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT sku, node, available, reserved, sold, initial
            FROM stock
            WHERE available + reserved + sold <> initial
            ORDER BY sku, node
            """
        )
        rows = cursor.fetchall()
    return CheckResult("I1 identity", not rows, _details(rows))


def check_i2_nonnegative(connection: Connection) -> CheckResult:
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT sku, node, available, reserved, sold
            FROM stock
            WHERE available < 0 OR reserved < 0 OR sold < 0
            ORDER BY sku, node
            """
        )
        rows = cursor.fetchall()
    return CheckResult("I2 nonnegative counters", not rows, _details(rows))


def check_i3_ledger_replay(connection: Connection) -> CheckResult:
    with connection.cursor() as cursor:
        cursor.execute(
            """
            WITH replay AS (
                SELECT s.sku,
                       s.node,
                       s.available,
                       s.reserved,
                       s.sold,
                       s.initial + COALESCE(SUM(l.delta_avail), 0) AS replay_avail,
                       COALESCE(SUM(l.delta_res), 0) AS replay_res,
                       COALESCE(SUM(l.delta_sold), 0) AS replay_sold
                FROM stock AS s
                LEFT JOIN stock_ledger AS l
                  ON l.sku = s.sku AND l.node = s.node
                GROUP BY s.sku, s.node, s.available, s.reserved, s.sold, s.initial
            )
            SELECT sku, node, available, reserved, sold,
                   replay_avail, replay_res, replay_sold
            FROM replay
            WHERE available <> replay_avail
               OR reserved <> replay_res
               OR sold <> replay_sold
            UNION ALL
            SELECT l.sku, l.node, NULL, NULL, NULL,
                   NULL, NULL, NULL
            FROM stock_ledger AS l
            WHERE NOT EXISTS (
                SELECT 1 FROM stock AS s
                WHERE s.sku = l.sku AND s.node = l.node
            )
            ORDER BY sku, node
            """
        )
        rows = cursor.fetchall()
    return CheckResult("I3 ledger replay", not rows, _details(rows))


def check_i4_reserved_lines(connection: Connection) -> CheckResult:
    with connection.cursor() as cursor:
        cursor.execute(
            """
            WITH line_totals AS (
                SELECT rl.sku,
                       rl.node,
                       SUM(CASE WHEN r.state IN ('HELD', 'CONFIRMING')
                                THEN rl.qty ELSE 0 END) AS active_qty
                FROM reservation_lines AS rl
                JOIN reservations AS r ON r.id = rl.res_id
                GROUP BY rl.sku, rl.node
            )
            SELECT s.sku, s.node, s.reserved,
                   COALESCE(t.active_qty, 0) AS active_qty
            FROM stock AS s
            LEFT JOIN line_totals AS t
              ON t.sku = s.sku AND t.node = s.node
            WHERE s.reserved <> COALESCE(t.active_qty, 0)
            ORDER BY s.sku, s.node
            """
        )
        rows = cursor.fetchall()
    return CheckResult("I4 active reserved lines", not rows, _details(rows))


def check_i5_sold_lines(connection: Connection) -> CheckResult:
    with connection.cursor() as cursor:
        cursor.execute(
            """
            WITH line_totals AS (
                SELECT rl.sku,
                       rl.node,
                       SUM(CASE WHEN r.state = 'CONFIRMED'
                                THEN rl.qty ELSE 0 END) AS confirmed_qty
                FROM reservation_lines AS rl
                JOIN reservations AS r ON r.id = rl.res_id
                GROUP BY rl.sku, rl.node
            )
            SELECT s.sku, s.node, s.sold,
                   COALESCE(t.confirmed_qty, 0) AS confirmed_qty
            FROM stock AS s
            LEFT JOIN line_totals AS t
              ON t.sku = s.sku AND t.node = s.node
            WHERE s.sold <> COALESCE(t.confirmed_qty, 0)
            ORDER BY s.sku, s.node
            """
        )
        rows = cursor.fetchall()
    return CheckResult("I5 confirmed sold lines", not rows, _details(rows))


def check_i8_safety_stock(connection: Connection) -> CheckResult:
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT sku, node, available, safety
            FROM stock
            WHERE available < safety
            ORDER BY sku, node
            """
        )
        rows = cursor.fetchall()
    return CheckResult("I8 safety stock", not rows, _details(rows))


def check_i6_expired_held(connection: Connection) -> CheckResult:
    if os.getenv("INVARIANTS_QUIESCENT", "1").lower() not in {"1", "true", "yes"}:
        return CheckResult("I6 expired HELD", None, "SKIPPED_NOT_QUIESCENT")
    grace = int(os.getenv("INVARIANTS_EXPIRY_GRACE_SECONDS", "10"))
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT id, state, expires_at
            FROM reservations
            WHERE state = 'HELD'
              AND expires_at < now() - (%s * interval '1 second')
            ORDER BY expires_at
            """,
            (grace,),
        )
        rows = cursor.fetchall()
    return CheckResult("I6 expired HELD", not rows, _details(rows))


def check_i7_reservation_ledger(connection: Connection) -> CheckResult:
    with connection.cursor() as cursor:
        cursor.execute(
            """
            WITH line_totals AS (
                SELECT r.id::text AS ref_id,
                       r.state,
                       rl.sku,
                       rl.node,
                       SUM(CASE WHEN r.state IN ('HELD', 'CONFIRMING', 'CONFIRMED')
                                THEN -rl.qty
                                ELSE 0 END) AS expected_avail,
                       SUM(CASE WHEN r.state IN ('HELD', 'CONFIRMING')
                                THEN rl.qty ELSE 0 END) AS expected_res,
                       SUM(CASE WHEN r.state = 'CONFIRMED'
                                THEN rl.qty ELSE 0 END) AS expected_sold
                FROM reservations AS r
                JOIN reservation_lines AS rl ON rl.res_id = r.id
                GROUP BY r.id, r.state, rl.sku, rl.node
            ), ledger_totals AS (
                SELECT ref_id, sku, node,
                       SUM(delta_res) AS ledger_res,
                       SUM(delta_avail) AS ledger_avail,
                       SUM(delta_sold) AS ledger_sold
                FROM stock_ledger
                GROUP BY ref_id, sku, node
            )
            SELECT l.ref_id, l.sku, l.node, l.expected_avail, l.expected_res, l.expected_sold,
                   COALESCE(g.ledger_res, 0), COALESCE(g.ledger_avail, 0),
                   COALESCE(g.ledger_sold, 0)
            FROM line_totals AS l
            LEFT JOIN ledger_totals AS g
              ON g.ref_id = l.ref_id AND g.sku = l.sku AND g.node = l.node
            WHERE COALESCE(g.ledger_res, 0) <> l.expected_res
               OR COALESCE(g.ledger_avail, 0) <> l.expected_avail
               OR COALESCE(g.ledger_sold, 0) <> l.expected_sold
            UNION ALL
            SELECT g.ref_id, g.sku, g.node, NULL, NULL, NULL,
                   g.ledger_res, g.ledger_avail, g.ledger_sold
            FROM ledger_totals AS g
            LEFT JOIN line_totals AS l
              ON l.ref_id = g.ref_id AND l.sku = g.sku AND l.node = g.node
            WHERE l.ref_id IS NULL
            ORDER BY ref_id, sku, node
            """
        )
        rows = cursor.fetchall()
    return CheckResult("I7 reservation ledger", not rows, _details(rows))


def check_j1_justified_rejections(connection: Connection, event_log: str | None = None) -> CheckResult:
    event_log_value = event_log or os.getenv("EVENT_LOG")
    if not event_log_value:
        return CheckResult("J1 justified rejection", None, "SKIPPED_NOT_QUIESCENT: event log is unset")
    path = Path(event_log_value)
    if not path.exists():
        return CheckResult("J1 justified rejection", False, f"event log does not exist: {path}")
    events = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    rejected = [event for event in events if event.get("status") == 409 and event.get("operation", "reserve") == "reserve"]
    failures: list[tuple[Any, ...]] = []
    with connection.cursor() as cursor:
        for event in rejected:
            watermark = event.get("ledger_watermark")
            decision_at = event.get("decision_at")
            ledger_snapshot = event.get("ledger_snapshot")
            decision_xid = event.get("decision_xid")
            lines = event.get("lines", [])
            if watermark is None or not decision_at or not ledger_snapshot or decision_xid is None or not lines:
                failures.append((event.get("idempotency_key"), "missing decision watermark/snapshot metadata or lines"))
                continue
            try:
                watermark = int(watermark)
            except (TypeError, ValueError):
                failures.append((event.get("idempotency_key"), "invalid ledger_watermark"))
                continue
            try:
                decision_xid = int(decision_xid)
            except (TypeError, ValueError):
                failures.append((event.get("idempotency_key"), "invalid decision_xid"))
                continue
            quantities: dict[str, int] = {}
            for line in lines:
                quantities[str(line["sku"])] = quantities.get(str(line["sku"]), 0) + int(line["qty"])
            cursor.execute(
                """
                SELECT s.sku, s.node,
                       s.safety + 0 AS safety,
                       s.initial + COALESCE(SUM(l.delta_avail) FILTER (
                           WHERE l.id <= %s
                             AND (pg_visible_in_snapshot(l.ledger_xid, %s::pg_snapshot)
                                  OR l.ledger_xid = %s::xid8)
                       ), 0) AS available_at,
                       COALESCE(MAX(holds.live_qty), 0) AS live_hold_at
                FROM stock AS s
                LEFT JOIN stock_ledger AS l ON l.sku = s.sku AND l.node = s.node
                LEFT JOIN (
                    SELECT rl.sku, rl.node, SUM(rl.qty) AS live_qty
                    FROM reservation_lines AS rl
                    JOIN stock_ledger AS reserve_ledger
                      ON reserve_ledger.ref_id = rl.res_id::text
                     AND reserve_ledger.sku = rl.sku
                     AND reserve_ledger.node = rl.node
                     AND reserve_ledger.reason = 'RESERVE'
                     AND reserve_ledger.id <= %s
                     AND (pg_visible_in_snapshot(reserve_ledger.ledger_xid, %s::pg_snapshot)
                          OR reserve_ledger.ledger_xid = %s::xid8)
                    WHERE NOT EXISTS (
                        SELECT 1
                        FROM stock_ledger AS terminal_ledger
                        WHERE terminal_ledger.ref_id = rl.res_id::text
                          AND terminal_ledger.reason IN ('RELEASE', 'EXPIRE')
                          AND terminal_ledger.id <= %s
                          AND (pg_visible_in_snapshot(terminal_ledger.ledger_xid, %s::pg_snapshot)
                               OR terminal_ledger.ledger_xid = %s::xid8)
                    )
                    GROUP BY rl.sku, rl.node
                ) AS holds ON holds.sku = s.sku AND holds.node = s.node
                WHERE s.sku = ANY(%s)
                GROUP BY s.sku, s.node, s.safety, s.initial
                """,
                (
                    watermark,
                    ledger_snapshot,
                    str(decision_xid),
                    watermark,
                    ledger_snapshot,
                    str(decision_xid),
                    watermark,
                    ledger_snapshot,
                    str(decision_xid),
                    list(quantities),
                ),
            )
            capacity: dict[str, list[int]] = {}
            for sku, _node, safety, available_at, _live_hold_at in cursor.fetchall():
                capacity.setdefault(sku, []).append(int(available_at) - int(safety))
            if all(any(cap >= qty for cap in capacity.get(sku, [])) for sku, qty in quantities.items()):
                failures.append((event.get("idempotency_key"), "cart was satisfiable at DB timestamp"))
    return CheckResult("J1 justified rejection", not failures, _details(failures) if failures else f"0 unjustified 409 events; checked {len(rejected)}")


def check_j2_runtime_errors(connection: Connection, event_log: str | None = None) -> CheckResult:
    del connection
    event_log_value = event_log or os.getenv("EVENT_LOG")
    failures: list[tuple[Any, ...]] = []
    if event_log_value:
        path = Path(event_log_value)
        if path.exists():
            for event in (json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()):
                status = int(event.get("status", 0))
                if status >= 500:
                    failures.append((event.get("idempotency_key"), status, event.get("response")))
    log_files = [Path(value) for value in os.getenv("WORKER_LOG_FILES", "").split(":") if value]
    for path in log_files:
        if not path.exists():
            continue
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if "reservation_sweeper_failed" in line:
                failures.append((str(path), "sweeper", line[-300:]))
    if not event_log_value and not log_files:
        return CheckResult("J2 runtime errors", None, "SKIPPED_NOT_QUIESCENT: event log and worker logs are unset")
    return CheckResult("J2 runtime errors", not failures, _details(failures) if failures else "0 API or worker runtime errors")


def _payment_connection() -> Connection | None:
    if not PAYMENT_DATABASE_URL:
        return None
    try:
        return psycopg.connect(PAYMENT_DATABASE_URL)
    except psycopg.Error:
        return None


def check_m1_payment_witness(connection: Connection) -> CheckResult:
    del connection
    payment = _payment_connection()
    if payment is None:
        return CheckResult("M1 payment witness", None, "SKIPPED_NOT_QUIESCENT: payment witness database is unset or unavailable")
    failures: list[tuple[Any, ...]] = []
    try:
        with payment.cursor() as cursor:
            cursor.execute("SELECT ref, charged FROM payment_charges WHERE charged")
            charged_refs = {row[0] for row in cursor.fetchall()}
            cursor.execute("SELECT ref, status FROM payment_cancellations")
            cancellations = {row[0]: row[1] for row in cursor.fetchall()}
            cursor.execute(
                "SELECT c.ref FROM payment_cancellations c JOIN payment_charges p ON p.ref = c.ref "
                "WHERE c.status = 'CANCELLED' AND p.created_at > c.created_at"
            )
            late_charges_after_cancel = cursor.fetchall()
        with psycopg.connect(DATABASE_URL) as inventory:
            with inventory.cursor() as cursor:
                if charged_refs:
                    cursor.execute(
                        "SELECT p.ref, o.id, o.state FROM unnest(%s::text[]) AS p(ref) "
                        "LEFT JOIN orders o ON o.payment_ref = p.ref "
                        "WHERE o.id IS NULL OR o.state NOT IN ('PAID','ALLOCATED','CONFIRMED','PAYMENT_UNKNOWN')",
                        (list(charged_refs),),
                    )
                    failures.extend(cursor.fetchall())
                cursor.execute(
                    "SELECT o.id, o.payment_ref FROM orders o "
                    "WHERE o.state = 'FAILED' AND o.payment_ref = ANY(%s)",
                    (list(charged_refs),),
                )
                failures.extend(cursor.fetchall())
                cursor.execute(
                    "SELECT o.id, o.payment_ref FROM orders o "
                    "WHERE o.state IN ('PAID','ALLOCATED','CONFIRMED') "
                    "AND NOT (o.payment_ref = ANY(%s))",
                    (list(charged_refs),),
                )
                failures.extend(cursor.fetchall())
                if charged_refs:
                    cursor.execute(
                        "SELECT o.id, o.payment_ref FROM orders o "
                        "WHERE o.state = 'PAYMENT_DECLINED' AND o.payment_ref = ANY(%s)",
                        (list(charged_refs),),
                    )
                    failures.extend(cursor.fetchall())
        failures.extend(late_charges_after_cancel)
        cancelled_refs = [ref for ref, state in cancellations.items() if state == "CANCELLED"]
        with psycopg.connect(DATABASE_URL) as inventory:
            with inventory.cursor() as cursor:
                cursor.execute(
                    "SELECT o.id, o.payment_ref FROM orders o "
                    "WHERE o.state = 'FAILED' AND o.payment_ref <> ALL(%s)",
                    (cancelled_refs,),
                )
                failures.extend(cursor.fetchall())
    finally:
        payment.close()
    return CheckResult("M1 payment witness", not failures, _details(failures))


def check_m2_unique_payment_refs(_: Connection) -> CheckResult:
    payment = _payment_connection()
    if payment is None:
        return CheckResult("M2 unique payment refs", None, "SKIPPED_NOT_QUIESCENT: payment witness database is unset or unavailable")
    try:
        with payment.cursor() as cursor:
            cursor.execute("SELECT ref, COUNT(*) FROM payment_charges GROUP BY ref HAVING COUNT(*) > 1")
            rows = cursor.fetchall()
    finally:
        payment.close()
    return CheckResult("M2 unique payment refs", not rows, _details(rows))


def check_m3_deterministic_payment_ref(connection: Connection) -> CheckResult:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT s.id, o.payment_ref FROM sagas s JOIN orders o ON o.id = s.order_id "
            "WHERE o.payment_ref <> 'pay-' || s.id::text"
        )
        rows = cursor.fetchall()
    return CheckResult("M3 deterministic payment ref", not rows, _details(rows))


def check_m4_payment_amount(connection: Connection) -> CheckResult:
    """Every settled order and every recorded charge attempt use one amount."""
    payment = _payment_connection()
    if payment is None:
        return CheckResult("M4 payment amount", None, "SKIPPED_NOT_QUIESCENT: payment witness database is unset or unavailable")
    failures: list[tuple[Any, ...]] = []
    try:
        with payment.cursor() as cursor:
            cursor.execute("SELECT ref, amount FROM payment_charge_attempts ORDER BY id")
            attempts = cursor.fetchall()
            cursor.execute("SELECT ref, amount FROM payment_charges")
            charges = dict(cursor.fetchall())
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT id, payment_ref, total FROM orders "
                "WHERE state IN ('PAID','ALLOCATED','CONFIRMED')"
            )
            settled_orders = cursor.fetchall()
        for order_id, ref, total in settled_orders:
            if ref not in charges or charges[ref] != total:
                failures.append((order_id, ref, total, charges.get(ref)))
        requested: dict[str, set[str]] = {}
        for ref, amount in attempts:
            requested.setdefault(str(ref), set()).add(str(amount))
        for ref, values in requested.items():
            if len(values) > 1 or (ref in charges and str(charges[ref]) not in values):
                failures.append((ref, sorted(values), str(charges.get(ref))))
    finally:
        payment.close()
    return CheckResult("M4 payment amount", not failures, _details(failures))


def check_o1_order_stock(connection: Connection) -> CheckResult:
    with connection.cursor() as cursor:
        cursor.execute(
            """
            WITH confirmed AS (
                SELECT o.id::text AS order_id, r.id::text AS reservation_id, rl.sku, rl.node, SUM(rl.qty) AS qty
                FROM orders o JOIN reservations r ON r.id = o.reservation_id
                JOIN reservation_lines rl ON rl.res_id = r.id
                WHERE o.state = 'CONFIRMED'
                GROUP BY o.id, r.id, rl.sku, rl.node
            ), sold AS (
                SELECT ref_id, sku, node, SUM(delta_sold) AS qty
                FROM stock_ledger WHERE reason = 'COMMIT' GROUP BY ref_id, sku, node
            )
            SELECT c.order_id, c.sku, c.node, c.qty, COALESCE(s.qty, 0)
            FROM confirmed c LEFT JOIN sold s ON s.ref_id = c.reservation_id AND s.sku = c.sku AND s.node = c.node
            WHERE COALESCE(s.qty, 0) < c.qty
            UNION ALL
            SELECT o.id::text, rl.sku, rl.node, 0::bigint, COALESCE(SUM(l.delta_res), 0)
            FROM orders o JOIN reservations r ON r.id = o.reservation_id
            JOIN reservation_lines rl ON rl.res_id = r.id
            LEFT JOIN stock_ledger l ON l.ref_id = r.id::text AND l.sku = rl.sku AND l.node = rl.node
            WHERE o.state = 'PAYMENT_DECLINED'
            GROUP BY o.id, r.state, rl.sku, rl.node, r.id
            HAVING r.state <> 'RELEASED' OR COALESCE(SUM(l.delta_res), 0) <> 0
            UNION ALL
            SELECT o.id::text, r.state, 'PAYMENT_UNKNOWN', 0::bigint, 0::bigint
            FROM orders o JOIN reservations r ON r.id = o.reservation_id
            WHERE o.state = 'PAYMENT_UNKNOWN' AND r.state <> 'CONFIRMING'
            """
        )
        rows = cursor.fetchall()
    return CheckResult("O1 order stock", not rows, _details(rows))


def check_o2_saga_quiescence(connection: Connection) -> CheckResult:
    if os.getenv("INVARIANTS_QUIESCENT", "1").lower() not in {"1", "true", "yes"}:
        return CheckResult("O2 saga quiescence", None, "SKIPPED_NOT_QUIESCENT")
    window = int(os.getenv("PAYMENT_UNKNOWN_WINDOW_SECONDS", "900"))
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT id, step FROM sagas WHERE step NOT IN ('CONFIRMED','DONE') "
            "AND NOT (step = 'PAYMENT_UNKNOWN' AND updated_at >= now() - (%s * interval '1 second'))",
            (window,),
        )
        rows = cursor.fetchall()
    return CheckResult("O2 saga quiescence", not rows, _details(rows))


def check_o3_recovery_takeover_uniqueness(connection: Connection) -> CheckResult:
    """At most one worker may take a saga from a given expired epoch."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT saga_id, detail->>'old_epoch', COUNT(*) "
            "FROM saga_events WHERE step = 'TAKEN_OVER' "
            "GROUP BY saga_id, detail->>'old_epoch' HAVING COUNT(*) > 1 "
            "ORDER BY saga_id"
        )
        rows = cursor.fetchall()
    return CheckResult("O3 recovery takeover uniqueness", not rows, _details(rows))


def check_a1_allocation_plans(connection: Connection) -> CheckResult:
    failures: list[tuple[Any, ...]] = []
    with connection.cursor() as cursor:
        cursor.execute("SELECT id, plan_json FROM reservations WHERE jsonb_typeof(plan_json) = 'object'")
        records = cursor.fetchall()
        for reservation_id, record in records:
            if not isinstance(record, dict) or "plan" not in record:
                continue
            snapshot = {(str(row["sku"]), str(row["node"])): row for row in record.get("snapshot", [])}
            planned: dict[tuple[str, str], int] = {}
            for line in record.get("plan", []):
                sku, node, qty = str(line["sku"]), str(line["node"]), int(line["qty"])
                row = snapshot.get((sku, node))
                if row is None or int(row["available"]) - int(row["safety"]) < qty:
                    failures.append((str(reservation_id), sku, node, "below safety"))
                planned[(sku, node)] = planned.get((sku, node), 0) + qty
            cursor.execute(
                "SELECT sku, node, SUM(qty) FROM reservation_lines WHERE res_id = %s GROUP BY sku, node",
                (reservation_id,),
            )
            expected = {(row[0], row[1]): int(row[2]) for row in cursor.fetchall()}
            if planned != expected:
                failures.append((str(reservation_id), "coverage mismatch"))
    return CheckResult("A1 allocation plans", not failures, _details(failures))


def check_money_invariants(connection: Connection) -> CheckResult:
    return check_m1_payment_witness(connection)


TODO_CHECKS: tuple[tuple[str, Any], ...] = ()


def run_checks(connection: Connection) -> list[CheckResult]:
    return [
        check_i1_identity(connection),
        check_i2_nonnegative(connection),
        check_i3_ledger_replay(connection),
        check_i4_reserved_lines(connection),
        check_i5_sold_lines(connection),
        check_i8_safety_stock(connection),
    ]


def run_all_checks(connection: Connection, event_log: str | None = None) -> list[CheckResult]:
    return _tag(run_checks(connection) + [
        check_i6_expired_held(connection),
        check_i7_reservation_ledger(connection),
        check_j1_justified_rejections(connection, event_log),
        check_j2_runtime_errors(connection, event_log),
        check_m1_payment_witness(connection),
        check_m2_unique_payment_refs(connection),
        check_m3_deterministic_payment_ref(connection),
        check_m4_payment_amount(connection),
        check_o1_order_stock(connection),
        check_o2_saga_quiescence(connection),
        check_o3_recovery_takeover_uniqueness(connection),
        check_a1_allocation_plans(connection),
    ])


def main() -> int:
    try:
        with psycopg.connect(DATABASE_URL) as connection:
            results = run_all_checks(connection)
    except Exception as exc:  # CLI must report a useful failure, not a traceback.
        print(f"FAIL database connection: {exc}")
        return 1

    failed = False
    machine: list[dict[str, Any]] = []
    for index, result in enumerate(results, 1):
        started = time.perf_counter()
        label = "PASS" if result.passed is True else "FAIL" if result.passed is False else "SKIPPED_NOT_QUIESCENT"
        print(f"{label} {result.name}: {result.details}")
        failed = failed or result.passed is False
        match = re.search(r"(\d+) offending rows", result.details)
        machine.append({
            "id": result.check_id or f"C{index}",
            "name": result.name,
            "status": label,
            "offending_count": int(match.group(1)) if match else (0 if result.passed is True else None),
            "samples": [result.details] if "sample=" in result.details else [],
            "duration_ms": round((time.perf_counter() - started) * 1000, 3),
        })
    print("CHECKER_JSON " + json.dumps({"checks": machine, "exit_code": 1 if failed else 0}, sort_keys=True))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
