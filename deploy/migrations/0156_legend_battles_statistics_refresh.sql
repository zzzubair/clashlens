-- Clash Lens deployment migration 0156.
-- PostgreSQL refreshed legend_battles' statistics only after 10% of the table
-- changed: 752,256 changed rows on 21 December 2026, about 4 days of battles.
-- The refresh taken on 17 December knew no Legend day after 16 December. By
-- 20 December one player's day lookup filtered up to 282,777 battles, and day
-- calculations at that Reset averaged 1,766 ms against 1,129 ms on 18 December.
-- Now the statistics refresh after every 25,000 changed rows, whatever the
-- table's size: about every 3 hours at 7,900 changes an hour. Each refresh
-- reads a fixed sample, about 5 seconds in production.
--
-- Setting these takes a SHARE UPDATE EXCLUSIVE lock, which blocks no reads or
-- writes, only other maintenance or schema changes on the table.
BEGIN;

ALTER TABLE legend_battles SET (
    autovacuum_analyze_scale_factor = 0,
    autovacuum_analyze_threshold = 25000
);

INSERT INTO clash_lens_schema_migrations(version) VALUES (156)
ON CONFLICT (version) DO NOTHING;

COMMIT;
