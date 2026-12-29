-- The game's final list names each finisher as they were called then. Most
-- finishers before May 2026 were never tracked, so no other table names them.
-- The 15 lists published by 30 November 2026 hold 1,032,301 names of about
-- 11 bytes each: 12 MB once, then about 2 MB a year.
BEGIN;

-- Empty for any list saved before this column existed.
ALTER TABLE season_list_finishes ADD COLUMN name text;

INSERT INTO clash_lens_schema_migrations(version) VALUES (190)
ON CONFLICT (version) DO NOTHING;
COMMIT;
