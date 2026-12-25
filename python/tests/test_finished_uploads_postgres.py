"""An upload row lasts only until its archived copy is all anyone needs."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import psycopg
from collector_db_postgres_support import _player
from collector_uploads_postgres_support import (
    NOW,
    _archive_instance,
    _handoff,
    upload_database,
)

from clashlens.collector_db import CollectorDatabase
from clashlens.collector_uploads import (
    archived_copy,
    claim_upload,
    complete_upload,
    fail_upload,
)
from clashlens.operator_recovery import _retry_upload

USUAL, SLOW = "a" * 64, "b" * 64


def _address(response_hash: str) -> str:
    return f"s3://evidence/sha256/{response_hash[:2]}/{response_hash}"


def test_an_upload_row_lasts_only_until_its_local_file_is_gone(database_url: str) -> None:
    with upload_database(database_url) as connection_info:
        _archive_instance(connection_info)
        player_id = _player(connection_info, now=NOW)
        database = CollectorDatabase(connection_info)

        def ask(query: str, *values: Any) -> list[tuple]:
            with psycopg.connect(connection_info) as connection:
                return connection.execute(query, values).fetchall()

        def see(response_hash: str, **later: float) -> bool:
            return database.record_response(_handoff(
                occurrence_key=f"{response_hash[0]}-{later}", response_hash=response_hash,
                player_id=player_id, completed_at=NOW + timedelta(**later))).changed

        def upload(**later: float) -> Any:
            claim = claim_upload(database, owner="uploader", now=NOW + timedelta(**later))
            assert claim is not None
            address = _address(claim.response_hash) + (
                f"/generation/{claim.generation}" if claim.generation else "")
            for _again in range(2):
                complete_upload(database, claim, archive_reference=address,
                                archive_instance_id="fixture-instance",
                                now=NOW + timedelta(**later))
            return claim, address

        def clean(*hashes: str) -> int:
            return database.delete_spool_if_deletable(list(hashes), lambda _hash: True)

        rows = "SELECT response_hash, state, archive_reference FROM collector_response_uploads"
        ended = """SELECT response_hash, archive_reference, byte_size, completed_at,
                          latest_sighting_at, attempt_count, last_error_detail
                   FROM finished_uploads_in_full ORDER BY local_deleted_at, response_hash"""

        see(SLOW, minutes=0)
        failed = claim_upload(database, owner="uploader", now=NOW)
        assert failed is not None
        fail_upload(database, failed, category="timeout", detail="too slow", now=NOW)
        upload(minutes=1)
        see(USUAL, minutes=2)
        claim, address = upload(minutes=3)
        queued = dict(ask("SELECT response_hash, created_at FROM collector_response_uploads"))
        assert clean(USUAL, SLOW) == 0
        with psycopg.connect(connection_info) as connection:
            connection.execute("UPDATE python_processing_jobs SET status = 'complete',"
                               " outcome = 'processed', completed_at = now()")
        assert clean(USUAL, SLOW) == 2
        assert ask(rows) == []
        first_two = [
            (USUAL, address, 1, NOW + timedelta(minutes=3), NOW + timedelta(minutes=2), 1, None),
            (SLOW, _address(SLOW), 1, NOW + timedelta(minutes=1), NOW, 2, "too slow"),
        ]
        assert ask(ended) == first_two
        assert dict(ask("SELECT response_hash, created_at FROM finished_uploads_in_full")) == queued
        assert ask("SELECT count(*), count(unusual) FROM finished_uploads") == [(1, 1)]
        assert database.referenced_spool_hashes() == set()
        complete_upload(database, claim, archive_reference=address,
                        archive_instance_id="fixture-instance", now=NOW + timedelta(minutes=4))
        with psycopg.connect(connection_info) as connection:
            assert _retry_upload(connection, upload_hash=USUAL, apply=True)[
                "reason"] == "archive_upload_is_complete"
        deadline = "SELECT retire_after, latest_sighting_at FROM archive_catalogue WHERE response_hash = %s"
        before = ask(deadline, USUAL)[0]
        assert see(USUAL, days=3) is False
        assert ask(rows) == []
        assert ask(deadline, USUAL) == [(before[0] + timedelta(days=3), NOW + timedelta(days=3))]
        assert ask(ended)[0][4] == NOW + timedelta(days=3)
        assert see(SLOW, days=4) is True
        assert see(USUAL, days=5) is True
        assert sorted(ask(rows)) == [
            (USUAL, "complete", address), (SLOW, "complete", _address(SLOW))]
        assert claim_upload(database, owner="uploader", now=NOW + timedelta(days=9)) is None
        assert ask("SELECT count(*) FROM collector_observations WHERE archive_reference IS NULL") == [(0,)]
        with psycopg.connect(connection_info) as connection:
            connection.execute("UPDATE python_processing_jobs SET status = 'complete',"
                               " outcome = 'processed', completed_at = now()")
        assert database.referenced_spool_hashes() == {USUAL, SLOW}
        assert clean(USUAL, SLOW) == 2
        assert ask(rows) == []
        ask("UPDATE archive_catalogue SET availability = 'expired' WHERE response_hash = %s"
            " RETURNING 1", USUAL)
        assert archived_copy(database, USUAL, bucket="evidence") is None
        assert see(SLOW, days=6) is True
        assert see(USUAL, days=7) is True
        ask("UPDATE collector_response_uploads SET next_attempt_at = %s RETURNING 1", NOW)
        claim, renewed = upload(days=7)
        assert (claim.response_hash, len(claim.generation)) == (USUAL, 32)
        with psycopg.connect(connection_info) as connection:
            connection.execute("UPDATE python_processing_jobs SET status = 'complete',"
                               " outcome = 'processed', completed_at = now()")
        assert clean(USUAL) == 1
        assert [row[:2] for row in ask(ended) if row[0] == USUAL] == [
            (USUAL, address), (USUAL, address), (USUAL, renewed)]


def test_an_operator_ends_only_rows_whose_local_file_is_gone(database_url: str) -> None:
    with upload_database(database_url) as connection_info:
        _archive_instance(connection_info)
        kept, unknown, gone = "1" * 64, "2" * 64, ("3" * 64, "4" * 64)
        with psycopg.connect(connection_info) as connection:
            for response_hash in (kept, *gone):
                connection.execute(
                    "INSERT INTO archive_catalogue (saved_response_hash, archive_reference,"
                    " byte_size, archive_instance_id, first_verified_at)"
                    " VALUES (NULL, %s, 1, 'fixture-instance', %s)",
                    (_address(response_hash), NOW))
            for response_hash in (kept, unknown, *gone):
                connection.execute(
                    "INSERT INTO collector_response_uploads (response_hash, byte_size, state,"
                    " attempt_count, saved_archive_reference, archive_instance_id, completed_at,"
                    " local_deleted_at) VALUES (%s, 1, 'complete', 1, %s, 'fixture-instance', %s, %s)",
                    (response_hash, _address(response_hash), NOW,
                     None if response_hash == kept else NOW + timedelta(hours=1)))
            wanted = connection.execute(
                "SELECT response_hash, archive_reference, byte_size, archive_instance_id,"
                " created_at, completed_at, latest_sighting_at, local_deleted_at, attempt_count,"
                " spool_key FROM collector_response_uploads WHERE response_hash = ANY(%s)"
                " ORDER BY 1", (list(gone),)).fetchall()
            last, steps = "", 0
            while last is not None:
                last = connection.execute(
                    "SELECT clashlens_finish_old_uploads(%s, 3)", (last,)).fetchone()[0]
                steps += 1
            assert steps == 3
            assert connection.execute(
                "SELECT response_hash, local_deleted_at IS NULL FROM collector_response_uploads"
                " ORDER BY 1").fetchall() == [(kept, True), (unknown, False)]
            assert connection.execute(
                "SELECT response_hash, archive_reference, byte_size, archive_instance_id,"
                " created_at, completed_at, latest_sighting_at, local_deleted_at, attempt_count,"
                " spool_key FROM finished_uploads_in_full ORDER BY 1").fetchall() == wanted
