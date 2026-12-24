-- Clash Lens deployment migration 0180.
-- Smaller indexes for "once for each response and parser".
--
-- Three tables hold a row for each response a parser read, and each has a
-- unique index that stops the same response being saved twice. Those indexes
-- repeated long names, such as 'supercell-battle-parser-v3', on every row. The
-- new ones hold an 8-byte number made from the name instead (and, for
-- parsed_source_payloads, 16 bytes of the response's 64-letter hash). Two
-- different names would share a number once in 18 billion billion. effect_kind
-- has only ever one value, by the table's own check, so its index leaves it
-- out.
--
-- Built without blocking writes, so this file runs outside a transaction:
-- ./ops sends it to psql one statement at a time. Building reads the whole
-- tables while ./ops up has the services stopped. To keep that out of the
-- deploy, run the CREATE INDEX lines by hand first, away from a Reset; the
-- file then skips them. A build that fails leaves an unusable index and
-- records no version, so the next run drops that index and builds it again.
DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_index WHERE indexrelid = to_regclass('player_profile_effects_once') AND NOT indisvalid) THEN DROP INDEX player_profile_effects_once; END IF; END $$;
DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_index WHERE indexrelid = to_regclass('battle_log_observations_once') AND NOT indisvalid) THEN DROP INDEX battle_log_observations_once; END IF; END $$;
DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_index WHERE indexrelid = to_regclass('parsed_source_payloads_once') AND NOT indisvalid) THEN DROP INDEX parsed_source_payloads_once; END IF; END $$;

CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS player_profile_effects_once
    ON player_profile_effects (observation_id, hashtextextended(parser_version, 0));
CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS battle_log_observations_once
    ON battle_log_observations (observation_id, hashtextextended(parser_version, 0));
CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS parsed_source_payloads_once
    ON parsed_source_payloads (
        (left(response_hash, 32)::uuid), endpoint, parser_version);

DROP INDEX CONCURRENTLY IF EXISTS player_profile_effects_observation_parser_kind_v4;
ALTER TABLE battle_log_observations
    DROP CONSTRAINT IF EXISTS battle_log_observations_observation_id_parser_version_key;
ALTER TABLE parsed_source_payloads
    DROP CONSTRAINT IF EXISTS parsed_source_payloads_endpoint_response_hash_parser_versio_key;

INSERT INTO clash_lens_schema_migrations(version) VALUES (180)
ON CONFLICT (version) DO NOTHING;
