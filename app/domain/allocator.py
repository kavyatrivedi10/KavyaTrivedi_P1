"""Pure, deterministic stand-in allocator for Phase 2."""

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
class Plan:
    lines: tuple[PlanLine, ...]

    def as_json(self) -> list[dict[str, object]]:
        return [
            {"sku": line.sku, "node": line.node, "qty": line.qty}
            for line in self.lines
        ]


def _distance(node: Node) -> float:
    return math.hypot(node.x, node.y)


def plan(
    cart_lines: Sequence[CartLine] | Iterable[Mapping[str, object]],
    stock_snapshot: Sequence[StockSnapshot] | Iterable[Mapping[str, object]],
    nodes: Sequence[Node] | Iterable[Mapping[str, object]],
) -> Plan | None:
    """Greedily choose one node per line without consuming safety stock.

    The function has no I/O, clock, randomness, or mutable global state. It
    accepts dataclasses and row-shaped mappings so callers can pass database
    snapshots without making the domain module database-aware.
    """

    def as_line(value: CartLine | Mapping[str, object]) -> CartLine:
        if isinstance(value, CartLine):
            return value
        return CartLine(sku=str(value["sku"]), qty=int(value["qty"]))

    def as_stock(value: StockSnapshot | Mapping[str, object]) -> StockSnapshot:
        if isinstance(value, StockSnapshot):
            return value
        return StockSnapshot(
            sku=str(value["sku"]),
            node=str(value["node"]),
            available=int(value["available"]),
            safety=int(value["safety"]),
        )

    def as_node(value: Node | Mapping[str, object]) -> Node:
        if isinstance(value, Node):
            return value
        return Node(node=str(value["node"]), x=float(value["x"]), y=float(value["y"]))

    lines = [as_line(line) for line in cart_lines]
    stocks = [as_stock(row) for row in stock_snapshot]
    node_by_id = {node.node: as_node(node) for node in nodes}
    by_sku: dict[str, list[StockSnapshot]] = {}
    for row in stocks:
        by_sku.setdefault(row.sku, []).append(row)

    used_nodes: set[str] = set()
    allocations: list[PlanLine] = []
    for line in lines:
        candidates = [
            row
            for row in by_sku.get(line.sku, [])
            if row.available - row.safety >= line.qty and row.node in node_by_id
        ]
        if not candidates:
            return None
        chosen = min(
            candidates,
            key=lambda row: (
                0 if row.node in used_nodes else 1,
                _distance(node_by_id[row.node]),
                row.node,
            ),
        )
        allocations.append(PlanLine(sku=line.sku, node=chosen.node, qty=line.qty))
        used_nodes.add(chosen.node)
    return Plan(lines=tuple(allocations))
