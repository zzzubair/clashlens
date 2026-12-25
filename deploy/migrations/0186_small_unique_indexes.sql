-- Clash Lens deployment migration 0186.
-- Keep archive addresses and occurrence keys unique with small indexes.
--
-- Each index holds a 16-byte fingerprint of the text, not the text itself: about
-- 42 bytes a row where the indexes that migration 0187 drops take 186 and 78.
-- Two different texts with one fingerprint would be refused, never mixed up;
-- with a trillion rows the odds of one such pair are 1 in 600 trillion.
--
-- Built without blocking writes, so this file runs outside a transaction, while
-- ./ops up has the services stopped. Building reads both tables twice. To keep
-- that out of the deploy, run the CREATE INDEX lines by hand first, away from a
-- Reset; the file then skips them. A build that fails leaves an unusable index
-- and records no version, so the next run drops that index and builds it again.
DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_index WHERE indexrelid = to_regclass('archive_catalogue_address_once') AND NOT indisvalid) THEN DROP INDEX archive_catalogue_address_once; END IF; END $$;
DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_index WHERE indexrelid = to_regclass('collector_observations_occurrence_once') AND NOT indisvalid) THEN DROP INDEX collector_observations_occurrence_once; END IF; END $$;

CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS archive_catalogue_address_once
    ON archive_catalogue ((md5(archive_reference)::uuid));
CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS collector_observations_occurrence_once
    ON collector_observations ((md5(occurrence_key)::uuid));

INSERT INTO clash_lens_schema_migrations(version) VALUES (186)
ON CONFLICT (version) DO NOTHING;
