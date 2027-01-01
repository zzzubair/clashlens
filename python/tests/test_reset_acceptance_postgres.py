"""The per-Reset record against the 05:30 board target, written through the
worker's database role as the alert check writes it."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import psycopg
from domain_test_support import domain_database, store_observation
from reconciliation_postgres_support import DAY_END, DAY_START, _processor
from reset_acceptance_postgres_support import (
    _as_worker,
)
from reset_scenarios_postgres_support import _tag
from test_reset_reliability_postgres import (
    LATE,
    PLAYERS,
    _board,
    _build,
    _calculate,
    _swept,
)

from clashlens import alerts, reset_acceptance
from clashlens.collector_db import CollectorDatabase

RESET = datetime(2026, 10, 8, 5, tzinfo=UTC)


def _seed_reset(connection: psycopg.Connection, reset: datetime) -> list[int]:
    """Three members: two collected and one failed after saving its profile;
    two readings still processing, one of them the failed member's."""
    players = [
        row[0]
        for row in connection.execute(
            "INSERT INTO players (normalized_tag) VALUES ('#2PP'), ('#8QQ'), ('#9RR')"
            " RETURNING id"
        ).fetchall()
    ]
    sweep_id = connection.execute(
        """
        INSERT INTO collector_reset_sweeps (boundary_at, member_ids, membership_captured_at)
        VALUES (%s, %s, %s) RETURNING id
        """,
        (reset, players, reset + timedelta(seconds=1)),
    ).fetchone()[0]
    for player, status, finished, observation in (
        (players[0], "complete", timedelta(minutes=5), 9001),
        (players[1], "complete", timedelta(minutes=9), 9002),
        (players[2], "failed", timedelta(minutes=8), 9003),
    ):
        connection.execute(
            """
            INSERT INTO collector_work (
                kind, lane, scope, player_id, normalized_tag, due_at, sweep_id,
                coalescing_key, status, completed_at, updated_at,
                profile_observation_id
            )
            SELECT 'reset_baseline', 'reset', 'player', id, normalized_tag, %s, %s,
                   'reset-test:' || id, %s,
                   CASE WHEN %s = 'complete' THEN %s::timestamptz END, %s, %s
            FROM players WHERE id = %s
            """,
            (reset, sweep_id, status, status, reset + finished, reset + finished,
             observation, player),
        )
    connection.execute(
        """
        INSERT INTO python_processing_jobs (
            work_type, deduplication_key, input_json, observation_id, status
        ) VALUES ('process_observation', 'reading-9001', '{}', 9001, 'complete'),
                 ('process_observation', 'reading-9002', '{}', 9002, 'pending'),
                 ('process_observation', 'reading-9003', '{}', 9003, 'pending')
        """
    )
    for player, state in ((players[0], "Complete"), (players[1], "Partial")):
        _day(connection, player, reset, state, version=1)
    return players


def _day(connection, player: int, reset: datetime, state: str, *, version: int) -> None:
    connection.execute(
        """
        INSERT INTO ranked_day_versions (
            player_id, ranked_day_start, ranked_day_end, official_season_id,
            season_day_number, season_anchor_rule_version,
            reconciliation_rule_version, input_hash, result_hash, version,
            state, confidence
        ) VALUES (%s, %s, %s, '2026-10', 3, 'test', 'test', repeat('a', 64),
                  repeat(%s, 64), %s, %s, 'confirmed')
        """,
        (player, reset - timedelta(days=1), reset, str(version), version, state),
    )


def _publish(connection, reset: datetime, players: list[int]) -> None:
    """The first frozen board: inputs frozen at 05:20, published at 05:24."""
    snapshot_id = connection.execute(
        """
        INSERT INTO leaderboard_snapshots (
            snapshot_kind, boundary_at, version, ordering_rule_version,
            freshness_rule_version, state, measured_coverage,
            stale_entry_count, published_at
        ) VALUES ('frozen', %s, 1, 'test', 'test', 'published', 1, 0, %s)
        RETURNING id
        """,
        (reset, reset + timedelta(minutes=24)),
    ).fetchone()[0]
    generation_id = connection.execute(
        """
        INSERT INTO boundary_publication_generations (
            boundary_at, generation, ordering_rule_version, freshness_rule_version,
            expected_population_count, expected_population_hash, target_at,
            snapshot_id, snapshot_state
        ) VALUES (%s, 1, 'test', 'test', 3, repeat('c', 64), %s, %s, 'published')
        RETURNING id
        """,
        (reset, reset + timedelta(minutes=5), snapshot_id),
    ).fetchone()[0]
    manifest_id = connection.execute(
        """
        INSERT INTO boundary_publication_manifests (
            generation_id, artifact_kind, rule_versions, digest, frozen_at
        ) VALUES (%s, 'snapshot', '{}', repeat('d', 64), %s) RETURNING id
        """,
        (generation_id, reset + timedelta(minutes=20)),
    ).fetchone()[0]
    connection.execute(
        "UPDATE boundary_publication_generations SET snapshot_manifest_id = %s"
        " WHERE id = %s",
        (manifest_id, generation_id),
    )
    for ordinal, (player, state) in enumerate(
        zip(players, ("Complete", "Partial", "Unavailable"), strict=True), start=1
    ):
        connection.execute(
            """
            INSERT INTO boundary_publication_manifest_rows (
                manifest_id, ordinal, player_id, ranked_day_version_id,
                classification, input_identity
            ) VALUES (%s, %s, %s, (SELECT max(id) FROM ranked_day_versions
                                   WHERE player_id = %s), %s, '{}')
            """,
            (manifest_id, ordinal, player, player, state),
        )


def test_the_reset_record_keeps_each_stage_time_and_the_board_counts(
    database_url: str,
) -> None:
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info, autocommit=True) as owner:
            owner.execute("SET session_replication_role = replica")
            players = _seed_reset(owner, RESET)

        def refresh(read_minutes: float | None = None) -> dict:
            read = None if read_minutes is None else RESET + timedelta(minutes=read_minutes)
            with psycopg.connect(_as_worker(connection_info)) as connection:
                record = reset_acceptance.refresh(
                    connection,
                    readable_boundary=None if read is None else RESET,
                    readable_at=read,
                )
            assert record is not None
            return record

        def finish(observation: int, minutes: int) -> None:
            with psycopg.connect(connection_info, autocommit=True) as owner:
                owner.execute("SET session_replication_role = replica")
                owner.execute(
                    "UPDATE python_processing_jobs SET status = 'complete',"
                    " completed_at = %s WHERE observation_id = %s",
                    (RESET + timedelta(minutes=minutes), observation),
                )

        # 05:12: collection over, two readings not yet processed, no board.
        record = refresh()
        assert (record["captured_count"], record["collected_count"]) == (3, 2)
        assert record["not_collected_count"] == 1
        assert record["membership_captured_at"] == RESET + timedelta(seconds=1)
        assert record["collection_finished_at"] == RESET + timedelta(minutes=9)
        assert record["proof_processed_at"] is None
        assert record["inputs_frozen_at"] is record["readable_at"] is None

        # The failed member's saved profile still holds the proof back.
        finish(9002, 15)
        assert refresh()["proof_processed_at"] is None
        # So does a Season-boundary league history a member saved.
        with psycopg.connect(connection_info, autocommit=True) as owner:
            owner.execute("SET session_replication_role = replica")
            owner.execute(
                "UPDATE collector_work SET league_history_observation_id = 9004"
                " WHERE player_id = %s",
                (players[0],),
            )
            owner.execute(
                "INSERT INTO python_processing_jobs (work_type, deduplication_key,"
                " input_json, observation_id, status) VALUES ('process_observation',"
                " 'reading-9004', '{}', 9004, 'pending')"
            )
        finish(9003, 16)
        assert refresh()["proof_processed_at"] is None
        finish(9004, 17)
        with psycopg.connect(connection_info, autocommit=True) as owner:
            owner.execute("SET session_replication_role = replica")
            _publish(owner, RESET, players)
        # The board's inputs froze, but the website does not show it yet.
        record = refresh()
        assert record["board_inputs"] is not None
        assert record["readable_at"] is None
        # The website first showed the board at 05:29; the check saved it later.
        record = refresh(29)
        assert record["proof_processed_at"] == RESET + timedelta(minutes=17)
        assert record["inputs_frozen_at"] == RESET + timedelta(minutes=20)
        assert record["published_at"] == RESET + timedelta(minutes=24)
        assert record["readable_at"] == RESET + timedelta(minutes=29)
        assert record["board_inputs"] == {"Complete": 1, "Partial": 1, "Unavailable": 1}
        # Each value is kept as first seen.
        record = refresh(40)
        assert record["readable_at"] == RESET + timedelta(minutes=29)


def test_an_older_reset_record_keeps_updating_until_its_readings_are_processed(
    database_url: str,
) -> None:
    # A reading can wait days, even beyond a week, for the archive while newer
    # Resets go by.
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info, autocommit=True) as owner:
            owner.execute("SET session_replication_role = replica")
            _seed_reset(owner, RESET)

        def refresh_and_read() -> dict:
            with psycopg.connect(_as_worker(connection_info)) as connection:
                reset_acceptance.refresh(connection, readable_boundary=None, readable_at=None)
            with psycopg.connect(connection_info) as owner:
                return owner.execute(
                    "SELECT proof_processed_at FROM reset_acceptance_records"
                    " WHERE boundary_at = %s",
                    (RESET,),
                ).fetchone()

        assert refresh_and_read() == (None,)
        # Newer Resets go by before the reading is processed.
        with psycopg.connect(connection_info, autocommit=True) as owner:
            owner.execute("SET session_replication_role = replica")
            for days in (1, 10):
                owner.execute(
                    "INSERT INTO collector_reset_sweeps (boundary_at, member_ids)"
                    " VALUES (%s, '{}')",
                    (RESET + timedelta(days=days),),
                )
        assert refresh_and_read() == (None,)
        with psycopg.connect(connection_info, autocommit=True) as owner:
            owner.execute("SET session_replication_role = replica")
            owner.execute(
                "UPDATE python_processing_jobs SET status = 'complete', completed_at = %s"
                " WHERE status = 'pending'",
                (RESET + timedelta(days=10, hours=3),),
            )
        assert refresh_and_read() == (RESET + timedelta(days=10, hours=3),)


def test_minute_monitor_skips_stuck_autumn_resets_but_follows_recent_ones(
    database_url, monkeypatch
):
    """The monitoring fix must stop revisiting 27 unfinished autumn sweeps,
    without losing late progress inside the last 14 Legend days."""
    latest = datetime(2026, 12, 18, 5, tzinfo=UTC)
    recent = latest - timedelta(days=13)
    cutoff = latest - timedelta(days=14)
    with domain_database(database_url) as info, psycopg.connect(info, autocommit=True) as owner:
        owner.execute("SET session_replication_role = replica")
        player, *_ = _seed_reset(owner, latest)
        owner.execute(
            """
            WITH stuck AS (
                INSERT INTO collector_reset_sweeps (boundary_at, member_ids)
                SELECT boundary, ARRAY[%s::bigint] FROM unnest(%s::timestamptz[]) AS boundary
                RETURNING id, boundary_at
            )
            INSERT INTO reset_acceptance_records (boundary_at, sweep_id, captured_count)
            SELECT boundary_at, id, 1 FROM stuck
            """,
            (player, [latest - timedelta(days=25 + n) for n in range(27)] + [cutoff, recent]),
        )
        owner.execute(
            """
            INSERT INTO collector_work (kind, lane, scope, player_id, normalized_tag, due_at,
                                        sweep_id, coalescing_key, status, completed_at)
            SELECT 'reset_baseline', 'reset', 'player', player.id, player.normalized_tag,
                   r.boundary_at, r.sweep_id, 'delayed:' || r.sweep_id, 'complete',
                   r.boundary_at + interval '10 minutes'
            FROM reset_acceptance_records AS r JOIN players AS player ON player.id = %s
            """,
            (player,),
        )

        def check():
            with psycopg.connect(_as_worker(info)) as worker:
                record = reset_acceptance.refresh(worker, readable_boundary=None, readable_at=None)
            assert record["boundary_at"] == latest
            assert record["proof_processed_at"] is record["readable_at"] is None
            return owner.execute(
                """SELECT count(*), sum(collected_count) FILTER (WHERE boundary_at <= %s),
                          sum(collected_count) FILTER (WHERE boundary_at = %s)
                   FROM reset_acceptance_records""",
                (cutoff, recent),
            ).fetchone()

        monkeypatch.delenv("CLASHLENS_RESET_ACCEPTANCE_RECHECK_ALL", raising=False)
        assert check() == (30, 0, 1)
        monkeypatch.setenv("CLASHLENS_RESET_ACCEPTANCE_RECHECK_ALL", "false")
        assert check() == (30, 0, 1)
        monkeypatch.setenv("CLASHLENS_RESET_ACCEPTANCE_RECHECK_ALL", "true")
        assert check() == (30, 28, 1)


def test_monitor_records_a_missed_reset_outside_the_window_only_once(database_url, monkeypatch):
    """The 14-day recheck limit must not lose the first record after a long outage."""
    monkeypatch.delenv("CLASHLENS_RESET_ACCEPTANCE_RECHECK_ALL", raising=False)
    with domain_database(database_url) as info, psycopg.connect(info, autocommit=True) as owner:
        owner.execute("SET session_replication_role = replica")
        _seed_reset(owner, RESET)
        owner.execute(
            "INSERT INTO collector_reset_sweeps (boundary_at, member_ids) VALUES (%s, '{}')",
            (RESET + timedelta(days=30),),
        )

        def check():
            with psycopg.connect(_as_worker(info)) as worker:
                reset_acceptance.refresh(worker, readable_boundary=None, readable_at=None)
            return owner.execute(
                "SELECT collection_finished_at, proof_processed_at FROM reset_acceptance_records"
                " WHERE boundary_at = %s", (RESET,),
            ).fetchone()

        first = check()
        assert first == (RESET + timedelta(minutes=9), None)
        owner.execute(
            "UPDATE python_processing_jobs SET status = 'complete', completed_at = %s"
            " WHERE status = 'pending'",
            (RESET + timedelta(days=30, minutes=5),),
        )
        assert check() == first


def test_a_reset_the_check_never_saw_gets_its_record_when_it_returns(
    database_url: str,
) -> None:
    # The alert check was down across three Resets.
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info, autocommit=True) as owner:
            owner.execute("SET session_replication_role = replica")
            _seed_reset(owner, RESET)
            for days in (1, 2):
                owner.execute(
                    "INSERT INTO collector_reset_sweeps (boundary_at, member_ids)"
                    " VALUES (%s, '{}')",
                    (RESET + timedelta(days=days),),
                )
        with psycopg.connect(_as_worker(connection_info)) as connection:
            reset_acceptance.refresh(connection, readable_boundary=None, readable_at=None)
        with psycopg.connect(connection_info) as owner:
            recorded = owner.execute(
                "SELECT boundary_at, captured_count, collection_finished_at"
                " FROM reset_acceptance_records ORDER BY boundary_at"
            ).fetchall()
        assert recorded[0] == (RESET, 3, RESET + timedelta(minutes=9))
        assert [row[0] for row in recorded] == [RESET + timedelta(days=d) for d in (0, 1, 2)]


def test_a_processed_time_whose_jobs_were_cleaned_up_stays_unknown(
    database_url: str,
) -> None:
    # Processing finished, but the finished-job cleanup removed one job before
    # the check saw it: the time is unknown, never the collection time.
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info, autocommit=True) as owner:
            owner.execute("SET session_replication_role = replica")
            _seed_reset(owner, RESET)
            owner.execute(
                "UPDATE python_processing_jobs SET status = 'complete', completed_at = %s",
                (RESET + timedelta(minutes=26),),
            )
            owner.execute("DELETE FROM python_processing_jobs WHERE observation_id = 9003")
        for _check in range(2):
            with psycopg.connect(_as_worker(connection_info)) as connection:
                record = reset_acceptance.refresh(
                    connection, readable_boundary=None, readable_at=None
                )
            assert record is not None
            assert record["collection_finished_at"] == RESET + timedelta(minutes=9)
            assert record["proof_processed_at"] is None


def test_a_reset_response_processed_by_a_replay_counts_as_processed(
    database_url: str,
) -> None:
    # The original job failed; the documented replay path processed the same
    # response in a separate job.
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info, autocommit=True) as owner:
            owner.execute("SET session_replication_role = replica")
            _seed_reset(owner, RESET)
            owner.execute(
                "UPDATE python_processing_jobs SET status = 'complete', completed_at = %s"
                " WHERE observation_id IN (9001, 9003)",
                (RESET + timedelta(minutes=15),),
            )
            owner.execute(
                "UPDATE python_processing_jobs SET status = 'failed'"
                " WHERE observation_id = 9002"
            )

        def refresh() -> dict:
            with psycopg.connect(_as_worker(connection_info)) as connection:
                record = reset_acceptance.refresh(
                    connection, readable_boundary=None, readable_at=None
                )
            assert record is not None
            return record

        assert refresh()["proof_processed_at"] is None
        with psycopg.connect(connection_info, autocommit=True) as owner:
            owner.execute("SET session_replication_role = replica")
            owner.execute(
                "INSERT INTO python_processing_jobs (work_type, deduplication_key,"
                " input_json, replay_observation_id, status, completed_at) VALUES"
                " ('replay_observation', 'replay-9002', '{\"replay_request_id\": 1}',"
                " 9002, 'complete', %s)",
                (RESET + timedelta(hours=2),),
            )
        assert refresh()["proof_processed_at"] == RESET + timedelta(hours=2)


def test_a_replaced_reset_response_still_holds_back_the_processed_time(
    database_url: str,
) -> None:
    # A retried Reset item saves a newer battle log; the one it replaced was
    # saved too and must be processed before the readings count as processed.
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info, autocommit=True) as owner:
            owner.execute("SET session_replication_role = replica")
            players = _seed_reset(owner, RESET)
            owner.execute(
                "INSERT INTO python_processing_jobs (work_type, deduplication_key,"
                " input_json, observation_id, status) VALUES"
                " ('process_observation', 'reading-9010', '{}', 9010, 'pending'),"
                " ('process_observation', 'reading-9011', '{}', 9011, 'complete')"
            )
            work_id = owner.execute(
                "SELECT id FROM collector_work WHERE player_id = %s", (players[1],)
            ).fetchone()[0]
            for observation in (9010, 9011):
                handoff = SimpleNamespace(
                    endpoint="battle_log", http_status=200, collector_work_id=work_id
                )
                with owner.transaction():
                    CollectorDatabase._record_intent_endpoint(owner, handoff, observation)
            owner.execute(
                "UPDATE python_processing_jobs SET status = 'complete', completed_at = %s"
                " WHERE observation_id IN (9002, 9003)",
                (RESET + timedelta(minutes=15),),
            )

        def refresh() -> dict:
            with psycopg.connect(_as_worker(connection_info)) as connection:
                record = reset_acceptance.refresh(
                    connection, readable_boundary=None, readable_at=None
                )
            assert record is not None
            return record

        assert refresh()["proof_processed_at"] is None
        with psycopg.connect(connection_info, autocommit=True) as owner:
            owner.execute("SET session_replication_role = replica")
            owner.execute(
                "UPDATE python_processing_jobs SET status = 'complete', completed_at = %s"
                " WHERE observation_id = 9010",
                (RESET + timedelta(minutes=20),),
            )
        assert refresh()["proof_processed_at"] == RESET + timedelta(minutes=20)


def test_the_alert_probe_prints_the_latest_resets_progress(
    database_url: str, tmp_path, monkeypatch, capsys
) -> None:
    reset = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    reset -= timedelta(hours=(reset.hour - 5) % 24)
    with domain_database(database_url) as connection_info:
        url_file = tmp_path / "database-url"
        url_file.write_text(_as_worker(connection_info))
        monkeypatch.setenv("CLASHLENS_DATABASE_URL_FILE", str(url_file))
        alerts.reset_probe("0", "0")
        assert capsys.readouterr().out.split() == ["0"] * 9
        with psycopg.connect(connection_info, autocommit=True) as owner:
            owner.execute("SET session_replication_role = replica")
            _seed_reset(owner, reset)
        shown = int(reset.timestamp())
        alerts.reset_probe(str(shown), str(shown + 1500))
        boundary, captured, ended, frozen, readable, *board = map(
            int, capsys.readouterr().out.split()
        )
        assert (boundary, captured, ended, frozen) == (shown, 3, 3, 0)
        assert readable == shown + 1500
        # No board generation yet: no member waits, failed or was left out.
        assert board == [0, 0, 0, 0]


def test_the_processed_time_follows_every_reading_of_each_reset(database_url: str) -> None:
    """One Reset per case, checked before and after its last job finishes.
    A reading is when it was saved, in minutes from the Reset (None: its row
    is gone), then its jobs: a state or the minute it finished, a replay last."""
    done = (1, [15])
    cases = (
        ("no readings", [], None, None),
        ("all processed", [done, (2, [19])], 19, 19),
        ("job cleaned up", [done, (2, [])], None, None),
        ("job cleaned up, saved at the Reset", [done, (0, [])], None, None),
        ("job cleaned up, saved before the Reset", [done, (-1, [])], 15, 15),
        ("only such readings", [(-1, []), (-2, [])], None, None),
        ("waiting, saved before the Reset", [done, (-1, ["pending"])], None, 50),
        ("row and job gone", [done, (None, [])], None, None),
        ("row gone, job processed", [done, (None, [21])], 21, 21),
        ("failed for good", [done, (2, ["failed"])], None, None),
        ("retrying", [done, (2, ["waiting_retry"])], None, 50),
        ("failed, replay waiting", [done, (2, ["failed", "pending"])], None, 50),
        ("failed, replay processed", [done, (2, ["failed", 33])], 33, 33),
        ("processed twice", [done, (2, [17, 40])], 17, 17),
    )

    def at(day: int, minutes: int) -> datetime:
        return RESET + timedelta(days=day, minutes=minutes)

    with domain_database(database_url) as info, psycopg.connect(info, autocommit=True) as owner:
        owner.execute("SET session_replication_role = replica")
        observation = 0
        for day, (_name, readings, *_times) in enumerate(cases):
            ids = []
            for saved, jobs in readings:
                observation += 1
                ids.append(observation)
                if saved is not None:
                    owner.execute(
                        """
                        INSERT INTO collector_observations (
                            id, occurrence_key, scope, player_id, normalized_tag, endpoint,
                            request_method, request_path, request_query,
                            source_adapter_version, paging_envelope_state, request_started_at, response_completed_at, http_status,
                            response_hash, archive_reference, archive_catalogue_hash,
                            collector_version, key_label, evidence_headers, created_at
                        ) OVERRIDING SYSTEM VALUE
                        SELECT %s, 'case-' || %s, 'player', 1, '#2PP', 'battle_log',
                               'GET', '/v1/players/%%232PP/battlelog', '', 'v1',
                               'not_applicable', at, at, 200,
                               hash, 's3://evidence/sha256/aa/' || hash, hash, 'collector-v2',
                               'normal-a', '{}', at
                        FROM (SELECT %s::timestamptz AS at, repeat('a', 64) AS hash) AS response
                        """,
                        (observation, observation, at(day, saved)),
                    )
                for number, job in enumerate(jobs):
                    finished = isinstance(job, int)
                    owner.execute(
                        """
                        INSERT INTO python_processing_jobs (
                            work_type, deduplication_key, input_json, observation_id,
                            replay_observation_id, status, completed_at
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                        """,
                        (
                            "replay_observation" if number else "process_observation",
                            f"case-{observation}-{number}",
                            '{"replay_request_id": 1}' if number else "{}",
                            None if number else observation,
                            observation if number else None,
                            "complete" if finished else job,
                            at(day, job) if finished else None,
                        ),
                    )
            # The last reading is one that a retried item replaced.
            owner.execute(
                """
                WITH sweep AS (
                    INSERT INTO collector_reset_sweeps (boundary_at, member_ids)
                    VALUES (%s, '{1}') RETURNING id, boundary_at)
                INSERT INTO collector_work (
                    kind, lane, scope, player_id, normalized_tag, due_at, sweep_id,
                    coalescing_key, status, completed_at, profile_observation_id,
                    replaced_observation_ids)
                SELECT 'reset_baseline', 'reset', 'player', 1, '#2PP', boundary_at, id,
                       'case:' || id, 'complete', boundary_at + interval '9 minutes', %s, %s
                FROM sweep
                """,
                (at(day, 0), ids[0] if ids else None, ids[1:]),
            )

        def check(column: int) -> None:
            with psycopg.connect(_as_worker(info)) as worker:
                reset_acceptance.refresh(worker, readable_boundary=None, readable_at=None)
            recorded = owner.execute(
                "SELECT proof_processed_at FROM reset_acceptance_records ORDER BY boundary_at"
            ).fetchall()
            expected = [
                None if case[column] is None else at(day, case[column])
                for day, case in enumerate(cases)
            ]
            names = [case[0] for case in cases]
            assert dict(zip(names, (row[0] for row in recorded), strict=True)) == dict(
                zip(names, expected, strict=True)
            )

        check(2)
        owner.execute(
            """
            UPDATE python_processing_jobs AS job
            SET status = 'complete', completed_at = sweep.boundary_at + interval '50 minutes'
            FROM collector_work AS work
            JOIN collector_reset_sweeps AS sweep ON sweep.id = work.sweep_id
            WHERE job.status IN ('pending', 'waiting_retry')
              AND COALESCE(job.observation_id, job.replay_observation_id)
                  = ANY(work.replaced_observation_ids || work.profile_observation_id)
            """
        )
        check(3)


def test_a_reset_that_can_never_finish_is_not_reread_while_the_next_one_finishes(
    database_url: str, archive_server, monkeypatch, tmp_path
) -> None:
    # On 24 Dec 2026 14 readings' jobs failed for good and the cleanup removed
    # the finished ones: the alert check read all 34,052 readings every minute.
    tags = (*PLAYERS, *(f"#{_tag(number)}" for number in range(1, 9)))
    with domain_database(database_url) as connection_info:
        database, processor = _processor(connection_info, archive_server)
        (tmp_path / "url").write_text(_as_worker(connection_info))
        monkeypatch.setenv("CLASHLENS_DATABASE_URL_FILE", str(tmp_path / "url"))

        def processed_at() -> list[datetime | None]:
            alerts.reset_probe("0", "0")
            with psycopg.connect(connection_info) as connection:
                return [row[0] for row in connection.execute(
                    "SELECT proof_processed_at FROM reset_acceptance_records"
                    " ORDER BY boundary_at").fetchall()]

        try:
            _swept(connection_info, archive_server, processor, tags)
            # A retried item's first battle log still waits for the worker.
            replaced, last_job = store_observation(
                connection_info, archive_server, occurrence_key="replaced",
                endpoint="battle_log", body=b'{"items": []}',
                observed_at=DAY_END + timedelta(minutes=1), normalized_tag=LATE,
            )
            with psycopg.connect(connection_info) as connection:
                connection.execute(
                    "UPDATE collector_work SET replaced_observation_ids = %s WHERE id = ("
                    " SELECT max(id) FROM collector_work WHERE normalized_tag = %s)",
                    ([replaced], LATE),
                )
                # The earlier Reset: every finished job is cleaned up.
                connection.execute(
                    """
                    DELETE FROM python_processing_jobs AS job USING collector_observations AS reading
                    WHERE reading.id = job.observation_id AND reading.response_completed_at < %s
                    """,
                    (DAY_START + timedelta(hours=1),),
                )
            assert processed_at() == [None, None]

            result = processor.process_job(last_job, owner="last-reading")
            assert result is not None and result.outcome == "superseded"
            for tag in tags:
                _calculate(database, processor, tag)
            _build(database, processor)
            assert _board(database)[1] == sorted(tags)
            with psycopg.connect(connection_info) as connection:
                finished = connection.execute(
                    "SELECT completed_at FROM python_processing_jobs WHERE id = %s", (last_job,)
                ).fetchone()[0]
            assert processed_at() == [None, finished]

            with psycopg.connect(_as_worker(connection_info)) as connection:
                # As on the real table, not a scan of this tiny one.
                connection.execute("SET enable_seqscan = off")
                reset_acceptance.refresh(connection, readable_boundary=None, readable_at=None)
                read = connection.execute(
                    "SELECT idx_tup_fetch + seq_tup_read FROM pg_stat_xact_user_tables"
                    " WHERE relname = 'collector_observations'").fetchone()[0]
            # Before, this read all 20 readings of the Reset that cannot finish.
            assert read == 1
        finally:
            database.close()
