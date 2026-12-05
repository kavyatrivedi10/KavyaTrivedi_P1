#!/usr/bin/env bash
set -Eeuo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

: "${DATABASE_URL:?DATABASE_URL is required}"
: "${PAYMENT_DATABASE_URL:?PAYMENT_DATABASE_URL is required}"
export PSQL_BIN="${PSQL_BIN:-psql}"
export PYTHON_BIN="${PYTHON_BIN:-python}"
export ENABLE_TEST_ENDPOINTS=1
export PAYMENT_TIMEOUT_MS="${PAYMENT_TIMEOUT_MS:-50}"
export SWEEP_INTERVAL_MS=60000

cleanup() { ./scripts/run_replicas.sh stop >/dev/null 2>&1 || true; }
trap cleanup EXIT

run_one() {
  local mutant="$1" mode="$2" seed="$3"
  local output="logs/mutant-phase3-${mutant}.txt"
  echo "=== MUTANT=${mutant} SEED=${seed} ==="
  SEED="$seed" make seed
  MUTANTS="$mutant" ./scripts/run_replicas.sh start
  sleep 2
  local started_at=$SECONDS
  MUTANTS="$mutant" "$PYTHON_BIN" -m harness.mutation_scenario --mode "$mode"
  ./scripts/run_replicas.sh stop
  set +e
  EVENT_LOG= MUTANTS="$mutant" "$PYTHON_BIN" -m harness.invariants | tee "$output"
  local status=${PIPESTATUS[0]}
  set -e
  echo "CHECKER_EXIT=${status} OUTPUT=${output}"
  echo "DETECTION_SECONDS=$((SECONDS - started_at))"
  [[ "$status" -eq 1 ]]
}

run_control() {
  local mode="$1" seed="$2"
  echo "=== HEALTHY CONTROL MODE=${mode} SEED=${seed} ==="
  SEED="$seed" make seed
  ./scripts/run_replicas.sh start
  sleep 2
  "$PYTHON_BIN" -m harness.mutation_scenario --mode "$mode"
  ./scripts/run_replicas.sh stop
  "$PYTHON_BIN" -m harness.invariants
  echo "HEALTHY_CONTROL_EXIT=0"
}

run_one RANDOM_PAYMENT_REF random-payment-ref 3001
run_one DOUBLE_COMPENSATE double-compensate 3002
run_one SKIP_COMMIT_LEDGER skip-commit-ledger 3003
run_one SWEEP_CONFIRMING sweep-confirming 3004

run_control random-payment-ref 3001
run_control double-compensate 3002
run_control skip-commit-ledger 3003
run_control sweep-confirming 3004

echo "=== MUTANT=NO_EPOCH_CHECK SEED=3005 (expected survivor in Phase 3) ==="
SEED=3005 make seed
MUTANTS=NO_EPOCH_CHECK ./scripts/run_replicas.sh start
sleep 2
MUTANTS=NO_EPOCH_CHECK "$PYTHON_BIN" -m harness.mutation_scenario --mode random-payment-ref
./scripts/run_replicas.sh stop
EVENT_LOG= MUTANTS=NO_EPOCH_CHECK "$PYTHON_BIN" -m harness.invariants || true
echo "NO_EPOCH_CHECK_EXPECTED_SURVIVOR=pending Phase 4 zombie test"
