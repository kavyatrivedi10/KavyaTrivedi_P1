#!/usr/bin/env bash
set -Eeuo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"
PYTHON_BIN="${PYTHON_BIN:-python}"
PSQL_BIN="${PSQL_BIN:-psql}"
[[ -n "${DATABASE_URL:-}" ]] || { echo "DATABASE_URL is unset" >&2; exit 2; }
export TEST_MODE=1

mutants=(SKIP_SAFETY_PREDICATE NON_ATOMIC_RESERVE SKIP_LEDGER_WRITE APP_CLOCK_EXPIRY UNSORTED_LOCK_ORDER SWEEPER_SPLIT_TXN)

wait_for_replicas() {
  for port in 8001 8002; do
    for attempt in $(seq 1 60); do
      if curl --fail --silent "http://127.0.0.1:${port}/healthz" >/dev/null; then break; fi
      [[ "$attempt" == 60 ]] && { echo "replica $port did not start"; exit 1; }
      sleep 0.2
    done
  done
}

run_build() {
  local label="$1" mutation="$2" seed="$3" ttl="$4" mode="$5" requests="$6" delay="$7" offset="$8"
  local event_log="logs/mutant-${label}-${seed}.jsonl"
  local log_files="logs/replica-8001.log:logs/replica-8002.log"
  ./scripts/run_replicas.sh stop >/dev/null 2>&1 || true
  make PYTHON="$PYTHON_BIN" PSQL_BIN="$PSQL_BIN" SEED="$seed" seed >/dev/null
  export MUTANTS="$mutation"
  export RESERVATION_TTL_SECONDS="$ttl"
  export SWEEP_INTERVAL_MS=100
  export RESERVE_TEST_DELAY_SECONDS="$delay"
  export APP_CLOCK_OFFSET_SECONDS="$offset"
  if [[ "$mutation" == UNSORTED_LOCK_ORDER ]]; then export DB_LOCK_TIMEOUT_MS=100; else unset DB_LOCK_TIMEOUT_MS; fi
  if [[ "$mutation" == SWEEPER_SPLIT_TXN ]]; then export SWEEPER_TEST_DELAY_SECONDS=0.05; else unset SWEEPER_TEST_DELAY_SECONDS; fi
  ./scripts/run_replicas.sh start
  wait_for_replicas
  local started_at finished_at
  started_at="$(date +%s)"
  local load_concurrency=100
  if [[ "$mutation" == SWEEPER_SPLIT_TXN ]]; then load_concurrency=20; fi
  if [[ "$mutation" == UNSORTED_LOCK_ORDER ]]; then load_concurrency=200; fi
  "$PYTHON_BIN" -m harness.load --seed "$seed" --requests "$requests" --concurrency "$load_concurrency" --mode "$mode" --output "$event_log"
  if [[ "$mutation" == APP_CLOCK_EXPIRY ]]; then sleep 12; else sleep 2; fi
  finished_at="$(date +%s)"
  echo "BUILD=$label MUTANT=${mutation:-NONE} SEED=$seed DETECTION_SECONDS=$((finished_at-started_at))"
  set +e
  EVENT_LOG="$event_log" WORKER_LOG_FILES="$log_files" "$PYTHON_BIN" -m harness.invariants
  local checker_rc=$?
  set -e
  echo "BUILD=$label CHECKER_EXIT=$checker_rc EVENT_LOG=$event_log"
  ./scripts/run_replicas.sh stop
  if [[ "$label" == mutant && "$checker_rc" == 0 ]]; then
    echo "SURVIVED: $mutation" >&2
    exit 1
  fi
  if [[ "$label" == healthy && "$checker_rc" != 0 ]]; then
    echo "HEALTHY_BUILD_FAILED: seed=$seed scenario=$mode" >&2
    exit 1
  fi
}

for index in "${!mutants[@]}"; do
  mutant_name="${mutants[$index]}"
  seed=$((910 + index))
  case "$mutant_name" in
    APP_CLOCK_EXPIRY) ttl=1; mode=contention; requests=300; delay=0; offset=-3600 ;;
    SWEEPER_SPLIT_TXN) ttl=1; mode=mixed; requests=200; delay=0; offset=0 ;;
    UNSORTED_LOCK_ORDER) ttl=60; mode=lock-order; requests=800; delay=0.05; offset=0 ;;
    NON_ATOMIC_RESERVE) ttl=60; mode=contention; requests=800; delay=0.05; offset=0 ;;
    *) ttl=60; mode=contention; requests=800; delay=0.02; offset=0 ;;
  esac
  run_build mutant "$mutant_name" "$seed" "$ttl" "$mode" "$requests" "$delay" "$offset"
  run_build healthy "" "$seed" "$ttl" "$mode" "$requests" "$delay" "$offset"
done
