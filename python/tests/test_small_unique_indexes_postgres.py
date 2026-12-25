"""Archive addresses and occurrence keys stay unique, and copies stay listed,
without the two large indexes and two foreign keys migration 0187 drops."""

from __future__ import annotations

from pathlib import Path

import psycopg
import pytest
from collector_db_postgres_support import _player
from collector_uploads_postgres_support import (
    NOW,
    _archive_instance,
    _handoff,
    upload_database,
)
from test_archive_retention_postgres import OPTIONS, DeleteClient, _seed

from clashlens.archive_retention import archive_copy, retire_archive_objects
from clashlens.collector_db import CollectorDatabase
from clashlens.spool import Spool

COPY = """INSERT INTO archive_catalogue (archive_reference, byte_size, archive_instance_id)
          VALUES (%s, 1, 'fixture-instance')"""
READ = """INSERT INTO collector_observations (occurrence_key, player_id, scope, normalized_tag,
              endpoint, request_started_at, response_completed_at, http_status,
              archive_reference, collector_version, key_label, evidence_headers)
          SELECT %s, id, 'player', normalized_tag, 'profile', %s, %s, 200, %s,
                 'collector-v2', 'normal-a', '{}' FROM players"""


def _address(letter: str) -> str:
    return f"s3://evidence/sha256/{letter * 2}/{letter * 64}"


def test_the_same_rows_are_refused_as_before(database_url: str) -> None:
    with upload_database(database_url) as dsn:
        _archive_instance(dsn)
        player_id = _player(dsn, now=NOW)
        database = CollectorDatabase(dsn)
        with psycopg.connect(dsn, autocommit=True) as connection:
            connection.execute(COPY, (_address("a"),))
            connection.execute(READ, ("first", NOW, NOW, _address("a")))
            for refused, statement, values in (
                (psycopg.errors.UniqueViolation, COPY, (_address("a"),)),
                (psycopg.errors.UniqueViolation, READ, ("first", NOW, NOW, _address("a"))),
                (psycopg.errors.RaiseException, READ, ("second", NOW, NOW, _address("b"))),
                (psycopg.errors.RaiseException,
                 "UPDATE collector_observations SET archive_reference = %s", (_address("b"),)),
                (psycopg.errors.ForeignKeyViolation,
                 "UPDATE archive_catalogue SET archive_reference = archive_reference || '/x'", ()),
                (psycopg.errors.ForeignKeyViolation, "DELETE FROM archive_catalogue", ()),
                (psycopg.errors.ForeignKeyViolation, "TRUNCATE archive_catalogue", ()),
            ):
                with pytest.raises(refused):
                    connection.execute(statement, values)
            connection.execute("UPDATE archive_catalogue SET archive_reference = archive_reference")
        again = _handoff(occurrence_key="twice", response_hash="c" * 64, player_id=player_id)
        first = database.record_response(again)
        assert database.record_response(again).observation_id == first.observation_id
        with pytest.raises(ValueError, match="occurrence"):
            database.record_response(_handoff(
                occurrence_key="twice", response_hash="d" * 64, player_id=player_id))
        database.close()


def test_a_copy_being_named_cannot_be_retired(database_url: str, tmp_path: Path) -> None:
    with upload_database(database_url) as dsn:
        with psycopg.connect(dsn, autocommit=True) as operator, psycopg.connect(dsn) as collector:
            _player(dsn, now=NOW)
            address = "s3://evidence/" + _seed(operator, 1)[0]
            collector.execute(READ, ("late", "2026-01-01", "2026-01-01", address))
            spool, client = Spool(tmp_path / "spool", max_body_bytes=1 << 20), DeleteClient()
            try:
                held = retire_archive_objects(operator, spool, client, apply=True, **OPTIONS)
                assert (held["marked_objects"], held["failed_objects"]) == (0, 1)
                collector.commit()
                freed = retire_archive_objects(operator, spool, client, apply=True, **OPTIONS)
                assert (freed["marked_objects"], freed["failed_objects"]) == (1, 0)
            finally:
                spool.close()
            assert archive_copy(operator, address) == "held"
            assert archive_copy(operator, address + "/x") is None
