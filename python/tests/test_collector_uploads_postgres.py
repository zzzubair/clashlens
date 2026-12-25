from __future__ import annotations

import time
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from collector_db_postgres_support import _hash, _player
from collector_uploads_postgres_support import (
    NOW,
    _archive_instance,
    _handoff,
    upload_database,
)
from collector_uploads_postgres_support import NOW as _PLAYER_NOW

from clashlens.collector_db import CollectorDatabase
from clashlens.collector_uploads import (
    NEXT_DUE_UPLOAD_SQL,
    RELEASE_EXPIRED_UPLOADS_SQL,
    UploadClaim,
    UploadLeaseLost,
    claim_upload,
    complete_upload,
    fail_upload,
    release_expired_uploads,
    renew_upload,
)
from clashlens.raw_body import RECORDED_SQL


def _kept_until(seen: datetime) -> datetime:
    """A raw response is kept to the end of its sighting's UTC day, plus 86 days."""
    return seen.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=87)


def test_cleanup_batch_marks_only_deleted_eligible_copies(database_url: str) -> None:
    with upload_database(database_url) as connection_info:
        _archive_instance(connection_info)
        database = CollectorDatabase(connection_info)
        hashes = [_hash(letter) for letter in "abc"]
        observations = {}
        for index, response_hash in enumerate(hashes):
            tag = f"#2P{'PYL'[index]}"
            observations[response_hash] = database.record_response(
                _handoff(
                    occurrence_key=f"batch-{index}",
                    response_hash=response_hash,
                    player_id=_player(connection_info, tag, now=_PLAYER_NOW),
                    tag=tag,
                )
            ).observation_id
            claim = claim_upload(database, owner="uploader", now=NOW)
            assert claim is not None
            complete_upload(
                database,
                claim,
                archive_reference=f"s3://evidence/{index}",
                archive_instance_id="fixture-instance",
                now=NOW,
            )
        deletable, protected, processing = hashes
        with psycopg.connect(connection_info) as connection:
            connection.execute(
                "UPDATE python_processing_jobs SET status = 'complete', completed_at = %s"
                " WHERE observation_id = ANY(%s)",
                (NOW, [observations[deletable], observations[protected]]),
            )
        attempted: list[str] = []

        def delete(candidate: str) -> bool:
            attempted.append(candidate)
            return candidate != protected

        assert database.delete_spool_if_deletable(hashes, delete) == 1
        assert sorted(attempted) == sorted([deletable, protected])
        assert database.deletable_hashes(limit=10) == [protected]
        assert deletable not in database.referenced_spool_hashes()
        assert processing in database.referenced_spool_hashes()


def test_upload_claim_is_fenced_and_cleanup_waits_for_processing(
    database_url: str,
) -> None:
    with upload_database(database_url) as connection_info:
        player_id = _player(connection_info, now=_PLAYER_NOW)
        database = CollectorDatabase(connection_info)
        response_hash = _hash("a")
        result = database.record_response(
            _handoff(
                occurrence_key="upload-response",
                response_hash=response_hash,
                player_id=player_id,
            )
        )
        claim = claim_upload(database, owner="uploader-a", lease_seconds=60, now=NOW)
        assert claim is not None
        assert claim.response_hash == response_hash
        assert (
            claim_upload(database, owner="uploader-b", lease_seconds=60, now=NOW)
            is None
        )
        with pytest.raises(RuntimeError, match="upload lease lost"):
            complete_upload(
                database,
                claim,
                archive_reference="s3://evidence/a",
                archive_instance_id="fixture-instance",
                owner="uploader-b",
                now=NOW,
            )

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
        complete_upload(
            database,
            claim,
            archive_reference="s3://evidence/a",
            archive_instance_id="fixture-instance",
            now=NOW,
        )
        assert database.deletable_hashes(limit=10) == []
        with psycopg.connect(connection_info) as connection:
            connection.execute(
                "UPDATE python_processing_jobs SET status = 'complete', completed_at = %s",
                (NOW,),
            )
        assert database.deletable_hashes(limit=10) == [response_hash]
        assert database.delete_spool_if_deletable([response_hash], lambda _: False) == 0
        assert database.deletable_hashes(limit=10) == [response_hash]
        assert database.delete_spool_if_deletable([response_hash], lambda _: True) == 1
        assert database.deletable_hashes(limit=10) == []
        republished = database.record_response(
            _handoff(
                occurrence_key="upload-response-again",
                response_hash=response_hash,
                player_id=player_id,
                completed_at=NOW + timedelta(minutes=5),
            )
        )
        assert republished.changed is False
        assert republished.observation_id is None
        assert republished.processing_job_id is None
        assert database.deletable_hashes(limit=10) == []
        assert response_hash not in database.referenced_spool_hashes()
        assert result.upload_id is not None


def test_cleanup_prioritizes_oldest_last_use_over_a_reused_upload(
    database_url: str,
) -> None:
    with upload_database(database_url) as connection_info:
        first_player = _player(connection_info, now=_PLAYER_NOW)
        second_player = _player(connection_info, "#8VV", now=_PLAYER_NOW)
        cold_player = _player(connection_info, "#9YY", now=_PLAYER_NOW)
        database = CollectorDatabase(connection_info)
        _archive_instance(connection_info)
        hot_hash = _hash("shared-history")
        cold_hash = _hash("one-use-profile")

        database.record_response(
            _handoff(
                occurrence_key="shared-history-first",
                response_hash=hot_hash,
                player_id=first_player,
                endpoint="league_history",
            )
        )
        hot_claim = claim_upload(database, owner="hot-uploader", now=NOW)
        assert hot_claim is not None
        complete_upload(
            database,
            hot_claim,
            archive_reference="s3://evidence/shared-history",
            archive_instance_id="fixture-instance",
            now=NOW,
        )
        database.record_response(
            _handoff(
                occurrence_key="cold-profile",
                response_hash=cold_hash,
                player_id=cold_player,
                tag="#9YY",
                completed_at=NOW + timedelta(minutes=5),
            )
        )
        cold_claim = claim_upload(
            database, owner="cold-uploader", now=NOW + timedelta(minutes=5)
        )
        assert cold_claim is not None
        complete_upload(
            database,
            cold_claim,
            archive_reference="s3://evidence/one-use-profile",
            archive_instance_id="fixture-instance",
            now=NOW + timedelta(minutes=5),
        )
        database.record_response(
            _handoff(
                occurrence_key="shared-history-reused",
                response_hash=hot_hash,
                player_id=second_player,
                tag="#8VV",
                endpoint="league_history",
                completed_at=NOW + timedelta(minutes=10),
            )
        )
        with psycopg.connect(connection_info) as connection:
            connection.execute(
                "UPDATE python_processing_jobs SET status = 'complete', completed_at = %s",
                (NOW + timedelta(minutes=10),),
            )

        assert database.deletable_hashes(limit=1) == [cold_hash]


def test_cleanup_lookup_checks_a_slice_of_a_resets_unprocessed_uploads(
    database_url: str,
) -> None:
    # 6 November 2026, 05:04: checking every upload a Reset left waiting for
    # processing took 7.6 s, and the next lookup 30 s later checked them all
    # again. Each lookup checks the next slice, so every one is still found.
    with upload_database(database_url) as connection_info:
        _archive_instance(connection_info)
        player_id = _player(connection_info, now=_PLAYER_NOW)
        database = CollectorDatabase(connection_info)
        hashes = [_hash(f"reset-{n}") for n in range(300)]
        for n, response_hash in enumerate(hashes):
            database.record_response(_handoff(
                occurrence_key=f"reset-{n}", response_hash=response_hash,
                player_id=player_id, completed_at=NOW + timedelta(seconds=n)))
        processed = hashes[::15]
        with psycopg.connect(connection_info) as connection:
            connection.execute(
                "UPDATE collector_response_uploads SET state = 'complete',"
                " saved_archive_reference = 's3://evidence/' || response_hash,"
                " archive_instance_id = 'fixture-instance', completed_at = %s",
                (NOW,),
            )
            connection.execute(
                """
                UPDATE python_processing_jobs AS job SET status = 'complete', completed_at = %s
                FROM collector_observations AS observation
                WHERE observation.id = job.observation_id
                  AND observation.response_hash = ANY(%s)
                """,
                (NOW, processed),
            )
        checked: list[int] = []

        @contextmanager
        def explained():
            with database.pool.connection() as connection:
                def execute(query: str, params: tuple) -> object:
                    plan = connection.execute(
                        f"EXPLAIN (ANALYZE, FORMAT JSON) {query}", params
                    ).fetchone()[0][0]["Plan"]
                    checked.append(_kept_uploads_read(plan))
                    return connection.execute(query, params)

                yield SimpleNamespace(execute=execute)

        database.connection = explained  # type: ignore[method-assign]
        try:
            found = [database.deletable_hashes(limit=50) for _ in range(7)]
        finally:
            database.close()

    assert max(checked) <= 50, checked
    # Six lookups check all 300, in order, then the seventh starts over.
    assert [hash for turn in found[:6] for hash in turn] == processed
    assert found[6] == []


def _kept_uploads_read(plan: dict) -> int:
    if plan.get("Relation Name") == "collector_response_uploads":
        return int(plan["Actual Rows"])
    return sum(_kept_uploads_read(child) for child in plan.get("Plans", []))


def test_upload_renewal_requires_the_same_live_claim(database_url: str) -> None:
    with upload_database(database_url) as connection_info:
        player_id = _player(connection_info, now=_PLAYER_NOW)
        database = CollectorDatabase(connection_info)
        database.record_response(
            _handoff(
                occurrence_key="renew-upload-response",
                response_hash=_hash("renew-upload"),
                player_id=player_id,
            )
        )
        claim = claim_upload(database, owner="uploader", lease_seconds=60, now=NOW)
        assert claim is not None

        renewed_until = renew_upload(
            database, claim, lease_seconds=60, now=NOW + timedelta(seconds=20)
        )

        assert renewed_until == NOW + timedelta(seconds=80)
        with pytest.raises(UploadLeaseLost, match="upload lease lost"):
            renew_upload(
                database,
                replace(claim, token="00000000-0000-0000-0000-000000000000"),
                lease_seconds=60,
                now=NOW + timedelta(seconds=40),
            )
        with pytest.raises(UploadLeaseLost, match="upload lease lost"):
            renew_upload(
                database,
                claim,
                lease_seconds=60,
                now=NOW + timedelta(seconds=81),
            )


def test_complete_upload_reconciles_only_the_exact_settled_claim(
    database_url: str,
) -> None:
    with upload_database(database_url) as connection_info:
        player_id = _player(connection_info, now=_PLAYER_NOW)
        database = CollectorDatabase(connection_info)
        response_hash = _hash("complete-retry")
        database.record_response(
            _handoff(
                occurrence_key="complete-retry-response",
                response_hash=response_hash,
                player_id=player_id,
            )
        )
        claim = claim_upload(database, owner="uploader", now=NOW)
        assert claim is not None
        _archive_instance(connection_info)
        reference = f"s3://evidence/sha256/{response_hash[:2]}/{response_hash}"

        complete_upload(
            database,
            claim,
            archive_reference=reference,
            archive_instance_id="fixture-instance",
            now=NOW + timedelta(seconds=1),
        )
        # This is the call made after a commit acknowledgement is lost.
        complete_upload(
            database,
            claim,
            archive_reference=reference,
            archive_instance_id="fixture-instance",
            now=NOW + timedelta(seconds=2),
        )

        with pytest.raises(UploadLeaseLost, match="upload lease lost"):
            complete_upload(
                database,
                claim,
                archive_reference=reference + "-different",
                archive_instance_id="fixture-instance",
                now=NOW + timedelta(seconds=2),
            )
        with pytest.raises(UploadLeaseLost, match="upload lease lost"):
            complete_upload(
                database,
                replace(claim, attempt_count=claim.attempt_count + 1),
                archive_reference=reference,
                archive_instance_id="fixture-instance",
                now=NOW + timedelta(seconds=2),
            )
        with psycopg.connect(connection_info) as connection:
            settled_token, catalogue_rows = connection.execute(
                """
                SELECT upload.settled_lease_token,
                       (SELECT count(*) FROM archive_catalogue
                        WHERE archive_reference = %s)
                FROM collector_response_uploads AS upload
                WHERE upload.response_hash = %s
                """,
                (reference, response_hash),
            ).fetchone()
        assert str(settled_token) == claim.token
        assert catalogue_rows == 1


def test_fail_upload_reconciles_exact_retry_but_fences_an_old_owner(
    database_url: str,
) -> None:
    with upload_database(database_url) as connection_info:
        player_id = _player(connection_info, now=_PLAYER_NOW)
        database = CollectorDatabase(connection_info)
        database.record_response(
            _handoff(
                occurrence_key="fail-retry-response",
                response_hash=_hash("fail-retry"),
                player_id=player_id,
            )
        )
        claim = claim_upload(database, owner="uploader-a", now=NOW)
        assert claim is not None

        fail_upload(
            database,
            claim,
            category="archive_unavailable",
            detail="offline",
            retryable=True,
            now=NOW + timedelta(seconds=1),
        )
        fail_upload(
            database,
            claim,
            category="archive_unavailable",
            detail="offline",
            retryable=True,
            now=NOW + timedelta(seconds=2),
        )
        with pytest.raises(UploadLeaseLost, match="upload lease lost"):
            fail_upload(
                database,
                claim,
                category="archive_unavailable",
                detail="different result",
                retryable=True,
                now=NOW + timedelta(seconds=2),
            )

        newer = claim_upload(
            database, owner="uploader-b", now=NOW + timedelta(seconds=7)
        )
        assert newer is not None
        assert newer.attempt_count == claim.attempt_count + 1
        with pytest.raises(UploadLeaseLost, match="upload lease lost"):
            fail_upload(
                database,
                claim,
                category="archive_unavailable",
                detail="offline",
                retryable=True,
                now=NOW + timedelta(seconds=8),
            )


def test_late_upload_counts_86_days_from_its_latest_sighting(
    database_url: str,
) -> None:
    response_at = datetime(2026, 8, 4, 12, 0, tzinfo=UTC)
    uploaded_later = response_at + timedelta(days=40)
    with upload_database(database_url) as connection_info:
        player_id = _player(connection_info, now=_PLAYER_NOW)
        database = CollectorDatabase(connection_info)
        response_hash = _hash("season-dated")
        database.record_response(
            _handoff(
                occurrence_key="season-dated-response",
                response_hash=response_hash,
                player_id=player_id,
                completed_at=response_at,
            )
        )
        claim = claim_upload(
            database, owner="uploader", lease_seconds=60, now=uploaded_later
        )
        assert claim is not None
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
        complete_upload(
            database,
            claim,
            archive_reference="s3://evidence/season-dated",
            archive_instance_id="fixture-instance",
            now=uploaded_later,
        )
        with psycopg.connect(connection_info) as connection:
            row = connection.execute(
                """
                SELECT retire_after, first_verified_at
                FROM archive_catalogue WHERE response_hash = %s
                """,
                (response_hash,),
            ).fetchone()
        assert row == (_kept_until(response_at), uploaded_later)


def test_pending_upload_uses_later_ignored_hash_sighting_for_retention(
    database_url: str,
) -> None:
    response_at = NOW
    seen_next_season = response_at + timedelta(days=29)
    upload_at = response_at + timedelta(days=2)
    with upload_database(database_url) as connection_info:
        player_id = _player(connection_info, now=_PLAYER_NOW)
        database = CollectorDatabase(connection_info)
        response_hash = _hash("pending-next-season")
        fingerprint = _hash("pending-used-fields")
        database.record_response(
            _handoff(
                occurrence_key="pending-first",
                response_hash=response_hash,
                content_fingerprint=fingerprint,
                player_id=player_id,
                completed_at=response_at,
            )
        )
        displaced = database.record_response(
            _handoff(
                occurrence_key="pending-ignored-hash",
                response_hash=_hash("pending-ignored-hash"),
                content_fingerprint=fingerprint,
                player_id=player_id,
                completed_at=seen_next_season,
            )
        )
        assert displaced.changed is False
        late = database.record_response(
            _handoff(
                occurrence_key="pending-late-replay",
                response_hash=response_hash,
                content_fingerprint=fingerprint,
                player_id=player_id,
                completed_at=response_at + timedelta(days=1),
            )
        )
        assert late.changed is False
        with psycopg.connect(connection_info) as connection:
            assert (
                connection.execute(
                    "SELECT latest_sighting_at FROM collector_response_uploads WHERE response_hash = %s",
                    (response_hash,),
                ).fetchone()[0]
                == seen_next_season
            )

        claim = claim_upload(database, owner="uploader", now=upload_at)
        assert claim is not None
        _archive_instance(connection_info)
        complete_upload(
            database,
            claim,
            archive_reference="s3://evidence/pending-next-season",
            archive_instance_id="fixture-instance",
            now=upload_at,
        )
        with psycopg.connect(connection_info) as connection:
            row = connection.execute(
                """
                SELECT retire_after,
                       clashlens_season_retire_after(%s),
                       clashlens_season_retire_after(%s)
                FROM archive_catalogue WHERE response_hash = %s
                """,
                (seen_next_season, upload_at, response_hash),
            ).fetchone()
        assert row is not None
        assert row[0] == row[1] == _kept_until(seen_next_season)
        assert row[0] != row[2]


def test_retryable_upload_failure_returns_to_pending_with_a_fence(
    database_url: str,
) -> None:
    with upload_database(database_url) as connection_info:
        player_id = _player(connection_info, now=_PLAYER_NOW)
        database = CollectorDatabase(connection_info)
        database.record_response(
            _handoff(
                occurrence_key="failed-upload-response",
                response_hash=_hash("a"),
                player_id=player_id,
            )
        )
        claim = claim_upload(database, owner="uploader", lease_seconds=60, now=NOW)
        assert claim is not None
        fail_upload(
            database, claim, category="archive_unavailable", detail="offline", now=NOW
        )
        retry = claim_upload(
            database,
            owner="uploader-retry",
            lease_seconds=60,
            now=NOW + timedelta(minutes=1),
        )
        assert retry is not None
        assert retry.response_hash == claim.response_hash


def test_retired_archive_location_reuploads_under_a_generation(
    database_url: str,
) -> None:
    with upload_database(database_url) as connection_info:
        player_id = _player(connection_info, now=_PLAYER_NOW)
        database = CollectorDatabase(connection_info)
        hash_a, hash_b = _hash("retired-a"), _hash("retired-b")
        database.record_response(
            _handoff(
                occurrence_key="retired-a-1",
                response_hash=hash_a,
                player_id=player_id,
            )
        )
        claim = claim_upload(database, owner="uploader", now=NOW)
        assert claim is not None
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
        complete_upload(
            database,
            claim,
            archive_reference="s3://evidence/old-a",
            archive_instance_id="fixture-instance",
            now=NOW,
        )
        # Retirement tombstones the old location; later re-observation must
        # not write to it again. B's upload completes first so the recycled
        # row is the only pending upload when A is observed again.
        with psycopg.connect(connection_info) as connection:
            connection.execute(
                "UPDATE archive_catalogue SET availability = 'expired' WHERE archive_reference = 's3://evidence/old-a'"
            )
        database.record_response(
            _handoff(
                occurrence_key="retired-b",
                response_hash=hash_b,
                player_id=player_id,
                completed_at=NOW + timedelta(minutes=5),
            )
        )
        claim_b = claim_upload(
            database, owner="uploader", now=NOW + timedelta(minutes=5)
        )
        assert claim_b is not None
        assert claim_b.response_hash == hash_b
        complete_upload(
            database,
            claim_b,
            archive_reference="s3://evidence/b-done",
            archive_instance_id="fixture-instance",
            now=NOW + timedelta(minutes=5),
        )
        reobserved = database.record_response(
            _handoff(
                occurrence_key="retired-a-2",
                response_hash=hash_a,
                player_id=player_id,
                completed_at=NOW + timedelta(minutes=10),
            )
        )
        assert reobserved.changed is True

        with psycopg.connect(connection_info) as connection:
            connection.execute(
                "UPDATE collector_response_uploads SET next_attempt_at = %s WHERE state = 'pending'",
                (NOW,),
            )
        recycled = claim_upload(
            database, owner="uploader", now=NOW + timedelta(minutes=10)
        )
        assert recycled is not None
        assert recycled.response_hash == hash_a
        assert len(recycled.generation) == 32
        generation_reference = (
            f"s3://evidence/sha256/{hash_a[:2]}/{hash_a}"
            f"/generation/{recycled.generation}"
        )
        complete_upload(
            database,
            recycled,
            archive_reference=generation_reference,
            archive_instance_id="fixture-instance",
            now=NOW + timedelta(minutes=10),
        )
        with psycopg.connect(connection_info) as connection:
            rows = connection.execute(
                """
                SELECT archive_reference, availability
                FROM archive_catalogue
                WHERE response_hash = %s
                ORDER BY first_verified_at
                """,
                (hash_a,),
            ).fetchall()
        assert rows == [
            ("s3://evidence/old-a", "expired"),
            (generation_reference, "verified"),
        ]


@pytest.mark.parametrize("availability", ["retiring", "expired"])
def test_identical_response_reuploads_when_its_location_is_tombstoned(
    database_url: str, availability: str
) -> None:
    with upload_database(database_url) as connection_info:
        player_id = _player(connection_info, now=_PLAYER_NOW)
        database = CollectorDatabase(connection_info)
        response_hash = _hash("identical-retired")
        database.record_response(
            _handoff(
                occurrence_key="identical-first",
                response_hash=response_hash,
                player_id=player_id,
            )
        )
        claim = claim_upload(database, owner="uploader", now=NOW)
        assert claim is not None
        _archive_instance(connection_info)
        old_reference = f"s3://evidence/sha256/{response_hash[:2]}/{response_hash}"
        complete_upload(
            database,
            claim,
            archive_reference=old_reference,
            archive_instance_id="fixture-instance",
            now=NOW,
        )
        with psycopg.connect(connection_info) as connection:
            connection.execute(
                "UPDATE archive_catalogue SET availability = %s WHERE archive_reference = %s",
                (availability, old_reference),
            )

        repeated = database.record_response(
            _handoff(
                occurrence_key=f"identical-after-{availability}",
                response_hash=response_hash,
                player_id=player_id,
                completed_at=NOW + timedelta(minutes=5),
            )
        )
        assert repeated.changed is True
        assert repeated.observation_id is not None
        assert repeated.processing_job_id is not None
        with psycopg.connect(connection_info) as connection:
            connection.execute(
                "UPDATE collector_response_uploads SET next_attempt_at = %s WHERE state = 'pending'",
                (NOW,),
            )
        recycled = claim_upload(
            database, owner="uploader", now=NOW + timedelta(minutes=5)
        )
        assert recycled is not None
        assert recycled.response_hash == response_hash
        assert len(recycled.generation) == 32
        assert recycled.generation not in old_reference
        with pytest.raises(UploadLeaseLost, match="upload lease lost"):
            complete_upload(
                database,
                claim,
                archive_reference=old_reference,
                archive_instance_id="fixture-instance",
                now=NOW + timedelta(minutes=5),
            )


@pytest.mark.parametrize(
    ("at_claim", "at_completion"),
    [
        ("verified", "verified"),
        ("retiring", "retiring"),
        ("expired", "expired"),
        ("verified", "retiring"),
    ],
)
def test_upload_never_reuses_a_tombstoned_legacy_location(
    database_url: str, at_claim: str, at_completion: str
) -> None:
    # An upload row queued without a generation while its location was already
    # catalogued (before migration 0183) would upload to the same key.
    with upload_database(database_url) as connection_info:
        player_id = _player(connection_info, now=_PLAYER_NOW)
        database = CollectorDatabase(connection_info)
        response_hash = _hash("legacy-location")
        reference = f"s3://evidence/sha256/{response_hash[:2]}/{response_hash}"
        _archive_instance(connection_info)
        with psycopg.connect(connection_info) as connection:
            connection.execute(
                """
                INSERT INTO archive_catalogue (
                    saved_response_hash, archive_reference, byte_size, archive_instance_id,
                    first_verified_at, retire_after, availability
                ) VALUES (%s, %s, 1, 'fixture-instance', %s, %s, %s)
                """,
                (response_hash, reference, NOW - timedelta(days=200), NOW - timedelta(days=1), at_claim),
            )
            connection.execute(
                "INSERT INTO collector_response_uploads (response_hash, byte_size, latest_sighting_at)"
                " VALUES (%s, 1, %s)",
                (response_hash, NOW),
            )
        observed = database.record_response(
            _handoff(
                occurrence_key="legacy-location-seen-again",
                response_hash=response_hash,
                player_id=player_id,
            )
        )
        claim = claim_upload(database, owner="uploader", lease_seconds=120, now=NOW)
        assert claim is not None
        # The write destination is chosen before any bytes are written.
        assert (claim.generation == "") is (at_claim == "verified")
        destination = reference + (f"/generation/{claim.generation}" if claim.generation else "")
        with psycopg.connect(connection_info) as connection:
            connection.execute(
                "UPDATE archive_catalogue SET availability = %s WHERE archive_reference = %s",
                (at_completion, reference),
            )
        complete_upload(
            database,
            claim,
            archive_reference=destination,
            archive_instance_id="fixture-instance",
            now=NOW + timedelta(minutes=1),
        )
        with psycopg.connect(connection_info) as connection:
            bound = connection.execute(
                "SELECT archive_reference FROM collector_observations WHERE id = %s",
                (observed.observation_id,),
            ).fetchone()[0]
            retire_after = connection.execute(
                "SELECT retire_after FROM archive_catalogue WHERE archive_reference = %s",
                (bound or reference,),
            ).fetchone()[0]
        if destination != reference:
            assert bound == destination
            assert retire_after == _kept_until(NOW)
            return
        if at_completion == "verified":
            assert bound == destination
            assert retire_after == _kept_until(NOW)
            return
        # Marked between claim and completion: never attached, uploaded again.
        assert bound is None
        assert retire_after == NOW - timedelta(days=1)
        with psycopg.connect(connection_info) as connection:
            connection.execute(
                "UPDATE collector_response_uploads SET next_attempt_at = %s WHERE response_hash = %s",
                (NOW + timedelta(minutes=1), response_hash),
            )
        retry = claim_upload(database, owner="uploader", now=NOW + timedelta(minutes=1))
        assert retry is not None and retry.response_hash == response_hash
        assert len(retry.generation) == 32


def test_ignored_raw_change_follows_the_retained_observation_archive(
    database_url: str,
) -> None:
    with upload_database(database_url) as connection_info:
        player_id = _player(connection_info, now=_PLAYER_NOW)
        database = CollectorDatabase(connection_info)
        hash_a, hash_b = _hash("retained-a"), _hash("ignored-b")
        fingerprint = _hash("used-fields")
        first = database.record_response(
            _handoff(
                occurrence_key="retained-a",
                response_hash=hash_a,
                content_fingerprint=fingerprint,
                player_id=player_id,
            )
        )
        claim = claim_upload(database, owner="uploader", now=NOW)
        assert claim is not None
        _archive_instance(connection_info)
        reference = f"s3://evidence/sha256/{hash_a[:2]}/{hash_a}"
        complete_upload(
            database,
            claim,
            archive_reference=reference,
            archive_instance_id="fixture-instance",
            now=NOW,
        )
        ignored = database.record_response(
            _handoff(
                occurrence_key="ignored-b-available",
                response_hash=hash_b,
                content_fingerprint=fingerprint,
                player_id=player_id,
                completed_at=NOW + timedelta(minutes=5),
            )
        )
        assert ignored.changed is False
        assert (
            claim_upload(database, owner="uploader", now=NOW + timedelta(minutes=5))
            is None
        )
        with psycopg.connect(connection_info) as connection:
            state = connection.execute(
                "SELECT last_response_hash, last_observation_id FROM collector_response_state"
            ).fetchone()
            assert state == (hash_b, first.observation_id)
            connection.execute(
                "UPDATE archive_catalogue SET availability = 'expired' WHERE archive_reference = %s",
                (reference,),
            )

        preserved = database.record_response(
            _handoff(
                occurrence_key="ignored-b-after-expiry",
                response_hash=hash_b,
                content_fingerprint=fingerprint,
                player_id=player_id,
                completed_at=NOW + timedelta(minutes=10),
            )
        )
        assert preserved.changed is True
        replacement = claim_upload(
            database, owner="uploader", now=NOW + timedelta(minutes=10)
        )
        assert replacement is not None
        assert replacement.response_hash == hash_b
        assert replacement.generation == ""


def test_hash_reuse_attaches_existing_archive_without_second_upload(
    database_url: str,
) -> None:
    with upload_database(database_url) as connection_info:
        player_id = _player(connection_info, now=_PLAYER_NOW)
        database = CollectorDatabase(connection_info)
        hash_a, hash_b = _hash("a"), _hash("b")
        first = database.record_response(
            _handoff(occurrence_key="a-1", response_hash=hash_a, player_id=player_id)
        )
        claim = claim_upload(database, owner="uploader", now=NOW)
        assert claim is not None
        with psycopg.connect(connection_info) as connection:
            connection.execute(
                """
                INSERT INTO archive_instances (
                    instance_id, endpoint, region, bucket, marker_key,
                    marker_hash, marker_payload_version
                ) VALUES ('fixture-instance', 'archive.test:443', 'us-east-1',
                          'evidence', 'clashlens/archive-instance.json', repeat('f', 64), 'v1')
                """
            )
        complete_upload(
            database,
            claim,
            archive_reference="s3://evidence/a",
            archive_instance_id="fixture-instance",
            now=NOW,
        )
        with psycopg.connect(connection_info) as connection:
            connection.execute(
                "UPDATE python_processing_jobs SET status = 'complete', completed_at = %s",
                (NOW,),
            )
        database.delete_spool_if_deletable([hash_a], lambda _: True)
        database.record_response(
            _handoff(
                occurrence_key="b-1",
                response_hash=hash_b,
                player_id=player_id,
                completed_at=NOW + timedelta(minutes=5),
            )
        )
        claim = claim_upload(database, owner="uploader", now=NOW + timedelta(minutes=5))
        assert claim is not None
        complete_upload(
            database,
            claim,
            archive_reference="s3://evidence/b",
            archive_instance_id="fixture-instance",
            now=NOW + timedelta(minutes=5),
        )
        with psycopg.connect(connection_info) as connection:
            connection.execute(
                "UPDATE python_processing_jobs SET status = 'complete', completed_at = %s",
                (NOW + timedelta(minutes=5),),
            )
        database.delete_spool_if_deletable([hash_b], lambda _: True)
        reused = database.record_response(
            _handoff(
                occurrence_key="a-2",
                response_hash=hash_a,
                player_id=player_id,
                completed_at=NOW + timedelta(minutes=10),
            )
        )
        assert reused.changed is True
        assert (
            claim_upload(
                database, owner="second-uploader", now=NOW + timedelta(minutes=10)
            )
            is None
        )
        with psycopg.connect(connection_info) as connection:
            assert connection.execute(
                "SELECT archive_reference, archive_catalogue_hash FROM collector_observations_in_full WHERE id = %s",
                (reused.observation_id,),
            ).fetchone() == ("s3://evidence/a", hash_a)
            assert (
                connection.execute(
                    "SELECT count(*) FROM archive_catalogue WHERE response_hash = %s",
                    (hash_a,),
                ).fetchone()[0]
                == 1
            )
        assert first.observation_id is not None


def test_an_upload_row_saves_only_names_its_hash_does_not_give(database_url: str) -> None:
    standard, odd = "a" * 64, "b" * 64
    generation = uuid4().hex
    with upload_database(database_url) as connection_info:
        _archive_instance(connection_info)
        player_id = _player(connection_info, now=_PLAYER_NOW)
        database = CollectorDatabase(connection_info)

        def see(response_hash: str, spool_key: str, sighting: int) -> None:
            database.record_response(replace(
                _handoff(occurrence_key=f"{response_hash[0]}-{sighting}",
                         response_hash=response_hash, player_id=player_id,
                         completed_at=NOW + timedelta(minutes=sighting)),
                spool_key=spool_key,
            ))

        def names(saved: str = "saved_") -> list[tuple[str | None, str | None]]:
            with psycopg.connect(connection_info) as connection:
                return connection.execute(
                    f"SELECT {saved}spool_key, {saved}archive_reference"
                    " FROM collector_response_uploads ORDER BY response_hash"
                ).fetchall()

        def complete(claim: UploadClaim, reference: str) -> None:
            complete_upload(database, claim, archive_reference=reference,
                            archive_instance_id="fixture-instance", now=NOW + timedelta(minutes=9))

        see(standard, f"sha256/aa/{standard}", 0)
        see(odd, "elsewhere/b", 1)
        assert names() == [(None, None), ("elsewhere/b", None)]
        assert names("") == [(f"sha256/aa/{standard}", None), ("elsewhere/b", None)]
        see(standard, f"sha256/aa/{standard}", 2)
        with pytest.raises(ValueError, match="different spool bytes"):
            see(odd, "elsewhere/other", 3)

        claims = {claim.response_hash: claim for _ in range(2) if (claim := claim_upload(
            database, owner="uploader", now=NOW + timedelta(minutes=9)))}
        assert {key: claim.spool_key for key, claim in claims.items()} == {
            standard: f"sha256/aa/{standard}", odd: "elsewhere/b"}
        address = f"s3://evidence/sha256/aa/{standard}"
        complete(claims[standard], address)
        complete(claims[standard], address)
        with pytest.raises(ValueError, match="already bound to different bytes"):
            complete(claims[odd], address)
        complete(claims[odd], "s3://evidence/odd")
        expected = [(f"sha256/aa/{standard}", address), ("elsewhere/b", "s3://evidence/odd")]
        assert names() == [(None, None), ("elsewhere/b", "s3://evidence/odd")]
        assert names("") == expected
        for table, change, refusal in (
            ("collector_observations", "archive_reference = %(address)s WHERE response_hash = %(odd)s",
             "verified archive location"),
            ("collector_observations", "saved_response_hash = %(odd)s WHERE archive_reference = %(address)s",
             "verified archive location"),
            ("archive_catalogue", "saved_response_hash = %(odd)s WHERE archive_reference = %(address)s",
             "keeps its hash"),
        ):
            with (psycopg.connect(connection_info) as connection,
                  pytest.raises(psycopg.errors.RaiseException, match=refusal)):
                connection.execute(f"UPDATE {table} SET {change}", {"address": address, "odd": odd})

        with psycopg.connect(connection_info) as connection:
            connection.execute("SET session_replication_role = replica")
            connection.execute(
                "UPDATE collector_response_uploads SET saved_spool_key = spool_key,"
                " saved_archive_reference = archive_reference, archive_bucket = NULL"
            )
        assert names() == names("") == expected
        with psycopg.connect(connection_info) as connection:
            assert connection.execute("SELECT clashlens_shorten_upload_rows('', 1)").fetchone()[0] == standard
            for _again in range(2):
                assert connection.execute(
                    "SELECT clashlens_shorten_upload_rows('', 9)").fetchone()[0] == odd
            assert connection.execute(
                "SELECT clashlens_shorten_upload_rows(%s, 9)", (odd,)).fetchone()[0] is None
        assert names() == [(None, None), ("elsewhere/b", "s3://evidence/odd")]
        assert names("") == expected

        with psycopg.connect(connection_info) as connection:
            connection.execute("UPDATE archive_catalogue SET availability = 'expired'"
                               " WHERE archive_reference = %s", (address,))
        see(standard, f"sha256/aa/{standard}", 10)
        assert names("")[0] == (f"sha256/aa/{standard}", None)
        with psycopg.connect(connection_info) as connection:
            connection.execute("UPDATE collector_response_uploads SET upload_generation = %s,"
                               " next_attempt_at = %s WHERE response_hash = %s",
                               (generation, NOW, standard))
        again = claim_upload(database, owner="uploader", now=NOW + timedelta(minutes=9))
        assert again is not None and again.response_hash == standard
        complete(again, f"{address}/generation/{generation}")
        assert names()[0] == (None, None)
        assert names("")[0][1] == f"{address}/generation/{generation}"


def test_claim_reads_only_the_next_due_row_in_a_production_sized_backlog(
    database_url: str,
) -> None:
    # Production on 2026-10-01 held about 456,000 complete and 57,600 due
    # rows; the old claim read every due row's table page, then sorted them.
    with upload_database(database_url) as connection_info:
        _archive_instance(connection_info)
        with psycopg.connect(connection_info) as connection:
            connection.execute(
                """
                INSERT INTO collector_response_uploads (
                    response_hash, saved_spool_key, byte_size, state,
                    saved_archive_reference, archive_instance_id, completed_at,
                    next_attempt_at, created_at
                )
                SELECT encode(sha256(n::text::bytea), 'hex'), 'sha256/' || n, 1,
                       kind.state,
                       CASE WHEN kind.state = 'complete' THEN 's3://evidence/' || n END,
                       CASE WHEN kind.state = 'complete' THEN 'fixture-instance' END,
                       CASE WHEN kind.state = 'complete' THEN %(now)s::timestamptz END,
                       CASE WHEN kind.state = 'failed'
                            THEN %(now)s::timestamptz + interval '1 hour'
                            ELSE %(now)s::timestamptz - n * interval '10 milliseconds'
                       END,
                       %(now)s::timestamptz - interval '1 day'
                FROM generate_series(1, 200000) AS n
                CROSS JOIN LATERAL (
                    SELECT CASE n %% 8 WHEN 0 THEN 'pending'
                                       WHEN 4 THEN 'failed'
                                       ELSE 'complete' END AS state
                ) AS kind
                """,
                {"now": NOW},
            )
            connection.execute("ANALYZE collector_response_uploads")
        with psycopg.connect(connection_info) as connection:
            with connection.transaction(force_rollback=True):
                plan = connection.execute(
                    "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + NEXT_DUE_UPLOAD_SQL,
                    (NOW,),
                ).fetchone()[0][0]["Plan"]
        pages = plan["Shared Hit Blocks"] + plan["Shared Read Blocks"]
        assert pages < 50, plan

        database = CollectorDatabase(connection_info)
        first = claim_upload(database, owner="uploader-a", now=NOW)
        second = claim_upload(database, owner="uploader-b", now=NOW)
        assert first is not None and second is not None
        assert first.spool_key == "sha256/200000"
        assert second.spool_key == "sha256/199992"


def test_expired_leases_return_to_the_queue_without_reading_the_table(
    database_url: str,
) -> None:
    # Production on 8 October 2026 held 2.93 million upload rows, and returning
    # expired leases read all of them, about 1.1 GB, every 30 seconds.
    with upload_database(database_url) as connection_info:
        _archive_instance(connection_info)
        with psycopg.connect(connection_info) as connection:
            connection.execute(
                """
                INSERT INTO collector_response_uploads (
                    response_hash, saved_spool_key, byte_size, state,
                    saved_archive_reference, archive_instance_id, completed_at,
                    lease_owner, lease_token, lease_expires_at
                )
                SELECT encode(sha256(n::text::bytea), 'hex'), 'sha256/' || n, 1,
                       kind.state,
                       CASE WHEN NOT kind.leased THEN 's3://evidence/' || n END,
                       CASE WHEN NOT kind.leased THEN 'fixture-instance' END,
                       CASE WHEN NOT kind.leased THEN %(now)s::timestamptz END,
                       CASE WHEN kind.leased THEN 'uploader-a' END,
                       CASE WHEN kind.leased THEN 'token-' || n END,
                       CASE WHEN kind.leased
                            THEN %(now)s::timestamptz
                                 + (n %% 2 * 2 - 1) * interval '1 minute'
                       END
                FROM generate_series(1, 200000) AS n
                CROSS JOIN LATERAL (
                    SELECT n %% 5000 < 3 AS leased,
                           CASE WHEN n %% 5000 < 3 THEN 'leased'
                                ELSE 'complete' END AS state
                ) AS kind
                """,
                {"now": NOW},
            )
            connection.execute("ANALYZE collector_response_uploads")
            leased = connection.execute(
                "SELECT count(*) FILTER (WHERE lease_expires_at <= %s), count(*)"
                " FROM collector_response_uploads WHERE state = 'leased'",
                (NOW,),
            ).fetchone()
        # 120 leases among 200,000 rows; 80 have run out.
        assert leased == (80, 120)
        with psycopg.connect(connection_info) as connection:
            with connection.transaction(force_rollback=True):
                plan = connection.execute(
                    "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) "
                    + RELEASE_EXPIRED_UPLOADS_SQL,
                    (NOW, 1000),
                ).fetchone()[0][0]["Plan"]

        def nodes(node: dict) -> list[dict]:
            return [node, *(n for child in node.get("Plans", []) for n in nodes(child))]

        uploads = [
            node
            for node in nodes(plan)
            if node.get("Relation Name") == "collector_response_uploads"
            and node["Node Type"] != "ModifyTable"
        ]
        # Leased rows are found through their own index, never by reading
        # the table; only the expired rows' pages are read.
        lookup = next(
            node
            for node in uploads
            if node.get("Index Name") == "collector_response_uploads_lease_expiry"
        )
        assert all(node["Node Type"] != "Seq Scan" for node in uploads), plan
        assert lookup["Shared Hit Blocks"] + lookup["Shared Read Blocks"] < 200

        database = CollectorDatabase(connection_info)
        # A pass returns a bounded batch; the next pass takes the rest.
        assert release_expired_uploads(database, limit=50, now=NOW) == 50
        assert release_expired_uploads(database, limit=50, now=NOW) == 30
        assert release_expired_uploads(database, limit=50, now=NOW) == 0
        released = claim_upload(database, owner="uploader-b", now=NOW)
        assert released is not None
        with psycopg.connect(connection_info) as connection:
            states = connection.execute(
                "SELECT state, lease_owner, count(*) FROM collector_response_uploads"
                " WHERE lease_token IS NOT NULL OR state = 'pending'"
                " GROUP BY state, lease_owner ORDER BY state, lease_owner"
            ).fetchall()
        # Leases still running are untouched.
        assert states == [
            ("leased", "uploader-a", 40),
            ("leased", "uploader-b", 1),
            ("pending", None, 79),
        ]


def _rescans_a_table(plan: dict) -> bool:
    children = plan.get("Plans", [])
    if plan["Node Type"] == "Nested Loop" and _scans_a_table(children[1]):
        return True
    return any(_rescans_a_table(child) for child in children)


def _scans_a_table(plan: dict) -> bool:
    return plan["Node Type"] == "Seq Scan" or any(
        _scans_a_table(child) for child in plan.get("Plans", [])
    )


def test_spool_reference_read_ignores_stale_statistics(database_url: str) -> None:
    # 7 October 2026: statistics taken before the Reset said no upload kept its
    # spool copy, the Reset then left 4,287 kept, and the planner rescanned all
    # 66,859 response-state rows for each one. Spool cleanup took 60 s instead
    # of 0.7 s, and each restarted collector spent its life waiting on it.
    with upload_database(database_url) as connection_info:
        _archive_instance(connection_info)
        with psycopg.connect(connection_info, autocommit=True) as connection:
            connection.execute(
                "ALTER TABLE collector_response_uploads SET (autovacuum_enabled = off)"
            )
            connection.execute(
                """
                WITH player AS (
                    INSERT INTO players (normalized_tag, active, next_due_at)
                    SELECT '#P' || n, true, %(now)s
                    FROM generate_series(1, 3000) AS n
                    RETURNING id, normalized_tag
                ), state AS (
                    INSERT INTO collector_response_state (
                        scope, identity_key, endpoint, player_id, normalized_tag,
                        last_response_hash, last_content_fingerprint,
                        last_occurrence_key, last_applied_occurrence_key,
                        last_seen_at
                    )
                    SELECT 'player', normalized_tag, 'profile', id, normalized_tag,
                           encode(sha256(normalized_tag::bytea), 'hex'),
                           encode(sha256(normalized_tag::bytea), 'hex'),
                           'stale-' || id, 'stale-' || id, %(now)s
                    FROM player
                    RETURNING last_response_hash
                )
                INSERT INTO collector_response_uploads (
                    response_hash, saved_spool_key, byte_size, state,
                    saved_archive_reference, archive_instance_id, completed_at,
                    local_deleted_at
                )
                SELECT last_response_hash, 'sha256/' || last_response_hash, 1,
                       'complete', 's3://evidence/' || last_response_hash,
                       'fixture-instance', %(now)s, %(now)s
                FROM state
                """,
                {"now": NOW},
            )
            connection.execute(
                "ANALYZE collector_response_uploads, collector_response_state"
            )
            kept = {
                row[0]
                for row in connection.execute(
                    """
                    UPDATE collector_response_uploads SET local_deleted_at = NULL
                    WHERE response_hash IN (
                        SELECT response_hash FROM collector_response_uploads
                        ORDER BY response_hash LIMIT 1000
                    )
                    RETURNING response_hash
                    """
                ).fetchall()
            }
            # Hash and merge joins cost about the same as that nested loop, so
            # which one stale statistics pick is luck. Forbid them: the read
            # must still have no plan that rescans a table per row.
            connection.execute("SET enable_hashjoin = off")
            connection.execute("SET enable_mergejoin = off")
            plan = connection.execute(
                "EXPLAIN (FORMAT JSON) " + RECORDED_SQL
            ).fetchone()[0][0]["Plan"]
        database = CollectorDatabase(connection_info)
        try:
            referenced = database.referenced_spool_hashes()
        finally:
            database.close()

    assert not _rescans_a_table(plan), plan
    assert referenced == kept


def test_spool_reference_read_reads_kept_copies_not_the_whole_table(
    database_url: str,
) -> None:
    # 7 October 2026: production's upload table held 2.64 million rows (1 GB)
    # and the read scanned all of them to find the few thousand kept copies.
    with upload_database(database_url) as connection_info:
        _archive_instance(connection_info)
        with psycopg.connect(connection_info, autocommit=True) as connection:
            connection.execute(
                """
                INSERT INTO collector_response_uploads (
                    response_hash, saved_spool_key, byte_size, state,
                    saved_archive_reference, archive_instance_id, completed_at,
                    local_deleted_at
                )
                SELECT encode(sha256(n::text::bytea), 'hex'), 'sha256/' || n, 1,
                       'complete', 's3://evidence/' || n, 'fixture-instance',
                       %(now)s, CASE WHEN n <= 198000 THEN %(now)s::timestamptz END
                FROM generate_series(1, 200000) AS n
                """,
                {"now": NOW},
            )
            connection.execute("ANALYZE collector_response_uploads")
            table_pages = connection.execute(
                "SELECT relpages FROM pg_class"
                " WHERE relname = 'collector_response_uploads'"
            ).fetchone()[0]
            plan = connection.execute(
                "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + RECORDED_SQL
            ).fetchone()[0][0]["Plan"]

    scan = _upload_table_scan(plan)
    assert scan is not None, plan
    assert scan["Actual Rows"] == 2000, scan
    assert scan["Shared Hit Blocks"] + scan["Shared Read Blocks"] < table_pages / 20


def _upload_table_scan(plan: dict) -> dict | None:
    if plan.get("Relation Name") == "collector_response_uploads":
        return plan
    for child in plan.get("Plans", []):
        if (found := _upload_table_scan(child)) is not None:
            return found
    return None


def test_cleanup_batch_flushes_its_removals_together(database_url: str) -> None:
    # 7 October 2026: each removal waited for its own filesystem commit, about
    # 64 files in 7 s, so deleting archived copies fell behind the Reset.
    with upload_database(database_url) as connection_info:
        _archive_instance(connection_info)
        hashes = [_hash(f"flush-{index}") for index in range(32)]
        with psycopg.connect(connection_info) as connection:
            connection.execute(
                """
                INSERT INTO collector_response_uploads (
                    response_hash, saved_spool_key, byte_size, state,
                    saved_archive_reference, archive_instance_id, completed_at
                )
                SELECT hash, 'sha256/' || hash, 1, 'complete',
                       's3://evidence/' || hash, 'fixture-instance', %s
                FROM unnest(%s::text[]) AS hash
                """,
                (NOW, hashes),
            )
        database = CollectorDatabase(connection_info)

        def slow_flush(_response_hash: str) -> bool:
            time.sleep(0.2)
            return True

        started = time.monotonic()
        try:
            assert database.delete_spool_if_deletable(hashes, slow_flush) == 32
            assert database.deletable_hashes(limit=100) == []
        finally:
            database.close()

    assert time.monotonic() - started < 2
