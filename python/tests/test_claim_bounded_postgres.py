from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import closing

import psycopg
import pytest
from claim_jobs_postgres_support import (
    _insert_job,
    _insert_observation,
)
from domain_test_support import domain_database

from clashlens import db
from clashlens.db import (
    PYTHON_LIVE_PRIORITY,
    PYTHON_RESET_PRIORITY,
    Database,
    _claim_select_statement,
)
from clashlens.job_contracts import (
    POPULATION_BUILD_WORK_TYPES,
    PYTHON_BACKFILL_PRIORITY,
    RESPONSE_WORK_TYPES,
    supported_job_filter,
)
from clashlens.worker import DERIVED_WITHOUT_BUILDS, MAX_CONCURRENCY

EXECUTION_TIME_PATTERN = re.compile(r"Execution Time: ([0-9.]+) ms")


def _database_text(value: str | bytes) -> str:
    if isinstance(value, bytes):
        return value.decode("ascii")
    return value


@pytest.fixture(scope="module")
def production_depth(database_url: str) -> Iterator[str]:
    """The name of one deep queue's database, for each test to copy."""
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info, autocommit=True) as connection:
            _seed_production_depth(connection)
            database = connection.info.dbname
        yield database


def _seed_production_depth(connection: psycopg.Connection) -> None:
    """Fill an adversarial production-depth queue over 116,460 observations.

    It combines 19,220 supported due jobs with 12,500 old future-schema jobs,
    12,500 older future-due jobs, 12,500 exhausted dependency resumptions at
    retired operator priorities, and 12,500 expired leases. The plan must find
    eligible work through compatibility/due/expiry indexes without scanning or
    sorting any adversarial prefix wholesale.
    """
    connection.execute(
        """
        INSERT INTO players (normalized_tag, active)
        SELECT '#' || lpad(i::text, 8, '0'), true
        FROM generate_series(1, 20000) AS i
        """
    )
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
    connection.execute(
        """
        INSERT INTO archive_catalogue (
            response_hash, archive_reference, byte_size, archive_instance_id
        )
        SELECT lpad(to_hex(i), 64, '0'),
               's3://evidence/seed-' || i, 0, 'fixture-instance'
        FROM generate_series(1, 116460) AS i
        ON CONFLICT (response_hash, archive_reference) DO NOTHING
        """
    )
    connection.execute(
        """
        INSERT INTO collector_observations (
            occurrence_key, player_id, scope, normalized_tag, endpoint,
            request_started_at, response_completed_at, http_status, response_hash,
            archive_reference, archive_catalogue_hash, collector_version,
            key_label, evidence_headers, request_method, request_path,
            request_query, paging_envelope_state, source_adapter_version
        )
        SELECT 'seed-observation:' || i, player.id, 'player', player.normalized_tag,
               'profile',
               clock_timestamp() - interval '1 minute', clock_timestamp(), 200,
               lpad(to_hex(i), 64, '0'), 's3://evidence/seed-' || i,
               lpad(to_hex(i), 64, '0'), 'collector-v1', 'normal-a', '{}',
               'GET', '/v1/players/' || player.id, '', 'not_applicable',
               'player-profile-v1'
        FROM generate_series(1, 116460) AS i
        JOIN players AS player ON player.id = ((i - 1) % 20000) + 1
        """
    )
    connection.execute(
        """
        INSERT INTO python_processing_jobs (
            observation_id, work_type, deduplication_key, input_json, status,
            due_at, priority, created_at, parser_version, processing_version,
            domain_rule_version, analytics_rule_version
        )
        SELECT observation.id, 'process_observation',
               'process-observation:seed:' || i, '{}', 'pending',
               clock_timestamp() - ((i % 30) || ' minutes')::interval, 100,
               clock_timestamp() - ((i % 600) || ' minutes')::interval,
               'supercell-source-parser-v1', 'clashlens-domain-processing-v1',
               'clashlens-domain-rules-v1', 'legend-analytics-v1'
        FROM generate_series(1, 19220) AS i
        JOIN collector_observations AS observation ON observation.id = i
        """
    )
    connection.execute(
        """
        INSERT INTO python_processing_jobs (
            observation_id, work_type, deduplication_key, input_json, status,
            due_at, priority, created_at, parser_version, processing_version,
            domain_rule_version, analytics_rule_version, attempt_count,
            max_attempts
        )
        SELECT observation.id, 'process_observation',
               'process-observation:dependency:' || i, '{}',
               'waiting_dependency', clock_timestamp() - interval '2 hours',
               CASE WHEN i % 2 = 0 THEN 10 ELSE 50 END,
               clock_timestamp() - interval '150 days',
               'supercell-source-parser-v1', 'clashlens-domain-processing-v1',
               'clashlens-domain-rules-v1', 'legend-analytics-v1', 5, 5
        FROM generate_series(56721, 69220) AS i
        JOIN collector_observations AS observation ON observation.id = i
        """
    )
    connection.execute(
        """
        INSERT INTO python_processing_jobs (
            observation_id, work_type, deduplication_key, input_json, status,
            due_at, priority, created_at, parser_version, processing_version,
            domain_rule_version, analytics_rule_version
        )
        SELECT observation.id, 'process_observation',
               'process-observation:seed:' || i, '{}', 'pending',
               clock_timestamp() - interval '1 hour', 100,
               clock_timestamp() - interval '60 days',
               'supercell-source-parser-v1', 'clashlens-domain-processing-v1',
               'clashlens-domain-rules-v1', 'legend-analytics-v1'
        FROM generate_series(19221, 31720) AS i
        JOIN collector_observations AS observation ON observation.id = i
        """
    )
    connection.execute(
        """
        INSERT INTO python_processing_jobs (
            observation_id, work_type, deduplication_key, input_json, status,
            due_at, priority, created_at, parser_version, processing_version,
            domain_rule_version, analytics_rule_version
        )
        SELECT observation.id, 'process_observation',
               'process-observation:seed:' || i, '{}', 'pending',
               clock_timestamp() + interval '1 day', 100,
               clock_timestamp() - interval '90 days',
               'supercell-source-parser-v1', 'clashlens-domain-processing-v1',
               'clashlens-domain-rules-v1', 'legend-analytics-v1'
        FROM generate_series(31721, 44220) AS i
        JOIN collector_observations AS observation ON observation.id = i
        """
    )
    # Model a forward migration that admits a future source schema, then make
    # its existing jobs recalculate the denormalized planner marker. The
    # authoritative worker predicate rejects the schema; migration 0003's
    # trigger must also keep this entire older-due prefix out of the partial
    # claim index.
    connection.execute(
        """
        ALTER TABLE collector_observations
            ALTER COLUMN schema_version DROP EXPRESSION;
        UPDATE collector_observations
        SET schema_version = 'profile-schema-v99'
        WHERE id BETWEEN 19221 AND 31720;
        UPDATE python_processing_jobs
        SET parser_version = parser_version
        WHERE observation_id BETWEEN 19221 AND 31720
        """
    )
    connection.execute(
        """
        INSERT INTO python_processing_jobs (
            observation_id, work_type, deduplication_key, input_json, status,
            due_at, priority, created_at, parser_version, processing_version,
            domain_rule_version, analytics_rule_version, lease_owner,
            lease_token, lease_expires_at, attempt_count, max_attempts
        )
        SELECT observation.id, 'process_observation',
               'process-observation:seed:' || i, '{}', 'leased',
               clock_timestamp() - interval '1 day', 100,
               clock_timestamp() - interval '120 days',
               'supercell-source-parser-v1', 'clashlens-domain-processing-v1',
               'clashlens-domain-rules-v1', 'legend-analytics-v1',
               'retired-worker', 'expired-' || i,
               clock_timestamp() - interval '1 day', 5, 5
        FROM generate_series(44221, 56720) AS i
        JOIN collector_observations AS observation ON observation.id = i
        """
    )
    connection.commit()
    connection.execute("ANALYZE collector_observations")
    connection.execute("ANALYZE python_processing_jobs")
    connection.commit()


def _explain_claim(
    connection: psycopg.Connection, work_types: tuple[str, ...] | None = None
) -> tuple[str, float]:
    """EXPLAIN ANALYZE the exact claim statement and return (plan, millis)."""
    statement, params = _claim_select_statement(
        "python_processing_jobs_worker", work_types=work_types
    )
    plan = connection.execute(
        f"EXPLAIN (ANALYZE, COSTS OFF) {statement}", params
    ).fetchall()
    plan_text = "\n".join(_database_text(row[0]) for row in plan)
    match = EXECUTION_TIME_PATTERN.search(plan_text)
    assert match is not None, f"claim plan has no execution time:\n{plan_text}"
    return plan_text, float(match.group(1))


def _response_job(connection: psycopg.Connection, key: str, **fields) -> int:
    return _insert_job(
        connection,
        work_type="process_observation",
        deduplication_key=key,
        input_json={},
        observation_id=_insert_observation(connection, occurrence_key=key),
        **fields,
    )


def test_claims_take_only_work_due_by_the_database_clock(database_url: str) -> None:
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info) as connection:
            due = _response_job(connection, "clock-due")
            _response_job(connection, "clock-later", due_at="infinity")
            leased = _response_job(connection, "clock-leased")
            connection.execute(
                """
                UPDATE python_processing_jobs
                SET status = 'leased', lease_owner = 'live-lane',
                    lease_token = 'live-token', attempt_count = 1,
                    lease_expires_at = clock_timestamp() + interval '1 hour'
                WHERE id = %s
                """,
                (leased,),
            )
            connection.commit()
        database = Database(connection_info)
        try:
            claimed = [database.claim_job(owner=f"clock-{index}") for index in range(2)]
        finally:
            database.close()
        assert [claim.job_id if claim else None for claim in claimed] == [due, None]


def test_every_parallel_lane_finds_work_while_the_others_claim(
    database_url: str,
) -> None:
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info) as connection:
            jobs = [
                _response_job(connection, f"lanes-{index}")
                for index in range(MAX_CONCURRENCY)
            ]
            connection.commit()
        database = Database(connection_info)
        try:
            with psycopg.connect(connection_info) as others:
                # Every other lane is midway through claiming the oldest jobs.
                others.execute(
                    "SELECT id FROM python_processing_jobs"
                    " WHERE id = ANY(%s) FOR UPDATE",
                    (jobs[:-1],),
                )
                claim = database.claim_job(owner="last-lane")
                others.rollback()
        finally:
            database.close()
        assert claim is not None and claim.job_id == jobs[-1]


def test_claim_plan_at_production_depth_is_bounded(
    database_url: str, production_depth: str
) -> None:
    with domain_database(database_url, template=production_depth) as connection_info:
        with psycopg.connect(connection_info, autocommit=True) as connection:
            # Production queues carry planner statistics (autovacuum analyze);
            # the bounded-plan assertion is meaningful against those.
            connection.execute("ANALYZE python_processing_jobs")
            connection.execute("ANALYZE collector_observations")
            future_contracts = connection.execute(
                """
                SELECT count(*)
                FROM python_processing_jobs AS job
                JOIN collector_observations AS observation
                  ON observation.id = job.observation_id
                WHERE observation.schema_version = 'profile-schema-v99'
                  AND job.claim_compatibility_version = 0
                """
            ).fetchone()[0]
            assert future_contracts == 12500
            plan_text, millis = _explain_claim(connection)
            assert "Seq Scan on python_processing_jobs" not in plan_text, (
                f"claim plan scans the whole queue:\n{plan_text}"
            )
            assert "Seq Scan on collector_observations" not in plan_text, (
                f"claim plan scans all observations:\n{plan_text}"
            )
            assert "Bitmap Heap Scan on python_processing_jobs" not in plan_text, (
                f"claim plan reads an unbounded candidate set:\n{plan_text}"
            )
            assert millis < 100, (
                f"claim took {millis:.1f} ms at production depth, want < 100 ms"
            )

            supported_filter, supported_params = supported_job_filter("job")
            maintenance_plan = connection.execute(
                f"""
                EXPLAIN (ANALYZE, COSTS OFF)
                SELECT job.id, ({supported_filter}) AS supported,
                       job.attempt_count >= job.max_attempts AS exhausted
                FROM python_processing_jobs_worker AS job
                WHERE job.state = 'leased'
                  AND job.lease_expires_at <= clock_timestamp()
                ORDER BY job.lease_expires_at, job.id
                LIMIT 100
                """,
                supported_params,
            ).fetchall()
            maintenance_plan_text = "\n".join(
                _database_text(row[0]) for row in maintenance_plan
            )
            assert "Seq Scan on python_processing_jobs" not in maintenance_plan_text, (
                maintenance_plan_text
            )
            maintenance_match = EXECUTION_TIME_PATTERN.search(maintenance_plan_text)
            assert maintenance_match is not None
            assert float(maintenance_match.group(1)) < 100

        database = Database(connection_info)
        try:
            claim = database.claim_job(owner="plan-depth-worker")
            assert claim is not None, "claim at production depth returned no job"
        finally:
            database.close()


def _insert_daily_jobs(connection: psycopg.Connection, count: int, due: str) -> None:
    connection.execute(
        """
        INSERT INTO python_processing_jobs (
            work_type, deduplication_key, input_json, status, due_at, priority,
            parser_version, processing_version, domain_rule_version,
            analytics_rule_version
        )
        SELECT 'reconcile_ranked_day', 'reconcile:depth:' || %s || ':' || i,
               jsonb_build_object('player_id', ((i - 1) %% 20000) + 1,
                                  'ranked_day_start', '2026-08-03T05:00:00Z'),
               'pending', clock_timestamp() - %s::interval, 100,
               'supercell-source-parser-v1', 'clashlens-domain-processing-v1',
               'clashlens-domain-rules-v1', 'legend-analytics-v1'
        FROM generate_series(1, %s) AS i
        """,
        (due, due, count),
    )
    connection.execute("ANALYZE python_processing_jobs")


def test_claims_of_named_jobs_stop_being_planned_again(
    database_url: str, production_depth: str
) -> None:
    # Small tables hide repeated planning: PostgreSQL can reuse an ordinary
    # array lookup on a few jobs, or on an empty history of attempts.
    with domain_database(database_url, template=production_depth) as info:
        with psycopg.connect(info, autocommit=True) as connection:
            connection.execute(
                """
                INSERT INTO python_processing_attempts (
                    job_id, attempt_number, lease_owner, lease_token,
                    started_at, lease_expires_at, state
                )
                SELECT id, attempt_count, lease_owner, lease_token,
                       lease_expires_at - interval '30 seconds', lease_expires_at, 'running'
                FROM python_processing_jobs WHERE status = 'leased'
                """
            )
            connection.execute("ANALYZE python_processing_attempts")
        with closing(Database(info, max_size=1)) as database:
            job_ids = database.newest_job_plan(limit=20)
            assert len(job_ids) == 20
            for job_id in job_ids:
                claim = database.claim_job(
                    owner="lane", job_id=job_id, work_types=RESPONSE_WORK_TYPES
                )
                assert claim is not None and claim.job_id == job_id
            with database.connection() as connection:
                plans = connection.execute(
                    "SELECT custom_plans, generic_plans, left(ltrim(statement), 80)"
                    " FROM pg_prepared_statements WHERE statement LIKE '%WITH candidate%'"
                    " OR statement LIKE '%max(attempt_number)%'"
                    " OR statement LIKE '%attempt_count = job.attempt_count%'"
                ).fetchall()
    assert len(plans) == 3, plans
    assert all(reused > individual for individual, reused, _ in plans), plans


def test_idle_poll_skips_finished_jobs_at_production_depth(
    database_url: str, production_depth: str
) -> None:
    # A poll after the backlog clears can still get a plan for a busy queue.
    # Its limit cannot stop a table scan when fewer jobs than the limit are due.
    with domain_database(database_url, template=production_depth) as info:
        with psycopg.connect(info, autocommit=True) as connection:
            connection.execute(
                "ALTER TABLE python_processing_jobs SET (autovacuum_enabled = false)"
            )
            _insert_daily_jobs(connection, 8, "1 minute")
            connection.execute(
                """
                UPDATE python_processing_jobs
                SET status = 'complete', completed_at = clock_timestamp(),
                    lease_owner = NULL, lease_token = NULL, lease_expires_at = NULL
                WHERE work_type = 'process_observation' AND due_at <= statement_timestamp()
                """
            )
            params = {"kinds": ["reconcile_pass"]}
            assert connection.execute(db._DUE_WORK, params).fetchone() == (False,)
            for refreshed in (False, True):
                if refreshed:
                    connection.execute("ANALYZE python_processing_jobs")
                plan = connection.execute(
                    f"EXPLAIN (ANALYZE, COSTS OFF) {db._DUE_WORK}", params
                )
                text = "\n".join(_database_text(row[0]) for row in plan)
                assert "Seq Scan on python_processing_jobs" not in text, text


def test_limited_claims_find_their_work_behind_the_other_kind(
    database_url: str, production_depth: str
) -> None:
    # Derived slots must find a daily job behind 19,220 due responses, and
    # response slots a response behind 20,000 older daily jobs, both quickly.
    with domain_database(database_url, template=production_depth) as connection_info:
        with psycopg.connect(connection_info, autocommit=True) as connection:
            _insert_daily_jobs(connection, 8, "0 minutes")
            for work_types in (POPULATION_BUILD_WORK_TYPES, DERIVED_WITHOUT_BUILDS):
                plan_text, millis = _explain_claim(connection, work_types)
                assert "Seq Scan on python_processing_jobs" not in plan_text
                assert millis < 100, (
                    f"derived claim took {millis:.1f} ms behind responses:\n"
                    f"{plan_text}"
                )
            _insert_daily_jobs(connection, 20000, "2 hours")
            plan_text, millis = _explain_claim(connection, RESPONSE_WORK_TYPES)
            assert "Seq Scan on python_processing_jobs" not in plan_text
            assert millis < 100, (
                f"response claim took {millis:.1f} ms behind daily jobs:\n"
                f"{plan_text}"
            )

        database = Database(connection_info)
        try:
            response = database.claim_job(
                owner="depth-response", work_types=RESPONSE_WORK_TYPES
            )
            derived = database.claim_job(
                owner="depth-derived", work_types=DERIVED_WITHOUT_BUILDS
            )
        finally:
            database.close()
        assert response is not None and response.work_type == "process_observation"
        assert derived is not None and derived.work_type == "reconcile_ranked_day"


def test_claim_skips_dead_queue_entries_left_before_vacuum(database_url: str) -> None:
    # Production keeps about a million finished jobs, and every finished job
    # leaves dead queue index entries until vacuum. The claim must look up its
    # few probed ids instead of walking those entries, however many there are.
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info, autocommit=True) as connection:
            connection.execute(
                "ALTER TABLE python_processing_jobs SET (autovacuum_enabled = false)"
            )
            _insert_observation(connection, occurrence_key="dead-entries-anchor")
            connection.execute(
                """
                INSERT INTO archive_catalogue (
                    response_hash, archive_reference, byte_size,
                    archive_instance_id
                )
                SELECT lpad(to_hex(i), 64, '0'), 's3://evidence/dead-' || i, 0,
                       'fixture-instance'
                FROM generate_series(1, 5001) AS i;
                INSERT INTO collector_observations (
                    occurrence_key, player_id, scope, normalized_tag, endpoint,
                    request_started_at, response_completed_at, http_status,
                    response_hash, archive_reference, archive_catalogue_hash,
                    collector_version, key_label, evidence_headers,
                    request_method, request_path, request_query,
                    paging_envelope_state, source_adapter_version
                )
                SELECT 'dead-entries:' || i, player.id, 'player',
                       player.normalized_tag, 'profile',
                       clock_timestamp() - interval '1 minute', clock_timestamp(),
                       200, lpad(to_hex(i), 64, '0'), 's3://evidence/dead-' || i,
                       lpad(to_hex(i), 64, '0'), 'collector-v1', 'normal-a', '{}',
                       'GET', '/v1/players/2PP', '', 'not_applicable',
                       'player-profile-v1'
                FROM generate_series(1, 5001) AS i
                CROSS JOIN players AS player;
                INSERT INTO python_processing_jobs (
                    observation_id, work_type, deduplication_key, input_json,
                    status, due_at, priority, parser_version,
                    processing_version, domain_rule_version,
                    analytics_rule_version
                )
                SELECT observation.id, 'process_observation',
                       'dead-entries:' || observation.id, '{}', 'pending',
                       clock_timestamp() - interval '1 minute', 100,
                       'supercell-source-parser-v1',
                       'clashlens-domain-processing-v1',
                       'clashlens-domain-rules-v1', 'legend-analytics-v1'
                FROM collector_observations AS observation
                WHERE observation.occurrence_key LIKE 'dead-entries:%'
                """
            )
            connection.execute(
                """
                UPDATE python_processing_jobs
                SET status = 'leased', lease_owner = 'finished-worker',
                    lease_token = 'finished-' || id,
                    lease_expires_at = clock_timestamp() - interval '1 second',
                    attempt_count = attempt_count + 1
                """
            )
            connection.execute(
                """
                UPDATE python_processing_jobs
                SET status = 'complete', lease_owner = NULL, lease_token = NULL,
                    lease_expires_at = NULL, completed_at = clock_timestamp()
                """
            )
            connection.execute("ANALYZE python_processing_jobs")
            waiting_id = connection.execute(
                """
                UPDATE python_processing_jobs
                SET status = 'pending', completed_at = NULL
                WHERE id = (SELECT max(id) FROM python_processing_jobs)
                RETURNING id
                """
            ).fetchone()[0]
            plan_text, _millis = _explain_claim(connection)
            assert "Bitmap Heap Scan on python_processing_jobs" not in plan_text, (
                f"claim walks dead queue entries:\n{plan_text}"
            )

        database = Database(connection_info)
        try:
            claim = database.claim_job(owner="dead-entries-worker")
            assert claim is not None and claim.job_id == waiting_id
        finally:
            database.close()


def test_claim_probe_skips_unsupported_head_and_keeps_age_fairness(
    database_url: str,
) -> None:
    # Unsupported jobs older than every supported job must not starve the
    # supported queue: the per-priority probe applies the full supported
    # filter, so the oldest supported job is found behind the unsupported
    # head. That old supported priority-100 job must also outrank a fresh
    # unknown-priority job (unbounded age fairness).
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info) as connection:
            for index in range(300):
                observation_id = _insert_observation(
                    connection, occurrence_key=f"unsupported-head-{index}"
                )
                _insert_job(
                    connection,
                    work_type="process_observation",
                    deduplication_key=f"unsupported-head:{index}",
                    input_json={},
                    observation_id=observation_id,
                    parser_version="supercell-source-parser-v99",
                    priority=100,
                )
            old_supported_id = _insert_job(
                connection,
                work_type="process_observation",
                deduplication_key="supported-behind-head",
                input_json={},
                observation_id=_insert_observation(
                    connection, occurrence_key="supported-behind-head"
                ),
                priority=100,
            )
            _insert_job(
                connection,
                work_type="process_observation",
                deduplication_key="fresh-unknown-priority",
                input_json={},
                observation_id=_insert_observation(
                    connection, occurrence_key="fresh-unknown-priority"
                ),
                priority=250,
            )
            connection.execute(
                """
                UPDATE python_processing_jobs
                SET created_at = clock_timestamp() - interval '2 hours'
                WHERE id = %s
                """,
                (old_supported_id,),
            )
            connection.commit()

        database = Database(connection_info)
        try:
            claim = database.claim_job(owner="starvation-guard")
            assert claim is not None
            assert claim.job_id == old_supported_id, (
                f"claimed job {claim.job_id}, want the old supported job "
                f"{old_supported_id} behind the unsupported head"
            )
        finally:
            database.close()


def test_unknown_priority_jobs_are_claimable(database_url: str) -> None:
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info) as connection:
            aged_unknown_id = _insert_job(
                connection,
                work_type="process_observation",
                deduplication_key="unknown:aged",
                input_json={},
                observation_id=_insert_observation(
                    connection, occurrence_key="unknown-aged"
                ),
                priority=250,
            )
            fresh_known_id = _insert_job(
                connection,
                work_type="process_observation",
                deduplication_key="unknown:fresh-known",
                input_json={},
                observation_id=_insert_observation(
                    connection, occurrence_key="unknown-fresh-known"
                ),
                priority=100,
            )
            connection.execute(
                """
                UPDATE python_processing_jobs
                SET created_at = clock_timestamp() - interval '30 minutes'
                WHERE id = %s
                """,
                (aged_unknown_id,),
            )
            connection.commit()

        database = Database(connection_info)
        try:
            first = database.claim_job(owner="unknown-first")
            assert first is not None and first.job_id == aged_unknown_id, (
                "aged unknown-priority job must outrank a fresh known-priority job"
            )
            second = database.claim_job(owner="unknown-second")
            assert second is not None and second.job_id == fresh_known_id
        finally:
            database.close()


def test_exhausted_dependencies_at_old_priorities_keep_age_fairness(
    database_url: str,
) -> None:
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info) as connection:
            dependency_id = _insert_job(
                connection,
                work_type="process_observation",
                deduplication_key="unknown:exhausted-dependency",
                input_json={},
                observation_id=_insert_observation(
                    connection, occurrence_key="unknown-exhausted-dependency"
                ),
                priority=50,
            )
            connection.execute(
                """
                UPDATE python_processing_jobs
                SET status = 'waiting_dependency', attempt_count = max_attempts,
                    due_at = clock_timestamp() - interval '1 minute',
                    created_at = clock_timestamp() - interval '3 hours'
                WHERE id = %s
                """,
                (dependency_id,),
            )
            second_dependency_id = _insert_job(
                connection,
                work_type="process_observation",
                deduplication_key="unknown:second-exhausted-dependency",
                input_json={},
                observation_id=_insert_observation(
                    connection, occurrence_key="unknown-second-exhausted-dependency"
                ),
                priority=10,
            )
            connection.execute(
                """
                UPDATE python_processing_jobs
                SET status = 'waiting_dependency', attempt_count = max_attempts,
                    due_at = clock_timestamp() - interval '1 minute',
                    created_at = clock_timestamp() - interval '2 hours'
                WHERE id = %s
                """,
                (second_dependency_id,),
            )
            for index in range(200):
                _insert_job(
                    connection,
                    work_type="process_observation",
                    deduplication_key=f"dependency:fresh-{index}",
                    input_json={},
                    observation_id=_insert_observation(
                        connection, occurrence_key=f"dependency-fresh-{index}"
                    ),
                )
            connection.commit()

        database = Database(connection_info)
        try:
            claim = database.claim_job(owner="unknown-dependency")
            assert claim is not None and claim.job_id == dependency_id, (
                "an old dependency resume must outrank fresh live work even at "
                "an operator-selected priority"
            )
            assert claim.is_dependency_resume
            assert claim.attempt_count == claim.max_attempts, (
                "dependency resumptions remain eligible without replenishing "
                "the ordinary retry budget"
            )
            second_claim = database.claim_job(owner="second-unknown-dependency")
            assert second_claim is not None
            assert second_claim.job_id == second_dependency_id
            assert second_claim.is_dependency_resume
            assert second_claim.attempt_count == second_claim.max_attempts
        finally:
            database.close()


def test_expired_lease_probe_claims_expired_lease_at_depth(database_url: str) -> None:
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info) as connection:
            expired_id = _insert_job(
                connection,
                work_type="process_observation",
                deduplication_key="expired:probe",
                input_json={},
                observation_id=_insert_observation(
                    connection, occurrence_key="expired-probe"
                ),
            )
            connection.execute(
                """
                UPDATE python_processing_jobs
                SET status = 'leased', lease_owner = 'retired-lane',
                    lease_token = 'retired-token',
                    lease_expires_at = clock_timestamp() - interval '1 minute',
                    attempt_count = 1, updated_at = clock_timestamp(),
                    created_at = clock_timestamp() - interval '3 hours'
                WHERE id = %s
                """,
                (expired_id,),
            )
            connection.execute(
                """
                INSERT INTO python_processing_attempts (
                    job_id, attempt_number, lease_owner, lease_token,
                    started_at, lease_expires_at, state
                ) VALUES (
                    %s, 1, 'retired-lane', 'retired-token',
                    clock_timestamp() - interval '4 hours',
                    clock_timestamp() - interval '1 minute', 'running'
                )
                """,
                (expired_id,),
            )
            for index in range(200):
                _insert_job(
                    connection,
                    work_type="process_observation",
                    deduplication_key=f"expired:fresh-{index}",
                    input_json={},
                    observation_id=_insert_observation(
                        connection, occurrence_key=f"expired-fresh-{index}"
                    ),
                )
            connection.commit()

        database = Database(connection_info)
        try:
            claim = database.claim_job(owner="expired-recovery")
            assert claim is not None
            assert claim.job_id == expired_id, (
                "the 3-hour-old expired lease must outrank 200 fresh pending jobs"
            )
            assert (
                database.scalar(
                    "SELECT lease_owner FROM python_processing_jobs WHERE id = %s",
                    (expired_id,),
                )
                == "expired-recovery"
            )
        finally:
            database.close()


@pytest.mark.parametrize(
    ("reset_first", "order"),
    [
        (None, (PYTHON_RESET_PRIORITY, PYTHON_LIVE_PRIORITY)),
        (True, (PYTHON_RESET_PRIORITY, PYTHON_LIVE_PRIORITY)),
        # A lane's other turn takes live work first; backfill stays last.
        (False, (PYTHON_LIVE_PRIORITY, PYTHON_RESET_PRIORITY)),
    ],
)
def test_reset_live_and_backfill_priorities_are_claimed_in_order(
    database_url: str, reset_first: bool | None, order: tuple[int, int]
) -> None:
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info) as connection:
            jobs = {
                priority: _insert_job(
                    connection,
                    work_type="process_observation",
                    deduplication_key=f"declared:{priority}",
                    input_json={},
                    observation_id=_insert_observation(
                        connection, occurrence_key=f"declared-{priority}"
                    ),
                    priority=priority,
                )
                for priority in (
                    PYTHON_BACKFILL_PRIORITY,
                    PYTHON_LIVE_PRIORITY,
                    PYTHON_RESET_PRIORITY,
                )
            }
            connection.commit()
        database = Database(connection_info)
        try:
            claimed = [
                database.claim_job(owner=f"declared-{index}", reset_first=reset_first)
                for index in range(4)
            ]
        finally:
            database.close()
        assert [claim.job_id if claim else None for claim in claimed] == [
            *(jobs[priority] for priority in order),
            jobs[PYTHON_BACKFILL_PRIORITY],
            None,
        ]


def test_claims_at_a_reset_backlog_skip_reset_work_they_cannot_take(
    database_url: str, production_depth: str
) -> None:
    # At 05:47 on 8 Oct 2026 a planned claim's check for waiting Reset work
    # read every finished Reset job first, 0.45 s, and every claim's catch-all
    # probe read every waiting Reset job, 6,404 of them at 05:50.
    with domain_database(database_url, template=production_depth) as connection_info:
        with psycopg.connect(connection_info, autocommit=True) as connection:
            connection.execute(
                """
                INSERT INTO python_processing_jobs (
                    observation_id, work_type, deduplication_key, input_json,
                    status, due_at, priority, created_at, completed_at,
                    parser_version, processing_version, domain_rule_version,
                    analytics_rule_version
                )
                SELECT id, 'process_observation', 'reset-backlog:' || id, '{}',
                       CASE WHEN id <= 89220 THEN 'pending' ELSE 'complete' END,
                       clock_timestamp() - interval '10 minutes', %s,
                       clock_timestamp() - interval '10 minutes',
                       CASE WHEN id > 89220 THEN clock_timestamp() END,
                       'supercell-source-parser-v1', 'clashlens-domain-processing-v1',
                       'clashlens-domain-rules-v1', 'legend-analytics-v1'
                FROM collector_observations WHERE id > 69220
                """,
                (PYTHON_RESET_PRIORITY,),
            )
            connection.execute("ANALYZE python_processing_jobs")
            live_job = connection.execute(
                "SELECT min(id) FROM python_processing_jobs WHERE priority = %s"
                " AND status = 'pending' AND due_at <= clock_timestamp()",
                (PYTHON_LIVE_PRIORITY,),
            ).fetchone()[0]
            for options in ({}, {"planned": True}, {"planned": True, "job_id": live_job}):
                statement, params = _claim_select_statement(
                    "python_processing_jobs_worker", reset_first=True, **options
                )
                plan_text = "\n".join(
                    _database_text(row[0])
                    for row in connection.execute(
                        f"EXPLAIN (ANALYZE, COSTS OFF) {statement}", params
                    ).fetchall()
                )
                removed = re.findall(r"Rows Removed by Filter: (\d+)", plan_text)
                assert max(map(int, removed), default=0) < 1000, (
                    f"claim {options} read Reset work it cannot take:\n{plan_text}"
                )


@pytest.mark.parametrize(
    ("status", "reset_first", "retried_first"),
    [("waiting_retry", None, True), ("waiting_retry", False, True),
     ("waiting_retry", True, False), ("pending", None, True)],
)
def test_a_retried_live_job_is_not_hidden_behind_newer_live_work(
    database_url: str, status: str, reset_first: bool | None, retried_first: bool
) -> None:
    # A live job that failed is due again from its retry time, so 40 newer live
    # jobs, retrying or pending, used to fill the 32 live jobs a claim looks at
    # and hide it while they all waited behind the Reset backlog. A retried job
    # whose lease ran out is back to pending with the same recent due time.
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info) as connection:
            for index in range(40):
                _response_job(connection, f"newer-live:{index}")
                _response_job(connection, f"reset:{index}", priority=PYTHON_RESET_PRIORITY)
            retried = _response_job(connection, "retried-live")
            connection.execute(
                """
                UPDATE python_processing_jobs SET
                    created_at = clock_timestamp() - CASE WHEN id = %(retried)s
                        THEN interval '30 minutes' ELSE interval '1 minute' END,
                    due_at = clock_timestamp() - CASE WHEN id = %(retried)s
                        THEN interval '10 seconds' ELSE interval '50 seconds' END,
                    status = CASE WHEN priority = %(reset)s THEN 'pending' ELSE %(status)s END,
                    attempt_count = CASE WHEN id = %(retried)s OR (priority <> %(reset)s
                        AND %(status)s = 'waiting_retry') THEN 1 ELSE 0 END
                """,
                {"retried": retried, "reset": PYTHON_RESET_PRIORITY, "status": status},
            )
            connection.commit()
        database = Database(connection_info)
        try:
            claim = database.claim_job(owner="retry-starvation", reset_first=reset_first)
        finally:
            database.close()
        assert claim is not None
        assert (claim.job_id == retried) is retried_first


@pytest.mark.parametrize("version", [4, 6])
def test_database_rejects_another_contract_without_an_explicit_version(
    database_url: str, version: int,
) -> None:
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info) as connection:
            connection.execute("UPDATE clash_lens_contract SET version = %s", (version,))
        with pytest.raises(RuntimeError, match="contract version does not match"):
            Database(connection_info)


def test_worker_and_api_readiness_default_to_the_current_contract(database_url: str) -> None:
    from domain_test_support import as_api_role

    from clashlens.api_db import ApiDatabase

    with domain_database(database_url) as connection_info:
        database = Database(connection_info)
        api = ApiDatabase(as_api_role(connection_info))
        try:
            assert database.is_ready()
            assert api.is_ready()
            with psycopg.connect(connection_info) as connection:
                connection.execute("UPDATE clash_lens_contract SET version = 4")
            assert not database.is_ready()
            assert not api.is_ready()
        finally:
            api.close()
            database.close()
