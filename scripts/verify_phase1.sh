#!/usr/bin/env bash
set -Eeuo pipefail

# Full Phase 1 verifier. This is intentionally not run automatically by the
# repository tests: it requires Docker, PostgreSQL, and a Python 3.12 runtime.

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

PYTHON_BIN="${PYTHON_BIN:-python3}"
COMPOSE_PROJECT_NAME="${COMPOSE_PROJECT_NAME:-omnichannel-phase1}"
export COMPOSE_PROJECT_NAME

die() {
  echo "verify_phase1: $*" >&2
  exit 1
}

need_command() {
  command -v "$1" >/dev/null 2>&1 || die "missing command: $1"
}

need_command docker
docker compose version >/dev/null
need_command curl
need_command "$PYTHON_BIN"

cleanup() {
  docker compose down >/dev/null 2>&1 || true
}
trap cleanup EXIT

echo "== Step 1: boot =="
docker compose up --build -d
docker compose ps

for service in db app1 app2 nginx mock-payment; do
  for attempt in $(seq 1 60); do
    row="$(docker compose ps --format '{{.Service}} {{.State}} {{.Health}}' "$service" 2>/dev/null || true)"
    if [[ "$row" == *"running"* && "$row" == *"healthy"* ]]; then
      break
    fi
    [[ "$attempt" == 60 ]] && die "$service did not become healthy: $row"
    sleep 2
  done
done

echo "== Step 1.2: schema =="
for table in stock stock_ledger reservations idempotency sagas orders; do
  docker compose exec -T db psql -U inventory -d inventory -c "\\d $table"
done

echo "== Step 1.3: health fanout =="
health_file="$(mktemp)"
trap 'rm -f "$health_file"; cleanup' EXIT
for _ in $(seq 1 20); do
  curl --fail --silent http://localhost:8080/healthz | tee -a "$health_file"
  echo
done
grep -q 'app1' "$health_file" || die "app1 was not observed"
grep -q 'app2' "$health_file" || die "app2 was not observed"

echo "== Step 1.4: logs =="
for service in db app1 app2 nginx mock-payment; do
  docker compose logs --tail=50 "$service"
done

echo "== Step 2: deterministic world =="
tmp_dir="$(mktemp -d)"
trap 'rm -rf "$tmp_dir"; rm -f "$health_file"; cleanup' EXIT
"$PYTHON_BIN" -m harness.generator --seed 41 --sql "$tmp_dir/a.sql" --world "$tmp_dir/a.json"
"$PYTHON_BIN" -m harness.generator --seed 41 --sql "$tmp_dir/b.sql" --world "$tmp_dir/b.json"
cmp "$tmp_dir/a.sql" "$tmp_dir/b.sql"
cmp "$tmp_dir/a.json" "$tmp_dir/b.json"
"$PYTHON_BIN" -m harness.generator --seed 42 --sql "$tmp_dir/c.sql" --world "$tmp_dir/c.json"
if cmp "$tmp_dir/a.sql" "$tmp_dir/c.sql"; then
  die "different seeds produced identical SQL"
fi
if cmp "$tmp_dir/a.json" "$tmp_dir/c.json"; then
  die "different seeds produced identical JSON"
fi

make seed
docker compose exec -T db psql -U inventory -d inventory <<'SQL'
SELECT COUNT(*) AS nodes FROM nodes;
SELECT COUNT(*) AS skus FROM (SELECT DISTINCT sku FROM stock) AS sku_count;
SELECT SUM(initial) AS total_units, COUNT(*) AS stock_rows FROM stock;
SELECT CASE WHEN node LIKE 'W%' THEN 'warehouses' ELSE 'stores' END AS group_name,
       SUM(initial) AS units
FROM stock GROUP BY 1 ORDER BY 1;
SELECT sku, SUM(initial) AS units FROM stock GROUP BY sku ORDER BY units DESC, sku LIMIT 5;
SQL

echo "== Step 3: clean checker =="
"$PYTHON_BIN" -m harness.invariants

echo "== Steps 4-6: adversarial and CAS tests =="
"$PYTHON_BIN" -m pytest --strict-markers -rs \
  tests/test_schema.py \
  tests/test_phase1_checker_teeth.py \
  tests/test_row_cas_smoke.py

echo "== Step 7: static review =="
grep -RInE 'datetime\.now|time\.time|pg_advisory|SERIALIZABLE' app || true
grep -RIn 'FOR UPDATE' app || true
git log --oneline --all

echo "== Step 8: zero-skip test gate =="
test_output="$tmp_dir/pytest-output.txt"
set +e
"$PYTHON_BIN" -m pytest --strict-markers -rs 2>&1 | tee "$test_output"
test_status=${PIPESTATUS[0]}
set -e
[[ "$test_status" == 0 ]] || exit "$test_status"
if grep -Eq '[0-9]+ skipped|SKIPPED' "$test_output"; then
  die "pytest reported skipped tests"
fi

echo "verify_phase1: PASS"
