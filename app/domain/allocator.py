"""Pure deterministic allocation planning.

The allocator never performs I/O and never reads a clock.  Database rows are
converted to immutable snapshots at the API boundary, then this module can be
tested independently from PostgreSQL.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Iterable, Mapping, Sequence


@dataclass(frozen=True)
class CartLine:
    sku: str
    qty: int


@dataclass(frozen=True)
class StockSnapshot:
    sku: str
    node: str
    available: int
    safety: int

    @property
    def online_capacity(self) -> int:
        return max(0, self.available - self.safety)


@dataclass(frozen=True)
class Node:
    node: str
    x: float
    y: float


@dataclass(frozen=True)
class PlanLine:
    sku: str
    node: str
    qty: int


@dataclass(frozen=True)
class Explanation:
    chosen_plan: tuple[dict[str, object], ...]
    rejected_alternatives: tuple[str, ...]
    optimality_certificate: str

    def as_json(self) -> dict[str, object]:
        return {
            "chosen_plan": [dict(item) for item in self.chosen_plan],
            "rejected_alternatives": list(self.rejected_alternatives),
            "optimality_certificate": self.optimality_certificate,
        }


@dataclass(frozen=True)
class Plan:
    lines: tuple[PlanLine, ...]
    explanation: Explanation
    split: bool = False
    proven_optimal: bool = True

    def as_json(self) -> list[dict[str, object]]:
        """Return the stable Phase 2 response shape."""

        return [
            {"sku": line.sku, "node": line.node, "qty": line.qty}
            for line in self.lines
        ]

    def as_record(self, snapshot: Sequence[StockSnapshot] = ()) -> dict[str, object]:
        capacities = [
            {
                "sku": row.sku,
                "node": row.node,
                "available": row.available,
                "safety": row.safety,
            }
            for row in snapshot
        ]
        return {
            "plan": self.as_json(),
            "split": self.split,
            "proven_optimal": self.proven_optimal,
            "explanation": self.explanation.as_json(),
            "snapshot": capacities,
        }


def _as_line(value: CartLine | Mapping[str, object]) -> CartLine:
    if isinstance(value, CartLine):
        return value
    return CartLine(sku=str(value["sku"]), qty=int(value["qty"]))


def _as_stock(value: StockSnapshot | Mapping[str, object]) -> StockSnapshot:
    if isinstance(value, StockSnapshot):
        return value
    return StockSnapshot(
        sku=str(value["sku"]),
        node=str(value["node"]),
        available=int(value["available"]),
        safety=int(value["safety"]),
    )


def _as_node(value: Node | Mapping[str, object]) -> Node:
    if isinstance(value, Node):
        return value
    return Node(node=str(value["node"]), x=float(value["x"]), y=float(value["y"]))


def _distance(node: Node, customer_x: float, customer_y: float) -> float:
    return math.hypot(node.x - customer_x, node.y - customer_y)


def _chosen_plan(lines: Sequence[CartLine], nodes: Sequence[str], quantities: Mapping[str, int]) -> tuple[PlanLine, ...]:
    return tuple(
        PlanLine(sku=line.sku, node=nodes[index], qty=quantities[line.sku])
        for index, line in enumerate(lines)
    )


def greedy_baseline(
    cart_lines: Sequence[CartLine] | Iterable[Mapping[str, object]],
    stock_snapshot: Sequence[StockSnapshot] | Iterable[Mapping[str, object]],
    nodes: Sequence[Node] | Iterable[Mapping[str, object]],
    *,
    customer_x: float = 0.0,
    customer_y: float = 0.0,
) -> Plan | None:
    """Greedy baseline used by the benchmark and the branch-and-bound seed."""

    lines = [_as_line(line) for line in cart_lines]
    stocks = [_as_stock(row) for row in stock_snapshot]
    node_by_id = {node.node: _as_node(node) for node in nodes}
    by_sku: dict[str, list[StockSnapshot]] = {}
    for row in stocks:
        by_sku.setdefault(row.sku, []).append(row)
    line_keys = [(line.sku, line.qty) for line in lines]
    uncovered = set(range(len(line_keys)))
    cover: dict[str, set[int]] = {}
    for node_name in node_by_id:
        cover[node_name] = {
            index
            for index, (sku, qty) in enumerate(line_keys)
            if any(row.node == node_name and row.online_capacity >= qty for row in by_sku.get(sku, ()))
        }
    selected: list[str] = []
    while uncovered:
        candidates = [node for node in node_by_id if cover[node] & uncovered]
        if not candidates:
            return None
        chosen_node = min(
            candidates,
            key=lambda node: (
                -(len(cover[node] & uncovered)),
                _distance(node_by_id[node], customer_x, customer_y),
                node,
            ),
        )
        selected.append(chosen_node)
        uncovered -= cover[chosen_node]

    allocations: list[PlanLine] = []
    for line in lines:
        candidates = [
            row for row in by_sku.get(line.sku, ())
            if row.node in selected and row.online_capacity >= line.qty
        ]
        chosen = min(
            candidates,
            key=lambda row: (_distance(node_by_id[row.node], customer_x, customer_y), row.node),
        )
        allocations.append(PlanLine(line.sku, chosen.node, line.qty))
    chosen_json = tuple({"sku": x.sku, "node": x.node, "qty": x.qty} for x in allocations)
    return Plan(
        lines=tuple(allocations),
        explanation=Explanation(chosen_json, (), "greedy baseline; optimality not proven"),
        proven_optimal=False,
    )


def _split_plan(
    lines: Sequence[CartLine],
    by_sku: Mapping[str, Sequence[StockSnapshot]],
    node_by_id: Mapping[str, Node],
    customer_x: float,
    customer_y: float,
) -> Plan | None:
    allocations: list[PlanLine] = []
    for line in lines:
        candidates = sorted(
            (row for row in by_sku.get(line.sku, ()) if row.online_capacity > 0 and row.node in node_by_id),
            key=lambda row: (_distance(node_by_id[row.node], customer_x, customer_y), row.node),
        )
        remaining = line.qty
        for row in candidates:
            quantity = min(remaining, row.online_capacity)
            if quantity:
                allocations.append(PlanLine(line.sku, row.node, quantity))
                remaining -= quantity
            if remaining == 0:
                break
        if remaining:
            return None
    chosen_json = tuple({"sku": x.sku, "node": x.node, "qty": x.qty} for x in allocations)
    return Plan(
        lines=tuple(allocations),
        split=True,
        explanation=Explanation(
            chosen_json,
            (),
            "split fallback: at least one line required multiple nodes because no single node had enough online capacity",
        ),
    )


def _branch_and_bound(
    masks: Sequence[int],
    distances: Sequence[float],
    names: Sequence[str],
    target: int,
    budget: int,
) -> tuple[tuple[int, ...] | None, bool]:
    best: tuple[int, float, tuple[str, ...], tuple[int, ...]] | None = None
    visits = 0
    exhausted = False

    def search(covered: int, selected: tuple[int, ...]) -> None:
        nonlocal best, visits, exhausted
        visits += 1
        if visits > budget:
            exhausted = True
            return
        if covered == target:
            candidate = (len(selected), sum(distances[index] for index in selected), tuple(names[index] for index in selected), selected)
            if best is None or candidate[:3] < best[:3]:
                best = candidate
            return
        if best is not None and len(selected) >= best[0]:
            return
        remaining = target ^ (covered & target)
        bit = remaining & -remaining
        choices = [index for index, mask in enumerate(masks) if mask & bit and index not in selected]
        choices.sort(key=lambda index: (-((masks[index] & remaining).bit_count()), distances[index], names[index]))
        for index in choices:
            search(covered | masks[index], selected + (index,))

    search(0, ())
    return (None if best is None else best[3]), not exhausted


def plan(
    cart_lines: Sequence[CartLine] | Iterable[Mapping[str, object]],
    stock_snapshot: Sequence[StockSnapshot] | Iterable[Mapping[str, object]],
    nodes: Sequence[Node] | Iterable[Mapping[str, object]],
    *,
    customer_x: float = 0.0,
    customer_y: float = 0.0,
    budget: int = 100_000,
) -> Plan | None:
    """Find a minimum-shipment, minimum-distance plan deterministically."""

    lines = [_as_line(line) for line in cart_lines]
    stocks = [_as_stock(row) for row in stock_snapshot]
    node_values = [_as_node(node) for node in nodes]
    node_by_id = {node.node: node for node in node_values}
    by_sku: dict[str, list[StockSnapshot]] = {}
    for row in stocks:
        by_sku.setdefault(row.sku, []).append(row)
    if not lines:
        empty = Explanation((), (), "empty cart")
        return Plan((), empty)

    rejected: list[str] = []
    coverage: dict[str, int] = {}
    distances: dict[str, float] = {}
    for node in node_values:
        mask = 0
        for index, line in enumerate(lines):
            row = next((item for item in by_sku.get(line.sku, ()) if item.node == node.node), None)
            if row is not None and row.online_capacity >= line.qty:
                mask |= 1 << index
            elif row is not None and row.available < line.qty + row.safety:
                rejected.append(f"{node.node} excluded: safety stock or capacity for {line.sku}")
        if mask:
            coverage[node.node] = mask
            distances[node.node] = _distance(node, customer_x, customer_y)

    split_required = any(
        not any(row.online_capacity >= line.qty for row in by_sku.get(line.sku, ()))
        for line in lines
    )
    if split_required:
        return _split_plan(lines, by_sku, node_by_id, customer_x, customer_y)

    # A node dominated by a no-farther node with a superset coverage can never
    # improve either objective. Ties are resolved by node id for determinism.
    kept: list[str] = []
    for node_name in sorted(coverage):
        node_mask = coverage[node_name]
        dominated = any(
            other != node_name
            and coverage[other] | node_mask == coverage[other]
            and distances[other] <= distances[node_name]
            and (distances[other] < distances[node_name] or other < node_name)
            for other in coverage
        )
        if dominated:
            rejected.append(f"{node_name} excluded: dominated coverage")
        else:
            kept.append(node_name)

    target = (1 << len(lines)) - 1
    selected_names: tuple[str, ...] | None = None
    proven = True
    if len(lines) <= 12:
        dp: dict[int, tuple[int, float, tuple[str, ...]]] = {0: (0, 0.0, ())}
        for node_name in kept:
            mask = coverage[node_name]
            distance = distances[node_name]
            for old_mask, (shipments, total_distance, chosen) in list(dp.items()):
                new_mask = old_mask | mask
                candidate = (shipments + 1, total_distance + distance, chosen + (node_name,))
                current = dp.get(new_mask)
                if current is None or candidate < current:
                    dp[new_mask] = candidate
        if target in dp:
            selected_names = dp[target][2]
    else:
        masks = [coverage[name] for name in kept]
        selected_indexes, proven = _branch_and_bound(
            masks, [distances[name] for name in kept], kept, target, max(1, budget)
        )
        if selected_indexes is not None:
            selected_names = tuple(kept[index] for index in selected_indexes)
        if selected_names is None:
            baseline = greedy_baseline(lines, stocks, node_values, customer_x=customer_x, customer_y=customer_y)
            if baseline is None:
                return None
            return Plan(
                baseline.lines,
                Explanation(tuple({"sku": x.sku, "node": x.node, "qty": x.qty} for x in baseline.lines), tuple(rejected), "budget exhausted; deterministic greedy fallback"),
                proven_optimal=False,
            )

    if selected_names is None:
        return None
    allocations: list[PlanLine] = []
    for index, line in enumerate(lines):
        candidates = [name for name in selected_names if coverage[name] & (1 << index)]
        if not candidates:
            return None
        chosen = min(candidates, key=lambda name: (distances[name], name))
        allocations.append(PlanLine(line.sku, chosen, line.qty))
    chosen_json = tuple({"sku": x.sku, "node": x.node, "qty": x.qty} for x in allocations)
    certificate = (
        f"min shipments = {len(set(selected_names))}; exact subset DP solved the coverage problem"
        if len(lines) <= 12 and proven
        else f"branch-and-bound solved with proven_optimal={proven}"
    )
    return Plan(
        tuple(allocations),
        Explanation(chosen_json, tuple(sorted(set(rejected))), certificate),
        split=False,
        proven_optimal=proven,
    )
