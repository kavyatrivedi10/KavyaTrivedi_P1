#!/usr/bin/env bash
set -Eeuo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"
PYTHON_BIN="${PYTHON_BIN:-python}"
PID_DIR=".run"
LOG_DIR="logs"
PORTS=(8001 8002 8003)

mkdir -p "$PID_DIR" "$LOG_DIR"

pid_file() { echo "$PID_DIR/replica-$1.pid"; }

is_running() {
  local port="$1" pid_file_path pid
  pid_file_path="$(pid_file "$port")"
  [[ -f "$pid_file_path" ]] || return 1
  pid="$(<"$pid_file_path")"
  kill -0 "$pid" 2>/dev/null
}

start() {
  for port in "${PORTS[@]}"; do
    if is_running "$port"; then
      echo "replica $port already running"
      continue
    fi
    rm -f "$(pid_file "$port")"
    if [[ "$port" == 8003 ]]; then
      TEST_MODE="${TEST_MODE:-1}" PAYMENT_DATABASE_URL="${PROVIDER_DATABASE_URL:-${PAYMENT_DATABASE_URL:-}}" PAYMENT_SCHEMA_READY="${PAYMENT_SCHEMA_READY:-0}" "$PYTHON_BIN" -m uvicorn harness.mock_payment.server:app \
        --host 127.0.0.1 --port "$port" --log-level info \
        >"$LOG_DIR/payment-$port.log" 2>&1 &
    else
      TEST_MODE="${TEST_MODE:-1}" DATABASE_URL="${APP_DATABASE_URL:-${DATABASE_URL:-}}" REPLICA_ID="replica-$port" "$PYTHON_BIN" -m uvicorn app.main:app \
        --host 127.0.0.1 --port "$port" --log-level info \
        >"$LOG_DIR/replica-$port.log" 2>&1 &
    fi
    echo $! >"$(pid_file "$port")"
    echo "started replica $port pid $(<"$(pid_file "$port")")"
  done
}

stop() {
  for port in "${PORTS[@]}"; do
    if is_running "$port"; then
      pid="$(<"$(pid_file "$port")")"
      kill "$pid" 2>/dev/null || true
      for _ in {1..20}; do
        kill -0 "$pid" 2>/dev/null || break
        sleep 0.1
      done
      kill -9 "$pid" 2>/dev/null || true
      echo "stopped replica $port"
    else
      echo "replica $port not running"
    fi
    rm -f "$(pid_file "$port")"
  done
}

status() {
  for port in "${PORTS[@]}"; do
    if is_running "$port"; then
      echo "replica $port running pid $(<"$(pid_file "$port")")"
    else
      echo "replica $port stopped"
    fi
  done
}

case "${1:-status}" in
  start) start ;;
  stop) stop ;;
  status) status ;;
  *) echo "usage: $0 {start|stop|status}" >&2; exit 2 ;;
esac
