-- Clash Lens deployment migration 0160.
-- Each Reset reads the Daily board's players before the players already
-- recorded below Legend I that week, so the collector must see the weekly
-- league record. It may read it and never change it.
--
-- A grant only edits the table's permission list; reads and writes go on.
BEGIN;

GRANT SELECT ON player_league_weeks TO clashlens_collector;

INSERT INTO clash_lens_schema_migrations(version) VALUES (160)
ON CONFLICT (version) DO NOTHING;

COMMIT;
