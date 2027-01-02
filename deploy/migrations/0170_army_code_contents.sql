-- Clash Lens deployment migration 0170.
-- An army share code's contents saved once, not with every battle side.
--
-- Each battle_army_decodes row carried its whole army: the share code, the
-- troops, spells, siege machine and heroes read from it, and two 64-letter
-- hashes, about 1.8 kB of its 2.1 kB. Both players' reports of one battle
-- repeat the same code, and players attack with the same army all day. The
-- decoder always reads the same contents from the same code, so new rows
-- leave those columns empty and name one shared army_code_contents row.
--
-- battle_army_decodes_with_contents shows every row in the old shape, with
-- the shared contents filled in. Rows saved before this keep their own copy,
-- which the view prefers: no stored row changes and nothing is deleted.
--
-- A new unit list version saves a code's contents once more, so each row still
-- names the list that was current when it was read.
--
-- Size: one row per different share code, about 1.7 kB with its index. It
-- grows by the codes first seen that day, always fewer than the rows it
-- replaces.
--
-- Locks: every statement changes only the table's description, not its rows,
-- so battle_army_decodes is locked for milliseconds at any size, in ./ops up's
-- trial on the running database too. The looser check is added NOT VALID
-- because every saved row already passed the stricter one.
BEGIN;

CREATE TABLE army_code_contents (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    code_hash bytea NOT NULL CHECK (octet_length(code_hash) = 32),
    decoder_version text NOT NULL,
    catalog_version text NOT NULL,
    catalog_hash text NOT NULL CHECK (catalog_hash ~ '^[0-9a-f]{64}$'),
    raw_code text NOT NULL,
    exact_army_id bigint NOT NULL REFERENCES exact_armies (id),
    identity_hash text NOT NULL CHECK (identity_hash ~ '^[0-9a-f]{64}$'),
    home_troops jsonb NOT NULL,
    spells jsonb NOT NULL,
    home_spells jsonb NOT NULL,
    cc_spells jsonb NOT NULL,
    siege jsonb NOT NULL,
    cc_troops jsonb NOT NULL,
    heroes jsonb NOT NULL,
    raw_m jsonb NOT NULL,
    UNIQUE (code_hash, decoder_version, catalog_version)
);

REVOKE ALL ON TABLE army_code_contents
    FROM PUBLIC, clashlens_python_worker, clashlens_python_api, clashlens_collector;
GRANT SELECT, INSERT ON TABLE army_code_contents TO clashlens_python_worker;
GRANT SELECT ON TABLE army_code_contents TO clashlens_python_api;

ALTER TABLE battle_army_decodes
    ADD COLUMN contents_id bigint REFERENCES army_code_contents (id),
    ALTER COLUMN catalog_hash DROP NOT NULL,
    DROP CONSTRAINT battle_army_decodes_result_check,
    ADD CONSTRAINT battle_army_decodes_result_check CHECK (
        (status = 'decoded' AND exact_army_id IS NOT NULL
            AND (identity_hash IS NOT NULL OR contents_id IS NOT NULL))
        OR (status = 'partial' AND exact_army_id IS NULL AND identity_hash IS NULL
            AND jsonb_array_length(unresolved_components) > 0)
        OR status = 'failed'
    ) NOT VALID;

-- No query looks a battle side up by this hash; exact_armies has its own.
DROP INDEX battle_army_decodes_identity;
-- battle_army_decodes_public_lookup starts with the same column.
DROP INDEX battle_army_decodes_evidence;

CREATE VIEW battle_army_decodes_with_contents AS
SELECT decode.id, decode.battle_id, decode.evidence_id,
       COALESCE(decode.raw_code, contents.raw_code) AS raw_code,
       decode.decoder_version, decode.catalog_version,
       COALESCE(decode.catalog_hash, contents.catalog_hash) AS catalog_hash,
       decode.status, decode.failure_category, decode.failure_detail,
       decode.exact_army_id,
       COALESCE(decode.identity_hash, contents.identity_hash) AS identity_hash,
       COALESCE(decode.home_troops, contents.home_troops) AS home_troops,
       COALESCE(decode.spells, contents.spells) AS spells,
       COALESCE(decode.home_spells, contents.home_spells) AS home_spells,
       COALESCE(decode.cc_spells, contents.cc_spells) AS cc_spells,
       COALESCE(decode.siege, contents.siege) AS siege,
       COALESCE(decode.cc_troops, contents.cc_troops) AS cc_troops,
       COALESCE(decode.heroes, contents.heroes) AS heroes,
       COALESCE(decode.raw_m, contents.raw_m) AS raw_m,
       decode.is_active, decode.created_at, decode.supersedes_id,
       decode.perspective, decode.unresolved_components
FROM battle_army_decodes AS decode
LEFT JOIN army_code_contents AS contents ON contents.id = decode.contents_id;

REVOKE ALL ON battle_army_decodes_with_contents FROM PUBLIC;
GRANT SELECT ON battle_army_decodes_with_contents
    TO clashlens_python_worker, clashlens_python_api;

-- Same columns as in migration 0058, reading the army through the new view.
CREATE OR REPLACE VIEW army_analytics_battle_facts_with_armies AS
SELECT fact.id, fact.battle_id, fact.evidence_id, fact.decode_id,
       fact.source_ranked_day_version_id, fact.ranked_day_start,
       fact.official_season_id, fact.season_day_number, fact.lens,
       fact.population_player_id, fact.battle_time_trophies, fact.stars,
       fact.destruction_percentage, fact.army_state, fact.failure_reason,
       COALESCE(fact.home_troops, decode.home_troops, '[]'::jsonb) AS home_troops,
       COALESCE(fact.spells, decode.spells, '[]'::jsonb) AS spells,
       COALESCE(fact.siege, decode.siege, '[]'::jsonb) AS siege,
       COALESCE(fact.cc_troops, decode.cc_troops, '[]'::jsonb) AS cc_troops,
       COALESCE(fact.heroes, decode.heroes, '[]'::jsonb) AS heroes,
       COALESCE(
           fact.unresolved_components, decode.unresolved_components, '[]'::jsonb
       ) AS unresolved_components,
       fact.perspective_disagreement, fact.input_hash, fact.version,
       fact.is_current, fact.created_at, fact.supersedes_id
FROM army_analytics_battle_facts AS fact
LEFT JOIN battle_army_decodes_with_contents AS decode ON decode.id = fact.decode_id;

-- Rows saved before this keep their size until an operator moves them, a batch
-- at a time and while everything runs:
--   SELECT clashlens_share_army_contents(0, 5000);
-- and again with the ID it returns, until it returns NULL. A row changes only
-- when its shared contents match its own copy in every column. A batch that
-- fails changes nothing and can be run again. VACUUM then
-- frees the space for new rows; only VACUUM FULL, which blocks the table while
-- it runs, gives it back to the disk.
CREATE FUNCTION clashlens_share_army_contents(after_id bigint, max_rows integer)
RETURNS bigint LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
DECLARE
    batch bigint[];
BEGIN
    SELECT array_agg(id) INTO batch FROM (
        SELECT id FROM battle_army_decodes WHERE id > after_id ORDER BY id LIMIT max_rows
    ) AS next;
    INSERT INTO army_code_contents (
        code_hash, decoder_version, catalog_version, catalog_hash, raw_code,
        exact_army_id, identity_hash, home_troops, spells, home_spells,
        cc_spells, siege, cc_troops, heroes, raw_m
    )
    SELECT sha256(convert_to(raw_code, 'UTF8')), found.*
    FROM (
        SELECT DISTINCT ON (raw_code, decoder_version, catalog_version)
               decoder_version, catalog_version, catalog_hash, raw_code, exact_army_id,
               identity_hash, home_troops, spells, home_spells, cc_spells, siege,
               cc_troops, heroes, raw_m
        FROM battle_army_decodes
        WHERE id = ANY(batch) AND contents_id IS NULL AND status = 'decoded'
          AND num_nulls(raw_code, home_troops, spells, home_spells, cc_spells, siege,
                        cc_troops, heroes, raw_m) = 0
        ORDER BY raw_code, decoder_version, catalog_version, id
    ) AS found
    -- The order the worker saves them in, so neither waits for the other.
    ORDER BY identity_hash, raw_code COLLATE "C"
    ON CONFLICT (code_hash, decoder_version, catalog_version) DO NOTHING;
    UPDATE battle_army_decodes AS decode
    SET contents_id = contents.id, catalog_hash = NULL, raw_code = NULL,
        identity_hash = NULL, home_troops = NULL, spells = NULL,
        home_spells = NULL, cc_spells = NULL, siege = NULL, cc_troops = NULL,
        heroes = NULL, raw_m = NULL
    FROM army_code_contents AS contents
    WHERE decode.id = ANY(batch) AND decode.contents_id IS NULL
      AND decode.status = 'decoded'
      AND contents.code_hash = sha256(convert_to(decode.raw_code, 'UTF8'))
      AND (contents.decoder_version, contents.catalog_version, contents.catalog_hash,
           contents.raw_code, contents.exact_army_id, contents.identity_hash,
           contents.home_troops, contents.spells, contents.home_spells,
           contents.cc_spells, contents.siege, contents.cc_troops, contents.heroes,
           contents.raw_m)
        = (decode.decoder_version, decode.catalog_version, decode.catalog_hash,
           decode.raw_code, decode.exact_army_id, decode.identity_hash,
           decode.home_troops, decode.spells, decode.home_spells,
           decode.cc_spells, decode.siege, decode.cc_troops, decode.heroes,
           decode.raw_m);
    RETURN batch[cardinality(batch)];
END $$;
REVOKE ALL ON FUNCTION clashlens_share_army_contents(bigint, integer) FROM PUBLIC;

INSERT INTO clash_lens_schema_migrations(version) VALUES (170)
ON CONFLICT (version) DO NOTHING;
COMMIT;
