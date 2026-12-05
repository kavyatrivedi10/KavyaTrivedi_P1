from __future__ import annotations

import itertools

from hypothesis import given, strategies as st

from app.domain.allocator import CartLine, Node, StockSnapshot, greedy_baseline, plan


def test_worked_w1_s7_w2_example_and_explanation() -> None:
    result = plan(
        [CartLine("A", 2), CartLine("B", 1), CartLine("C", 1)],
        [
            StockSnapshot("A", "W1", 2, 0), StockSnapshot("B", "W1", 1, 0),
            StockSnapshot("C", "W1", 0, 0), StockSnapshot("A", "S7", 2, 1),
            StockSnapshot("B", "S7", 1, 0), StockSnapshot("C", "S7", 1, 0),
            StockSnapshot("A", "W2", 2, 0), StockSnapshot("B", "W2", 0, 0),
            StockSnapshot("C", "W2", 1, 0),
        ],
        [Node("W1", 10, 0), Node("S7", 2, 0), Node("W2", 20, 0)],
        customer_x=0,
        customer_y=0,
    )
    assert result is not None
    assert len({line["node"] for line in result.as_json()}) == 2
    assert result.proven_optimal is True
    assert result.explanation.optimality_certificate


def test_split_fallback_and_safety() -> None:
    result = plan(
        [CartLine("A", 4)],
        [StockSnapshot("A", "W1", 3, 1), StockSnapshot("A", "W2", 3, 1)],
        [Node("W1", 0, 0), Node("W2", 1, 0)],
    )
    assert result is not None and result.split is True
    assert sum(line["qty"] for line in result.as_json()) == 4
    assert plan([CartLine("A", 3)], [StockSnapshot("A", "W1", 3, 1)], [Node("W1", 0, 0)]) is None


def test_more_than_twelve_lines_reports_budget_fallback() -> None:
    lines = [CartLine(f"S{i}", 1) for i in range(13)]
    stocks = [StockSnapshot(line.sku, "W1", 1, 0) for line in lines]
    result = plan(lines, stocks, [Node("W1", 0, 0)], budget=1)
    assert result is not None
    assert result.proven_optimal is False
    assert len(result.as_json()) == 13


@given(st.lists(st.tuples(st.integers(min_value=0, max_value=5), st.integers(min_value=0, max_value=2)), min_size=1, max_size=6))
def test_property_plan_never_uses_safety(rows) -> None:
    lines = [CartLine(f"S{i}", 1) for i in range(len(rows))]
    stocks = [StockSnapshot(f"S{i}", "N0", qty, safety) for i, (qty, safety) in enumerate(rows)]
    result = plan(lines, stocks, [Node("N0", 0, 0)])
    if result is not None:
        for allocation in result.lines:
            row = stocks[int(allocation.sku[1:])]
            assert row.available - allocation.qty >= row.safety


@given(st.lists(st.integers(min_value=0, max_value=4), min_size=1, max_size=6))
def test_property_dp_is_no_worse_than_greedy(capacities) -> None:
    lines = [CartLine(f"S{i}", 1) for i in range(len(capacities))]
    stocks = [
        StockSnapshot(line.sku, node, capacities[i], 0)
        for i, line in enumerate(lines)
        for node in ("N0", "N1")
    ]
    nodes = [Node("N0", 0, 0), Node("N1", 10, 0)]
    optimal = plan(lines, stocks, nodes)
    baseline = greedy_baseline(lines, stocks, nodes)
    if optimal is not None and baseline is not None:
        assert len({line.node for line in optimal.lines}) <= len({line.node for line in baseline.lines})


def test_greedy_baseline_selects_nodes_by_uncovered_line_coverage() -> None:
    lines = [CartLine("a", 1), CartLine("b", 1), CartLine("c", 1)]
    nodes = [Node("near", 0, 0), Node("cover-two", 10, 0), Node("far", 20, 0)]
    stocks = [
        StockSnapshot("a", "near", 1, 0),
        StockSnapshot("a", "cover-two", 1, 0),
        StockSnapshot("b", "cover-two", 1, 0),
        StockSnapshot("c", "far", 1, 0),
    ]
    result = greedy_baseline(lines, stocks, nodes)
    assert result is not None
    assert {line.node for line in result.lines} == {"cover-two", "far"}


def test_exact_dp_matches_small_bruteforce() -> None:
    lines = [CartLine("A", 1), CartLine("B", 1), CartLine("C", 1)]
    nodes = [Node("N0", 0, 0), Node("N1", 3, 0), Node("N2", 7, 0)]
    stocks = [
        StockSnapshot("A", "N0", 1, 0), StockSnapshot("A", "N1", 1, 0),
        StockSnapshot("B", "N1", 1, 0), StockSnapshot("B", "N2", 1, 0),
        StockSnapshot("C", "N0", 1, 0), StockSnapshot("C", "N2", 1, 0),
    ]
    result = plan(lines, stocks, nodes)
    assert result is not None
    candidates = {
        frozenset(node for node in subset)
        for size in range(1, 4)
        for subset in itertools.combinations(("N0", "N1", "N2"), size)
        if all(any(row.sku == line.sku and row.node in subset and row.online_capacity >= line.qty for row in stocks) for line in lines)
    }
    assert len({line.node for line in result.lines}) == min(map(len, candidates))
