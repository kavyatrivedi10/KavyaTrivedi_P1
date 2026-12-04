"""Invariant checker v1 for a running PostgreSQL inventory database."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any

import psycopg
from psycopg import Connection


DATABASE_URL = os.getenv(
    "DATABASE_URL", "postgresql://inventory:inventory@localhost:5432/inventory"
)


@dataclass(frozen=True)
class CheckResult:
    name: str
    passed: bool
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


def main() -> int:
    try:
        with psycopg.connect(DATABASE_URL) as connection:
            results = run_checks(connection)
    except Exception as exc:  # CLI must report a useful failure, not a traceback.
        print(f"FAIL database connection: {exc}")
        return 1

    failed = False
    for result in results:
        label = "PASS" if result.passed else "FAIL"
        print(f"{label} {result.name}: {result.details}")
        failed = failed or not result.passed
    for name, check in TODO_CHECKS:
        try:
            check(None)  # type: ignore[arg-type]
        except NotImplementedError as exc:
            print(f"NOT IMPLEMENTED {name}: {exc}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
