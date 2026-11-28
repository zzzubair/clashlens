"""Shared setup for collector uploads postgres tests."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from functools import partial

import psycopg
from collector_db_postgres_support import _handoff as player_handoff
from domain_test_support import domain_database
from psycopg import sql

NOW = datetime(2020, 9, 13, 4, 0, tzinfo=UTC)
_handoff = partial(player_handoff, completed_at=NOW)


@contextmanager
def upload_database(database_url: str) -> Iterator[str]:
    with domain_database(database_url) as connection_info:
        # Upload admission normally uses the database clock. Seed its due time
        # on the same controlled timeline as claim/renew/complete below, even
        # when the real clock has passed every date in this test file.
        with psycopg.connect(connection_info) as connection:
            connection.execute(
                sql.SQL(
                    "ALTER TABLE collector_response_uploads "
                    "ALTER COLUMN next_attempt_at SET DEFAULT {}"
                ).format(sql.Literal(NOW))
            )
        yield connection_info


def _archive_instance(connection_info: str) -> None:
    with psycopg.connect(connection_info) as connection:
        connection.execute(
            """
            INSERT INTO archive_instances (
                instance_id, endpoint, region, bucket, marker_key,
                marker_hash, marker_payload_version
            ) VALUES ('fixture-instance', 'archive.test:443', 'us-east-1',
                      'evidence', 'clashlens/archive-instance.json',
                      repeat('f', 64), 'v1')
            ON CONFLICT (instance_id) DO NOTHING
            """
        )
