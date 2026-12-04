from harness.generator import build_world, seed_sql


def test_world_generation_is_seeded_and_skewed() -> None:
    first = build_world(17)
    second = build_world(17)

    assert first == second
    assert len(first["nodes"]) == 205
    assert len(first["skus"]) == 50
    assert sum(row["initial"] for row in first["stock"]) == 1200
    assert sum(
        row["initial"]
        for row in first["stock"]
        if row["node"].startswith("W")
    ) > sum(
        row["initial"]
        for row in first["stock"]
        if row["node"].startswith("S")
    )
    assert all(1 <= len(cart["lines"]) <= 12 for cart in first["carts"])
    assert all(1 <= line["qty"] <= 3 for cart in first["carts"] for line in cart["lines"])
    assert "INSERT INTO stock" in seed_sql(first)
