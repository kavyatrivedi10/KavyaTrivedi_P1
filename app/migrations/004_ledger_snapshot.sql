ALTER TABLE stock_ledger
    ADD COLUMN IF NOT EXISTS ledger_xid xid8 NOT NULL DEFAULT pg_current_xact_id();
