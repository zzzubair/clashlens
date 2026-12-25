-- Clash Lens deployment migration 0173.
-- Profile versions stop keeping a second copy of themselves.
--
-- player_profile_versions has one row each time a player's profile changes.
-- Next to its own columns, every row also kept the same facts again as one
-- JSON document, semantic_projection, only so the worker could ask "have we
-- already saved this exact profile?" The document, and the index holding it
-- a second time, were more than half of the table.
--
-- The worker now builds that document from the row's own columns while it
-- compares, so new rows leave semantic_projection empty. One kind of row still
-- saves it: when a profile's Season IDs contradict the known Season, the row's
-- two state columns change after it is saved, and the document keeps what they
-- said first.
--
-- Locks: the statements below change only the table's description, not its
-- rows, so the table is locked for milliseconds at any size. Migration 0174
-- changes the indexes.
BEGIN;

ALTER TABLE player_profile_versions
    ALTER COLUMN semantic_projection DROP NOT NULL,
    ALTER COLUMN semantic_projection DROP DEFAULT;

-- The document exactly as the worker writes it (ingestion.py).
CREATE FUNCTION clashlens_profile_projection(version player_profile_versions)
RETURNS jsonb LANGUAGE sql STABLE PARALLEL SAFE
RETURN jsonb_build_object(
    'normalized_tag', version.normalized_tag,
    'name', version.name,
    'trophies', version.trophies,
    'league_tier_id', version.league_tier_id,
    'league_tier_name', version.league_tier_name,
    'eligibility_state', version.eligibility_state,
    'eligibility_reason', version.eligibility_reason,
    'source_contract_state', version.source_contract_state,
    'current_league_season_id', version.current_league_season_id,
    'previous_league_season_id', version.previous_league_season_id,
    'season_anchor_state', version.season_anchor_state,
    'clan_name', version.profile_json -> 'clan' -> 'name'
);

-- Rows saved before this keep their copy, and keep matching by it, until an
-- operator empties them, a batch at a time and while everything runs:
--   SELECT clashlens_empty_profile_copies(0, 5000);
-- and again with the version ID it returns, until it returns NULL. Only a copy
-- equal to what the row's own columns give is emptied. VACUUM then frees the
-- space for new rows; only VACUUM FULL, which blocks the table while it runs,
-- gives it back to the disk.
CREATE FUNCTION clashlens_empty_profile_copies(after_id bigint, max_rows integer)
RETURNS bigint LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
DECLARE
    batch bigint[];
BEGIN
    SELECT array_agg(id) INTO batch FROM (
        SELECT id FROM player_profile_versions WHERE id > after_id ORDER BY id LIMIT max_rows
    ) AS next;
    UPDATE player_profile_versions AS version SET semantic_projection = NULL
    WHERE id = ANY(batch)
      AND semantic_projection = clashlens_profile_projection(version);
    RETURN batch[cardinality(batch)];
END $$;
REVOKE ALL ON FUNCTION clashlens_empty_profile_copies(bigint, integer) FROM PUBLIC;

INSERT INTO clash_lens_schema_migrations(version) VALUES (173)
ON CONFLICT (version) DO NOTHING;
COMMIT;
