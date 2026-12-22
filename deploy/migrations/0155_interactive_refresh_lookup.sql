-- Clash Lens deployment migration 0155.
-- A Refresh, and the first collection of a looked-up player, reuse the
-- player's waiting interactive work if any waits. When none waits and the
-- caller keeps the cooldown (30 seconds by default),
-- clashlens_enqueue_interactive (migration 0026) looks for the player's
-- newest interactive work that finished within the cooldown and answers with
-- it instead of asking the game again. No index covered that lookup, so
-- PostgreSQL read the whole collector_work table each time. In production,
-- with 2.75 million rows in the table, it averaged 2.18 seconds and read
-- 5.7 TB over 11,473 calls in 9.4 days to 19 December 2026, and on
-- 19 December API calls to it ran past the API's 10-second statement limit
-- and failed.
--
-- This index lists each player's finished interactive work, newest first,
-- so the lookup reads only the asking player's own rows: one when that work
-- finished within the cooldown, otherwise each of them, because the
-- cooldown's start comes from clock_timestamp(), which cannot narrow an
-- index search.
--
-- An entry takes about 40 bytes when built and up to about 60 as later work
-- lands between entries, one for each Refresh or first collection that was
-- not answered by waiting or recently finished work. Only an operator's
-- hand-run cleanup deletes collector_work rows, so the index keeps growing:
-- at most about 75 kB a day at those 11,473 calls in 9.4 days.
--
-- The index is built without blocking writes, so this file runs outside a
-- transaction: ./ops sends it to psql one statement at a time. A build that
-- fails leaves an unusable index and records no version, so the next run
-- drops that index and builds it again.
DROP INDEX CONCURRENTLY IF EXISTS collector_work_interactive_completed;

CREATE INDEX CONCURRENTLY collector_work_interactive_completed
    ON collector_work (player_id, completed_at DESC, id DESC)
    WHERE lane = 'interactive' AND status = 'complete';

INSERT INTO clash_lens_schema_migrations(version) VALUES (155)
ON CONFLICT (version) DO NOTHING;
