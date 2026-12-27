"""Canonical parsed payloads and player identities saved by source ingestion."""

from typing import Any

from psycopg.types.json import Jsonb

from .db_rows import text_value
from .in_step import Ask, Save, Steps, stepped


@stepped
def record_parsed_payload(
    connection: Any,
    *,
    endpoint: str,
    response_hash: str,
    parser_version: str,
    schema_version: str,
    parse_outcome: str,
    parsed_json: Any,
    representation: str | None = None,
) -> Steps:
    """The id of this response's saved content, saving it the first time. It
    is looked up first: most battle logs hold what the player's last one did."""
    stored_json = {"representation": representation} if representation else parsed_json
    saved = Ask(
        """
        SELECT id, schema_version, parse_outcome, parsed_json
        FROM parsed_source_payloads
        WHERE endpoint = %s AND response_hash = %s AND parser_version = %s
        """,
        "text, text, text", (endpoint, response_hash, parser_version),
    )
    [existing] = yield [saved]
    [inserted] = yield [None if existing else Save(
        """
        INSERT INTO parsed_source_payloads (
            endpoint, response_hash, parser_version, schema_version,
            parse_outcome, parsed_json
        ) VALUES (%s, %s, %s, %s, %s, %s)
        ON CONFLICT (endpoint, response_hash, parser_version) DO NOTHING
        RETURNING id
        """,
        (
            endpoint,
            response_hash,
            parser_version,
            schema_version,
            parse_outcome,
            Jsonb(stored_json),
        ),
        returns=True,
    )]
    if inserted:
        return int(inserted[0][0])
    if not existing:
        [existing] = yield [saved]
    if not existing:
        raise RuntimeError("canonical parsed payload disappeared")
    [(payload_id, schema, parsed_as, content)] = existing
    if (
        text_value(schema) != schema_version
        or text_value(parsed_as) != parse_outcome
        or content not in (parsed_json, stored_json)
    ):
        raise ValueError("canonical parsed payload identity conflict")
    return int(payload_id)


def upsert_player(connection: Any, normalized_tag: str, *, active: bool) -> int:
    row = connection.execute(
        """
        INSERT INTO players (normalized_tag, active, eligibility_state)
        VALUES (%s, %s, 'unknown')
        ON CONFLICT (normalized_tag) DO UPDATE
            SET updated_at = clock_timestamp()
        RETURNING id
        """,
        (normalized_tag, active),
    ).fetchone()
    assert row is not None
    return int(row[0])
