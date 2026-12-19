-- At 12,450 finishers per Season, about 16 MB of compressed answers and
-- 30 to 50 MB of indexed finishes per year. Older lists have up to 169,012
-- finishers in the sample, so allow 300 to 500 MB for the one-time import.
BEGIN;

-- Turning lists off restores the original refresh policy for players who
-- never used it, but cannot discard finishes already retained as fallback.
ALTER TABLE clashking_history_fetches ADD COLUMN keep_finishes boolean NOT NULL DEFAULT false;

-- Older imports sometimes used the following Season's ID. Keep their rows
-- intact without preventing a different source label from using that ID.
ALTER TABLE clashking_season_finishes
    DROP CONSTRAINT clashking_season_finishes_pkey,
    ADD PRIMARY KEY (player_id, season_id, source_season);

CREATE TABLE season_list_pages (
    season_end timestamptz NOT NULL CHECK (
        season_end >= '2025-11-03 05:00:00+00'
        AND mod(extract(epoch FROM season_end - timestamptz '2025-11-03 05:00:00+00'), 2419200) = 0
    ),
    page_number integer NOT NULL CHECK (page_number > 0),
    game_season_id text NOT NULL,
    requested_after text,
    requested_at timestamptz NOT NULL CHECK (requested_at >= season_end),
    completed_at timestamptz NOT NULL CHECK (completed_at >= requested_at),
    body_sha256 bytea NOT NULL CHECK (octet_length(body_sha256) = 32),
    -- The digest is of the bytes received. Only decompress for proof if
    -- the game sent plain JSON and the collector compressed it for storage.
    received_gzip boolean NOT NULL,
    body_gzip bytea NOT NULL CHECK (octet_length(body_gzip) > 0),
    PRIMARY KEY (season_end, page_number),
    CHECK ((page_number = 1) = (requested_after IS NULL))
);

-- A finisher need not be tracked. Importing a list must not start tracking
-- or turn the result into a league-history observation for a settled day.
CREATE TABLE season_list_finishes (
    season_end timestamptz NOT NULL,
    page_number integer NOT NULL,
    normalized_tag text NOT NULL CHECK (normalized_tag ~ '^#[0289PYLQGRJCUV]+$'),
    placement integer NOT NULL CHECK (placement > 0),
    trophies integer NOT NULL CHECK (trophies >= 0),
    PRIMARY KEY (normalized_tag, season_end),
    UNIQUE (season_end, placement),
    FOREIGN KEY (season_end, page_number) REFERENCES season_list_pages (season_end, page_number)
);

-- The sweep can finish hours later. Compare at read time in either order,
-- without granting the collector access to a player's league history.
CREATE VIEW season_list_comparisons WITH (security_invoker = true) AS
SELECT page.season_end, page.completed_at AS first_seen_at,
       page.completed_at - page.season_end AS first_seen_delay,
       comparison.*
FROM season_list_pages AS page
CROSS JOIN LATERAL (
    SELECT count(list.placement) AS list_count, count(sweep.normalized_tag) AS sweep_count,
           max(list.placement) - count(list.placement) AS skipped_ranks,
           count(*) FILTER (WHERE list.normalized_tag IS NULL) AS sweep_only,
           count(*) FILTER (WHERE sweep.normalized_tag IS NULL) AS list_only,
           count(*) FILTER (WHERE list.normalized_tag IS NOT NULL AND sweep.normalized_tag IS NOT NULL
               AND (list.placement, list.trophies) IS DISTINCT FROM
                   (sweep.placement, sweep.league_trophies)) AS disagreements
    FROM (SELECT * FROM season_list_finishes WHERE season_end = page.season_end) AS list
    FULL JOIN (
        SELECT player.normalized_tag, history.placement, history.league_trophies
        FROM player_league_history_entries AS history
        JOIN players AS player ON player.id = history.player_id
        WHERE history.league_tier_id = 105000036
          AND history.league_season_id = extract(epoch FROM page.season_end)::bigint::text
    ) AS sweep USING (normalized_tag)
) AS comparison
WHERE page.page_number = 1;

REVOKE ALL ON season_list_pages, season_list_finishes, season_list_comparisons
    FROM PUBLIC, clashlens_collector, clashlens_python_api, clashlens_python_worker;
GRANT INSERT, SELECT (season_end, page_number) ON season_list_pages TO clashlens_collector;
GRANT INSERT ON season_list_finishes TO clashlens_collector;
GRANT SELECT ON season_list_finishes TO clashlens_python_api;
GRANT SELECT (season_end, page_number, completed_at) ON season_list_pages TO clashlens_python_api;

INSERT INTO clash_lens_schema_migrations(version) VALUES (151)
ON CONFLICT (version) DO NOTHING;
COMMIT;
