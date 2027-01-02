-- Clash Lens deployment migration 0172.
-- Smaller indexes on the rows migration 0171 shortened.
--
-- collector_observations kept two sorted indexes on long text: the response
-- hash (64 letters) and the archive address (about 107 letters, the hash
-- inside it). Every lookup asks for one exact hash, so a hash index, which
-- keeps 4 bytes of each value, answers it. A lookup by address now names the
-- address's hash too and uses the same index. The few rows still waiting for
-- their archive address get a small list of their own.
--
-- observation_processing_outcomes repeated two long version names on every row
-- of the unique index that stops an outcome being saved twice. The new one
-- holds an 8-byte number made from the two names instead. Two different pairs
-- of names would share a number once in 18 billion billion.
--
-- Built without blocking writes, so this file runs outside a transaction:
-- ./ops sends it to psql one statement at a time. Building reads the whole
-- table while ./ops up has the services stopped. To keep that out of the
-- deploy, run the CREATE INDEX lines by hand first, away from a Reset;
-- the file then skips them. A build that fails leaves an unusable index and
-- records no version, so the next run drops that index and builds it again.
DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_index WHERE indexrelid = to_regclass('collector_observations_response_lookup') AND NOT indisvalid) THEN DROP INDEX collector_observations_response_lookup; END IF; END $$;
DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_index WHERE indexrelid = to_regclass('collector_observations_unarchived') AND NOT indisvalid) THEN DROP INDEX collector_observations_unarchived; END IF; END $$;
DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_index WHERE indexrelid = to_regclass('observation_processing_outcomes_once') AND NOT indisvalid) THEN DROP INDEX observation_processing_outcomes_once; END IF; END $$;
DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_index WHERE indexrelid = to_regclass('observation_processing_outcomes_payload') AND NOT indisvalid) THEN DROP INDEX observation_processing_outcomes_payload; END IF; END $$;

CREATE INDEX CONCURRENTLY IF NOT EXISTS collector_observations_response_lookup
    ON collector_observations USING hash (response_hash);
CREATE INDEX CONCURRENTLY IF NOT EXISTS collector_observations_unarchived
    ON collector_observations (response_hash) WHERE archive_reference IS NULL;
CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS observation_processing_outcomes_once
    ON observation_processing_outcomes (
        observation_id,
        hashtextextended(parser_version, hashtextextended(processing_version, 0)));
CREATE INDEX CONCURRENTLY IF NOT EXISTS observation_processing_outcomes_payload
    ON observation_processing_outcomes (parsed_payload_id) WHERE parsed_payload_id IS NOT NULL;

DROP INDEX CONCURRENTLY IF EXISTS collector_observations_response_hash;
DROP INDEX CONCURRENTLY IF EXISTS collector_observations_archive_reference;
ALTER TABLE observation_processing_outcomes
    DROP CONSTRAINT IF EXISTS observation_processing_outcom_observation_id_parser_version_key;
DROP INDEX CONCURRENTLY IF EXISTS observation_processing_outcomes_payload_v4;

INSERT INTO clash_lens_schema_migrations(version) VALUES (172)
ON CONFLICT (version) DO NOTHING;
