BEGIN;

-- Claim before the request. Restarts keep the daily count, the one spelling
-- awaiting proof and its next retry, even if the game or the save fails.
CREATE TABLE league_tier_refresh (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    attempted_on date,
    attempts smallint NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND 6),
    retry_at timestamptz,
    pending_id integer CHECK (pending_id BETWEEN 105000001 AND 105000036),
    pending_name varchar(128),
    last_read_ok boolean,
    CHECK ((pending_id IS NULL) = (pending_name IS NULL))
);
INSERT INTO league_tier_refresh DEFAULT VALUES;

-- Keep one original answer for each set of newly proven names. Old spellings
-- remain evidence when the worker replays a saved profile.
CREATE TABLE league_tier_lists (
    received_at timestamptz PRIMARY KEY,
    body bytea NOT NULL CHECK (octet_length(body) BETWEEN 1 AND 262144)
);
CREATE TABLE league_tiers (
    tier_id integer NOT NULL CHECK (tier_id BETWEEN 105000000 AND 105000036),
    name text NOT NULL CHECK (length(name) BETWEEN 1 AND 128 AND name = btrim(name)),
    first_list_at timestamptz NOT NULL REFERENCES league_tier_lists (received_at),
    PRIMARY KEY (tier_id, name)
);

REVOKE ALL ON league_tier_refresh, league_tier_lists, league_tiers
    FROM PUBLIC, clashlens_collector, clashlens_python_worker, clashlens_python_api;
GRANT SELECT, UPDATE (attempted_on, attempts, retry_at, pending_id, pending_name, last_read_ok)
    ON league_tier_refresh TO clashlens_collector;
GRANT INSERT ON league_tier_lists TO clashlens_collector;
GRANT SELECT, INSERT ON league_tiers TO clashlens_collector;
GRANT SELECT (tier_id, name) ON league_tiers TO clashlens_python_worker;

INSERT INTO clash_lens_schema_migrations(version) VALUES (150);
COMMIT;
