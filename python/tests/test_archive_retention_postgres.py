"""Raw-response expiry: 86 days after the latest sighting, then a recovery hold, then delete."""

from __future__ import annotations

import hashlib
import re
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from clashlens.archive_retention import (
    ArchiveCopy,
    archive_copy,
    retire_archive_objects,
)
from clashlens.spool import Spool

FIXTURE = Path(__file__).parents[1] / "testdata" / "legend_i_profile_v1.json"
OPTIONS = {"bucket": "evidence", "instance_id": "fixture-instance"}


class DeleteClient:
    def __init__(self, keys=(), failing=()):
        self.keys = set(keys)
        self.failing = set(failing)
        self.calls = []

    def remove_object(self, bucket, key):
        assert bucket == "evidence"
        self.calls.append(key)
        if key in self.failing:
            self.failing.discard(key)
            raise TimeoutError("unknown delete result")
        self.keys.discard(key)


def _seed(connection, count: int, *, deadline: str = "-1 minute") -> list[str]:
    connection.execute(
        """
        INSERT INTO archive_instances (
            instance_id, endpoint, region, bucket, marker_key,
            marker_hash, marker_payload_version
        ) VALUES ('fixture-instance', 'archive.test:443', 'us-east-1',
                  'evidence', 'clashlens/archive-instance.json', repeat('f', 64), 'v1')
        ON CONFLICT (instance_id) DO NOTHING
        """
    )
    keys = []
    for _ in range(count):
        digest = hashlib.sha256(uuid4().bytes).hexdigest()
        key = f"sha256/{digest[:2]}/{digest}"
        connection.execute(
            """
            INSERT INTO archive_catalogue (
                response_hash, archive_reference, byte_size, archive_instance_id, retire_after
            ) VALUES (%s, %s, 1000, 'fixture-instance', clock_timestamp() + %s::interval)
            """,
            (digest, "s3://evidence/" + key, deadline),
        )
        keys.append(key)
    return keys


def _as_cleanup_role(dsn: str) -> str:
    options = conninfo_to_dict(dsn).get("options", "")
    return make_conninfo(dsn, options=f"{options} -c role=clashlens_archive_retention".strip())


def _store_finished(connection, archive_server, count: int) -> list[str]:
    """The references of ``count`` due responses, each with its finished
    upload, its observation and that observation's finished job, whose ids
    are the response's place in the list, from 1."""
    from domain_test_support import store_observation

    observation, job = store_observation(
        "", archive_server, occurrence_key="finished", endpoint="profile",
        body=FIXTURE.read_bytes(), normalized_tag="#2PP", observed_at=datetime.now(UTC),
        existing_connection=connection,
    )
    with connection.transaction():
        connection.execute("SET LOCAL session_replication_role = replica")
        connection.execute("DELETE FROM archive_catalogue")
        connection.execute(
            """
            CREATE TABLE finished AS
            SELECT n, hash, 's3://evidence/sha256/' || left(hash, 2) || '/' || hash AS reference
            FROM (SELECT n, encode(sha256(n::text::bytea), 'hex') AS hash
                  FROM generate_series(1, %s) AS n) AS each_response
            """, (count,),
        )
        connection.execute(
            """
            INSERT INTO archive_catalogue (
                response_hash, archive_reference, byte_size, archive_instance_id, retire_after)
            SELECT hash, reference, 1000, 'fixture-instance',
                clock_timestamp() - interval '1 day' + n * interval '1 millisecond'
            FROM finished
            """
        )
        connection.execute(
            """
            INSERT INTO collector_response_uploads (
                response_hash, spool_key, byte_size, state,
                archive_reference, archive_instance_id, completed_at)
            SELECT hash, hash, 1000, 'complete', reference, 'fixture-instance', clock_timestamp()
            FROM finished
            """
        )
        for table, template, values in (
            ("collector_observations", observation, """
                'occurrence_key', 'finished-' || n, 'response_hash', hash,
                'archive_catalogue_hash', hash, 'archive_reference', reference"""),
            ("python_processing_jobs", job, """
                'observation_id', n, 'deduplication_key', 'finished-' || n,
                'status', 'complete'"""),
        ):
            connection.execute(
                f"CREATE TABLE template AS SELECT * FROM {table} WHERE id = %s", (template,))
            connection.execute(f"DELETE FROM {table}")
            columns = connection.execute(
                "SELECT string_agg(quote_ident(attname), ', ') FROM pg_attribute"
                " WHERE attrelid = %s::regclass AND attnum > 0 AND NOT attisdropped"
                " AND attgenerated = ''", (table,)).fetchone()[0]
            connection.execute(
                f"""
                INSERT INTO {table} ({columns}) OVERRIDING SYSTEM VALUE
                SELECT {columns} FROM (
                    SELECT stored.* FROM template, finished, jsonb_populate_record(
                        NULL::{table},
                        to_jsonb(template) || jsonb_build_object('id', n, {values})) AS stored
                ) AS each_row
                """
            )
            connection.execute("DROP TABLE template")
    return [row[0] for row in connection.execute(
        "SELECT reference FROM finished ORDER BY n").fetchall()]


def _allowed(connection, table: str, column: str) -> list[str]:
    """Every value the database lets ``column`` hold."""
    (rule,), = connection.execute(
        "SELECT pg_get_constraintdef(oid) FROM pg_constraint"
        " WHERE conrelid = %s::regclass AND contype = 'c'"
        " AND pg_get_constraintdef(oid) LIKE %s", (table, f"CHECK (({column} = ANY%"),
    ).fetchall()
    return re.findall(r"'(\w+)'", rule)


def _set_upload(connection, reference: str, state: str) -> None:
    connection.execute(
        """
        UPDATE collector_response_uploads
        SET state = %(state)s,
            lease_owner = CASE WHEN %(state)s = 'leased' THEN 'uploader' END,
            lease_token = CASE WHEN %(state)s = 'leased' THEN 'token' END,
            lease_expires_at = CASE WHEN %(state)s = 'leased' THEN clock_timestamp() END
        WHERE archive_reference = %(reference)s
        """, {"state": state, "reference": reference},
    )


def _marked(connection) -> set[str]:
    return {row[0] for row in connection.execute(
        "SELECT archive_reference FROM archive_catalogue WHERE availability = 'retiring'"
    ).fetchall()}


class BetweenObjects:
    """A spool that runs ``steps[n]`` before the batch takes its nth lock, so
    after the batch was chosen."""

    def __init__(self, spool, steps):
        self.spool, self.steps, self.locks = spool, steps, 0

    @contextmanager
    def storage_lock(self):
        self.locks += 1
        self.steps.get(self.locks, lambda: None)()
        with self.spool.storage_lock():
            yield


def _availability(connection) -> list[str]:
    return [
        row[0]
        for row in connection.execute(
            "SELECT availability FROM archive_catalogue ORDER BY availability"
        ).fetchall()
    ]


def _hold_elapsed(connection, age: str) -> None:
    connection.execute(
        "UPDATE archive_catalogue SET retiring_since = clock_timestamp() - %s::interval WHERE availability = 'retiring'",
        (age,),
    )


def test_response_is_due_86_days_after_its_latest_sighting_day(database_url, tmp_path):
    from domain_test_support import domain_database

    today = "date_trunc('day', clock_timestamp(), 'UTC')"
    with domain_database(database_url) as dsn, psycopg.connect(dsn, autocommit=True) as connection:
        _seed(connection, 1)
        spool = Spool(tmp_path / "spool", max_body_bytes=1 << 20)
        client = DeleteClient()
        try:
            # Never less than 86 days after the sighting, and the whole of the
            # sighting's UTC day is kept.
            for last_seen, marked in (
                ("clock_timestamp() - interval '85 days'", 0),
                ("clock_timestamp() - interval '85 days 23 hours 59 minutes'", 0),
                (f"{today} - interval '86 days'", 0),
                (f"{today} - interval '86 days 1 second'", 1),
            ):
                connection.execute(
                    f"UPDATE archive_catalogue SET retire_after = clashlens_season_retire_after({last_seen})"
                )
                report = retire_archive_objects(connection, spool, client, apply=True, **OPTIONS)
                assert report["marked_objects"] == marked, last_seen
        finally:
            spool.close()


def test_bytes_survive_the_recovery_hold_and_reruns_are_safe(database_url, tmp_path):
    from domain_test_support import domain_database

    with domain_database(database_url) as dsn, psycopg.connect(dsn, autocommit=True) as connection:
        keys = _seed(connection, 3)
        _seed(connection, 1, deadline="1 day")
        spool = Spool(tmp_path / "spool", max_body_bytes=1 << 20)
        client = DeleteClient(keys, failing=keys[:1])
        try:
            preview = retire_archive_objects(connection, spool, client, max_objects=2, **OPTIONS)
            assert (preview["marked_objects"], preview["marked_bytes"], preview["deleted_objects"]) == (2, 2000, 0)
            assert _availability(connection) == ["verified"] * 4

            assert retire_archive_objects(connection, spool, client, apply=True, **OPTIONS)["marked_objects"] == 3
            assert _availability(connection) == ["retiring"] * 3 + ["verified"]
            # A restore to any point in the last seven days, plus two days to
            # perform it, must still find the bytes; the hold is twelve days.
            _hold_elapsed(connection, "11 days 23 hours 59 minutes")
            report = retire_archive_objects(connection, spool, client, apply=True, **OPTIONS)
            assert report["deleted_objects"] == report["marked_objects"] == 0
            assert client.calls == [] and client.keys == set(keys)

            _hold_elapsed(connection, "12 days 1 minute")
            preview = retire_archive_objects(connection, spool, client, **OPTIONS)
            assert (preview["deleted_objects"], preview["deleted_bytes"]) == (3, 3000)
            assert client.calls == []

            # One unknown DELETE outcome does not stop the batch; it stays
            # marked, the run reports a failure, and the next run retries it.
            report = retire_archive_objects(connection, spool, client, apply=True, **OPTIONS)
            assert (report["deleted_objects"], report["deleted_bytes"], report["failed_objects"]) == (2, 2000, 1)
            assert _availability(connection) == ["expired", "expired", "retiring", "verified"]
            report = retire_archive_objects(connection, spool, client, apply=True, **OPTIONS)
            assert (report["deleted_objects"], report["failed_objects"]) == (1, 0)
            assert client.keys == set()
            report = retire_archive_objects(connection, spool, client, apply=True, **OPTIONS)
            assert report["deleted_objects"] == report["marked_objects"] == report["failed_objects"] == 0
            assert len(client.calls) == 4
            assert _availability(connection) == ["expired"] * 3 + ["verified"]
        finally:
            spool.close()


def test_cleanup_role_can_mark_and_delete_but_nothing_else(database_url, tmp_path):
    from types import SimpleNamespace

    from domain_test_support import domain_database

    from clashlens.db import Database

    with domain_database(database_url) as dsn, psycopg.connect(dsn, autocommit=True) as owner:
        keys = _seed(owner, 2)
        role_dsn = _as_cleanup_role(dsn)
        # The command checks the archive identity before any cleanup.
        database = Database(role_dsn)
        try:
            assert database.validate_archive_instance(SimpleNamespace(
                instance_id="fixture-instance", endpoint="archive.test:443", region="us-east-1",
                bucket="evidence", marker_key="clashlens/archive-instance.json",
                marker_hash="f" * 64, marker_payload_version="v1",
            ))
        finally:
            database.close()
        spool = Spool(tmp_path / "spool", max_body_bytes=1 << 20)
        client = DeleteClient(keys)
        try:
            with psycopg.connect(role_dsn, autocommit=True) as cleanup:
                assert retire_archive_objects(cleanup, spool, client, apply=True, **OPTIONS)["marked_objects"] == 2
                _hold_elapsed(owner, "12 days 1 minute")
                report = retire_archive_objects(cleanup, spool, client, apply=True, **OPTIONS)
                assert (report["deleted_objects"], report["failed_objects"]) == (2, 0)
                assert _availability(owner) == ["expired", "expired"]
                for statement in (
                    "UPDATE archive_catalogue SET retire_after = clock_timestamp() + interval '1 year'",
                    "DELETE FROM archive_catalogue",
                    "UPDATE collector_observations SET archive_reference = NULL",
                    "UPDATE python_processing_jobs SET status = 'cancelled'",
                    "SELECT count(*) FROM players",
                ):
                    with pytest.raises(psycopg.errors.InsufficientPrivilege):
                        cleanup.execute(statement)
        finally:
            spool.close()


def test_retirement_fences_replay_and_keeps_active_work(
    database_url: str, archive_server, tmp_path: Path
) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from time import monotonic, sleep

    from domain_test_support import _processor, domain_database, store_observation
    from parsed_content_dedup_postgres_support import _replay_job

    with domain_database(database_url) as dsn:
        database, processor = _processor(dsn, archive_server)
        spool = Spool(tmp_path / "retention-spool", max_body_bytes=1 << 20)
        client = DeleteClient()
        try:
            observation, job = store_observation(
                dsn, archive_server, occurrence_key="expiry-first", endpoint="profile",
                body=FIXTURE.read_bytes(), normalized_tag="#2PP", observed_at=datetime.now(UTC),
            )
            assert processor.process_job(job, owner="expiry").outcome == "processed"
            with psycopg.connect(dsn, autocommit=True) as connection, psycopg.connect(
                _as_cleanup_role(dsn), autocommit=True
            ) as cleanup:
                reference = connection.execute(
                    "SELECT archive_reference FROM collector_observations WHERE id = %s",
                    (observation,),
                ).fetchone()[0]
                reference = reference.decode() if isinstance(reference, bytes) else reference
                client.keys.add(reference.removeprefix("s3://evidence/"))

                def racing_replay():
                    with psycopg.connect(dsn, autocommit=True, application_name="expiry-racing-replay") as replay:
                        replay.execute("SET statement_timeout = '5s'")
                        _replay_job(replay, observation, "supercell-source-parser-v2")

                # Make a replay wait behind retirement. Its availability check
                # must run after the observation lock, not before the FK waits.
                with ThreadPoolExecutor(max_workers=1) as executor:
                    with connection.transaction():
                        connection.execute(
                            "SELECT id FROM collector_observations WHERE id = %s FOR UPDATE",
                            (observation,),
                        )
                        future = executor.submit(racing_replay)
                        deadline = monotonic() + 3
                        while not connection.execute(
                            "SELECT EXISTS (SELECT 1 FROM pg_stat_activity WHERE application_name = 'expiry-racing-replay' AND wait_event_type = 'Lock')"
                        ).fetchone()[0]:
                            assert monotonic() < deadline, "replay did not reach the observation fence"
                            connection.execute("SELECT pg_stat_clear_snapshot()")
                            sleep(0.01)
                        connection.execute("UPDATE archive_catalogue SET availability = 'retiring'")
                    with pytest.raises(psycopg.errors.RaiseException, match="expired"):
                        future.result(timeout=5)
                connection.execute("UPDATE archive_catalogue SET availability = 'verified'")
                connection.execute("UPDATE archive_catalogue SET retire_after = clock_timestamp() - interval '1 minute'")
                # A duplicate sighting extends retention without another raw object.
                _, pending = store_observation(
                    dsn, archive_server, occurrence_key="expiry-duplicate", endpoint="profile",
                    body=FIXTURE.read_bytes(), normalized_tag="#2PP", observed_at=datetime.now(UTC),
                )
                assert retire_archive_objects(cleanup, spool, client, **OPTIONS)["marked_objects"] == 0
                connection.execute("UPDATE archive_catalogue SET retire_after = clock_timestamp() - interval '1 minute'")
                # Unfinished processing keeps the response usable.
                report = retire_archive_objects(cleanup, spool, client, apply=True, **OPTIONS)
                assert report["marked_objects"] == 0
                assert archive_copy(connection, reference) is ArchiveCopy.PROTECTED
                assert processor.process_job(pending, owner="expiry-duplicate").outcome == "processed"
                assert archive_copy(connection, reference) is ArchiveCopy.DUE
                assert retire_archive_objects(cleanup, spool, client, apply=True, **OPTIONS)["marked_objects"] == 1
                assert archive_copy(connection, reference) is ArchiveCopy.HELD
                with pytest.raises(psycopg.errors.RaiseException, match="expired"):
                    _replay_job(connection, observation, "supercell-source-parser-v2")
                # Recollection gets a separate location. Deleting the old key can
                # never affect this new generation.
                renewed = reference + "/generation/" + "a" * 32
                client.keys.add(renewed.removeprefix("s3://evidence/"))
                connection.execute(
                    """
                    INSERT INTO archive_catalogue(response_hash, archive_reference, byte_size, archive_instance_id)
                    SELECT response_hash, %s, byte_size, archive_instance_id
                    FROM archive_catalogue WHERE archive_reference = %s
                    """, (renewed, reference),
                )
                assert archive_copy(connection, renewed) is ArchiveCopy.KEPT
                _hold_elapsed(connection, "13 days")
                assert archive_copy(connection, reference) is ArchiveCopy.RELEASED
                assert retire_archive_objects(cleanup, spool, client, apply=True, **OPTIONS)["deleted_objects"] == 1
                assert client.keys == {renewed.removeprefix("s3://evidence/")}
                assert (archive_copy(connection, reference), archive_copy(connection, renewed)) == (
                    ArchiveCopy.EXPIRED, ArchiveCopy.KEPT)
                assert connection.execute("SELECT count(*) FROM player_profile_versions").fetchone()[0] == 1
        finally:
            spool.close()
            database.close()


@pytest.mark.parametrize("waiting", [0, 5000])
def test_a_batch_reads_its_own_uploads_and_not_every_upload(
    database_url: str, archive_server, tmp_path: Path, waiting: int
) -> None:
    """PostgreSQL's statistics still expect every response to be due, as
    production's expected 2.5 million when 370 were, and know of no waiting
    upload. Each response's upload is read once to choose it and once more
    under its lock."""
    from domain_test_support import domain_database

    responses, due = 20_000, 10
    with domain_database(database_url) as dsn, psycopg.connect(dsn, autocommit=True) as connection:
        references = _store_finished(connection, archive_server, responses)
        for table in ("archive_catalogue", "collector_response_uploads",
                      "collector_observations", "python_processing_jobs"):
            connection.execute(f"ALTER TABLE {table} SET (autovacuum_enabled = false)")
            connection.execute(f"VACUUM ANALYZE {table}")
        connection.execute(
            "UPDATE archive_catalogue SET retire_after = clock_timestamp() + interval '30 days'"
            " WHERE archive_reference <> ALL(%s)", (references[:due],))
        connection.execute(
            "UPDATE collector_response_uploads SET state = 'pending'"
            " WHERE archive_reference = ANY(%s)", (references[due:due + waiting],))

        def uploads_read() -> int:
            connection.execute("SELECT pg_stat_force_next_flush()")
            return connection.execute(
                "SELECT seq_tup_read + idx_tup_fetch FROM pg_stat_user_tables"
                " WHERE relname = 'collector_response_uploads'"
            ).fetchone()[0]

        connection.execute("SET max_parallel_workers_per_gather = 0")
        spool = Spool(tmp_path / "spool", max_body_bytes=1 << 20)
        before = uploads_read()
        try:
            report = retire_archive_objects(
                connection, spool, DeleteClient(), apply=True, max_objects=due, **OPTIONS)
        finally:
            spool.close()
        read = uploads_read() - before
        assert report["marked_objects"] == due
        assert _marked(connection) == set(references[:due])
    assert read == 2 * due


def test_only_responses_no_unfinished_work_uses_are_chosen(
    database_url: str, archive_server, tmp_path: Path
) -> None:
    """Every state the database allows an upload or a job, and an upload state
    nobody has added yet: an unknown one must keep the archived copy."""
    from domain_test_support import domain_database

    with domain_database(database_url) as dsn, psycopg.connect(dsn, autocommit=True) as connection:
        uploads = [*_allowed(connection, "collector_response_uploads", "state"), "paused"]
        jobs = _allowed(connection, "python_processing_jobs", "status")
        assert {"pending", "leased", "failed", "complete"} < set(uploads)
        cases = [("upload", state) for state in uploads] + [("no upload", "")] + [
            (kind, status) for kind in ("job", "replay") for status in jobs]
        references = dict(zip(
            cases, _store_finished(connection, archive_server, len(cases)), strict=True))
        connection.execute("ALTER TABLE collector_response_uploads"
                           " DROP CONSTRAINT collector_response_uploads_state_check")
        connection.execute("SET session_replication_role = replica")
        for place, ((kind, state), reference) in enumerate(references.items(), 1):
            if kind == "upload":
                _set_upload(connection, reference, state)
            elif kind == "no upload":
                connection.execute(
                    "DELETE FROM collector_response_uploads WHERE archive_reference = %s", (reference,))
            else:
                connection.execute(
                    """
                    UPDATE python_processing_jobs
                    SET status = %(status)s,
                        lease_owner = CASE WHEN %(status)s = 'leased' THEN 'worker' END,
                        lease_token = CASE WHEN %(status)s = 'leased' THEN 'token' END,
                        lease_expires_at = CASE WHEN %(status)s = 'leased' THEN clock_timestamp() END
                    WHERE id = %(id)s
                    """, {"status": state, "id": place})
                if kind == "replay":
                    connection.execute(
                        """
                        UPDATE python_processing_jobs
                        SET work_type = 'replay_observation', observation_id = NULL,
                            replay_observation_id = id, input_json = '{"replay_request_id": 1}'
                        WHERE id = %s
                        """, (place,))
        connection.execute("SET session_replication_role = DEFAULT")
        unused = {references[case] for case in (
            ("upload", "complete"), ("no upload", ""), ("job", "complete"), ("job", "cancelled"),
            ("replay", "complete"), ("replay", "cancelled"))}
        assert {reference for reference in references.values()
                if archive_copy(connection, reference) is ArchiveCopy.DUE} == unused
        spool = Spool(tmp_path / "spool", max_body_bytes=1 << 20)
        try:
            report = retire_archive_objects(connection, spool, DeleteClient(), apply=True, **OPTIONS)
        finally:
            spool.close()
        assert (report["marked_objects"], report["protected_objects"],
                report["failed_objects"]) == (len(unused), 0, 0)
        assert _marked(connection) == unused


def test_a_batch_survives_new_uploads_and_a_lost_connection(
    database_url: str, archive_server, tmp_path: Path
) -> None:
    """An upload that starts again after the batch was chosen keeps its
    response. A connection lost halfway leaves the rest for the next run."""
    from domain_test_support import domain_database

    with domain_database(database_url) as dsn, psycopg.connect(dsn, autocommit=True) as owner:
        references = _store_finished(owner, archive_server, 6)
        role_dsn = _as_cleanup_role(dsn)
        spool = Spool(tmp_path / "spool", max_body_bytes=1 << 20)
        try:
            with psycopg.connect(role_dsn, autocommit=True) as cleanup:
                process = cleanup.info.backend_pid
                report = retire_archive_objects(cleanup, BetweenObjects(spool, {
                    1: lambda: _set_upload(owner, references[1], "leased"),
                    4: lambda: owner.execute("SELECT pg_terminate_backend(%s, 5000)", (process,)),
                }), DeleteClient(), apply=True, **OPTIONS)
            assert (report["marked_objects"], report["protected_objects"],
                    report["failed_objects"]) == (2, 1, 3)
            assert _marked(owner) == {references[0], references[2]}

            with psycopg.connect(role_dsn, autocommit=True) as cleanup:
                for marked in (3, 0):
                    report = retire_archive_objects(
                        cleanup, spool, DeleteClient(), apply=True, **OPTIONS)
                    assert (report["marked_objects"], report["failed_objects"]) == (marked, 0)
                    assert _marked(owner) == set(references) - {references[1]}
                _set_upload(owner, references[1], "complete")
                assert retire_archive_objects(
                    cleanup, spool, DeleteClient(), apply=True, **OPTIONS)["marked_objects"] == 1
            assert _marked(owner) == set(references)
        finally:
            spool.close()
