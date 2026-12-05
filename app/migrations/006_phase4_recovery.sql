ALTER TABLE orders
    ADD COLUMN IF NOT EXISTS next_check_at timestamptz,
    ADD COLUMN IF NOT EXISTS attempts integer NOT NULL DEFAULT 0;

ALTER TABLE sagas
    ADD COLUMN IF NOT EXISTS next_check_at timestamptz;

CREATE INDEX IF NOT EXISTS orders_payment_unknown_due_idx
    ON orders (state, next_check_at)
    WHERE state = 'PAYMENT_UNKNOWN';
