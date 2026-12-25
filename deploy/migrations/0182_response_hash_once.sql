-- Clash Lens deployment migration 0182.
-- Save a response's hash once in each row, not beside an address that holds it.
--
-- An archived response is stored at s3://bucket/sha256/ab/<hash>. Both tables
-- that name such an address, collector_observations and archive_catalogue, also
-- saved the same 64 letters in response_hash. That column is now worked out
-- when read, so every query sees it as before. A row keeps its own copy, in
-- saved_response_hash, only while it has no address yet or when the address has
-- any other shape.
--
-- Nothing can swap the hash: a saved response keeps the one it came with
-- whatever happens to its address, is still refused an address whose bytes have
-- another hash, and an archived copy still cannot change its own.
--
-- Locks: only the tables' descriptions change, not their rows, so each table is
-- locked for milliseconds at any size, in ./ops up's trial on the running
-- database too. The new checks are added NOT VALID, so no saved row is read.
BEGIN;

ALTER TABLE collector_observations RENAME COLUMN response_hash TO saved_response_hash;
ALTER TABLE collector_observations
    ALTER COLUMN saved_response_hash DROP NOT NULL,
    ADD COLUMN response_hash text GENERATED ALWAYS AS (
        COALESCE(saved_response_hash, split_part(archive_reference, '/', 6))) VIRTUAL,
    ADD CONSTRAINT collector_observations_response_hash_check CHECK (
        COALESCE(response_hash, '') ~ '^[0-9a-f]{64}$'
        AND COALESCE(archive_catalogue_hash = response_hash, true)) NOT VALID;
ALTER TABLE archive_catalogue RENAME COLUMN response_hash TO saved_response_hash;
DROP TRIGGER archive_catalogue_keep_hash ON archive_catalogue;
ALTER TABLE archive_catalogue
    ALTER COLUMN saved_response_hash DROP NOT NULL,
    ADD COLUMN response_hash text GENERATED ALWAYS AS (
        COALESCE(saved_response_hash, split_part(archive_reference, '/', 6))) VIRTUAL,
    ADD CONSTRAINT archive_catalogue_hash_check CHECK (
        COALESCE(response_hash, '') ~ '^[0-9a-f]{64}$') NOT VALID;
CREATE TRIGGER archive_catalogue_keep_hash
    BEFORE UPDATE OF saved_response_hash, archive_reference ON archive_catalogue
    FOR EACH ROW WHEN (
        COALESCE(NEW.saved_response_hash, split_part(NEW.archive_reference, '/', 6))
        IS DISTINCT FROM
        COALESCE(OLD.saved_response_hash, split_part(OLD.archive_reference, '/', 6)))
    EXECUTE FUNCTION clashlens_keep_archived_hash();
GRANT SELECT (response_hash) ON collector_observations, archive_catalogue
    TO clashlens_archive_retention;

-- Replaced by the two indexes of migration 0181. Neither exists yet when ./ops up
-- tries this file before 0172 and 0176 ran, as it leaves index files out.
DROP INDEX IF EXISTS collector_observations_response_lookup;
DROP INDEX IF EXISTS archive_catalogue_response;

-- The two views over collector_observations followed the renamed column. They
-- keep their columns and read the worked out one instead.
DO $$
DECLARE shown text;
BEGIN
    FOREACH shown IN ARRAY ARRAY[
        'collector_observations_in_full', 'observation_processing_outcomes_in_full'
    ] LOOP
        EXECUTE format('CREATE OR REPLACE VIEW %I AS %s', shown, replace(
            pg_get_viewdef(shown::regclass), 'saved_response_hash', 'response_hash'));
    END LOOP;
END $$;

-- As before, for a new response and one that gets its address later, and then
-- leaves the hash out when the address holds it. A rule that runs before the
-- save cannot read a worked out column, so it works the hash out itself.
CREATE OR REPLACE FUNCTION clashlens_observed_archive_retention()
RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE known_hash text := NEW.saved_response_hash;
BEGIN
    IF TG_OP = 'UPDATE' THEN
        known_hash := COALESCE(known_hash, OLD.saved_response_hash,
                               split_part(OLD.archive_reference, '/', 6));
        NEW.saved_response_hash := known_hash;
    END IF;
    IF NEW.archive_reference IS NULL THEN
        RETURN NEW;
    END IF;
    known_hash := COALESCE(known_hash, split_part(NEW.archive_reference, '/', 6));
    IF NOT EXISTS (
        SELECT 1 FROM archive_catalogue
        WHERE response_hash = known_hash
          AND archive_reference = NEW.archive_reference
          AND availability = 'verified'
    ) THEN
        RAISE EXCEPTION 'observation requires a currently verified archive location';
    END IF;
    UPDATE archive_catalogue
    SET retire_after = clashlens_season_retire_after(NEW.response_completed_at)
    WHERE response_hash = known_hash
      AND archive_reference = NEW.archive_reference
      AND retire_after < clashlens_season_retire_after(NEW.response_completed_at);
    NEW.saved_response_hash := NULLIF(
        known_hash, split_part(NEW.archive_reference, '/', 6));
    RETURN NEW;
END $$;
DROP TRIGGER collector_observations_archive_copy ON collector_observations;
CREATE TRIGGER collector_observations_archive_copy
    BEFORE UPDATE OF saved_response_hash, archive_reference ON collector_observations
    FOR EACH ROW WHEN (
        NEW.archive_reference IS DISTINCT FROM OLD.archive_reference
        OR COALESCE(NEW.saved_response_hash, split_part(NEW.archive_reference, '/', 6))
           IS DISTINCT FROM
           COALESCE(OLD.saved_response_hash, split_part(OLD.archive_reference, '/', 6)))
    EXECUTE FUNCTION clashlens_observed_archive_retention();

-- As in migration 0171, and it leaves out the hash.
CREATE OR REPLACE FUNCTION clashlens_shorten_observation() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.scope := CASE WHEN NEW.endpoint = 'global_player_rankings' THEN 'global'
                      ELSE COALESCE(NEW.scope, 'player') END;
    NEW.collector_version := NULLIF(NEW.collector_version, 'clashlens-python-collector-v1');
    NEW.request_method := NULLIF(NEW.request_method, 'GET');
    NEW.request_path := NULLIF(
        NEW.request_path, clashlens_standard_request_path(NEW.endpoint, NEW.normalized_tag)
    );
    NEW.request_query := NULLIF(
        NEW.request_query,
        CASE WHEN NEW.scope = 'global' THEN 'limit=200' ELSE '' END
    );
    NEW.paging_envelope_state := NULLIF(
        NEW.paging_envelope_state,
        CASE WHEN NEW.scope = 'global' THEN 'malformed' ELSE 'not_applicable' END
    );
    NEW.source_adapter_version := NULLIF(
        NEW.source_adapter_version, clashlens_standard_adapter(NEW.endpoint)
    );
    NEW.archive_catalogue_hash := NULLIF(
        NEW.archive_catalogue_hash,
        COALESCE(NEW.saved_response_hash, split_part(NEW.archive_reference, '/', 6)));
    NEW.saved_response_hash := NULLIF(
        NEW.saved_response_hash, split_part(NEW.archive_reference, '/', 6));
    NEW.evidence_headers := clashlens_short_headers(NEW.evidence_headers);
    RETURN NEW;
END $$;

-- As in migration 0171, and it also picks rows whose only repeat is the hash:
-- those saved, or already shortened, between 0171 and this.
CREATE OR REPLACE FUNCTION clashlens_shorten_saved_responses(after_id bigint, max_rows integer)
RETURNS bigint LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
DECLARE
    batch bigint[];
BEGIN
    SELECT array_agg(id) INTO batch FROM (
        SELECT id FROM collector_observations WHERE id > after_id ORDER BY id LIMIT max_rows
    ) AS next;
    UPDATE collector_observations SET archive_catalogue_hash = archive_catalogue_hash
    WHERE id = ANY(batch) AND (num_nonnulls(
        collector_version, request_method, request_path, request_query,
        paging_envelope_state, source_adapter_version, archive_catalogue_hash) > 0
        OR saved_response_hash = split_part(archive_reference, '/', 6));
    UPDATE observation_processing_outcomes SET endpoint = endpoint
    WHERE observation_id = ANY(batch) AND num_nonnulls(
        endpoint, response_hash, source_http_status, source_observed_at) > 0;
    RETURN batch[cardinality(batch)];
END $$;

-- Archived copies saved before this keep their hash until an operator takes it
-- out, a batch at a time and while everything runs:
--   SELECT clashlens_shorten_archive_rows('', 5000);
-- and again with the address it returns, until it returns NULL. VACUUM then
-- frees the space for new rows. Rewriting a row adds an entry to each index, so
-- the address index doubles until it is rebuilt, also while everything runs:
--   reindexdb --concurrently --index=archive_catalogue_archive_reference_key
CREATE FUNCTION clashlens_shorten_archive_rows(after_reference text, max_rows integer)
RETURNS text LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
DECLARE
    batch text[];
BEGIN
    SELECT array_agg(archive_reference ORDER BY archive_reference) INTO batch FROM (
        SELECT archive_reference FROM archive_catalogue
        WHERE archive_reference > after_reference
        ORDER BY archive_reference LIMIT max_rows
    ) AS next;
    UPDATE archive_catalogue SET saved_response_hash = NULL
    WHERE archive_reference = ANY(batch)
      AND saved_response_hash = split_part(archive_reference, '/', 6);
    RETURN batch[cardinality(batch)];
END $$;
REVOKE ALL ON FUNCTION clashlens_shorten_archive_rows(text, integer) FROM PUBLIC;

INSERT INTO clash_lens_schema_migrations(version) VALUES (182)
ON CONFLICT (version) DO NOTHING;
COMMIT;
