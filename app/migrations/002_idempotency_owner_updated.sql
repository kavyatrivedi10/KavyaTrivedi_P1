ALTER TABLE idempotency
    ADD COLUMN IF NOT EXISTS owner text,
    ADD COLUMN IF NOT EXISTS updated_at timestamptz NOT NULL DEFAULT now();
