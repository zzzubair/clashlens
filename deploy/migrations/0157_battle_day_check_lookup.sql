-- Clash Lens deployment migration 0157.
-- The minute alert check's battle-day count (alerts.battle_day_probe) looks
-- for saved days with a 9th attack or defense and for reports stamped 05:03:40
-- to 05:07:00 after a Reset. With no index on either, it read every saved day
-- version of the current and previous Legend day and every report of the last
-- three Legend days' battles. In production on 22 December 2026 that was
-- 164,000 day versions, a sample of which sat almost one per 8 kB page of a
-- 5.6 GB table, and 525,000 reports. Over 186 runs after 21 December it
-- averaged 31.6 seconds, longest 90, against the alert's 25-second limit.
--
-- These indexes list only rows matching the check's conditions, from every
-- day kept: the check then fetches those rows from their tables and counts
-- the ones of its own days. On 22 December the table's statistics put the
-- matching saved day versions at about 140, and 3 of the 844,579 reports
-- saved after their day had ended were stamped in that window (reports saved
-- on time were not counted). Each grows only when the game breaks its
-- 8-battle or Reset rules, or a day is saved wrongly.
--
-- The query repeats both conditions exactly, so PostgreSQL can use them.
-- The indexes are built without blocking writes, so this file runs outside a
-- transaction: ./ops sends it to psql one statement at a time. A build that
-- fails leaves an unusable index and records no version, so the next run
-- drops that index and builds it again.
DROP INDEX CONCURRENTLY IF EXISTS ranked_day_versions_over_eight;

CREATE INDEX CONCURRENTLY ranked_day_versions_over_eight
    ON ranked_day_versions (ranked_day_end)
    WHERE attack_count > 8 OR defense_count > 8;

DROP INDEX CONCURRENTLY IF EXISTS battle_evidence_no_attack_window;

CREATE INDEX CONCURRENTLY battle_evidence_no_attack_window
    ON battle_evidence (battle_timestamp)
    WHERE battle_timestamp - date_bin(
              INTERVAL '1 day', battle_timestamp, TIMESTAMPTZ '2000-01-01 05:00:00+00')
          BETWEEN INTERVAL '3 minutes 40 seconds' AND INTERVAL '7 minutes';

INSERT INTO clash_lens_schema_migrations(version) VALUES (157)
ON CONFLICT (version) DO NOTHING;
