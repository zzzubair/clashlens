-- Clash Lens deployment migration 0183.
-- An upload row lasts only as long as the upload has work left.
--
-- collector_response_uploads kept one row, with its own index entry, for every
-- different response for good: 2.64 million rows by 7 October 2026. Once a
-- response is archived and its local file is deleted, archive_catalogue already
-- says everything the collector still asks: the address, size, archive and when
-- it was verified. The row now goes away at that point. If the same bytes come
-- back, the collector makes the row again from archive_catalogue.
--
-- What only the row knew goes to finished_uploads, one row for each cleanup
-- batch: when the upload was queued, when its bytes were last seen and when the
-- local file was deleted. Anything unusual, such as a failed attempt, is saved
-- there too. finished_uploads_in_full shows one line for each upload. Three
-- working values of a finished job are not kept: the used-up lease token, the
-- next attempt's time and updated_at, which is the local deletion's time.
--
-- Locks: archive_catalogue gets one empty column, which changes only its
-- description, so it is locked for milliseconds at any size.
BEGIN;

-- When these bytes were last seen since the deadline last moved: until now only
-- the upload row said so.
ALTER TABLE archive_catalogue ADD COLUMN latest_sighting_at timestamptz;

CREATE TABLE finished_uploads (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    -- The first half of each response's hash, 16 bytes.
    response_keys uuid[] NOT NULL,
    created_at timestamptz[] NOT NULL,
    latest_sighting_at timestamptz[] NOT NULL,
    local_deleted_at timestamptz[] NOT NULL,
    -- By response key, only for uploads that differ from the usual: one attempt,
    -- no error, the usual file name, verified by this upload.
    unusual jsonb,
    CHECK (cardinality(response_keys) > 0
           AND cardinality(created_at) = cardinality(response_keys)
           AND cardinality(latest_sighting_at) = cardinality(response_keys)
           AND cardinality(local_deleted_at) = cardinality(response_keys))
);

CREATE VIEW finished_uploads_in_full AS
SELECT copy.response_hash, copy.archive_reference, copy.byte_size, copy.archive_instance_id,
       one.created_at,
       COALESCE((one.unusual ->> 'completed_at')::timestamptz, copy.first_verified_at)
           AS completed_at,
       GREATEST(one.latest_sighting_at, copy.latest_sighting_at) AS latest_sighting_at,
       one.local_deleted_at,
       COALESCE((one.unusual ->> 'attempt_count')::integer, 1) AS attempt_count,
       COALESCE(one.unusual ->> 'spool_key',
                'sha256/' || substring(copy.response_hash FOR 2) || '/' || copy.response_hash)
           AS spool_key,
       one.unusual ->> 'last_error_category' AS last_error_category,
       one.unusual ->> 'last_error_detail' AS last_error_detail
FROM finished_uploads AS batch
CROSS JOIN LATERAL (
    SELECT each.*, batch.unusual -> each.response_key::text AS unusual
    FROM unnest(batch.response_keys, batch.created_at, batch.latest_sighting_at,
                batch.local_deleted_at)
        AS each (response_key, created_at, latest_sighting_at, local_deleted_at)
) AS one
JOIN archive_catalogue AS copy
  ON left(copy.response_hash, 32)::uuid = one.response_key
 AND COALESCE(copy.archive_reference = one.unusual ->> 'archive_reference',
              position('/generation/' IN copy.archive_reference) = 0);

-- Ends uploads whose local file is gone. file_gone says the caller has just
-- deleted these files; without it only rows already marked so are ended. A row
-- the archive's records do not match stays, marked as deleted, as before.
CREATE FUNCTION clashlens_finish_uploads(hashes text[], file_gone boolean)
RETURNS integer LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
DECLARE
    finished_at timestamptz := clock_timestamp();
    finished integer;
BEGIN
    WITH ended AS (
        DELETE FROM collector_response_uploads AS upload
        USING archive_catalogue AS copy
        WHERE upload.response_hash = ANY(hashes)
          AND upload.state = 'complete'
          AND (file_gone OR upload.local_deleted_at IS NOT NULL)
          AND copy.archive_reference = upload.archive_reference
          AND copy.response_hash = upload.response_hash
          AND copy.byte_size = upload.byte_size
          AND copy.archive_instance_id = upload.archive_instance_id
        RETURNING left(upload.response_hash, 32)::uuid AS response_key,
            upload.created_at, upload.latest_sighting_at,
            COALESCE(upload.local_deleted_at, finished_at) AS local_deleted_at,
            NULLIF(jsonb_strip_nulls(jsonb_build_object(
                'archive_reference', CASE WHEN upload.upload_generation <> ''
                                          THEN upload.archive_reference END,
                'completed_at', NULLIF(upload.completed_at, copy.first_verified_at),
                'attempt_count', NULLIF(upload.attempt_count, 1),
                'spool_key', upload.saved_spool_key,
                'last_error_category', upload.last_error_category,
                'last_error_detail', upload.last_error_detail)), '{}') AS unusual
    ), logged AS (
        INSERT INTO finished_uploads (
            response_keys, created_at, latest_sighting_at, local_deleted_at, unusual
        )
        SELECT array_agg(response_key ORDER BY response_key),
               array_agg(created_at ORDER BY response_key),
               array_agg(latest_sighting_at ORDER BY response_key),
               array_agg(local_deleted_at ORDER BY response_key),
               jsonb_object_agg(response_key, unusual) FILTER (WHERE unusual IS NOT NULL)
        FROM ended HAVING count(*) > 0
    )
    SELECT count(*) INTO finished FROM ended;
    IF file_gone THEN
        UPDATE collector_response_uploads
        SET local_deleted_at = finished_at, updated_at = finished_at
        WHERE response_hash = ANY(hashes) AND state = 'complete'
          AND local_deleted_at IS NULL;
    END IF;
    RETURN finished;
END $$;

-- Rows that finished before this stay until an operator ends them, a batch at a
-- time and while everything runs:
--   SELECT clashlens_finish_old_uploads('', 5000);
-- and again with the hash it returns, until it returns NULL. The table is then
-- nearly empty, so VACUUM FULL collector_response_uploads takes seconds and
-- gives its space back to the disk.
CREATE FUNCTION clashlens_finish_old_uploads(after_hash text, max_rows integer)
RETURNS text LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
DECLARE
    batch text[];
BEGIN
    SELECT array_agg(response_hash) INTO batch FROM (
        SELECT response_hash FROM collector_response_uploads
        WHERE response_hash > after_hash ORDER BY response_hash LIMIT max_rows
    ) AS next;
    PERFORM clashlens_finish_uploads(batch, false);
    RETURN batch[cardinality(batch)];
END $$;
REVOKE ALL ON FUNCTION clashlens_finish_uploads(text[], boolean) FROM PUBLIC;
REVOKE ALL ON FUNCTION clashlens_finish_old_uploads(text, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION clashlens_finish_uploads(text[], boolean) TO clashlens_collector;
GRANT DELETE ON collector_response_uploads TO clashlens_collector;
REVOKE ALL ON finished_uploads, finished_uploads_in_full FROM PUBLIC;
GRANT SELECT, INSERT ON finished_uploads TO clashlens_collector;
GRANT SELECT ON finished_uploads_in_full TO clashlens_collector;
GRANT SELECT ON finished_uploads, finished_uploads_in_full TO clashlens_python_worker;

INSERT INTO clash_lens_schema_migrations(version) VALUES (183)
ON CONFLICT (version) DO NOTHING;
COMMIT;
