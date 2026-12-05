CREATE TABLE IF NOT EXISTS payment_charges (
    ref text PRIMARY KEY,
    amount numeric(12, 2) NOT NULL CHECK (amount >= 0),
    outcome text NOT NULL CHECK (outcome IN ('APPROVED', 'DECLINED', 'UNKNOWN')),
    charged boolean NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS payment_cancellations (
    ref text PRIMARY KEY,
    status text NOT NULL CHECK (status IN ('CANCELLED', 'ALREADY_CHARGED')),
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE OR REPLACE FUNCTION reject_payment_charge_mutation()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    RAISE EXCEPTION 'payment_charges is append-only';
END;
$$;

DROP TRIGGER IF EXISTS payment_charges_append_only ON payment_charges;
CREATE TRIGGER payment_charges_append_only
BEFORE UPDATE OR DELETE ON payment_charges
FOR EACH ROW EXECUTE FUNCTION reject_payment_charge_mutation();

CREATE OR REPLACE FUNCTION reject_payment_cancellation_mutation()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'payment_cancellations is append-only';
END;
$$;

DROP TRIGGER IF EXISTS payment_cancellations_append_only ON payment_cancellations;
CREATE TRIGGER payment_cancellations_append_only
BEFORE UPDATE OR DELETE ON payment_cancellations
FOR EACH ROW EXECUTE FUNCTION reject_payment_cancellation_mutation();
