-- Current details only. Keep the cache proportional to the tracked population,
-- not the promotion list, past players or the number of profile checks.
BEGIN;

CREATE TABLE player_profile_extras (
    player_id bigint PRIMARY KEY REFERENCES players(id),
    observed_at timestamptz NOT NULL,
    response_hash text NOT NULL CHECK (response_hash ~ '^[0-9a-f]{64}$'),
    details jsonb NOT NULL CHECK (jsonb_typeof(details) = 'object')
);
GRANT SELECT, INSERT, UPDATE (observed_at, response_hash, details)
    ON player_profile_extras TO clashlens_collector;

CREATE FUNCTION clashlens_expire_profile_extras() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER AS $$
BEGIN
    DELETE FROM player_profile_extras WHERE player_id = OLD.id;
    RETURN NULL;
END;
$$;
DO $$
BEGIN
    EXECUTE format(
        'ALTER FUNCTION %I.clashlens_expire_profile_extras() SET search_path TO pg_catalog, %I, pg_temp',
        current_schema(), current_schema()
    );
END $$;
REVOKE ALL ON FUNCTION clashlens_expire_profile_extras() FROM PUBLIC;
CREATE TRIGGER expire_profile_extras AFTER UPDATE OF active ON players
    FOR EACH ROW WHEN (OLD.active AND NOT NEW.active)
    EXECUTE FUNCTION clashlens_expire_profile_extras();

-- Older logs can give a date in battleTime instead of a duration. Return
-- seconds only, without giving the API access to the rest of the report.
CREATE VIEW api_battle_details AS
SELECT id,
       CASE WHEN source_json ->> 'battleTimestamp' IS NOT NULL
                 AND source_json ->> 'battleTime' ~ '^[0-9]{1,3}$'
            THEN (source_json ->> 'battleTime')::integer END AS battle_time,
       CASE WHEN source_json ->> 'opponentTownHallLevel' ~ '^[1-9][0-9]?$'
            THEN (source_json ->> 'opponentTownHallLevel')::integer END AS opponent_town_hall_level
FROM battle_source_rows WHERE outcome = 'valid_legend';
GRANT SELECT ON api_battle_details TO clashlens_python_api;

INSERT INTO clash_lens_schema_migrations(version) VALUES (152);
COMMIT;
