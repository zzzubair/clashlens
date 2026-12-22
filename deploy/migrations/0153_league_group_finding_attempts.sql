-- Clash Lens deployment migration 0153.
-- The group finder's weekly read count and each player's tries, saved before
-- a finding read is sent, so a restart keeps the week's 75,000-read cap and
-- the two tries each player gets, whether a read failed, got an answer that
-- could not be saved or was answered. A request no key started gives its try
-- back. Promotion proof reads are not counted here.
--
-- Size: one row per player read that week, at most 75,000 (the cap), about
-- 6 MB with its key. The finder deletes earlier weeks' rows when a new week
-- starts, so the table never holds more than one week.
BEGIN;

CREATE TABLE league_group_finding_attempts (
    week_start timestamptz NOT NULL CHECK (week_start = clashlens_week_start(week_start)),
    player_tag text NOT NULL,
    tries smallint NOT NULL CHECK (tries > 0),
    PRIMARY KEY (week_start, player_tag)
);

REVOKE ALL ON TABLE league_group_finding_attempts
    FROM PUBLIC, clashlens_python_worker, clashlens_python_api, clashlens_collector;
GRANT SELECT, INSERT, DELETE ON TABLE league_group_finding_attempts TO clashlens_collector;
GRANT UPDATE (tries) ON TABLE league_group_finding_attempts TO clashlens_collector;

INSERT INTO clash_lens_schema_migrations(version) VALUES (153)
ON CONFLICT (version) DO NOTHING;
COMMIT;
