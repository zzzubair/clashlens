-- Clash Lens deployment migration 0157.
-- Freezing a Reset's Daily board finds each member's newest profile at the
-- Reset by walking their newest profile responses and checking each one's
-- sightings. Through the (response, parser, kind) index each check read the
-- sighting's table row too, scattered across the table. On 4 December 2026
-- the accepted-profile lookup took 94 seconds and the not-played-yet lookup
-- 24, of the 138 the freeze spent on its rows.
--
-- This index carries each sighting's profile, time and id beside its
-- response, so the walk and the winning sighting can be read from index
-- pages alone wherever the table page is marked visible to every
-- transaction; a page changed since the table's last vacuum is still read.
--
-- An entry takes about 44 bytes: on 22 December 2026 production held 15.8
-- million sightings, so the index takes about 0.75 GB when built, and the
-- table's 2.7 GB is read twice to build it. About 205,000 sightings are
-- saved a day (4 million from 3 to 22 December), so it grows by about
-- 10 MB a day, 3.5 GB a year. 99.9 percent of the sightings table's pages
-- were marked that way, so the lookups could skip its rows for nearly all of
-- them.
--
-- The index is built without blocking writes, so this file runs outside a
-- transaction: ./ops sends it to psql one statement at a time. A build that
-- fails leaves an unusable index and records no version, so the next run
-- drops that unusable index and builds it again.
DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_index WHERE indexrelid = to_regclass('player_profile_effects_response_sighting') AND NOT indisvalid) THEN DROP INDEX player_profile_effects_response_sighting; END IF; END $$;

CREATE INDEX CONCURRENTLY IF NOT EXISTS player_profile_effects_response_sighting
    ON player_profile_effects (observation_id) INCLUDE (profile_version_id, observed_at, id);

INSERT INTO clash_lens_schema_migrations(version) VALUES (157)
ON CONFLICT (version) DO NOTHING;
