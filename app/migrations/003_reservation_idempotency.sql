ALTER TABLE reservations
    ADD COLUMN IF NOT EXISTS idempotency_key text;

CREATE UNIQUE INDEX IF NOT EXISTS reservations_idempotency_key_uq
    ON reservations (idempotency_key)
    WHERE idempotency_key IS NOT NULL;
