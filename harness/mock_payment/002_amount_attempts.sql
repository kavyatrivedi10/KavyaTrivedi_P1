CREATE TABLE IF NOT EXISTS payment_charge_attempts (
    id bigserial PRIMARY KEY,
    ref text NOT NULL,
    amount numeric(12, 2) NOT NULL CHECK (amount >= 0),
    requested_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS payment_charge_attempts_ref_idx
    ON payment_charge_attempts (ref, id);
