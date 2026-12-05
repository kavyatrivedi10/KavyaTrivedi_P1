#!/usr/bin/env bash
set -Eeuo pipefail

PAYMENT_DATABASE_URL="${PAYMENT_DATABASE_URL:-${DATABASE_URL%/*}/inventory_payments}"
PSQL_BIN="${PSQL_BIN:-psql}"
base_url="${PAYMENT_DATABASE_URL%/*}/postgres"
db_name="${PAYMENT_DATABASE_URL##*/}"

if ! "$PSQL_BIN" "$base_url" -Atc "SELECT 1 FROM pg_database WHERE datname = '$db_name'" | grep -q '^1$'; then
  "$PSQL_BIN" "$base_url" -v ON_ERROR_STOP=1 -c "CREATE DATABASE \"$db_name\""
fi
"$PSQL_BIN" "$PAYMENT_DATABASE_URL" -v ON_ERROR_STOP=1 -f harness/mock_payment/001_init.sql >/dev/null
"$PSQL_BIN" "$PAYMENT_DATABASE_URL" -v ON_ERROR_STOP=1 -f harness/mock_payment/002_amount_attempts.sql >/dev/null
