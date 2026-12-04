"""Invariant checker v1 for a running PostgreSQL inventory database."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg
from psycopg import Connection


DATABASE_URL = os.getenv(
    "DATABASE_URL", "postgresql://inventory:inventory@localhost:5432/inventory"
)


@dataclass(frozen=True)
class CheckResult:
    name: str
    passed: bool | None
    details: str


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
                       SUM(CASE WHEN r.state IN ('HELD', 'CONFIRMING')
                                THEN rl.qty ELSE 0 END) AS expected_res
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
            SELECT l.ref_id, l.sku, l.node, l.expected_res,
                   COALESCE(g.ledger_res, 0), COALESCE(g.ledger_avail, 0),
                   COALESCE(g.ledger_sold, 0)
            FROM line_totals AS l
            LEFT JOIN ledger_totals AS g
              ON g.ref_id = l.ref_id AND g.sku = l.sku AND g.node = l.node
            WHERE COALESCE(g.ledger_res, 0) <> l.expected_res
               OR COALESCE(g.ledger_avail, 0) <> -l.expected_res
               OR COALESCE(g.ledger_sold, 0) <> 0
            UNION ALL
            SELECT g.ref_id, g.sku, g.node, NULL,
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
            timestamp = event.get("db_ts")
            lines = event.get("lines", [])
            if not timestamp or not lines:
                failures.append((event.get("idempotency_key"), "missing db_ts or lines"))
                continue
            quantities: dict[str, int] = {}
            for line in lines:
                quantities[str(line["sku"])] = quantities.get(str(line["sku"]), 0) + int(line["qty"])
            cursor.execute(
                """
                SELECT s.sku, s.node,
                       s.safety + 0 AS safety,
                       s.initial + COALESCE(SUM(l.delta_avail) FILTER (WHERE l.ts <= %s), 0) AS available_at
                FROM stock AS s
                LEFT JOIN stock_ledger AS l ON l.sku = s.sku AND l.node = s.node
                WHERE s.sku = ANY(%s)
                GROUP BY s.sku, s.node, s.safety, s.initial
                """,
                (timestamp, list(quantities)),
            )
            capacity: dict[str, list[int]] = {}
            for sku, _node, safety, available_at in cursor.fetchall():
                capacity.setdefault(sku, []).append(int(available_at) - int(safety))
            if all(any(cap >= qty for cap in capacity.get(sku, [])) for sku, qty in quantities.items()):
                failures.append((event.get("idempotency_key"), "cart was satisfiable at DB timestamp"))
    return CheckResult("J1 justified rejection", not failures, _details(failures) if failures else f"0 unjustified 409 events; checked {len(rejected)}")


def check_money_invariants(_: Connection) -> CheckResult:
    raise NotImplementedError("money invariants are deferred")


def check_justified_rejections(_: Connection) -> CheckResult:
    raise NotImplementedError("justified-rejection checks are deferred")


def check_no_expired_hold_after_window(_: Connection) -> CheckResult:
    raise NotImplementedError("expired-hold window checks are deferred")


TODO_CHECKS = (
    ("money invariants", check_money_invariants),
    ("justified rejection", check_justified_rejections),
    ("no expired hold after window", check_no_expired_hold_after_window),
)


def run_checks(connection: Connection) -> list[CheckResult]:
    return [
        check_i1_identity(connection),
        check_i2_nonnegative(connection),
        check_i3_ledger_replay(connection),
        check_i4_reserved_lines(connection),
        check_i5_sold_lines(connection),
    ]


def run_all_checks(connection: Connection, event_log: str | None = None) -> list[CheckResult]:
    return run_checks(connection) + [
        check_i6_expired_held(connection),
        check_i7_reservation_ledger(connection),
        check_j1_justified_rejections(connection, event_log),
    ]


def main() -> int:
    try:
        with psycopg.connect(DATABASE_URL) as connection:
            results = run_all_checks(connection)
    except Exception as exc:  # CLI must report a useful failure, not a traceback.
        print(f"FAIL database connection: {exc}")
        return 1

    failed = False
    for result in results:
        label = "PASS" if result.passed is True else "FAIL" if result.passed is False else "SKIPPED_NOT_QUIESCENT"
        print(f"{label} {result.name}: {result.details}")
        failed = failed or result.passed is False
    for name, check in TODO_CHECKS:
        try:
            check(None)  # type: ignore[arg-type]
        except NotImplementedError as exc:
            print(f"NOT IMPLEMENTED {name}: {exc}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
