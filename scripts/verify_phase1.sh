#!/usr/bin/env bash
set -Eeuo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

PYTHON_BIN="${PYTHON_BIN:-python}"
PSQL_BIN="${PSQL_BIN:-psql}"
PGISREADY_BIN="${PGISREADY_BIN:-pg_isready}"
DB_ONLY="${VERIFY_DB_ONLY:-0}"
if [[ "${1:-}" == "--db-only" ]]; then
  DB_ONLY=1
fi

die() {
  echo "verify_phase1: $*" >&2
  exit 1
}

need_command() {
  command -v "$1" >/dev/null 2>&1 || die "missing command: $1"
}

need_command "$PYTHON_BIN"
need_command "$PSQL_BIN"
need_command "$PGISREADY_BIN"
[[ -n "${DATABASE_URL:-}" ]] || die "DATABASE_URL is unset"

run_psql() {
  "$PSQL_BIN" "$DATABASE_URL" "$@"
}

cleanup() {
  if [[ "$DB_ONLY" != 1 ]]; then
    docker compose down >/dev/null 2>&1 || true
  else
    ./scripts/run_replicas.sh stop >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT

if [[ "$DB_ONLY" == 1 ]]; then
  echo "DEFERRED: no Docker — compose boot, nginx, two replicas, health fan-out, and service logs"
  "$PGISREADY_BIN"
  need_command curl
  export PAYMENT_DATABASE_URL="${PAYMENT_DATABASE_URL:-${DATABASE_URL%/*}/inventory_payments}"
  ./scripts/ensure_payment_db.sh
  ./scripts/setup_roles.sh
  dsn_with_user() {
    local user="$1" dsn="$2"
    if [[ "$dsn" == *'@'* ]]; then
      echo "$dsn" | sed -E "s#(postgresql(\+[^:]*)?://)[^@]+@#\1${user}:${user}@#"
    else
      echo "${dsn%%://*}://${user}:${user}@${dsn#*://}"
    fi
  }
  export APP_DATABASE_URL="${APP_DATABASE_URL:-$(dsn_with_user app_rw "$DATABASE_URL")}"
  export PROVIDER_DATABASE_URL="${PROVIDER_DATABASE_URL:-$(dsn_with_user provider_rw "$PAYMENT_DATABASE_URL")}"
  export PAYMENT_SCHEMA_READY=1
  CHECKER_DATABASE_URL="${CHECKER_DATABASE_URL:-$(dsn_with_user checker_ro "$DATABASE_URL")}"
  CHECKER_PAYMENT_DATABASE_URL="${CHECKER_PAYMENT_DATABASE_URL:-$(dsn_with_user checker_ro "$PAYMENT_DATABASE_URL")}"
  export PAYMENT_SEED="${PAYMENT_SEED:-phase4}"
  export TEST_MODE=1
  # The full integration suite includes a 500-request idempotency fan-in.
  # Keep the verification hold alive for that workload; expiry tests set
  # expires_at explicitly and do not rely on this integration TTL.
  export RESERVATION_TTL_SECONDS="${RESERVATION_TTL_SECONDS:-300}"
  export SWEEP_INTERVAL_MS="${SWEEP_INTERVAL_MS:-200}"
  ./scripts/run_replicas.sh start
  for port in 8001 8002 8003; do
    for attempt in $(seq 1 60); do
      if curl --fail --silent "http://127.0.0.1:${port}/healthz"; then
        echo
        break
      fi
      [[ "$attempt" == 60 ]] && die "native replica $port did not become healthy"
      sleep 0.2
    done
  done
else
  need_command docker
  docker compose version >/dev/null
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
fi

echo "== Step 1: migrations and schema =="
for migration in app/migrations/*.sql; do
  run_psql -v ON_ERROR_STOP=1 -f "$migration"
done
if [[ "$DB_ONLY" == 1 ]]; then
  "$PSQL_BIN" "$PAYMENT_DATABASE_URL" -v ON_ERROR_STOP=1 -f harness/mock_payment/001_init.sql
  "$PSQL_BIN" "$PAYMENT_DATABASE_URL" -v ON_ERROR_STOP=1 -f harness/mock_payment/002_amount_attempts.sql
  ./scripts/setup_roles.sh
fi
run_psql -c '\dt'
for table in stock stock_ledger reservations idempotency sagas orders; do
  run_psql -c "\\d $table"
done

if [[ "$DB_ONLY" != 1 ]]; then
  echo "== Step 1: health fanout and logs =="
  health_file="$(mktemp)"
  for _ in $(seq 1 20); do
    curl --fail --silent http://localhost:8080/healthz | tee -a "$health_file"
    echo
  done
  grep -q 'app1' "$health_file" || die "app1 was not observed"
  grep -q 'app2' "$health_file" || die "app2 was not observed"
  for service in db app1 app2 nginx mock-payment; do
    docker compose logs --tail=50 "$service"
  done
else
  echo "DEFERRED: no Docker — 20 healthz calls and per-service logs"
fi

echo "== Step 2: deterministic world =="
tmp_dir="$(mktemp -d)"
python_cmd="$PYTHON_BIN"
"$python_cmd" -m harness.generator --seed 41 --sql "$tmp_dir/a.sql" --world "$tmp_dir/a.json"
"$python_cmd" -m harness.generator --seed 41 --sql "$tmp_dir/b.sql" --world "$tmp_dir/b.json"
cmp "$tmp_dir/a.sql" "$tmp_dir/b.sql"
echo "same-seed SQL: identical"
cmp "$tmp_dir/a.json" "$tmp_dir/b.json"
echo "same-seed JSON: identical"
"$python_cmd" -m harness.generator --seed 42 --sql "$tmp_dir/c.sql" --world "$tmp_dir/c.json"
if cmp "$tmp_dir/a.sql" "$tmp_dir/c.sql"; then die "different seeds produced identical SQL"; fi
echo "different-seed SQL: differs"
if cmp "$tmp_dir/a.json" "$tmp_dir/c.json"; then die "different seeds produced identical JSON"; fi
echo "different-seed JSON: differs"

make PYTHON="$python_cmd" seed
run_psql <<'SQL'
SELECT kind, COUNT(*) AS nodes FROM nodes GROUP BY kind ORDER BY kind;
SELECT COUNT(DISTINCT sku) AS skus, SUM(initial) AS total_units, COUNT(*) AS stock_rows FROM stock;
SELECT CASE WHEN node LIKE 'W%' THEN 'warehouses' ELSE 'stores' END AS node_group,
       SUM(initial) AS units,
       ROUND(100.0 * SUM(initial) / NULLIF((SELECT SUM(initial) FROM stock), 0), 2) AS share_pct
FROM stock GROUP BY 1 ORDER BY 1;
SELECT sku, SUM(initial) AS units FROM stock GROUP BY sku ORDER BY units DESC, sku LIMIT 5;
SQL

echo "== Step 3: clean checker =="
  DATABASE_URL="$CHECKER_DATABASE_URL" PAYMENT_DATABASE_URL="$CHECKER_PAYMENT_DATABASE_URL" "$python_cmd" -m harness.invariants

echo "== Steps 4-6: adversarial, schema, and CAS tests =="
test_output="$tmp_dir/pytest-targeted.txt"
"$python_cmd" -m pytest --strict-markers -rs \
  tests/test_checker_teeth.py \
  tests/test_schema_safety.py \
  tests/test_row_cas_smoke.py 2>&1 | tee "$test_output"
if grep -Eq '[0-9]+ skipped|SKIPPED' "$test_output"; then
  die "targeted pytest reported skipped tests"
fi

echo "== Step 7: static review =="
rg -n 'datetime\.now|time\.time|LOCK TABLE|pg_advisory|SERIALIZABLE|FOR UPDATE' app || true
git log --oneline --all

echo "== Step 8: zero-skip full test gate =="
full_output="$tmp_dir/pytest-full.txt"
set +e
"$python_cmd" -m pytest --strict-markers -rs 2>&1 | tee "$full_output"
test_status=${PIPESTATUS[0]}
set -e
[[ "$test_status" == 0 ]] || exit "$test_status"
if grep -Eq '[0-9]+ skipped|SKIPPED' "$full_output"; then
  die "full pytest reported skipped tests"
fi

echo "verify_phase1: PASS (database-only mode)"
