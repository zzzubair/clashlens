-- Clash Lens deployment migration 0185.
-- Finds the lists that name a list as their base (migration 0184), which the
-- database checks before that list may go. Built while everything runs. A build
-- that fails leaves an unusable index and records no version, so the next run
-- drops that index and builds it again.
DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_index WHERE indexrelid = to_regclass('battle_payload_row_lists_base') AND NOT indisvalid) THEN DROP INDEX battle_payload_row_lists_base; END IF; END $$;
CREATE INDEX CONCURRENTLY IF NOT EXISTS battle_payload_row_lists_base
    ON battle_payload_row_lists (base_payload_id) WHERE base_payload_id IS NOT NULL;

INSERT INTO clash_lens_schema_migrations(version) VALUES (185)
ON CONFLICT (version) DO NOTHING;
