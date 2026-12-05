"""Report offline stock-out fill-rate bounds; fill rate is not a safety invariant."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from harness.generator import build_world
from app.domain.allocator import CartLine, Node, StockSnapshot, plan


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--seed", type=int, default=53000)
    parser.add_argument("--carts", type=int, default=1000)
    parser.add_argument("--sample", type=int, default=100)
    parser.add_argument("--output", type=Path, default=Path("docs/fill_rate.md"))
    args = parser.parse_args()
    world = build_world(args.seed, cart_count=args.carts)
    stocks = [StockSnapshot(row["sku"], row["node"], int(row["initial"]), int(row["safety"])) for row in world["stock"]]
    nodes = [Node(row["node"], float(row["x"]), float(row["y"])) for row in world["nodes"]]
    demand: dict[str, int] = {}
    for cart in world["carts"]:
        for line in cart["lines"]:
            demand[line["sku"]] = demand.get(line["sku"], 0) + int(line["qty"])
    capacity: dict[str, int] = {}
    for row in stocks:
        capacity[row.sku] = capacity.get(row.sku, 0) + row.online_capacity
    demand_units = sum(demand.values())
    sku_upper = sum(min(demand[sku], capacity.get(sku, 0)) for sku in demand)
    remaining = {(row.sku, row.node): row.online_capacity for row in stocks}
    sampled_demand = 0
    sampled_placed = 0
    for cart in world["carts"][: args.sample]:
        lines = [CartLine(str(line["sku"]), int(line["qty"])) for line in cart["lines"]]
        snapshot = [StockSnapshot(sku, node, qty, 0) for (sku, node), qty in remaining.items()]
        selected = plan(lines, snapshot, nodes)
        sampled_demand += sum(line.qty for line in lines)
        if selected is not None:
            sampled_placed += sum(line.qty for line in selected.lines)
            for line in selected.lines:
                remaining[(line.sku, line.node)] -= line.qty
    gap = demand_units - sku_upper
    report = {
        "seed": args.seed,
        "carts": args.carts,
        "demand_units": demand_units,
        "per_sku_capacity_upper_units": sku_upper,
        "capacity_gap_units": gap,
        "capacity_gap_percent": round(100 * gap / max(1, demand_units), 3),
        "sample": args.sample,
        "sample_demand_units": sampled_demand,
        "sample_greedy_exact_placed_units": sampled_placed,
        "note": "fill rate is an availability/quality metric, not a correctness invariant; rejecting every cart can preserve safety while being operationally useless",
    }
    args.output.write_text("# Fill-rate report\n\n```json\n" + json.dumps(report, indent=2, sort_keys=True) + "\n```\n")
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
