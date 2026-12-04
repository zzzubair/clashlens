-- Clash Lens deployment migration 0148.
-- A Reset from Tuesday to Sunday leaves out of its sweep a player the weekly
-- league record already put below Legend I this week from two lower-league
-- answers (collector_reset.begin_reset), so the collector reads the record.
-- A grant only; it locks nothing for longer than the catalog update.
BEGIN;

GRANT SELECT ON player_league_weeks TO clashlens_collector;

INSERT INTO clash_lens_schema_migrations(version) VALUES (148)
ON CONFLICT (version) DO NOTHING;
COMMIT;
