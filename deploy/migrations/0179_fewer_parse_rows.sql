-- Clash Lens deployment migration 0179.
-- A saved profile response no longer gets a row that only repeats others.
--
-- parsed_source_payloads has one row for each different response a parser
-- read. For player rankings and league history it holds the parsed answer. For
-- a profile it held only the endpoint, the response's hash, the parser and
-- "valid": what observation_processing_outcomes already says for that response
-- with "processed". New profile responses skip it, and leave parsed_payload_id
-- empty where it was saved beside the profile. Rows already saved stay.
--
-- A battle log keeps its row, because its list of battles hangs on it, but
-- leaves out two values that were the same on every one.
-- parsed_source_payloads_in_full fills them in, for old and new rows alike.
--
-- Locks: only the table's description changes, not its rows, so the table is
-- locked for milliseconds at any size. Migration 0180 changes the indexes.
BEGIN;

ALTER TABLE parsed_source_payloads
    ALTER COLUMN schema_version DROP NOT NULL,
    ALTER COLUMN parsed_json DROP NOT NULL,
    ADD CONSTRAINT parsed_source_payloads_empty_check CHECK (
        endpoint = 'battle_log' OR (schema_version IS NOT NULL AND parsed_json IS NOT NULL)
    ) NOT VALID;

CREATE VIEW parsed_source_payloads_in_full AS
SELECT id, endpoint, response_hash, parser_version,
       COALESCE(schema_version, 'battle-log-schema-v1') AS schema_version,
       parse_outcome,
       COALESCE(parsed_json, '{"representation": "battle_payload_rows"}'::jsonb) AS parsed_json,
       created_at
FROM parsed_source_payloads;
REVOKE ALL ON parsed_source_payloads_in_full FROM PUBLIC;
GRANT SELECT ON parsed_source_payloads_in_full TO clashlens_python_worker;

INSERT INTO clash_lens_schema_migrations(version) VALUES (179)
ON CONFLICT (version) DO NOTHING;
COMMIT;
