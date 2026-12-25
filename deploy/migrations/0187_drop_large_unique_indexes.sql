-- Clash Lens deployment migration 0187.
-- Drop the two large unique indexes that migration 0186 replaced.
--
-- A foreign key needs a unique index on the whole address, so the two that point
-- at archive_catalogue go too. What they refused is still refused:
-- - a saved response or group read naming a copy that is not in the catalogue,
--   by the checks both tables already had on every insert and change;
-- - deleting a copy or changing its address, by the guard below. It refuses
--   every copy, not only one in use: nothing deletes them.
--
-- Locks: only the tables' descriptions change, so each is locked for
-- milliseconds at any size, in ./ops up's trial on the running database too.
BEGIN;

CREATE FUNCTION clashlens_keep_archived_copy() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'UPDATE' AND NEW.archive_reference = OLD.archive_reference THEN
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'an archived copy stays listed under its address'
        USING ERRCODE = 'foreign_key_violation';
END $$;
CREATE TRIGGER archive_catalogue_listed
    BEFORE DELETE OR UPDATE OF archive_reference ON archive_catalogue
    FOR EACH ROW EXECUTE FUNCTION clashlens_keep_archived_copy();
CREATE TRIGGER archive_catalogue_all_listed
    BEFORE TRUNCATE ON archive_catalogue
    FOR EACH STATEMENT EXECUTE FUNCTION clashlens_keep_archived_copy();

-- As in migration 0182, and it now holds the copy until the transaction ends, as
-- the foreign key did, so it cannot be retired in between.
CREATE OR REPLACE FUNCTION clashlens_observed_archive_retention()
RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE known_hash text := NEW.saved_response_hash;
BEGIN
    IF TG_OP = 'UPDATE' THEN
        known_hash := COALESCE(known_hash, OLD.saved_response_hash,
                               split_part(OLD.archive_reference, '/', 6));
        NEW.saved_response_hash := known_hash;
    END IF;
    IF NEW.archive_reference IS NULL THEN
        RETURN NEW;
    END IF;
    known_hash := COALESCE(known_hash, split_part(NEW.archive_reference, '/', 6));
    PERFORM 1 FROM archive_catalogue
    WHERE response_hash = known_hash
      AND archive_reference = NEW.archive_reference
      AND availability = 'verified'
    FOR KEY SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'observation requires a currently verified archive location';
    END IF;
    UPDATE archive_catalogue
    SET retire_after = clashlens_season_retire_after(NEW.response_completed_at)
    WHERE response_hash = known_hash
      AND archive_reference = NEW.archive_reference
      AND retire_after < clashlens_season_retire_after(NEW.response_completed_at);
    NEW.saved_response_hash := NULLIF(
        known_hash, split_part(NEW.archive_reference, '/', 6));
    RETURN NEW;
END $$;

-- As in migration 0171, finding the copy by its address's fingerprint.
CREATE OR REPLACE FUNCTION clashlens_lock_archive_reference_work(target_reference text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER AS $$
DECLARE target_hash text;
BEGIN
    SELECT response_hash INTO target_hash FROM archive_catalogue
    WHERE md5(archive_reference)::uuid = md5(target_reference)::uuid
      AND archive_reference = target_reference;
    PERFORM 1 FROM collector_observations
    WHERE response_hash = target_hash AND archive_reference = target_reference
    ORDER BY id FOR UPDATE;
    PERFORM 1 FROM python_processing_jobs AS p
    JOIN collector_observations AS o
      ON o.id = COALESCE(p.observation_id, p.replay_observation_id)
    WHERE o.response_hash = target_hash AND o.archive_reference = target_reference
    ORDER BY p.id FOR UPDATE OF p;
END $$;
DO $$ BEGIN
    EXECUTE format(
        'ALTER FUNCTION clashlens_lock_archive_reference_work(text)'
        ' SET search_path TO pg_catalog, %I, pg_temp', current_schema());
END $$;

ALTER TABLE collector_observations
    DROP CONSTRAINT collector_observations_archive_copy_fk,
    DROP CONSTRAINT collector_observations_occurrence_key_key;
ALTER TABLE league_group_reads DROP CONSTRAINT league_group_reads_archive_copy_fk;
ALTER TABLE archive_catalogue DROP CONSTRAINT archive_catalogue_archive_reference_key;

INSERT INTO clash_lens_schema_migrations(version) VALUES (187)
ON CONFLICT (version) DO NOTHING;
COMMIT;
