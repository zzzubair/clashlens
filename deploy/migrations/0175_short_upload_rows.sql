-- Clash Lens deployment migration 0175.
-- Upload rows stop saving a file name their own hash already gives, and rows
-- that name an archived copy are checked against its address alone.
--
-- collector_response_uploads keeps one row for each different response, for
-- good. Beside the response's hash it saved two texts made from that hash: its
-- file name in the spool folder, 75 bytes, and its archive address, about 107.
-- Both columns are now worked out when read, so every query sees them as
-- before, and the row keeps only the archive's bucket name. A name or address
-- of any other shape is saved whole, in saved_spool_key or
-- saved_archive_reference; a trigger decides, so writers name those two.
--
-- A saved response and a League group read that name an archived copy were
-- checked against (response_hash, archive_reference), so archive_catalogue kept
-- a second unique index with both texts, its largest. An address already belongs
-- to one row only. The triggers that run when a row's address or hash is set
-- still refuse a copy with another hash, and a copy can no longer change its
-- own. Migration 0176 drops that index.
--
-- Locks: only the tables' descriptions change, not their rows, so each table is
-- locked for milliseconds at any size. The foreign keys are added NOT VALID, so
-- no saved row is read; 0176 validates the group reads' one, which was valid.
BEGIN;

ALTER TABLE collector_response_uploads RENAME COLUMN spool_key TO saved_spool_key;
ALTER TABLE collector_response_uploads
    RENAME COLUMN archive_reference TO saved_archive_reference;
ALTER TABLE collector_response_uploads
    ALTER COLUMN saved_spool_key DROP NOT NULL,
    ADD COLUMN archive_bucket text,
    ADD COLUMN spool_key text GENERATED ALWAYS AS (COALESCE(
        saved_spool_key,
        'sha256/' || substring(response_hash FOR 2) || '/' || response_hash)) VIRTUAL,
    ADD COLUMN archive_reference text GENERATED ALWAYS AS (COALESCE(
        saved_archive_reference,
        's3://' || archive_bucket || '/sha256/' || substring(response_hash FOR 2) || '/'
            || response_hash || CASE WHEN upload_generation = '' THEN ''
                                     ELSE '/generation/' || upload_generation END)) VIRTUAL,
    DROP CONSTRAINT collector_response_uploads_check1,
    ADD CONSTRAINT collector_response_uploads_complete_check CHECK (
        state <> 'complete' OR (
            num_nonnulls(saved_archive_reference, archive_bucket) = 1
            AND archive_instance_id IS NOT NULL AND completed_at IS NOT NULL)) NOT VALID;

CREATE FUNCTION clashlens_shorten_upload() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    file text := 'sha256/' || substring(NEW.response_hash FOR 2) || '/' || NEW.response_hash;
BEGIN
    NEW.saved_spool_key := NULLIF(NEW.saved_spool_key, file);
    IF NEW.saved_archive_reference IS NOT NULL THEN
        NEW.archive_bucket := substring(NEW.saved_archive_reference FROM '^s3://([^/]+)/');
        file := file || CASE WHEN NEW.upload_generation = '' THEN ''
                             ELSE '/generation/' || NEW.upload_generation END;
        IF NEW.saved_archive_reference = 's3://' || NEW.archive_bucket || '/' || file THEN
            NEW.saved_archive_reference := NULL;
        ELSE
            NEW.archive_bucket := NULL;
        END IF;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER collector_response_uploads_shorten
    BEFORE INSERT OR UPDATE OF saved_spool_key, saved_archive_reference
    ON collector_response_uploads
    FOR EACH ROW EXECUTE FUNCTION clashlens_shorten_upload();

ALTER TABLE collector_observations
    DROP CONSTRAINT collector_observations_catalogue_fk,
    ADD CONSTRAINT collector_observations_archive_copy_fk
        FOREIGN KEY (archive_reference)
        REFERENCES archive_catalogue (archive_reference) NOT VALID;
-- The same check as on a new row, for one that gets its address later.
CREATE TRIGGER collector_observations_archive_copy
    BEFORE UPDATE OF response_hash, archive_reference ON collector_observations
    FOR EACH ROW WHEN ((NEW.response_hash, NEW.archive_reference)
                       IS DISTINCT FROM (OLD.response_hash, OLD.archive_reference))
    EXECUTE FUNCTION clashlens_observed_archive_retention();
ALTER TABLE league_group_reads
    DROP CONSTRAINT league_group_reads_response_hash_archive_reference_fkey,
    ADD CONSTRAINT league_group_reads_archive_copy_fk
        FOREIGN KEY (archive_reference)
        REFERENCES archive_catalogue (archive_reference) NOT VALID;
CREATE OR REPLACE TRIGGER league_group_reads_archived
    BEFORE INSERT OR UPDATE OF response_hash, archive_reference ON league_group_reads
    FOR EACH ROW EXECUTE FUNCTION clashlens_league_group_read_archived();
CREATE FUNCTION clashlens_keep_archived_hash() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'an archived copy keeps its hash';
END $$;
CREATE TRIGGER archive_catalogue_keep_hash
    BEFORE UPDATE OF response_hash ON archive_catalogue
    FOR EACH ROW WHEN (NEW.response_hash IS DISTINCT FROM OLD.response_hash)
    EXECUTE FUNCTION clashlens_keep_archived_hash();

-- Rows saved before this keep both texts until an operator shortens them, a
-- batch at a time and while everything runs:
--   SELECT clashlens_shorten_upload_rows('', 5000);
-- and again with the hash it returns, until it returns NULL. VACUUM then frees
-- the space for new rows; only VACUUM FULL, which blocks the table while it
-- runs, gives it back to the disk.
CREATE FUNCTION clashlens_shorten_upload_rows(after_hash text, max_rows integer)
RETURNS text LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
DECLARE
    batch text[];
BEGIN
    SELECT array_agg(response_hash) INTO batch FROM (
        SELECT response_hash FROM collector_response_uploads
        WHERE response_hash > after_hash ORDER BY response_hash LIMIT max_rows
    ) AS next;
    UPDATE collector_response_uploads SET saved_archive_reference = saved_archive_reference
    WHERE response_hash = ANY(batch)
      AND num_nonnulls(saved_spool_key, saved_archive_reference) > 0;
    RETURN batch[cardinality(batch)];
END $$;
REVOKE ALL ON FUNCTION clashlens_shorten_upload_rows(text, integer) FROM PUBLIC;

INSERT INTO clash_lens_schema_migrations(version) VALUES (175)
ON CONFLICT (version) DO NOTHING;
COMMIT;
