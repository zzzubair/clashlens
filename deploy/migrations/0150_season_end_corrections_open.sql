-- Clash Lens deployment migration 0150.
-- Lets the collector ask one thing about the Daily board of a Reset that ends
-- a Season: whether a correction to that board is still waiting or underway
-- (queued, waiting on its inputs, being started or being rebuilt). A
-- published board with no open work can still change: a day saved after its
-- deadline queues a correction, and the rebuild that applies it may start an
-- hour or more later. The Legend II and III group reader stays quiet after a
-- Season's last Reset until that board is final, so it needs this answer and
-- no other: any other Reset, and a correction only to the army breakdown
-- (affected_artifacts {army}), answer false. An empty affected_artifacts
-- rebuilds everything, the board included. Seasons are 28 days from the
-- Season that started at 1783918800, as clashlens_season_retire_after
-- (migration 0026) counts them. The collector still cannot read the
-- corrections table itself. Adds no table and no row.
BEGIN;

CREATE FUNCTION clashlens_season_end_corrections_open(reset_at timestamptz)
RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER
AS $$
    SELECT mod(extract(epoch FROM reset_at) - 1783918800, 2419200) = 0
       AND EXISTS (
        SELECT 1 FROM boundary_publication_corrections AS correction
        WHERE correction.boundary_at = reset_at
          AND correction.state NOT IN ('finalized', 'terminal')
          AND (correction.affected_artifacts = ARRAY[]::text[]
               OR 'snapshot' = ANY(correction.affected_artifacts))
    );
$$;

DO $$
BEGIN
    EXECUTE format(
        'ALTER FUNCTION %I.clashlens_season_end_corrections_open(timestamptz) SET search_path TO pg_catalog, %I, pg_temp',
        current_schema(), current_schema()
    );
END $$;
REVOKE ALL ON FUNCTION clashlens_season_end_corrections_open(timestamptz)
    FROM PUBLIC, clashlens_python_worker, clashlens_python_api, clashlens_collector;
GRANT EXECUTE ON FUNCTION clashlens_season_end_corrections_open(timestamptz)
    TO clashlens_collector;

INSERT INTO clash_lens_schema_migrations(version) VALUES (150)
ON CONFLICT (version) DO NOTHING;
COMMIT;
