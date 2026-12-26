-- Clash Lens deployment migration 0188.
-- Lets the worker read the country lists the collector already pulls at
-- 17:00 UTC (migration 0143). A player's own readings can each look late
-- after a battle for the same trophies the game left out all day; the list
-- between them shows which it was (reset_total.py). On 24 December 2026 the
-- Daily board showed #8V28L2C8P 40 below the game's own list for that.
--
-- Only read access, only to the columns that lookup uses. Nothing new is
-- stored, and nothing changes in how long the lists are kept (28 days).
BEGIN;

GRANT SELECT (boundary_at, purpose, location_id, failure, requested_at, body_gzip)
    ON TABLE game_ranking_pulls TO clashlens_python_worker;

INSERT INTO clash_lens_schema_migrations(version) VALUES (188)
ON CONFLICT (version) DO NOTHING;
COMMIT;
