-- Clash Lens deployment migration 0174.
-- A small lookup for "have we already saved this exact profile?".
--
-- player_profile_versions_semantic_projection_v4 held every version's whole
-- JSON document, more than 400 bytes, to find one equal to a new response.
-- The player and the trophy count already narrow it to a handful of rows, so
-- the new index holds only those two numbers, about 25 bytes a row, and the
-- worker compares the rest in the rows it finds.
--
-- Built without blocking writes, so this file runs outside a transaction:
-- ./ops sends it to psql one statement at a time. Building reads the whole
-- table while ./ops up has the services stopped. To keep that out of the
-- deploy, run the CREATE INDEX line by hand first, away from a Reset; the file
-- then skips it. A build that fails leaves an unusable index and records no
-- version, so the next run drops that index and builds it again.
DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_index WHERE indexrelid = to_regclass('player_profile_versions_player_trophies') AND NOT indisvalid) THEN DROP INDEX player_profile_versions_player_trophies; END IF; END $$;

CREATE INDEX CONCURRENTLY IF NOT EXISTS player_profile_versions_player_trophies
    ON player_profile_versions (player_id, trophies);

DROP INDEX CONCURRENTLY IF EXISTS player_profile_versions_semantic_projection_v4;

INSERT INTO clash_lens_schema_migrations(version) VALUES (174)
ON CONFLICT (version) DO NOTHING;
