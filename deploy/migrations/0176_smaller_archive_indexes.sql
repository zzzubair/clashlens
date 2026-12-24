-- Clash Lens deployment migration 0176.
-- Smaller indexes on the list of archived copies.
--
-- archive_catalogue has one row for each archived response, about 270 bytes,
-- and three indexes that together held its 107-letter archive address three
-- more times. The unique one on the address itself stays. The other two:
--
--   (response_hash, archive_reference) was there for two foreign keys, which
--   migration 0175 points at the address alone. Finding a copy by its hash now
--   uses a hash index, which holds 4 bytes of each hash.
--
--   "which copies are due to be retired" now holds only the date. Copies due
--   at the same moment are retired in no set order.
--
-- This file runs outside a transaction, while ./ops up has the services
-- stopped: ./ops sends it to psql one statement at a time. Both new indexes can
-- be built by hand first, away from a Reset and with everything running; this
-- file then skips them, and only reads league_group_reads once to check its new
-- foreign key. A step that fails records no version and the next run repeats it.
DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_index WHERE indexrelid = to_regclass('archive_catalogue_due') AND NOT indisvalid) THEN DROP INDEX archive_catalogue_due; END IF; END $$;

DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_index WHERE indexrelid = to_regclass('archive_catalogue_response') AND NOT indisvalid) THEN DROP INDEX archive_catalogue_response; END IF; END $$;

CREATE INDEX CONCURRENTLY IF NOT EXISTS archive_catalogue_due
    ON archive_catalogue (retire_after) WHERE availability = 'verified';

CREATE INDEX CONCURRENTLY IF NOT EXISTS archive_catalogue_response
    ON archive_catalogue USING hash (response_hash);

DROP INDEX CONCURRENTLY IF EXISTS archive_catalogue_retention;

ALTER TABLE archive_catalogue DROP CONSTRAINT IF EXISTS archive_catalogue_response_hash_archive_reference_key;

ALTER TABLE league_group_reads VALIDATE CONSTRAINT league_group_reads_archive_copy_fk;

INSERT INTO clash_lens_schema_migrations(version) VALUES (176)
ON CONFLICT (version) DO NOTHING;
