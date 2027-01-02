-- Clash Lens deployment migration 0171.
-- Smaller rows for every response the collector saves.
--
-- Each response, about 14,000 players times 25 or more a day, saved the same
-- text again and again: its request path (the player's tag and the endpoint
-- give it), its collector and adapter versions, its hash twice, the same
-- three answer headers spelled out in full, and three columns PostgreSQL
-- worked out from the others and still stored. Its
-- processing outcome then repeated the response's hash, endpoint, status and
-- time. New rows leave out each value the rest of the row already gives:
--
--   collector_observations: empty means the standard value for the endpoint,
--     and evidence_headers keeps the two numbers that differ, for example
--     [1796027515, 89] for a date and a max-age.
--   observation_processing_outcomes: empty means the same as its observation.
--
-- A value that differs from the standard one is still saved, so nothing is
-- lost. Two views, collector_observations_in_full and
-- observation_processing_outcomes_in_full, show every row, old or new, with
-- every column filled in. No stored row changes and nothing is deleted.
--
-- Locks: every statement changes only the tables' descriptions, not their
-- rows, so each table is locked for milliseconds at any size, in ./ops up's
-- trial on the running database too. The foreign key is added NOT VALID, as
-- the one it replaces was. Migration 0172 changes the indexes.
BEGIN;

ALTER TABLE collector_observations
    ALTER COLUMN collector_version DROP NOT NULL,
    ALTER COLUMN request_method DROP NOT NULL,
    ALTER COLUMN request_path DROP NOT NULL,
    ALTER COLUMN request_query DROP NOT NULL,
    ALTER COLUMN paging_envelope_state DROP NOT NULL,
    ALTER COLUMN source_adapter_version DROP NOT NULL,
    DROP CONSTRAINT collector_observations_catalogue_fk_v3,
    ADD CONSTRAINT collector_observations_catalogue_fk
        FOREIGN KEY (response_hash, archive_reference)
        REFERENCES archive_catalogue (response_hash, archive_reference) NOT VALID;

-- Worked out when read instead of stored. Dropping endpoint_version also
-- drops collector_observations_source_contract_v3, which no query used.
ALTER TABLE collector_observations
    DROP COLUMN response_observed_at,
    DROP COLUMN endpoint_version,
    DROP COLUMN schema_version;
ALTER TABLE collector_observations
    ADD COLUMN response_observed_at timestamptz
        GENERATED ALWAYS AS (response_completed_at) VIRTUAL,
    ADD COLUMN endpoint_version text GENERATED ALWAYS AS (CASE endpoint
        WHEN 'profile' THEN 'profile-v1'
        WHEN 'battle_log' THEN 'battle-log-v1'
        WHEN 'global_player_rankings' THEN 'global-player-rankings-v1'
        WHEN 'league_history' THEN 'league-history-v1'
    END) VIRTUAL,
    ADD COLUMN schema_version text GENERATED ALWAYS AS (CASE endpoint
        WHEN 'profile' THEN 'profile-schema-v1'
        WHEN 'battle_log' THEN 'battle-log-schema-v1'
        WHEN 'global_player_rankings' THEN 'global-player-rankings-schema-v1'
        WHEN 'league_history' THEN 'league-history-schema-v1'
    END) VIRTUAL;

CREATE FUNCTION clashlens_standard_request_path(endpoint text, normalized_tag text)
RETURNS text LANGUAGE sql IMMUTABLE PARALLEL SAFE
RETURN CASE endpoint
    WHEN 'global_player_rankings' THEN '/v1/locations/global/rankings/players'
    ELSE '/v1/players/%23' || substring(normalized_tag FROM 2) || CASE endpoint
        WHEN 'battle_log' THEN '/battlelog'
        WHEN 'league_history' THEN '/leaguehistory'
        ELSE '' END
END;

CREATE FUNCTION clashlens_standard_adapter(endpoint text)
RETURNS text LANGUAGE sql IMMUTABLE PARALLEL SAFE
RETURN CASE endpoint
    WHEN 'profile' THEN 'player-profile-v1'
    WHEN 'battle_log' THEN 'battle-log-v1'
    WHEN 'global_player_rankings' THEN 'global-player-rankings-v1'
    WHEN 'league_history' THEN 'league-history-v1'
END;

-- The game answers with the same three headers every time; only the date and
-- the cache time change. Headers in any other shape are saved as they came.
CREATE FUNCTION clashlens_full_headers(saved jsonb)
RETURNS jsonb LANGUAGE sql STABLE PARALLEL SAFE
RETURN CASE WHEN jsonb_typeof(saved -> 0) = 'number' THEN jsonb_build_object(
    'date', to_char(to_timestamp((saved ->> 0)::bigint) AT TIME ZONE 'UTC',
                    'Dy, DD Mon YYYY HH24:MI:SS "GMT"'),
    'content-type', 'application/json; charset=utf-8',
    'cache-control', 'public max-age=' || (saved ->> 1)
) ELSE saved END;
CREATE FUNCTION clashlens_short_headers(headers jsonb)
RETURNS jsonb LANGUAGE plpgsql STABLE PARALLEL SAFE AS $$
DECLARE short jsonb;
BEGIN
    IF headers ->> 'date' ~ '^[A-Z][a-z]{2}, \d{2} [A-Z][a-z]{2} \d{4} \d{2}:\d{2}:\d{2} GMT$'
       AND headers ->> 'cache-control' ~ '^public max-age=\d{1,9}$'
       AND pg_input_is_valid(headers ->> 'date', 'timestamptz') THEN
        short := jsonb_build_array(
            extract(epoch FROM (headers ->> 'date')::timestamptz)::bigint,
            substring(headers ->> 'cache-control' FROM 16)::integer);
        IF clashlens_full_headers(short) = headers THEN
            RETURN short;
        END IF;
    END IF;
    RETURN headers;
END $$;

-- Takes over from clashlens_fill_collector_provenance_v2, which filled these
-- in. The checks on the table still refuse a wrong value that is saved.
CREATE FUNCTION clashlens_shorten_observation() RETURNS trigger LANGUAGE plpgsql AS $$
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
    NEW.archive_catalogue_hash := NULLIF(NEW.archive_catalogue_hash, NEW.response_hash);
    NEW.evidence_headers := clashlens_short_headers(NEW.evidence_headers);
    RETURN NEW;
END $$;
DROP TRIGGER collector_observations_fill_provenance_v2 ON collector_observations;
CREATE TRIGGER collector_observations_shorten
    BEFORE INSERT OR UPDATE OF archive_catalogue_hash ON collector_observations
    FOR EACH ROW EXECUTE FUNCTION clashlens_shorten_observation();

CREATE VIEW collector_observations_in_full AS
SELECT id, occurrence_key, player_id, normalized_tag, endpoint, request_started_at,
       response_completed_at, http_status, response_hash, archive_reference,
       COALESCE(collector_version, 'clashlens-python-collector-v1') AS collector_version,
       key_label, clashlens_full_headers(evidence_headers) AS evidence_headers,
       created_at, scope,
       COALESCE(request_method, 'GET') AS request_method,
       COALESCE(request_path, clashlens_standard_request_path(endpoint, normalized_tag))
           AS request_path,
       COALESCE(request_query, CASE WHEN scope = 'global' THEN 'limit=200' ELSE '' END)
           AS request_query,
       COALESCE(paging_envelope_state, CASE WHEN scope = 'global' THEN 'malformed'
                                            ELSE 'not_applicable' END)
           AS paging_envelope_state,
       COALESCE(source_adapter_version, clashlens_standard_adapter(endpoint))
           AS source_adapter_version,
       response_observed_at,
       CASE WHEN archive_reference IS NOT NULL THEN response_hash END
           AS archive_catalogue_hash,
       endpoint_version, schema_version
FROM collector_observations;

-- As before, reading the observation's own hash instead of its second copy.
CREATE OR REPLACE FUNCTION clashlens_observed_archive_retention()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.archive_reference IS NULL THEN
        RETURN NEW;
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM archive_catalogue
        WHERE response_hash = NEW.response_hash
          AND archive_reference = NEW.archive_reference
          AND availability = 'verified'
    ) THEN
        RAISE EXCEPTION 'observation requires a currently verified archive location';
    END IF;
    UPDATE archive_catalogue
    SET retire_after = clashlens_season_retire_after(NEW.response_completed_at)
    WHERE response_hash = NEW.response_hash
      AND archive_reference = NEW.archive_reference
      AND retire_after < clashlens_season_retire_after(NEW.response_completed_at);
    RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION clashlens_reject_expired_job_source()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER AS $$
BEGIN
    -- Acquire the observation fence BEFORE checking availability. Relying on
    -- the later FK check lets an INSERT pass this trigger, wait for retirement,
    -- then create active replay work against an already expired location.
    PERFORM 1 FROM collector_observations
    WHERE id = COALESCE(NEW.observation_id, NEW.replay_observation_id)
    FOR KEY SHARE;
    IF NEW.status NOT IN ('complete', 'cancelled', 'failed') AND EXISTS (
        SELECT 1 FROM collector_observations AS observation
        JOIN archive_catalogue AS catalogue
          ON catalogue.response_hash = observation.response_hash
         AND catalogue.archive_reference = observation.archive_reference
        WHERE observation.id = COALESCE(NEW.observation_id, NEW.replay_observation_id)
          AND catalogue.availability <> 'verified'
    ) THEN
        RAISE EXCEPTION 'raw evidence expired; historical poll replay is unavailable';
    END IF;
    RETURN NEW;
END $$;

-- An archive address holds its bytes' hash, which has the index.
CREATE OR REPLACE FUNCTION clashlens_lock_archive_reference_work(target_reference text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER AS $$
DECLARE target_hash text;
BEGIN
    SELECT response_hash INTO target_hash FROM archive_catalogue
    WHERE archive_reference = target_reference;
    PERFORM 1 FROM collector_observations
    WHERE response_hash = target_hash AND archive_reference = target_reference
    ORDER BY id FOR UPDATE;
    PERFORM 1 FROM python_processing_jobs AS p
    JOIN collector_observations AS o
      ON o.id = COALESCE(p.observation_id, p.replay_observation_id)
    WHERE o.response_hash = target_hash AND o.archive_reference = target_reference
    ORDER BY p.id FOR UPDATE OF p;
END $$;
DO $$
DECLARE fixed text;
BEGIN
    FOREACH fixed IN ARRAY ARRAY[
        'clashlens_reject_expired_job_source()',
        'clashlens_lock_archive_reference_work(text)'
    ] LOOP
        EXECUTE format(
            'ALTER FUNCTION %s SET search_path TO pg_catalog, %I, pg_temp',
            fixed, current_schema()
        );
    END LOOP;
END $$;
GRANT SELECT (response_hash) ON collector_observations TO clashlens_archive_retention;
-- The outcome now relies on its observation, so the collector may only add the
-- archive address later, the one change it makes.
REVOKE UPDATE ON collector_observations FROM clashlens_collector;
GRANT UPDATE (archive_reference, archive_catalogue_hash) ON collector_observations
    TO clashlens_collector;

ALTER TABLE observation_processing_outcomes
    ALTER COLUMN endpoint DROP NOT NULL,
    ALTER COLUMN response_hash DROP NOT NULL,
    ALTER COLUMN source_http_status DROP NOT NULL,
    ALTER COLUMN source_observed_at DROP NOT NULL;

-- The same checks as before, against the observation itself, then the four
-- values the observation already holds are left out.
CREATE OR REPLACE FUNCTION clashlens_validate_processing_payload_v4()
RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE payload parsed_source_payloads%ROWTYPE;
       source collector_observations%ROWTYPE;
BEGIN
    SELECT * INTO source FROM collector_observations WHERE id = NEW.observation_id;
    IF NEW.parsed_payload_id IS NOT NULL THEN
        SELECT * INTO payload FROM parsed_source_payloads WHERE id = NEW.parsed_payload_id;
        IF NOT FOUND
           OR payload.endpoint IS DISTINCT FROM COALESCE(NEW.endpoint, source.endpoint)
           OR payload.response_hash
              IS DISTINCT FROM COALESCE(NEW.response_hash, source.response_hash)
           OR payload.parser_version IS DISTINCT FROM NEW.parser_version
           OR payload.parse_outcome NOT IN ('valid', 'valid_with_gaps') THEN
            RAISE EXCEPTION 'processing outcome canonical payload identity does not match';
        END IF;
        IF payload.response_hash IS DISTINCT FROM source.response_hash
           OR payload.endpoint IS DISTINCT FROM source.endpoint THEN
            RAISE EXCEPTION 'processing outcome does not match collector observation';
        END IF;
    END IF;
    NEW.endpoint := NULLIF(NEW.endpoint, source.endpoint);
    NEW.response_hash := NULLIF(NEW.response_hash, source.response_hash);
    NEW.source_http_status := NULLIF(NEW.source_http_status, source.http_status);
    NEW.source_observed_at := NULLIF(NEW.source_observed_at, source.response_completed_at);
    RETURN NEW;
END $$;

CREATE VIEW observation_processing_outcomes_in_full AS
SELECT outcome.id, outcome.observation_id, outcome.parser_version,
       outcome.processing_version,
       COALESCE(outcome.endpoint, source.endpoint) AS endpoint,
       COALESCE(outcome.response_hash, source.response_hash) AS response_hash,
       COALESCE(outcome.source_http_status, source.http_status) AS source_http_status,
       COALESCE(outcome.source_observed_at, source.response_completed_at)
           AS source_observed_at,
       outcome.outcome, outcome.failure_category, outcome.created_at,
       outcome.attempt_id, outcome.parsed_payload_id
FROM observation_processing_outcomes AS outcome
LEFT JOIN collector_observations AS source ON source.id = outcome.observation_id;

REVOKE ALL ON collector_observations_in_full, observation_processing_outcomes_in_full
    FROM PUBLIC;
GRANT SELECT ON collector_observations_in_full, observation_processing_outcomes_in_full
    TO clashlens_python_worker, clashlens_collector;

-- Rows saved before this keep their size until an operator rewrites them, a
-- batch at a time and while everything runs:
--   SELECT clashlens_shorten_saved_responses(0, 5000);
-- and again with the observation ID it returns, until it returns NULL. The
-- triggers above leave out only what the views fill back in. VACUUM then frees
-- the space for new rows; only VACUUM FULL, which blocks the table while it
-- runs, gives it back to the disk.
CREATE FUNCTION clashlens_shorten_saved_responses(after_id bigint, max_rows integer)
RETURNS bigint LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
DECLARE
    batch bigint[];
BEGIN
    SELECT array_agg(id) INTO batch FROM (
        SELECT id FROM collector_observations WHERE id > after_id ORDER BY id LIMIT max_rows
    ) AS next;
    UPDATE collector_observations SET archive_catalogue_hash = archive_catalogue_hash
    WHERE id = ANY(batch) AND num_nonnulls(
        collector_version, request_method, request_path, request_query,
        paging_envelope_state, source_adapter_version, archive_catalogue_hash) > 0;
    UPDATE observation_processing_outcomes SET endpoint = endpoint
    WHERE observation_id = ANY(batch) AND num_nonnulls(
        endpoint, response_hash, source_http_status, source_observed_at) > 0;
    RETURN batch[cardinality(batch)];
END $$;
REVOKE ALL ON FUNCTION clashlens_shorten_saved_responses(bigint, integer) FROM PUBLIC;

INSERT INTO clash_lens_schema_migrations(version) VALUES (171)
ON CONFLICT (version) DO NOTHING;
COMMIT;
