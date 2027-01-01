-- Clash Lens deployment migration 0190.
-- Each collector_work row is rewritten about three times before it is done, and
-- the old row versions stay in the indexes of waiting work until vacuum removes
-- them. Every poll for waiting work reads them. The default 20% trigger waits
-- for about 665,000 dead rows, nearly 6 days at production's 117,600 a day; on
-- 1 January 2027 it held 314,000 dead rows and a poll averaged 76,000 pages.
--
-- Clean this table at 1%, as 0042 and 0045 do for theirs: about 33,000 dead
-- rows, 3 or 4 vacuums a day, mostly in the hour after the Reset. At 0.5%
-- PostgreSQL skipped the indexes more often, because too few pages had changed,
-- and polls read more, not less.
--
-- Setting this takes a SHARE UPDATE EXCLUSIVE lock, which blocks no reads or
-- writes, only other maintenance or schema changes on the table. To undo it:
-- ALTER TABLE collector_work RESET (autovacuum_vacuum_scale_factor);
BEGIN;

ALTER TABLE collector_work SET (autovacuum_vacuum_scale_factor = 0.01);

INSERT INTO clash_lens_schema_migrations(version) VALUES (190)
ON CONFLICT (version) DO NOTHING;
COMMIT;
