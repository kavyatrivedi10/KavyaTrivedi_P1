"""Deterministically generate the Phase 1 inventory world and cart workload."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import random
from typing import Any


WAREHOUSE_COUNT = 5
STORE_COUNT = 200
SKU_COUNT = 50
TOTAL_UNITS = 1_200


def _sql_text(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _nodes() -> list[dict[str, Any]]:
    warehouses = [
        {"node": f"W{i:02d}", "kind": "warehouse", "x": float(i * 25), "y": 0.0}
        for i in range(1, WAREHOUSE_COUNT + 1)
    ]
    stores: list[dict[str, Any]] = []
    for i in range(STORE_COUNT):
        row, column = divmod(i, 20)
        stores.append(
            {
                "node": f"S{i + 1:03d}",
                "kind": "store",
                "x": float(column * 5),
                "y": float((row + 1) * 5),
            }
        )
    return warehouses + stores


def build_world(seed: int, cart_count: int = 100) -> dict[str, Any]:
    rng = random.Random(seed)
    nodes = _nodes()
    skus = [f"SKU{i:03d}" for i in range(1, SKU_COUNT + 1)]
    hot_skus = set(skus[:5])

    stock: dict[tuple[str, str], int] = {
        (sku, node["node"]): 0 for node in nodes for sku in skus
    }
    warehouse_keys = [
        key for key in stock if key[1].startswith("W")
    ]
    store_keys = [key for key in stock if key[1].startswith("S")]
    warehouse_weights = [10 if sku in hot_skus else 1 for sku, _ in warehouse_keys]
    store_weights = [6 if sku in hot_skus else 1 for sku, _ in store_keys]
    for _ in range(900):
        stock[rng.choices(warehouse_keys, weights=warehouse_weights, k=1)[0]] += 1
    for _ in range(TOTAL_UNITS - 900):
        stock[rng.choices(store_keys, weights=store_weights, k=1)[0]] += 1

    stock_rows = [
        {
            "sku": sku,
            "node": node,
            "initial": initial,
            "available": initial,
            "reserved": 0,
            "sold": 0,
            "safety": min(initial, 1 if sku in hot_skus else 0),
        }
        for (sku, node), initial in sorted(stock.items())
    ]

    carts: list[dict[str, Any]] = []
    for cart_number in range(1, cart_count + 1):
        line_count = rng.randint(1, 12)
        selected: set[str] = set()
        while len(selected) < line_count:
            if rng.random() < 0.65:
                selected.add(rng.choice(skus[:5]))
            else:
                selected.add(rng.choice(skus[5:]))
        lines = [
            {"sku": sku, "qty": rng.randint(1, 3)}
            for sku in sorted(selected)
        ]
        carts.append({"cart_id": f"cart-{cart_number:04d}", "lines": lines})

    return {
        "seed": seed,
        "nodes": nodes,
        "skus": skus,
        "stock": stock_rows,
        "carts": carts,
    }


def seed_sql(world: dict[str, Any]) -> str:
    lines = [
        "BEGIN;",
        "TRUNCATE saga_events, stock_ledger, idempotency, sagas, orders, "
        "reservation_lines, reservations, stock, nodes RESTART IDENTITY CASCADE;",
    ]
    for node in world["nodes"]:
        lines.append(
            "INSERT INTO nodes (node, kind, x, y) VALUES "
            f"({_sql_text(node['node'])}, {_sql_text(node['kind'])}, "
            f"{node['x']}, {node['y']});"
        )
    for row in world["stock"]:
        lines.append(
            "INSERT INTO stock "
            "(sku, node, initial, available, reserved, sold, safety) VALUES "
            f"({_sql_text(row['sku'])}, {_sql_text(row['node'])}, "
            f"{row['initial']}, {row['available']}, {row['reserved']}, "
            f"{row['sold']}, {row['safety']});"
        )
    lines.extend(["COMMIT;", ""])
    return "\n".join(lines)


def write_outputs(seed: int, sql_path: Path, world_path: Path, cart_count: int) -> None:
    world = build_world(seed, cart_count=cart_count)
    sql_path.parent.mkdir(parents=True, exist_ok=True)
    world_path.parent.mkdir(parents=True, exist_ok=True)
    sql_path.write_text(seed_sql(world), encoding="utf-8")
    world_path.write_text(json.dumps(world, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--sql", type=Path, default=Path("generated/seed.sql"))
    parser.add_argument("--world", type=Path, default=Path("generated/world.json"))
    parser.add_argument("--carts", type=int, default=100)
    args = parser.parse_args()
    write_outputs(args.seed, args.sql, args.world, args.carts)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
