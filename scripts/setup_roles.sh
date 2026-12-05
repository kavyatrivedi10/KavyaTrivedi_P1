#!/usr/bin/env bash
set -Eeuo pipefail

PSQL_BIN="${PSQL_BIN:-psql}"
DATABASE_URL="${DATABASE_URL:?DATABASE_URL is required}"
PAYMENT_DATABASE_URL="${PAYMENT_DATABASE_URL:?PAYMENT_DATABASE_URL is required}"
ADMIN_DATABASE_URL="${ADMIN_DATABASE_URL:-${DATABASE_URL%/*}/postgres}"

"$PSQL_BIN" "$ADMIN_DATABASE_URL" -v ON_ERROR_STOP=1 <<'SQL'
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_rw') THEN CREATE ROLE app_rw LOGIN PASSWORD 'app_rw'; END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'provider_rw') THEN CREATE ROLE provider_rw LOGIN PASSWORD 'provider_rw'; END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'checker_ro') THEN CREATE ROLE checker_ro LOGIN PASSWORD 'checker_ro'; END IF;
END $$;
ALTER ROLE app_rw PASSWORD 'app_rw';
ALTER ROLE provider_rw PASSWORD 'provider_rw';
ALTER ROLE checker_ro PASSWORD 'checker_ro';
SQL

"$PSQL_BIN" "$DATABASE_URL" -v ON_ERROR_STOP=1 <<'SQL'
GRANT CONNECT ON DATABASE inventory TO app_rw, checker_ro;
GRANT USAGE ON SCHEMA public TO app_rw, checker_ro;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO app_rw;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO app_rw;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO checker_ro;
REVOKE ALL ON DATABASE inventory_payments FROM app_rw;
SQL

"$PSQL_BIN" "$PAYMENT_DATABASE_URL" -v ON_ERROR_STOP=1 \
    -f harness/mock_payment/001_init.sql \
    -f harness/mock_payment/002_amount_attempts.sql >/dev/null
"$PSQL_BIN" "$PAYMENT_DATABASE_URL" -v ON_ERROR_STOP=1 <<'SQL'
GRANT CONNECT ON DATABASE inventory_payments TO provider_rw, checker_ro;
GRANT USAGE ON SCHEMA public TO provider_rw, checker_ro;
GRANT SELECT, INSERT ON payment_charges, payment_cancellations, payment_charge_attempts TO provider_rw;
GRANT USAGE, SELECT ON SEQUENCE payment_charge_attempts_id_seq TO provider_rw;
GRANT SELECT ON payment_charges, payment_cancellations, payment_charge_attempts TO checker_ro;
REVOKE UPDATE, DELETE, TRUNCATE ON payment_charges, payment_cancellations, payment_charge_attempts FROM provider_rw;
REVOKE ALL ON DATABASE inventory_payments FROM app_rw;
SQL

echo "roles configured: app_rw inventory-only; provider_rw witness INSERT/SELECT; checker_ro read-only"
