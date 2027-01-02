from __future__ import annotations

import threading
import time
from dataclasses import replace
from datetime import UTC, datetime

import psycopg
import pytest
from claim_jobs_postgres_support import (
    ANALYTICS_RULE_VERSION,
    CURRENT_ANALYTICS_INPUT,
    PARSER_VERSION,
    _insert_job,
    _insert_observation,
    _processor,
)
from domain_test_support import domain_database, store_observation

from clashlens import background_pacing, claimed_jobs, db, reconciliation_db
from clashlens.db import (
    Database,
    LeaseLost,
)
from clashlens.job_contracts import POPULATION_BUILD_WORK_TYPES, RESPONSE_WORK_TYPES
from clashlens.worker import (
    DERIVED_WITHOUT_BUILDS,
    ObservationProcessor,
    ProcessResult,
)


def test_expired_refund_cannot_change_a_job_another_worker_took(
    database_url: str,
) -> None:
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info) as connection:
            job_id = _insert_job(
                connection,
                work_type="build_analytics",
                deduplication_key="expired-refund-fence",
                input_json=CURRENT_ANALYTICS_INPUT,
                max_attempts=3,
            )
        database = Database(connection_info)
        try:
            expired = database.claim_job(owner="expired-worker", job_id=job_id)
            assert expired is not None
            database.expire_lease(job_id)
            assert database.claim_job(owner="next-worker", job_id=job_id)
            with pytest.raises(LeaseLost), database.connection() as connection, connection.transaction():
                claimed_jobs.refund_claim_attempt(connection, expired)
            database.expire_lease(job_id)
            assert database.maintain_queue(max_jobs=1) == 1
            with pytest.raises(LeaseLost), database.connection() as connection, connection.transaction():
                claimed_jobs.refund_claim_attempt(connection, expired)
            assert (
                database.scalar(
                    "SELECT attempt_count FROM python_processing_jobs WHERE id = %s",
                    (job_id,),
                )
                == 2
            )
        finally:
            database.close()


def test_queue_health_reports_an_empty_active_queue(
    database_url: str,
) -> None:
    with domain_database(database_url) as connection_info:
        database = Database(connection_info)
        try:
            assert database.queue_health() == {
                "pending": 0,
                "waiting_retry": 0,
                "waiting_dependency": 0,
                "leased": 0,
                "failed": 0,
                "failed_count_capped": False,
                "oldest_due_seconds": None,
                "overdue": 0,
                "scheduled_later": 0,
                "kinds": {},
            }
        finally:
            database.close()


def test_queue_health_counts_overdue_and_scheduled_later_work_apart(
    database_url: str,
) -> None:
    # 7 Oct 2026: 21,887 recalculations due over the next day read as backlog.
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info) as connection:
            for key, due_at in (
                ("late", "2026-08-01T00:00:00Z"),
                ("tomorrow", "2999-01-01T00:00:00Z"),
                ("next-day", "2999-01-02T00:00:00Z"),
            ):
                _insert_job(
                    connection,
                    work_type="process_observation",
                    deduplication_key=key,
                    input_json={},
                    observation_id=_insert_observation(connection, occurrence_key=key),
                    due_at=due_at,
                    max_attempts=3,
                )
        database = Database(connection_info)
        try:
            health = database.queue_health()
        finally:
            database.close()
    assert (health["pending"], health["overdue"], health["scheduled_later"]) == (3, 1, 2)
    assert health["oldest_due_seconds"] > 0


def test_queue_health_reads_scheduled_work_only_once(database_url: str) -> None:
    scheduled = 5000
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info, autocommit=True) as connection:
            connection.execute(
                """
                INSERT INTO python_processing_jobs (
                    work_type, deduplication_key, input_json, status, due_at,
                    parser_version, processing_version, domain_rule_version,
                    analytics_rule_version
                )
                SELECT 'reconcile_ranked_day', 'scheduled:' || i,
                       '{"player_id": 1, "ranked_day_start": "2026-08-01T05:00:00Z"}',
                       (ARRAY['pending', 'waiting_retry', 'waiting_dependency'])[1 + i %% 3],
                       clock_timestamp()
                           + CASE WHEN i <= 3 THEN -1 ELSE 1 END * interval '1 day',
                       'supercell-source-parser-v1', 'clashlens-domain-processing-v1',
                       'clashlens-domain-rules-v1', 'legend-analytics-v1'
                FROM generate_series(1, %s + 3) AS i
                """,
                (scheduled,),
            )
            connection.execute("ANALYZE python_processing_jobs")

            def rows_read() -> int:
                return connection.execute(
                    """
                    SELECT (SELECT seq_tup_read FROM pg_stat_user_tables
                            WHERE relname = 'python_processing_jobs')
                         + (SELECT sum(idx_tup_read) FROM pg_stat_user_indexes
                            WHERE relname = 'python_processing_jobs')
                    """
                ).fetchone()[0]

            database = Database(connection_info, max_size=1)
            try:
                before = rows_read()
                health = database.queue_health()
                database.scalar("SELECT pg_stat_force_next_flush()")
                read = rows_read() - before
            finally:
                database.close()
    assert (health["overdue"], health["scheduled_later"]) == (3, scheduled)
    assert health["kinds"]["results"]["overdue"] == 3
    assert scheduled <= read < scheduled * 1.5


@pytest.mark.parametrize(
    ("endpoint", "parser_version", "claimable"),
    [
        (endpoint, parser_version, claimable)
        for endpoint in ("profile", "battle_log", "global_player_rankings")
        for parser_version, claimable in (
            ("supercell-source-parser-v1", True),
            ("supercell-source-parser-v2", True),
            ("supercell-source-parser-v99", False),
            # The corrected battle parser reads battle logs only.
            ("supercell-battle-parser-v3", endpoint == "battle_log"),
        )
    ],
)
def test_claim_job_applies_each_endpoint_parser_contract(
    database_url: str,
    archive_server,
    endpoint: str,
    parser_version: str,
    claimable: bool,
) -> None:
    with domain_database(database_url) as connection_info:
        _observation_id, job_id = store_observation(
            connection_info,
            archive_server,
            occurrence_key=f"claim-contract:{endpoint}:{parser_version}",
            endpoint=endpoint,
            body=b"{}",
            observed_at=datetime(2026, 8, 3, 19, 35, 1, tzinfo=UTC),
            normalized_tag=None if endpoint == "global_player_rankings" else "#2PP",
            parser_version=parser_version,
        )
        database = Database(connection_info)
        try:
            claim = database.claim_job(owner="source-contract-test", job_id=job_id)

            assert (claim is not None) is claimable
            if claim is not None:
                assert claim.endpoint == endpoint
                assert claim.parser_version == parser_version
                # Older worker images claim classes 1-6 only.
                assert (
                    database.scalar(
                        "SELECT claim_compatibility_version"
                        " FROM python_processing_jobs WHERE id = %s",
                        (job_id,),
                    )
                    == 7
                ) is (parser_version == "supercell-battle-parser-v3")
            else:
                assert (
                    database.scalar(
                        "SELECT status FROM python_processing_jobs WHERE id = %s",
                        (job_id,),
                    )
                    == "pending"
                )
        finally:
            database.close()


def test_replay_observation_claim_carries_source_metadata_and_processes(
    database_url: str, archive_server
) -> None:
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info) as connection:
            observation_id = _insert_observation(
                connection, occurrence_key="replay-source-observation"
            )
            connection.execute(
                """
                INSERT INTO archive_catalogue (
                    response_hash, archive_reference, byte_size, archive_instance_id
                ) VALUES (%s, %s, 0, 'fixture-instance')
                ON CONFLICT (response_hash, archive_reference) DO NOTHING
                """,
                (archive_server[2], archive_server[1]),
            )
            connection.execute(
                """
                UPDATE collector_observations
                SET response_hash = %s, archive_reference = %s,
                    archive_catalogue_hash = %s
                WHERE id = %s
                """,
                (
                    archive_server[2],
                    archive_server[1],
                    archive_server[2],
                    observation_id,
                ),
            )
            connection.commit()
            job_id = _insert_job(
                connection,
                work_type="replay_observation",
                deduplication_key="replay:source-observation:v1",
                input_json={"replay_request_id": 1},
                replay_observation_id=observation_id,
            )

        database = Database(connection_info)
        try:
            claim = database.claim_job(owner="replay-claim-test", lease_seconds=30)
            assert claim is not None
            assert claim.job_id == job_id
            assert claim.work_type == "replay_observation"
            assert claim.observation_id == observation_id
            assert claim.normalized_tag == "#2PP"
            assert claim.endpoint == "profile"
            assert claim.endpoint_version == "profile-v1"
            assert claim.schema_version == "profile-schema-v1"
            assert claim.response_hash == archive_server[2]
            assert claim.archive_reference == archive_server[1]
            assert claim.observed_at is not None
            assert claim.parser_version == PARSER_VERSION

            # Release the inspected claim so the processor can pick the same
            # job back up through its public claim path.
            database.expire_lease(job_id)
            result = _processor(database, archive_server).process_job(
                job_id, owner="replay-claim-test"
            )
            assert result is not None
            assert result.outcome == "processed"
            assert (
                database.scalar(
                    "SELECT status FROM python_processing_jobs WHERE id = %s",
                    (job_id,),
                )
                == "complete"
            )
            assert database.scalar("SELECT count(*) FROM player_profile_versions") == 1
        finally:
            database.close()


def test_unsupported_work_types_stay_pending_and_are_not_claimed(
    database_url: str,
) -> None:
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info) as connection:
            # Unknown future work types cannot be inserted under the v2 check
            # constraints; drop them in this isolated schema so the claim
            # filter can be proven to ignore such rows.
            connection.execute(
                "ALTER TABLE python_processing_jobs "
                "DROP CONSTRAINT IF EXISTS python_processing_jobs_work_type_v2_check"
            )
            connection.execute(
                "ALTER TABLE python_processing_jobs "
                "DROP CONSTRAINT IF EXISTS python_processing_jobs_input_v2_check"
            )
            connection.execute(
                "ALTER TABLE python_processing_jobs "
                "DROP CONSTRAINT IF EXISTS python_processing_jobs_input_v5_check"
            )
            export_job_id = _insert_job(
                connection,
                work_type="build_export",
                deduplication_key="export:unsupported",
                input_json={"export_request_id": 7},
            )
            unknown_job_id = _insert_job(
                connection,
                work_type="future_work_type",
                deduplication_key="future:unsupported",
                input_json={},
            )
            observation_id = _insert_observation(
                connection, occurrence_key="supported-behind-unsupported"
            )
            supported_job_id = _insert_job(
                connection,
                work_type="replay_observation",
                deduplication_key="replay:supported-behind-unsupported",
                input_json={"replay_request_id": 2},
                replay_observation_id=observation_id,
            )
            connection.commit()

        database = Database(connection_info)
        try:
            claim = database.claim_job(owner="unsupported-filter-test")
            assert claim is not None
            assert claim.job_id == supported_job_id
            for job_id in (export_job_id, unknown_job_id):
                assert (
                    database.scalar(
                        "SELECT status FROM python_processing_jobs WHERE id = %s",
                        (job_id,),
                    )
                    == "pending"
                )
        finally:
            database.close()


def test_direct_job_id_claim_is_subject_to_the_supported_contract_filter(
    database_url: str,
) -> None:
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info) as connection:
            export_job_id = _insert_job(
                connection,
                work_type="build_export",
                deduplication_key="export:direct",
                input_json={"export_request_id": 9},
            )
            observation_id = _insert_observation(
                connection, occurrence_key="direct-supported"
            )
            supported_job_id = _insert_job(
                connection,
                work_type="replay_observation",
                deduplication_key="replay:direct",
                input_json={"replay_request_id": 3},
                replay_observation_id=observation_id,
            )
            connection.commit()

        database = Database(connection_info)
        try:
            denied = database.claim_job(
                owner="direct-unsupported", job_id=export_job_id
            )
            assert denied is None
            assert (
                database.scalar(
                    "SELECT status FROM python_processing_jobs WHERE id = %s",
                    (export_job_id,),
                )
                == "pending"
            )
            allowed = database.claim_job(
                owner="direct-supported", job_id=supported_job_id
            )
            assert allowed is not None
            assert allowed.job_id == supported_job_id
        finally:
            database.close()


@pytest.mark.parametrize(
    ("column", "replacement"),
    [
        ("processing_version", "processing-v99"),
        ("domain_rule_version", "domain-rules-v99"),
        ("parser_version", "supercell-source-parser-v99"),
    ],
)
def test_claim_skips_observation_jobs_with_unsupported_versions(
    database_url: str,
    column: str,
    replacement: str,
) -> None:
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info) as connection:
            observation_id = _insert_observation(
                connection, occurrence_key=f"unsupported-{column}"
            )
            job_id = _insert_job(
                connection,
                work_type="process_observation",
                deduplication_key=f"unsupported:{column}",
                input_json={},
                observation_id=observation_id,
            )
            connection.execute(
                f"UPDATE python_processing_jobs SET {column} = %s WHERE id = %s",
                (replacement, job_id),
            )
            connection.commit()

        database = Database(connection_info)
        try:
            claim = database.claim_job(owner="unsupported-version-test")
            assert claim is None
            assert (
                database.scalar(
                    "SELECT status FROM python_processing_jobs WHERE id = %s",
                    (job_id,),
                )
                == "pending"
            )
        finally:
            database.close()


def test_claim_skips_analytics_build_with_unsupported_analytics_rule_version(
    database_url: str,
) -> None:
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info) as connection:
            job_id = _insert_job(
                connection,
                work_type="build_analytics",
                deduplication_key="analytics:unsupported-version",
                input_json=CURRENT_ANALYTICS_INPUT,
                analytics_rule_version="analytics-v99",
            )
            connection.commit()

        database = Database(connection_info)
        try:
            claim = database.claim_job(owner="unsupported-analytics-test")
            assert claim is None
            assert (
                database.scalar(
                    "SELECT status FROM python_processing_jobs WHERE id = %s",
                    (job_id,),
                )
                == "pending"
            )
        finally:
            database.close()


def test_claim_skips_reconciliation_with_unsupported_analytics_rule_version(
    database_url: str,
) -> None:
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info) as connection:
            _insert_observation(
                connection, occurrence_key="reconcile-unsupported-analytics"
            )
            player_id = connection.execute(
                "SELECT id FROM players WHERE normalized_tag = '#2PP'"
            ).fetchone()[0]
            job_id = _insert_job(
                connection,
                work_type="reconcile_ranked_day",
                deduplication_key="reconcile:unsupported-analytics",
                input_json={
                    "player_id": player_id,
                    "ranked_day_start": "2026-08-03T05:00:00Z",
                },
                analytics_rule_version="analytics-v99",
                due_at="2026-08-03T19:35:01+00:00",
            )
            connection.commit()

        database = Database(connection_info)
        try:
            claim = database.claim_job(owner="unsupported-reconcile-test")
            assert claim is None
            assert (
                database.scalar(
                    "SELECT status FROM python_processing_jobs WHERE id = %s",
                    (job_id,),
                )
                == "pending"
            )
        finally:
            database.close()


def test_repair_outlasting_its_lease_completes_on_its_first_attempt(
    database_url: str, monkeypatch
) -> None:
    # On 2026-10-02 a repair ran for minutes with a 60 s lease. It was rolled
    # back at completion, retried from scratch and failed after three tries.
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info) as connection:
            _insert_observation(connection, occurrence_key="long-repair-source")
            player_id = connection.execute(
                "SELECT id FROM players WHERE normalized_tag = '#2PP'"
            ).fetchone()[0]
            job_id = _insert_job(
                connection,
                work_type="reconcile_ranked_day",
                deduplication_key="reconcile:long-repair",
                input_json={
                    "player_id": player_id,
                    "ranked_day_start": "2026-08-03T05:00:00Z",
                },
                due_at="2026-08-03T19:35:01+00:00",
                max_attempts=3,
            )

        database = Database(connection_info)
        try:
            taken_while_running: list[object] = []

            def slow_rebuild(*_args, **_kwargs) -> None:
                time.sleep(1.5)
                taken_while_running.append(database.maintain_queue(max_jobs=10))
                taken_while_running.append(
                    database.claim_job(owner="other-lane", job_id=job_id)
                )

            monkeypatch.setattr(
                reconciliation_db, "recalculate_ranked_day", slow_rebuild
            )
            result = ObservationProcessor(database, archive=object()).process_job(
                job_id, owner="slow-repair", lease_seconds=1
            )

            assert taken_while_running == [0, None]
            assert result == ProcessResult(job_id, "processed")
            assert (
                database.scalar(
                    "SELECT status || ':' || attempt_count FROM python_processing_jobs "
                    "WHERE id = %s",
                    (job_id,),
                )
                == "complete:1"
            )
        finally:
            database.close()


def test_stuck_repair_is_cancelled_and_retried_without_using_its_last_attempt(
    database_url: str, monkeypatch
) -> None:
    # The 2026-10-03 audit held a lock a repair needed: the repair waited
    # forever, kept its job row locked, and looked healthy the whole time.
    # Its short lock wait limit now gives up instead.
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info) as connection:
            _insert_observation(connection, occurrence_key="stuck-repair-source")
            player_id = connection.execute(
                "SELECT id FROM players WHERE normalized_tag = '#2PP'"
            ).fetchone()[0]
            job_id = _insert_job(
                connection,
                work_type="reconcile_ranked_day",
                deduplication_key="reconcile:stuck-repair",
                input_json={
                    "player_id": player_id,
                    "ranked_day_start": "2026-08-03T05:00:00Z",
                },
                due_at="2026-08-03T19:35:01+00:00",
                max_attempts=1,
            )

        def stuck_rebuild(_database, connection, **_kwargs) -> None:
            connection.execute(
                "UPDATE players SET active = true WHERE id = %s", (player_id,)
            )
            connection.execute("SELECT pg_advisory_xact_lock(4242)")

        monkeypatch.setattr(reconciliation_db, "recalculate_ranked_day", stuck_rebuild)
        database = Database(connection_info, statement_timeout_seconds=1)
        results: list[ProcessResult | None] = []
        try:
            with psycopg.connect(connection_info, autocommit=True) as holder:
                holder.execute("SELECT pg_advisory_lock(4242)")
                lane = threading.Thread(
                    target=lambda: results.append(
                        ObservationProcessor(database, archive=object()).process_job(
                            job_id, owner="stuck-repair", lease_seconds=1
                        )
                    ),
                    daemon=True,
                )
                lane.start()
                lane.join(timeout=15)
                stuck = lane.is_alive()
            lane.join(timeout=15)

            assert not stuck, "the stuck repair was never cancelled"
            assert results == [ProcessResult(job_id, "retrying", "database_lock_busy")]
            # Its partial work was rolled back and its only attempt is unused.
            assert (
                database.scalar(
                    "SELECT active FROM players WHERE id = %s", (player_id,)
                )
                is False
            )
            # It hands its lease back to wait out a back-off, and its only
            # attempt still runs it once that ends.
            with psycopg.connect(connection_info) as connection:
                assert connection.execute(
                    "UPDATE python_processing_jobs SET due_at = now() WHERE id = %s"
                    " AND status = 'waiting_dependency' AND lease_owner IS NULL"
                    " RETURNING attempt_count", (job_id,)).fetchone() == (1,)
            assert database.claim_job(owner="retry", job_id=job_id) is not None
        finally:
            database.close()


def test_reconcile_snapshot_and_analytics_jobs_with_current_versions_are_claimable(
    database_url: str,
) -> None:
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info) as connection:
            _insert_observation(connection, occurrence_key="claim-build-source")
            player_id = connection.execute(
                "SELECT id FROM players WHERE normalized_tag = '#2PP'"
            ).fetchone()[0]
            _insert_job(
                connection,
                work_type="reconcile_ranked_day",
                deduplication_key="reconcile:claimable",
                input_json={
                    "player_id": player_id,
                    "ranked_day_start": "2026-08-03T05:00:00Z",
                },
                due_at="2026-08-03T19:35:01+00:00",
            )
            _insert_job(
                connection,
                work_type="build_snapshot",
                deduplication_key="snapshot:claimable",
                input_json={
                    "boundary_at": "2026-08-03T05:00:00Z",
                    "generation": 1,
                    "manifest_id": 1,
                    "manifest_digest": "a" * 64,
                },
                due_at="2026-08-03T19:35:02+00:00",
            )
            _insert_job(
                connection,
                work_type="build_analytics",
                deduplication_key="analytics:claimable",
                input_json=CURRENT_ANALYTICS_INPUT,
                due_at="2026-08-03T19:35:03+00:00",
            )
            connection.commit()

        database = Database(connection_info)
        try:
            first = database.claim_job(owner="claim-reconcile")
            assert first is not None and first.work_type == "reconcile_ranked_day"
            second = database.claim_job(owner="claim-snapshot")
            assert second is not None and second.work_type == "build_snapshot"
            # One population build at a time: the next waits for this one.
            assert database.claim_job(owner="claim-analytics") is None
            assert database.release_claims([second]) == 1
            third = database.claim_job(
                owner="claim-analytics", work_types=("build_analytics",)
            )
            assert third is not None and third.work_type == "build_analytics"
        finally:
            database.close()


def test_legacy_analytics_job_with_relabeled_version_but_legacy_input_stays_pending(
    database_url: str,
) -> None:
    # The migration relabels legacy analytics jobs to the current analytics
    # rule version but leaves their legacy input_json shape untouched. Such
    # jobs must stay pending and unclaimed; only complete current-shape input
    # is claimable by this image.
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info) as connection:
            selection_legacy_job_id = _insert_job(
                connection,
                work_type="build_analytics",
                deduplication_key="analytics:legacy-selection",
                input_json={
                    "selection": {"ranked_day_version_id": 1},
                    "generation": 1,
                    "manifest_id": 1,
                    "manifest_digest": "a" * 64,
                },
                analytics_rule_version=ANALYTICS_RULE_VERSION,
                due_at="2026-08-03T19:35:01+00:00",
            )
            v1_legacy_job_id = _insert_job(
                connection,
                work_type="build_analytics",
                deduplication_key="analytics:legacy-v1",
                input_json={
                    "snapshot_id": 1,
                    "generation": 1,
                    "manifest_id": 1,
                    "manifest_digest": "a" * 64,
                },
                analytics_rule_version=ANALYTICS_RULE_VERSION,
                due_at="2026-08-03T19:35:02+00:00",
            )
            current_job_id = _insert_job(
                connection,
                work_type="build_analytics",
                deduplication_key="analytics:current-shape",
                input_json=CURRENT_ANALYTICS_INPUT,
                analytics_rule_version=ANALYTICS_RULE_VERSION,
                due_at="2026-08-03T19:35:03+00:00",
            )
            connection.commit()

        database = Database(connection_info)
        try:
            claim = database.claim_job(owner="legacy-analytics-test")
            assert claim is not None
            assert claim.job_id == current_job_id
            for job_id in (selection_legacy_job_id, v1_legacy_job_id):
                assert (
                    database.scalar(
                        "SELECT status FROM python_processing_jobs WHERE id = %s",
                        (job_id,),
                    )
                    == "pending"
                )
        finally:
            database.close()


def test_explicit_live_class_outranks_aged_army_backfill(
    database_url: str,
) -> None:
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info) as connection:
            backfill_job_id = _insert_job(
                connection,
                work_type="redecode_army",
                deduplication_key="historical-army-backfill",
                input_json={"battle_ids": [1]},
                priority=25,
                analytics_rule_version="army-analytics-v2",
            )
            connection.execute(
                "UPDATE python_processing_jobs "
                "SET created_at = clock_timestamp() - interval '2 hours' "
                "WHERE id = %s",
                (backfill_job_id,),
            )
            live_observation_id = _insert_observation(
                connection, occurrence_key="live-before-army-backfill"
            )
            live_job_id = _insert_job(
                connection,
                work_type="process_observation",
                deduplication_key="live-before-army-backfill",
                input_json={},
                observation_id=live_observation_id,
                priority=100,
            )
            connection.commit()

        database = Database(connection_info)
        try:
            live_claim = database.claim_job(owner="live-before-backfill")
            assert live_claim is not None and live_claim.job_id == live_job_id
            assert (
                database.scalar(
                    "SELECT status FROM python_processing_jobs WHERE id = %s",
                    (backfill_job_id,),
                )
                == "pending"
            )
        finally:
            database.close()


def test_low_priority_job_eventually_outranks_a_fresh_high_priority_job(
    database_url: str,
) -> None:
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info) as connection:
            old_observation_id = _insert_observation(
                connection, occurrence_key="priority-old"
            )
            fresh_observation_id = _insert_observation(
                connection, occurrence_key="priority-fresh"
            )
            old_job_id = _insert_job(
                connection,
                work_type="process_observation",
                deduplication_key="priority:old",
                input_json={},
                observation_id=old_observation_id,
                priority=100,
                due_at="2026-08-03T19:35:01+00:00",
            )
            fresh_job_id = _insert_job(
                connection,
                work_type="process_observation",
                deduplication_key="priority:fresh",
                input_json={},
                observation_id=fresh_observation_id,
                priority=300,
            )
            connection.execute(
                "UPDATE python_processing_jobs "
                "SET created_at = clock_timestamp() - interval '2 hours' "
                "WHERE id = %s",
                (old_job_id,),
            )
            connection.commit()

        database = Database(connection_info)
        try:
            # An old low-priority job outranks a fresh high-priority job.
            first = database.claim_job(owner="priority-old-first")
            assert first is not None
            assert first.job_id == old_job_id
            # A fresh high-priority job still outranks any remaining fresh job.
            second = database.claim_job(owner="priority-fresh-second")
            assert second is not None
            assert second.job_id == fresh_job_id
        finally:
            database.close()


def test_claim_order_tie_breaks_by_due_at_then_id(database_url: str) -> None:
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info) as connection:
            observation_ids = [
                _insert_observation(connection, occurrence_key=f"tie-{label}")
                for label in ("a", "b", "c")
            ]
            later_due = "2026-08-03T19:35:02+00:00"
            earlier_due = "2026-08-03T19:35:01+00:00"
            job_ids = [
                _insert_job(
                    connection,
                    work_type="process_observation",
                    deduplication_key=f"tie:{label}",
                    input_json={},
                    observation_id=observation_id,
                    due_at=due_at,
                )
                for label, observation_id, due_at in (
                    ("a", observation_ids[0], earlier_due),
                    ("b", observation_ids[1], later_due),
                    ("c", observation_ids[2], later_due),
                )
            ]
            # Equal creation time so the priority + age score ties.
            connection.execute(
                "UPDATE python_processing_jobs "
                "SET created_at = clock_timestamp() "
                "WHERE id = ANY(%s::bigint[])",
                (job_ids,),
            )
            connection.commit()

        database = Database(connection_info)
        try:
            first = database.claim_job(owner="tie-one")
            assert first is not None and first.job_id == job_ids[0]
            second = database.claim_job(owner="tie-two")
            assert second is not None and second.job_id == job_ids[1]
            third = database.claim_job(owner="tie-three")
            assert third is not None and third.job_id == job_ids[2]
        finally:
            database.close()


def test_claim_does_not_sweep_expired_unsupported_lease_but_maintenance_does(
    database_url: str,
) -> None:
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info) as connection:
            export_job_id = _insert_job(
                connection,
                work_type="build_export",
                deduplication_key="export:expired-lease",
                input_json={"export_request_id": 11},
                max_attempts=2,
            )
            connection.execute(
                """
                UPDATE python_processing_jobs
                SET status = 'leased', lease_owner = 'retired-worker',
                    lease_token = 'retired-token',
                    lease_expires_at = clock_timestamp() - interval '1 minute',
                    attempt_count = 2, updated_at = clock_timestamp()
                WHERE id = %s
                """,
                (export_job_id,),
            )
            connection.execute(
                """
                INSERT INTO python_processing_attempts (
                    job_id, attempt_number, lease_owner, lease_token,
                    started_at, lease_expires_at, state
                ) VALUES (
                    %s, 1, 'retired-worker', 'retired-token',
                    clock_timestamp() - interval '2 minutes',
                    clock_timestamp() - interval '1 minute', 'running'
                )
                """,
                (export_job_id,),
            )
            observation_id = _insert_observation(
                connection, occurrence_key="cleanup-supported"
            )
            supported_job_id = _insert_job(
                connection,
                work_type="replay_observation",
                deduplication_key="replay:cleanup",
                input_json={"replay_request_id": 4},
                replay_observation_id=observation_id,
            )
            connection.commit()

        database = Database(connection_info)
        try:
            claim = database.claim_job(owner="cleanup-test")
            assert claim is not None
            assert claim.job_id == supported_job_id
            assert (
                database.scalar(
                    "SELECT status FROM python_processing_jobs WHERE id = %s",
                    (export_job_id,),
                )
                == "leased"
            )
            assert database.maintain_queue(max_jobs=100) == 1
            assert (
                database.scalar(
                    "SELECT status FROM python_processing_jobs WHERE id = %s",
                    (export_job_id,),
                )
                == "pending"
            )
            assert (
                database.scalar(
                    "SELECT failure_category FROM python_processing_jobs WHERE id = %s",
                    (export_job_id,),
                )
                is None
            )
            assert (
                database.scalar(
                    "SELECT lease_owner FROM python_processing_jobs WHERE id = %s",
                    (export_job_id,),
                )
                is None
            )
            assert (
                database.scalar(
                    "SELECT state FROM python_processing_attempts WHERE job_id = %s",
                    (export_job_id,),
                )
                == "stale"
            )
        finally:
            database.close()


def test_limited_claims_never_take_or_skip_past_other_work(database_url: str) -> None:
    # Older responses in every claimable state sit ahead of one daily job.
    # A derived-only claim takes the daily job and leaves every response
    # untouched; a response-only claim then reaches each of them.
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info) as connection:
            response_ids = []
            for state, priority in (
                ("pending", 100),
                ("pending", 60),
                ("waiting_retry", 100),
                ("waiting_dependency", 100),
                ("leased", 100),
            ):
                key = f"limited:{state}:{priority}"
                response_ids.append(
                    _insert_job(
                        connection,
                        work_type="process_observation",
                        deduplication_key=key,
                        input_json={},
                        observation_id=_insert_observation(
                            connection, occurrence_key=key
                        ),
                        priority=priority,
                        due_at="2026-08-01T00:00:00Z",
                        max_attempts=3,
                    )
                )
                connection.execute(
                    """
                    UPDATE python_processing_jobs
                    SET status = %s, attempt_count = 1,
                        lease_owner = CASE WHEN %s = 'leased' THEN 'gone' END,
                        lease_token = CASE WHEN %s = 'leased' THEN 'gone' END,
                        lease_expires_at = CASE WHEN %s = 'leased'
                            THEN clock_timestamp() - interval '1 minute' END
                    WHERE id = %s
                    """,
                    (state, state, state, state, response_ids[-1]),
                )
            player_id = connection.execute(
                "SELECT id FROM players WHERE normalized_tag = '#2PP'"
            ).fetchone()[0]
            daily_id = _insert_job(
                connection,
                work_type="reconcile_ranked_day",
                deduplication_key="limited:daily",
                input_json={
                    "player_id": player_id,
                    "ranked_day_start": "2026-08-03T05:00:00Z",
                },
                due_at="2026-08-03T19:35:01+00:00",
            )
            connection.commit()

        database = Database(connection_info)
        try:
            derived = database.claim_job(
                owner="derived-lane", work_types=DERIVED_WITHOUT_BUILDS
            )
            assert derived is not None and derived.job_id == daily_id
            assert (
                database.claim_job(
                    owner="build-lane", work_types=POPULATION_BUILD_WORK_TYPES
                )
                is None
            )
            assert (
                database.claim_job(
                    owner="build-lane",
                    job_id=response_ids[0],
                    work_types=POPULATION_BUILD_WORK_TYPES,
                )
                is None
            )
            assert database.scalar(
                """
                SELECT count(*) FROM python_processing_jobs AS job
                WHERE job.id = ANY(%s) AND (job.attempt_count <> 1
                   OR EXISTS (SELECT 1 FROM python_processing_attempts AS attempt
                              WHERE attempt.job_id = job.id))
                """,
                (response_ids,),
            ) == 0
            claimed = {
                claim.job_id
                for claim in (
                    database.claim_job(
                        owner="response-lane", work_types=RESPONSE_WORK_TYPES
                    )
                    for _ in response_ids
                )
                if claim is not None
            }
            assert claimed == set(response_ids)
        finally:
            database.close()


def test_a_claim_with_nothing_due_never_waits_behind_another_claim(
    database_url: str, monkeypatch
) -> None:
    """Every idle lane claims once a second. Each used to queue for the
    background permit the claims finding work hold."""
    monkeypatch.setattr(background_pacing, "PERMIT_WAIT", "20s")
    with _production_database(database_url) as connection_info:
        database = Database(connection_info)
        try:
            with psycopg.connect(connection_info) as other:
                other.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                    (background_pacing.BACKGROUND_PERMIT_KEY,),
                )
                started_at = time.monotonic()
                assert database.claim_job(owner="idle") is None
                assert time.monotonic() - started_at < 10
        finally:
            database.close()


def test_a_claim_finds_due_work_of_every_priority_and_state(database_url: str) -> None:
    """The question an idle lane asks first never misses work a claim takes."""
    with _production_database(database_url) as connection_info:
        with psycopg.connect(connection_info, autocommit=True) as connection:
            database = Database(connection_info)
            try:
                for priority in (10, 25, 26, 100, 200, 300, 350):
                    for state in ("pending", "waiting_retry", "waiting_dependency", "leased"):
                        key = f"every:{state}:{priority}"
                        job_id = _insert_job(
                            connection,
                            work_type="reconcile_ranked_day",
                            deduplication_key=key,
                            input_json={"player_id": 1, "ranked_day_start": "2026-08-03T05:00:00Z"},
                            priority=priority,
                            due_at="2026-08-01T00:00:00Z",
                            max_attempts=3,
                        )
                        connection.execute(
                            """
                            UPDATE python_processing_jobs
                            SET status = %(state)s, attempt_count = 1,
                                lease_owner = CASE WHEN %(state)s = 'leased' THEN 'gone' END,
                                lease_token = CASE WHEN %(state)s = 'leased' THEN 'gone' END,
                                lease_expires_at = CASE WHEN %(state)s = 'leased'
                                    THEN clock_timestamp() - interval '1 minute' END
                            WHERE id = %(id)s
                            """,
                            {"state": state, "id": job_id},
                        )
                        claim = database.claim_job(owner="lane", work_types=DERIVED_WITHOUT_BUILDS)
                        assert claim is not None and claim.job_id == job_id, key
                        connection.execute(
                            "UPDATE python_processing_jobs SET status = 'complete', lease_owner = NULL,"
                            " lease_token = NULL, lease_expires_at = NULL,"
                            " completed_at = clock_timestamp() WHERE id = %s", (job_id,))
            finally:
                database.close()


def test_claims_of_named_jobs_stop_being_planned_again(database_url: str) -> None:
    """Planning the claim of one named job took 5.4 ms and running it 0.1 ms."""
    with _production_database(database_url) as connection_info:
        with psycopg.connect(connection_info, autocommit=True) as connection:
            job_ids = [
                _insert_job(
                    connection,
                    work_type="reconcile_ranked_day",
                    deduplication_key=f"named:{number}",
                    input_json={"player_id": 1, "ranked_day_start": "2026-08-03T05:00:00Z"},
                )
                for number in range(20)
            ]
            connection.execute("ANALYZE python_processing_jobs")
        database = Database(connection_info, max_size=1)
        try:
            for job_id in job_ids:
                claim = database.claim_job(owner="lane", job_id=job_id)
                assert claim is not None and claim.job_id == job_id
            with database.connection() as connection:
                plans = connection.execute(
                    "SELECT custom_plans, generic_plans, statement FROM pg_prepared_statements"
                    " WHERE statement LIKE '%WITH candidate%'"
                    " OR statement LIKE '%max(attempt_number)%'"
                    " OR statement LIKE '%attempt_count = job.attempt_count%'"
                ).fetchall()
        finally:
            database.close()
    assert len(plans) == 3
    for custom, generic, statement in plans:
        assert custom <= 6 and generic >= 5, (custom, generic, statement[:80])


def test_a_claim_finds_its_work_behind_a_backlog_of_other_kinds(database_url: str) -> None:
    """An idle lane's question reads a bounded number of due jobs, then lets
    the claim itself look past the ones that are not the lane's."""
    with _production_database(database_url) as connection_info:
        with psycopg.connect(connection_info, autocommit=True) as connection:
            for number in range(db._DUE_JOBS_READ + 5):
                _insert_job(
                    connection, work_type="reconcile_ranked_day",
                    deduplication_key=f"ahead:{number}", priority=100,
                    input_json={"player_id": 1, "ranked_day_start": "2026-08-03T05:00:00Z"},
                    due_at="2026-08-01T00:00:00Z",
                )
            behind = _insert_job(
                connection, work_type="reconcile_pass", deduplication_key="behind",
                priority=100, due_at="2026-08-02T00:00:00Z",
                input_json={"slot": "2026-08-02:morning", "after_player_id": 0, "queued": 0,
                            "ranked_day_start": "2026-08-01T05:00:00Z"},
            )
        database = Database(connection_info)
        try:
            claim = database.claim_job(owner="lane", work_types=["reconcile_pass"])
            assert claim is not None and claim.job_id == behind
            assert database.claim_job(owner="lane", work_types=["reconcile_pass"]) is None
        finally:
            database.close()


def test_a_job_lost_after_a_trusted_check_saves_nothing(database_url: str) -> None:
    with _production_database(database_url) as connection_info:
        with psycopg.connect(connection_info, autocommit=True) as connection:
            _insert_job(
                connection, work_type="reconcile_ranked_day", deduplication_key="lost",
                input_json={"player_id": 1, "ranked_day_start": "2026-08-03T05:00:00Z"},
            )
            database = Database(connection_info)
            try:
                claim = database.claim_job(owner="lane", lease_seconds=60)
                connection.execute(
                    "UPDATE python_processing_jobs SET lease_token = 'another-lane'")
                database.renew_claim(claim, lease_seconds=60, trust_recent=True)
                with pytest.raises(LeaseLost):
                    reconciliation_db.complete_reconciliation(database, claim)
                with pytest.raises(LeaseLost):
                    database.renew_claim(claim, lease_seconds=60)
                half_used = replace(claim, held_until_monotonic=time.monotonic() + 29)
                with pytest.raises(LeaseLost):
                    database.renew_claim(half_used, lease_seconds=60, trust_recent=True)
                assert connection.execute(
                    "SELECT count(*) FROM ranked_day_versions").fetchone() == (0,)
            finally:
                database.close()


def test_an_idle_lanes_question_reads_few_jobs_however_many_are_due(database_url: str) -> None:
    """Even with the plan its connection kept from when the queue was empty."""
    due_jobs = 3 * db._DUE_JOBS_READ
    rows_read = (
        "SELECT seq_tup_read + coalesce(idx_tup_fetch, 0) FROM pg_stat_xact_all_tables"
        " WHERE relname = 'python_processing_jobs'"
    )
    with _production_database(database_url) as connection_info:
        database = Database(connection_info, max_size=1)
        try:
            enough_to_keep_a_plan = 10
            for _ in range(enough_to_keep_a_plan):
                assert database.claim_job(owner="idle", work_types=["reconcile_pass"]) is None
            with psycopg.connect(connection_info) as connection:
                for number in range(due_jobs):
                    _insert_job(
                        connection, work_type="reconcile_ranked_day",
                        deduplication_key=f"due:{number}", due_at="2026-08-01T00:00:00Z",
                        input_json={"player_id": 1, "ranked_day_start": "2026-08-03T05:00:00Z"},
                    )
            with database.connection() as connection, connection.transaction():
                before = connection.execute(rows_read).fetchone()[0]
                assert db.execute_long(
                    connection, db._due_statement("python_processing_jobs_worker"),
                    {"kinds": ["reconcile_pass"]},
                ).fetchone()[0]
                assert connection.execute(rows_read).fetchone()[0] - before <= db._DUE_JOBS_READ
        finally:
            database.close()
