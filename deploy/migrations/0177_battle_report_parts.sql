-- Clash Lens deployment migration 0177.
-- Save the parts of a battle report that repeat once, not on every battle.
--
-- battle_source_rows keeps every battle report as the game sent it. About two
-- thirds of a Legend battle's report repeats from battle to battle: three loot
-- lists (looted, extra and available gold, elixir and dark elixir), which
-- nothing in Clash Lens reads, and the army share code, which the battle's
-- evidence also has. New Legend reports save each as the number of a row in
-- battle_report_parts. clashlens_full_battle_report gives a report back exactly
-- as it was sent. Reports of other battle types are saved whole as before.
--
-- Parts are compared as text, because PostgreSQL calls the numbers 1 and 1.0
-- equal. source_json, also where battle_log_observation_source_rows lists it,
-- no longer holds a shared part.
--
-- Size: one row of about 260 bytes, with its indexes, for each army share code
-- never seen before, about 10,000 a day, so roughly 1 GB a year, in place of
-- about 145 bytes on every report.
--
-- Locks: a new table and two empty columns, so battle_source_rows is locked
-- for milliseconds at any size. Migration 0178 changes the indexes.
BEGIN;

CREATE TABLE battle_report_parts (
    id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    part jsonb NOT NULL,
    CONSTRAINT battle_report_parts_one_each EXCLUDE USING hash ((part::text) WITH =)
);
GRANT SELECT, INSERT ON battle_report_parts TO clashlens_python_worker;

ALTER TABLE battle_source_rows
    ADD COLUMN loot_id integer REFERENCES battle_report_parts (id),
    ADD COLUMN army_id integer REFERENCES battle_report_parts (id);

CREATE FUNCTION clashlens_full_battle_report(source battle_source_rows)
RETURNS jsonb LANGUAGE sql STABLE PARALLEL SAFE
RETURN CASE WHEN num_nonnulls(source.loot_id, source.army_id) = 0 THEN source.source_json
    ELSE source.source_json || COALESCE(
        (SELECT loot.part FROM battle_report_parts AS loot WHERE loot.id = source.loot_id),
        '{}'::jsonb
    ) || COALESCE(
        (SELECT army.part FROM battle_report_parts AS army WHERE army.id = source.army_id),
        '{}'::jsonb
    ) END;

-- What can be shared: only a report's own keys, and only a code that is text.
CREATE FUNCTION clashlens_report_loot(report jsonb) RETURNS jsonb
LANGUAGE sql IMMUTABLE PARALLEL SAFE
RETURN CASE WHEN report ->> 'battleType' = 'legend' THEN (
    SELECT jsonb_object_agg(key, value) FROM jsonb_each(report)
    WHERE key IN ('lootedResources', 'extraLootedResources', 'availableLoot')) END;
CREATE FUNCTION clashlens_report_army(report jsonb) RETURNS jsonb
LANGUAGE sql IMMUTABLE PARALLEL SAFE
RETURN CASE WHEN report ->> 'battleType' = 'legend'
             AND jsonb_typeof(report -> 'armyShareCode') = 'string'
             AND report ->> 'armyShareCode' <> ''
    THEN jsonb_build_object('armyShareCode', report -> 'armyShareCode') END;

-- Reports saved before this stay whole until an operator shortens them, a
-- batch at a time and while everything runs:
--   SELECT clashlens_share_report_parts(0, 5000);
-- and again with the report ID it returns, until it returns NULL. VACUUM then
-- frees the space for new rows; only VACUUM FULL, which blocks the table while
-- it runs, gives it back to the disk.
CREATE FUNCTION clashlens_share_report_parts(after_id bigint, max_rows integer)
RETURNS bigint LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
DECLARE
    batch bigint[];
BEGIN
    SELECT array_agg(id) INTO batch FROM (
        SELECT id FROM battle_source_rows WHERE id > after_id ORDER BY id LIMIT max_rows
    ) AS next;
    CREATE TEMP TABLE IF NOT EXISTS shared_parts (id bigint, loot jsonb, army jsonb)
        ON COMMIT DROP;
    TRUNCATE shared_parts;
    INSERT INTO shared_parts
    SELECT id, clashlens_report_loot(source_json), clashlens_report_army(source_json)
    FROM battle_source_rows
    WHERE id = ANY(batch) AND loot_id IS NULL AND army_id IS NULL;
    INSERT INTO battle_report_parts (part)
    SELECT DISTINCT ON (part::text) part
    FROM (SELECT loot FROM shared_parts UNION ALL SELECT army FROM shared_parts)
        AS found (part)
    WHERE part IS NOT NULL ORDER BY part::text
    ON CONFLICT DO NOTHING;
    UPDATE battle_source_rows AS source
    SET loot_id = loot.id, army_id = army.id,
        source_json = source.source_json
            - ARRAY(SELECT jsonb_object_keys(COALESCE(loot.part, '{}') || COALESCE(army.part, '{}')))
    FROM shared_parts
    LEFT JOIN battle_report_parts AS loot ON loot.part::text = shared_parts.loot::text
    LEFT JOIN battle_report_parts AS army ON army.part::text = shared_parts.army::text
    WHERE source.id = shared_parts.id AND num_nonnulls(loot.id, army.id) > 0;
    RETURN batch[cardinality(batch)];
END $$;
REVOKE ALL ON FUNCTION clashlens_share_report_parts(bigint, integer) FROM PUBLIC;

INSERT INTO clash_lens_schema_migrations(version) VALUES (177)
ON CONFLICT (version) DO NOTHING;
COMMIT;
