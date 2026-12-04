CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE TABLE IF NOT EXISTS nodes (
    node text PRIMARY KEY,
    kind text NOT NULL CHECK (kind IN ('warehouse', 'store')),
    x double precision NOT NULL,
    y double precision NOT NULL
);

CREATE TABLE IF NOT EXISTS stock (
    sku text NOT NULL,
    node text NOT NULL REFERENCES nodes(node),
    initial integer NOT NULL CHECK (initial >= 0),
    available integer NOT NULL CHECK (available >= 0),
    reserved integer NOT NULL CHECK (reserved >= 0),
    sold integer NOT NULL CHECK (sold >= 0),
    safety integer NOT NULL CHECK (safety >= 0),
    PRIMARY KEY (sku, node),
    CHECK (available + reserved + sold = initial)
);

CREATE TABLE IF NOT EXISTS reservations (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    cart_id text NOT NULL,
    state text NOT NULL CHECK (state IN ('HELD', 'CONFIRMING', 'CONFIRMED', 'RELEASED', 'EXPIRED')),
    expires_at timestamptz NOT NULL,
    plan_json jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS reservations_state_expires_idx
    ON reservations (state, expires_at);

CREATE TABLE IF NOT EXISTS reservation_lines (
    res_id uuid NOT NULL REFERENCES reservations(id) ON DELETE CASCADE,
    sku text NOT NULL,
    node text NOT NULL,
    qty integer NOT NULL CHECK (qty > 0),
    PRIMARY KEY (res_id, sku, node),
    FOREIGN KEY (sku, node) REFERENCES stock(sku, node)
);

CREATE TABLE IF NOT EXISTS orders (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    reservation_id uuid NOT NULL UNIQUE REFERENCES reservations(id),
    state text NOT NULL CHECK (state IN (
        'PENDING', 'PAYMENT_UNKNOWN', 'PAID', 'ALLOCATED', 'CONFIRMED',
        'PAYMENT_DECLINED', 'FAILED'
    )),
    payment_ref text NOT NULL UNIQUE,
    total numeric(12, 2) NOT NULL CHECK (total >= 0),
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS sagas (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    order_id uuid NOT NULL UNIQUE REFERENCES orders(id),
    step text NOT NULL CHECK (step IN (
        'CLAIM_RESERVATION', 'CHARGE', 'PERSIST_PAYMENT', 'ALLOCATE',
        'FINALIZE', 'RELEASE', 'DONE'
    )),
    epoch integer NOT NULL DEFAULT 0 CHECK (epoch >= 0),
    owner text,
    lease_until timestamptz,
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS idempotency (
    key text PRIMARY KEY,
    request_hash text NOT NULL,
    status text NOT NULL,
    response_code integer NOT NULL,
    response_body jsonb NOT NULL,
    resource_id uuid,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS stock_ledger (
    id bigserial PRIMARY KEY,
    sku text NOT NULL,
    node text NOT NULL,
    delta_avail integer NOT NULL,
    delta_res integer NOT NULL,
    delta_sold integer NOT NULL,
    reason text NOT NULL,
    ref_id text NOT NULL,
    ts timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (sku, node) REFERENCES stock(sku, node)
);

CREATE OR REPLACE FUNCTION reject_stock_ledger_mutation()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    RAISE EXCEPTION 'stock_ledger is append-only';
END;
$$;

DROP TRIGGER IF EXISTS stock_ledger_append_only ON stock_ledger;
CREATE TRIGGER stock_ledger_append_only
BEFORE UPDATE OR DELETE ON stock_ledger
FOR EACH ROW EXECUTE FUNCTION reject_stock_ledger_mutation();

CREATE TABLE IF NOT EXISTS saga_events (
    saga_id uuid NOT NULL REFERENCES sagas(id) ON DELETE CASCADE,
    seq integer NOT NULL CHECK (seq >= 0),
    step text NOT NULL,
    detail jsonb NOT NULL,
    ts timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (saga_id, seq)
);
