-- Clash Lens deployment migration 0181.
-- Look responses up by hash after migration 0182, which leaves the hash out of
-- rows whose archive address already holds it.
--
-- Each index covers the hash wherever the row has it: its own column or the
-- sixth part of its address, s3://bucket/sha256/ab/<hash>. They replace the two
-- hash indexes from migrations 0172 and 0176, which 0182 drops, and are as big.
--
-- Built without blocking writes, so this file runs outside a transaction, while
-- ./ops up has the services stopped. Building reads both tables once. To keep
-- that out of the deploy, run the CREATE INDEX lines by hand first, away from a
-- Reset; the file then skips them. A build that fails leaves an unusable index
-- and records no version, so the next run drops that index and builds it again.
DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_index WHERE indexrelid = to_regclass('collector_observations_hash_lookup') AND NOT indisvalid) THEN DROP INDEX collector_observations_hash_lookup; END IF; END $$;
DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_index WHERE indexrelid = to_regclass('archive_catalogue_hash_lookup') AND NOT indisvalid) THEN DROP INDEX archive_catalogue_hash_lookup; END IF; END $$;

CREATE INDEX CONCURRENTLY IF NOT EXISTS collector_observations_hash_lookup
    ON collector_observations
    USING hash (COALESCE(response_hash, split_part(archive_reference, '/', 6)));
CREATE INDEX CONCURRENTLY IF NOT EXISTS archive_catalogue_hash_lookup
    ON archive_catalogue
    USING hash (COALESCE(response_hash, split_part(archive_reference, '/', 6)));
-- Without this PostgreSQL would guess that each hash fits 1 row in 200. It reads
-- a sample, not the whole table.
ANALYZE collector_observations;
ANALYZE archive_catalogue;

INSERT INTO clash_lens_schema_migrations(version) VALUES (181)
ON CONFLICT (version) DO NOTHING;
