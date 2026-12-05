#!/usr/bin/env bash
set -Eeuo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"
PYTHON_BIN="${PYTHON_BIN:-python3}"

: "${DATABASE_URL:?DATABASE_URL is required}"
: "${PAYMENT_DATABASE_URL:?PAYMENT_DATABASE_URL is required}"
export ENABLE_TEST_ENDPOINTS=1
export RESERVATION_TTL_SECONDS="${RESERVATION_TTL_SECONDS:-5}"
export SWEEP_INTERVAL_MS="${SWEEP_INTERVAL_MS:-200}"
export RECOVERY_INTERVAL_MS="${RECOVERY_INTERVAL_MS:-200}"
export RECONCILE_INTERVAL_MS="${RECONCILE_INTERVAL_MS:-200}"

cleanup() { ./scripts/run_replicas.sh stop >/dev/null 2>&1 || true; }
trap cleanup EXIT

echo '== DEMO: seed =='
SEED="${SEED:-7001}" make PYTHON="$PYTHON_BIN" seed
echo '== DEMO: start =='
./scripts/run_replicas.sh start
for port in 8001 8002 8003; do
  for attempt in $(seq 1 60); do
    curl --fail --silent "http://127.0.0.1:${port}/healthz" && { echo; break; }
    [[ "$attempt" == 60 ]] && { echo "health timeout: $port" >&2; exit 1; }
    sleep .2
  done
done

echo '== DEMO: reserve =='
reserve_body="$(curl --fail --silent -X POST http://127.0.0.1:8001/reservations \
  -H 'content-type: application/json' -H 'idempotency-key: demo-reserve-7001' \
  -d '{"cart_id":"demo-cart-7001","lines":[{"sku":"SKU001","qty":1}]}')"
echo "$reserve_body"
reservation_id="$(printf '%s' "$reserve_body" | "$PYTHON_BIN" -c 'import json,sys; print(json.load(sys.stdin)["reservation_id"])')"

echo '== DEMO: kill app1 after reservation =='
./scripts/run_replicas.sh stop >/dev/null
echo '== DEMO: restart survivor =='
./scripts/run_replicas.sh start >/dev/null
sleep 1
echo '== DEMO: replay =='
curl --fail --silent "http://127.0.0.1:8002/reservations/${reservation_id}"; echo
echo '== DEMO: checker =='
"$PYTHON_BIN" -m harness.invariants
