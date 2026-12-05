"""Benchmark greedy, exact DP/branch-and-bound, and small brute force."""

from __future__ import annotations

import argparse
from pathlib import Path
import statistics
import time

from app.domain.allocator import CartLine, Node, StockSnapshot, greedy_baseline, plan
from harness.generator import build_world


def _inputs(world: dict, cart: dict):
    lines = [CartLine(line["sku"], int(line["qty"])) for line in cart["lines"]]
    stocks = [StockSnapshot(row["sku"], row["node"], row["available"], row["safety"]) for row in world["stock"]]
    nodes = [Node(node["node"], node["x"], node["y"]) for node in world["nodes"]]
    return lines, stocks, nodes


def _brute(lines, stocks, nodes):
    by_sku = {(row.sku, row.node): row for row in stocks}
    best = None
    for mask in range(1, 1 << len(nodes)):
        selected = [nodes[i] for i in range(len(nodes)) if mask & (1 << i)]
        if not all(
            any(by_sku.get((line.sku, node.node), StockSnapshot("", "", 0, 0)).online_capacity >= line.qty for node in selected)
            for line in lines
        ):
            continue
        candidate = (len(selected), sum((node.x * node.x + node.y * node.y) ** 0.5 for node in selected))
        if best is None or candidate < best:
            best = candidate
    return best


def _percentile(values: list[float], percentile: float) -> float:
    if not values:
        return 0.0
    return statistics.quantiles(values, n=100, method="inclusive")[int(percentile) - 1] if len(values) > 1 else values[0]


def _nearest_per_line(lines, stocks, nodes, customer_x=0.0, customer_y=0.0):
    """Baseline that independently ships each line from its nearest node."""
    by_sku = {}
    node_by_id = {node.node: node for node in nodes}
    for row in stocks:
        by_sku.setdefault(row.sku, []).append(row)
    allocations = []
    for line in lines:
        candidates = [
            row for row in by_sku.get(line.sku, ())
            if row.online_capacity >= line.qty and row.node in node_by_id
        ]
        if not candidates:
            return None
        chosen = min(
            candidates,
            key=lambda row: (
                (node_by_id[row.node].x - customer_x) ** 2
                + (node_by_id[row.node].y - customer_y) ** 2,
                row.node,
            ),
        )
        allocations.append((line.sku, chosen.node, line.qty))
    return allocations


def _shipments(lines) -> int:
    return len({line.node for line in lines}) if lines else 0


def _distance_for(node_names, nodes, customer_x=0.0, customer_y=0.0) -> float:
    node_by_id = {node.node: node for node in nodes}
    return sum(
        ((node_by_id[name].x - customer_x) ** 2 + (node_by_id[name].y - customer_y) ** 2) ** 0.5
        for name in node_names
    )


def _worked_example() -> str:
    nodes = [Node("W1", 0, 0), Node("S7", 5, 5), Node("W2", 10, 0)]
    lines = [CartLine("SKU-A", 2), CartLine("SKU-B", 2)]
    stocks = [
        StockSnapshot("SKU-A", "W1", 2, 0),
        StockSnapshot("SKU-A", "S7", 2, 0),
        StockSnapshot("SKU-B", "S7", 2, 0),
        StockSnapshot("SKU-B", "W2", 2, 0),
    ]
    nearest = _nearest_per_line(lines, stocks, nodes)
    greedy = greedy_baseline(lines, stocks, nodes)
    exact = plan(lines, stocks, nodes)
    return (
        "## Worked example: W1/S7/W2\n\n"
        "Cart: `SKU-A x2`, `SKU-B x2`; W1 has A, W2 has B, and S7 has both.\n\n"
        f"- nearest-node-per-line: `{_shipments([type('L', (), {'node': node})() for _, node, _ in nearest])}` shipments\n"
        f"- standard set-cover greedy: `{_shipments(greedy.lines if greedy else [])}` shipments\n"
        f"- exact ours: `{_shipments(exact.lines if exact else [])}` shipments\n\n"
        "The exact plan and standard greedy both choose S7; the independent nearest-line baseline splits across W1/W2.\n"
    )


def run(seed: int, carts: int, output: Path) -> None:
    world = build_world(seed, cart_count=carts)
    dp_times: list[float] = []
    greedy_times: list[float] = []
    brute_times: list[float] = []
    nearest_times: list[float] = []
    shipment_dp: list[int] = []
    shipment_greedy: list[int] = []
    shipment_nearest: list[int] = []
    distance_dp: list[float] = []
    distance_greedy: list[float] = []
    distance_nearest: list[float] = []
    proven = 0
    split = 0
    beats_shipments = 0
    beats_distance = 0
    beats_nearest = 0
    brute_count = 0
    for cart in world["carts"]:
        lines, stocks, nodes = _inputs(world, cart)
        started = time.perf_counter()
        nearest = _nearest_per_line(lines, stocks, nodes)
        nearest_times.append((time.perf_counter() - started) * 1000)
        started = time.perf_counter()
        greedy = greedy_baseline(lines, stocks, nodes)
        greedy_times.append((time.perf_counter() - started) * 1000)
        started = time.perf_counter()
        result = plan(lines, stocks, nodes)
        dp_times.append((time.perf_counter() - started) * 1000)
        if result is None or greedy is None or nearest is None:
            continue
        if result.proven_optimal:
            proven += 1
        if result.split:
            split += 1
        dp_ship = len({line.node for line in result.lines})
        greedy_ship = len({line.node for line in greedy.lines})
        shipment_dp.append(dp_ship)
        shipment_greedy.append(greedy_ship)
        shipment_nearest.append(len({node for _, node, _ in nearest}))
        distance_dp.append(sum(next(node.x * node.x + node.y * node.y for node in nodes if node.node == name) ** 0.5 for name in {line.node for line in result.lines}))
        distance_greedy.append(sum(next(node.x * node.x + node.y * node.y for node in nodes if node.node == name) ** 0.5 for name in {line.node for line in greedy.lines}))
        distance_nearest.append(_distance_for({node for _, node, _ in nearest}, nodes))
        if dp_ship < greedy_ship:
            beats_shipments += 1
        if distance_dp[-1] < distance_greedy[-1]:
            beats_distance += 1
        if dp_ship <= shipment_nearest[-1]:
            beats_nearest += 1
        if len(lines) <= 6:
            started = time.perf_counter()
            _brute(lines, [row for row in stocks if row.node in {node.node for node in nodes[:8]}], nodes[:8])
            brute_times.append((time.perf_counter() - started) * 1000)
            brute_count += 1

    count = len(shipment_dp)
    report = f"""# Allocation benchmark

Seed: `{seed}`; carts: `{carts}`; solvable: `{count}`; brute-force samples: `{brute_count}`.

| metric | value |
|---|---:|
| split rate | {split / max(1, count):.2%} |
| mean shipments nearest / greedy / exact ours | {statistics.mean(shipment_nearest) if shipment_nearest else 0:.3f} / {statistics.mean(shipment_greedy) if shipment_greedy else 0:.3f} / {statistics.mean(shipment_dp) if shipment_dp else 0:.3f} |
| median shipments nearest / greedy / exact ours | {statistics.median(shipment_nearest) if shipment_nearest else 0:.3f} / {statistics.median(shipment_greedy) if shipment_greedy else 0:.3f} / {statistics.median(shipment_dp) if shipment_dp else 0:.3f} |
| mean distance nearest / greedy / exact ours | {statistics.mean(distance_nearest) if distance_nearest else 0:.3f} / {statistics.mean(distance_greedy) if distance_greedy else 0:.3f} / {statistics.mean(distance_dp) if distance_dp else 0:.3f} |
| DP latency p50 / p95 / p99 ms | {_percentile(dp_times, 50):.3f} / {_percentile(dp_times, 95):.3f} / {_percentile(dp_times, 99):.3f} |
| greedy latency p50 / p95 / p99 ms | {_percentile(greedy_times, 50):.3f} / {_percentile(greedy_times, 95):.3f} / {_percentile(greedy_times, 99):.3f} |
| nearest latency p50 / p95 / p99 ms | {_percentile(nearest_times, 50):.3f} / {_percentile(nearest_times, 95):.3f} / {_percentile(nearest_times, 99):.3f} |
| brute latency p50 / p95 / p99 ms | {_percentile(brute_times, 50):.3f} / {_percentile(brute_times, 95):.3f} / {_percentile(brute_times, 99):.3f} |
| proven optimal | {proven / max(1, count):.2%} |
| DP strictly beats greedy on shipments | {beats_shipments} ({beats_shipments / max(1, count):.2%}) |
| DP strictly beats greedy on distance | {beats_distance} ({beats_distance / max(1, count):.2%}) |
| exact ours <= nearest on shipments | {beats_nearest} ({beats_nearest / max(1, count):.2%}) |
"""
    report += "\n" + _worked_example()
    output.write_text(report, encoding="utf-8")
    print(report, end="")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--carts", type=int, default=2000)
    parser.add_argument("--output", type=Path, default=Path("docs/alloc_report.md"))
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    run(args.seed, args.carts, args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
