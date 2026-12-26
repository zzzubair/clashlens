-- Clash Lens deployment migration 0158.
-- Each player's newest profile reading of a Legend day, kept as readings are
-- saved, so the freeze of a Daily board reads it instead of searching every
-- member's responses (python/src/clashlens/newest_profiles.py). That search
-- took 119 of the 133 seconds the first freeze of 23 December 2026 spent on
-- its rows.
--
-- player_newest_profiles: for each player, twice over (of the accepted
-- profiles, and of every profile), the newest reading of each of the last
-- three Legend days that have one: the day under way, the day a board is
-- published for, and the one before, for its corrected boards. A player has
-- either all their rows or none. The worker saves a player's first rows from
-- their history in its maintenance turns, and only then do the triggers keep
-- them; a player with none is searched for as before. So deleting a player's
-- rows is always safe, and this migration reads no history: readings wait for
-- it only while it creates the triggers, which locks the tables they are on.
--
-- About 104,000 rows and 25 MB for 17,415 tracked players, at most 257,000
-- rows and 60 MB for all 42,845 players. It does not grow with days: made-up
-- data with 10,779 players stayed at 15 MB through a week of readings.
BEGIN;

CREATE TABLE player_newest_profiles (
    player_id bigint NOT NULL REFERENCES players (id),
    accepted boolean NOT NULL,
    -- The Reset ending the reading's Legend day.
    reset_at timestamptz NOT NULL,
    observed_at timestamptz NOT NULL,
    effect_id bigint NOT NULL,
    profile_version_id bigint NOT NULL,
    observation_id bigint NOT NULL,
    PRIMARY KEY (player_id, accepted, reset_at)
) WITH (fillfactor = 70);
GRANT SELECT, INSERT ON player_newest_profiles TO clashlens_python_worker;

-- The Reset a reading counts up to; one at exactly 05:00 UTC belongs to the
-- day ending then, as a board reads every reading up to its Reset.
CREATE FUNCTION clashlens_reading_reset(at timestamptz) RETURNS timestamptz
    LANGUAGE sql IMMUTABLE PARALLEL SAFE
    RETURN date_bin('24 hours', at - interval '1 microsecond',
                    timestamptz '2000-01-01 05:00+00') + interval '24 hours';

-- A saved reading, however late, takes its day's row when it is the newest.
-- The player is locked before their rows are looked for: the worker saves
-- first rows under the same lock, so it either sees this reading or this sees
-- its rows. ingestion.complete_profile takes that lock next anyway.
CREATE FUNCTION clashlens_keep_newest_profile() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER AS $$
DECLARE
    player bigint;
BEGIN
    SELECT player_id INTO player FROM player_profile_versions WHERE id = NEW.profile_version_id;
    PERFORM FROM players WHERE id = player FOR NO KEY UPDATE;
    IF NOT EXISTS (SELECT FROM player_newest_profiles WHERE player_id = player) THEN
        RETURN NULL;
    END IF;
    INSERT INTO player_newest_profiles AS saved
        (player_id, accepted, reset_at, observed_at, effect_id, profile_version_id, observation_id)
    SELECT player, kind.accepted, clashlens_reading_reset(NEW.observed_at),
           NEW.observed_at, NEW.id, NEW.profile_version_id, NEW.observation_id
    FROM player_profile_versions AS version
    JOIN (VALUES (false), (true)) AS kind (accepted)
      ON NOT kind.accepted OR version.source_contract_state = 'accepted'
    WHERE version.id = NEW.profile_version_id
    ON CONFLICT (player_id, accepted, reset_at) DO UPDATE
    SET observed_at = excluded.observed_at, effect_id = excluded.effect_id,
        profile_version_id = excluded.profile_version_id,
        observation_id = excluded.observation_id
    WHERE (excluded.observed_at, excluded.effect_id) > (saved.observed_at, saved.effect_id);
    -- newest_profiles.DAYS is the same three.
    DELETE FROM player_newest_profiles AS kept
    WHERE kept.player_id = player AND kept.reset_at < (
        SELECT day.reset_at FROM player_newest_profiles AS day
        WHERE day.player_id = player AND day.accepted = kept.accepted
        ORDER BY day.reset_at DESC OFFSET 2 LIMIT 1);
    RETURN NULL;
END $$;

-- A reading corrected or removed, or a profile whose accepted state changed,
-- empties the player's rows, and the worker saves them again. A new profile
-- marked a conflict before its first reading is saved changes none. One with
-- no reading that becomes accepted does: a legacy profile counts by itself.
-- The player is locked before a profile's readings are looked for: one being
-- saved is then either seen here or finds the profile's new state.
CREATE FUNCTION clashlens_forget_newest_profiles() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER AS $$
DECLARE
    profiles bigint[];
    changed bigint[];
BEGIN
    IF TG_TABLE_NAME = 'player_profile_effects' THEN
        profiles := ARRAY[OLD.profile_version_id, NEW.profile_version_id];
    ELSE
        profiles := ARRAY[NEW.id];
    END IF;
    SELECT array_agg(player_id) INTO changed
    FROM player_profile_versions WHERE id = ANY(profiles);
    PERFORM FROM players WHERE id = ANY(changed) ORDER BY id FOR NO KEY UPDATE;
    IF TG_TABLE_NAME = 'player_profile_versions' THEN
        IF NEW.source_contract_state <> 'accepted' AND NOT EXISTS (
            SELECT FROM player_profile_effects WHERE profile_version_id = NEW.id) THEN
            RETURN NULL;
        END IF;
    END IF;
    DELETE FROM player_newest_profiles WHERE player_id = ANY(changed);
    RETURN NULL;
END $$;

DO $$
DECLARE
    function_name text;
BEGIN
    FOREACH function_name IN ARRAY ARRAY[
        'clashlens_keep_newest_profile', 'clashlens_forget_newest_profiles'
    ] LOOP
        EXECUTE format('ALTER FUNCTION %I.%I() SET search_path TO pg_catalog, %I, pg_temp',
                       current_schema(), function_name, current_schema());
        EXECUTE format('REVOKE ALL ON FUNCTION %I.%I() FROM PUBLIC',
                       current_schema(), function_name);
    END LOOP;
END $$;

CREATE TRIGGER player_profile_effects_newest_profile
AFTER INSERT ON player_profile_effects
FOR EACH ROW EXECUTE FUNCTION clashlens_keep_newest_profile();
CREATE TRIGGER player_profile_effects_newest_profile_changed
AFTER DELETE OR UPDATE OF profile_version_id, observation_id, observed_at ON player_profile_effects
FOR EACH ROW EXECUTE FUNCTION clashlens_forget_newest_profiles();
CREATE TRIGGER player_profile_versions_newest_profile_changed
AFTER UPDATE OF source_contract_state ON player_profile_versions
FOR EACH ROW WHEN (OLD.source_contract_state IS DISTINCT FROM NEW.source_contract_state)
EXECUTE FUNCTION clashlens_forget_newest_profiles();

INSERT INTO clash_lens_schema_migrations(version) VALUES (158)
ON CONFLICT (version) DO NOTHING;
COMMIT;
