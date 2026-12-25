-- Clash Lens deployment migration 0178.
-- A smaller "have we already saved this battle report?" index.
--
-- Every battle log lists up to 50 battles, about 47 of them already saved, so
-- each report's 64-letter SHA-256 hash is looked up in a unique index. The new
-- index holds the hash's first 32 letters as 16 bytes: about 35 bytes a row
-- instead of about 130. Those 128 bits still tell every report apart, and the
-- worker compares the whole hash in the row it finds.
--
-- battle_source_rows_payload_order_v4 repeated the unique index
-- battle_source_rows_payload_order_v4_key column for column.
--
-- Built without blocking writes, so this file runs outside a transaction:
-- ./ops sends it to psql one statement at a time. Building reads the whole
-- table while ./ops up has the services stopped. To keep that out of the
-- deploy, run the CREATE INDEX line by hand first, away from a Reset; the file
-- then skips it. A build that fails leaves an unusable index and records no
-- version, so the next run drops that index and builds it again.
DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_index WHERE indexrelid = to_regclass('battle_source_rows_report') AND NOT indisvalid) THEN DROP INDEX battle_source_rows_report; END IF; END $$;

CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS battle_source_rows_report
    ON battle_source_rows ((left(report_hash, 32)::uuid)) WHERE report_hash IS NOT NULL;

DROP INDEX CONCURRENTLY IF EXISTS battle_source_rows_report_hash;
DROP INDEX CONCURRENTLY IF EXISTS battle_source_rows_payload_order_v4;

INSERT INTO clash_lens_schema_migrations(version) VALUES (178)
ON CONFLICT (version) DO NOTHING;
