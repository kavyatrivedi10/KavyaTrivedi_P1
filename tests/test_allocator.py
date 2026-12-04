from app.domain.allocator import CartLine, Node, StockSnapshot, plan


def test_allocator_prefers_reusing_a_node_then_distance() -> None:
    result = plan(
        [CartLine("sku-a", 1), CartLine("sku-b", 1)],
        [
            StockSnapshot("sku-a", "near", 2, 1),
            StockSnapshot("sku-b", "near", 2, 0),
            StockSnapshot("sku-b", "far", 2, 0),
        ],
        [Node("near", 1, 1), Node("far", 10, 10)],
    )

    assert result is not None
    assert result.as_json() == [
        {"sku": "sku-a", "node": "near", "qty": 1},
        {"sku": "sku-b", "node": "near", "qty": 1},
    ]


def test_allocator_never_uses_safety_stock() -> None:
    result = plan(
        [CartLine("sku-a", 2)],
        [StockSnapshot("sku-a", "near", 2, 1)],
        [Node("near", 0, 0)],
    )

    assert result is None


def test_allocator_returns_none_when_any_line_is_impossible() -> None:
    result = plan(
        [CartLine("sku-a", 1), CartLine("sku-b", 1)],
        [StockSnapshot("sku-a", "near", 2, 0)],
        [Node("near", 0, 0)],
    )

    assert result is None
