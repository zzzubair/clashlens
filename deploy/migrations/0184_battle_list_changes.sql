-- Clash Lens deployment migration 0184.
-- Save a battle log's list of battles as what changed since an earlier list.
--
-- battle_payload_row_lists saved up to 50 battle ids for every battle log, with
-- one index entry for each, though a log usually repeats all but one or two of
-- its player's previous log. A list can now name an earlier full list of the
-- same player, its base, and the part of it that it repeats, and keep only its
-- own ids. A list that repeats too little is saved in full, as before, and is
-- the next lists' base. A base is always a full list, so reading a list never
-- needs more than one other row.
--
-- battle_payload_row_lists_in_full shows every list whole, in the same order. The
-- ids kept in the table still answer "does any of this player's logs list this
-- battle": an id a list repeats is in its base.
--
-- The old column gets a new name, so a program that expects whole lists there
-- stops instead of missing battles.
--
-- Locks: only the table's description changes. The new checks and the link to
-- the base are added NOT VALID, so no saved row is read.
BEGIN;

ALTER TABLE battle_payload_row_lists RENAME COLUMN source_row_ids TO saved_row_ids;
ALTER TABLE battle_payload_row_lists
    ADD COLUMN base_payload_id bigint,
    -- How many of its own ids come before the repeated part.
    ADD COLUMN own_before smallint,
    ADD COLUMN base_from smallint,
    ADD COLUMN base_to smallint,
    ADD CONSTRAINT battle_payload_row_lists_base_fkey
        FOREIGN KEY (base_payload_id, reporting_player_id)
        REFERENCES battle_payload_row_lists (parsed_payload_id, reporting_player_id)
        NOT VALID,
    ADD CONSTRAINT battle_payload_row_lists_base_check CHECK (
        num_nulls(base_payload_id, own_before, base_from, base_to) = 4
        OR (num_nulls(base_payload_id, own_before, base_from, base_to) = 0
            AND base_payload_id <> parsed_payload_id
            AND own_before BETWEEN 0 AND cardinality(saved_row_ids)
            AND 1 <= base_from AND base_from <= base_to
            AND cardinality(saved_row_ids) + base_to - base_from < 50)) NOT VALID;

CREATE VIEW battle_payload_row_lists_in_full AS
SELECT list.parsed_payload_id, list.reporting_player_id,
       CASE WHEN list.base_payload_id IS NULL THEN list.saved_row_ids
            ELSE list.saved_row_ids[:list.own_before]
                 || base.saved_row_ids[list.base_from:list.base_to]
                 || list.saved_row_ids[list.own_before + 1:]
       END AS source_row_ids
FROM battle_payload_row_lists AS list
LEFT JOIN battle_payload_row_lists AS base
  ON base.parsed_payload_id = list.base_payload_id
 AND base.reporting_player_id = list.reporting_player_id;
GRANT SELECT ON battle_payload_row_lists_in_full TO clashlens_python_worker;

-- How to save one log's list: against the base of the player's previous log, if
-- it repeats at least 4 of its ids in a row and adds at most 15. The lock, which
-- workers share, keeps clashlens_shorten_row_lists from shortening that base in
-- the meantime.
CREATE FUNCTION clashlens_shorten_row_list(
    ids bigint[], player bigint, log bigint, payload bigint,
    OUT saved_row_ids bigint[], OUT base_payload_id bigint,
    OUT own_before smallint, OUT base_from smallint, OUT base_to smallint
) LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
#variable_conflict use_column
DECLARE
    this record;
    base record;
    total integer := cardinality(ids);
    start integer := 1;
    place integer;
    run integer := 0;
BEGIN
    saved_row_ids := ids;
    PERFORM pg_advisory_xact_lock_shared(
        hashtextextended('battle-row-lists:' || player, 0));
    SELECT parser_version, observed_at INTO this
    FROM battle_log_observations WHERE id = log AND player_id = player;
    -- With this log's own values known, the index leads straight to the previous
    -- log; a join would read all of the player's earlier ones.
    SELECT whole.parsed_payload_id AS id, whole.saved_row_ids AS ids INTO base
    FROM (
        SELECT earlier.parsed_payload_id FROM battle_log_observations AS earlier
        WHERE earlier.player_id = player
          AND earlier.parser_version = this.parser_version
          AND (earlier.observed_at, earlier.id) < (this.observed_at, log)
          AND earlier.parsed_payload_id IS NOT NULL
        ORDER BY earlier.observed_at DESC, earlier.id DESC LIMIT 1
    ) AS previous
    JOIN battle_payload_row_lists AS last
      ON last.parsed_payload_id = previous.parsed_payload_id
     AND last.reporting_player_id = player
    JOIN battle_payload_row_lists AS whole
      ON whole.parsed_payload_id = COALESCE(last.base_payload_id, last.parsed_payload_id)
     AND whole.reporting_player_id = player;
    -- The same bytes again: this list is saved already, and never its own base.
    IF base.id IS NULL OR base.id = payload THEN
        RETURN;
    END IF;
    WHILE start <= total LOOP
        place := array_position(base.ids, ids[start]);
        EXIT WHEN ids[start] IS NOT NULL AND place IS NOT NULL;
        start := start + 1;
    END LOOP;
    WHILE start + run <= total AND ids[start + run] = base.ids[place + run] LOOP
        run := run + 1;
    END LOOP;
    IF run >= 4 AND total - run <= 15 THEN
        saved_row_ids := ids[:start - 1] || ids[start + run:];
        base_payload_id := base.id;
        own_before := start - 1;
        base_from := place;
        base_to := place + run - 1;
    END IF;
END $$;

-- Lists saved before this stay whole until an operator shortens them, a batch at
-- a time and while everything runs:
--   SELECT clashlens_shorten_row_lists(0, 500);
-- and again with the id it returns, until it returns NULL. A list whose player is
-- being saved at that moment stays as it is. A batch holds one lock for each of
-- its players until it ends, so keep it at 500.
CREATE FUNCTION clashlens_shorten_row_lists(after_payload bigint, max_rows integer)
RETURNS bigint LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
DECLARE
    list record;
    last_payload bigint;
BEGIN
    FOR list IN
        SELECT saved.parsed_payload_id, saved.reporting_player_id, saved.saved_row_ids,
               saved.base_payload_id, (
                   SELECT log.id FROM battle_log_observations AS log
                   WHERE log.parsed_payload_id = saved.parsed_payload_id
                     AND log.player_id = saved.reporting_player_id
                   ORDER BY log.observed_at, log.id LIMIT 1
               ) AS log
        FROM battle_payload_row_lists AS saved
        WHERE saved.parsed_payload_id > after_payload
        ORDER BY saved.parsed_payload_id FETCH FIRST max_rows ROWS WITH TIES
    LOOP
        last_payload := list.parsed_payload_id;
        CONTINUE WHEN list.base_payload_id IS NOT NULL OR list.log IS NULL
            OR NOT pg_try_advisory_xact_lock(
                hashtextextended('battle-row-lists:' || list.reporting_player_id, 0));
        -- On its own, so it sees what was saved until the lock was free.
        CONTINUE WHEN EXISTS (
            SELECT FROM battle_payload_row_lists AS other
            WHERE other.base_payload_id = list.parsed_payload_id
              AND other.reporting_player_id = list.reporting_player_id);
        UPDATE battle_payload_row_lists AS saved
        SET saved_row_ids = short.saved_row_ids, base_payload_id = short.base_payload_id,
            own_before = short.own_before, base_from = short.base_from, base_to = short.base_to
        FROM clashlens_shorten_row_list(
            list.saved_row_ids, list.reporting_player_id, list.log,
            list.parsed_payload_id) AS short
        WHERE saved.parsed_payload_id = list.parsed_payload_id
          AND saved.reporting_player_id = list.reporting_player_id
          AND saved.saved_row_ids = list.saved_row_ids
          AND short.base_payload_id IS NOT NULL;
    END LOOP;
    RETURN last_payload;
END $$;
REVOKE ALL ON FUNCTION clashlens_shorten_row_list(bigint[], bigint, bigint, bigint) FROM PUBLIC;
REVOKE ALL ON FUNCTION clashlens_shorten_row_lists(bigint, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION clashlens_shorten_row_list(bigint[], bigint, bigint, bigint)
    TO clashlens_python_worker;

CREATE OR REPLACE FUNCTION clashlens_listed_battle_source_guard()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM battle_payload_row_lists
        WHERE saved_row_ids @> ARRAY[OLD.id]
    ) THEN
        RAISE EXCEPTION 'battle source row % is still listed by a battle log', OLD.id
            USING ERRCODE = 'foreign_key_violation';
    END IF;
    RETURN OLD;
END $$;

-- The view that lists each log's rows reads whole lists and stays the same
-- otherwise.
DO $$
BEGIN
    EXECUTE 'CREATE OR REPLACE VIEW battle_log_observation_source_rows AS ' || replace(replace(
        pg_get_viewdef('battle_log_observation_source_rows'::regclass),
        'battle_payload_row_lists list', 'battle_payload_row_lists_in_full list'),
        'list.saved_row_ids', 'list.source_row_ids');
END $$;

INSERT INTO clash_lens_schema_migrations(version) VALUES (184)
ON CONFLICT (version) DO NOTHING;
COMMIT;
