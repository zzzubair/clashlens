"""The Reset speedup must save several players at once without changing their board."""

from datetime import timedelta
from threading import Event

import psycopg
from domain_test_support import domain_database
from reset_scenarios_postgres_support import (
    READ_AFTER,
    SEASON,
    Battle,
    _even,
    _ranked,
    _story,
    _tag,
    attacks,
    day,
    defenses,
)

from clashlens import (
    boundary_publication,
    claimed_jobs,
    cli,
    db,
    ingestion,
    reconciliation_db,
    worker,
)
from clashlens.archive import SpoolFirstReader
from clashlens.job_contracts import POPULATION_BUILD_WORK_TYPES, RESPONSE_WORK_TYPES
from clashlens.worker import DERIVED_WITHOUT_BUILDS


def _prepare_reset(story, tmp_path):
    starts = {tag: 5400 - index for index, tag in enumerate(story.players)}
    story.reset(day(3), {tag: (start, SEASON) for tag, start in starts.items()})
    for index, player in enumerate(story.players.values()):
        start = day(3) + timedelta(minutes=index)
        player.battles = attacks(start, 40) + defenses(start, 30)
    expected = {tag: start + 10 for tag, start in starts.items()}
    story.reset(day(4), {tag: (end, SEASON) for tag, end in expected.items()}, run=False)
    database, processor = story._worker()
    processor.archive = SpoolFirstReader(
        processor.archive, spool_root=str(tmp_path), validate_database=False)
    for key, body in story.archive_server[3].objects.items():
        processor.archive.spool.publish(body, key.rsplit("/", 1)[1])
    with psycopg.connect(story.connection_info) as connection:
        connection.execute(
            """
            UPDATE python_processing_jobs SET priority = %s,
                   due_at = now() - CASE WHEN endpoint = 'profile' THEN interval '2 minutes'
                                         ELSE interval '1 minute' END
            WHERE status = 'pending' AND endpoint IN ('profile', 'battle_log')
            """, (db.PYTHON_RESET_PRIORITY,))
    return database, processor, expected


def _save_reset(story, tmp_path, batch):
    database, processor, expected = _prepare_reset(story, tmp_path)
    processor.claim_batch = batch
    processor.batch_lanes.update({RESPONSE_WORK_TYPES: batch, DERIVED_WITHOUT_BUILDS: batch})
    for _ in range(20):
        boundary_publication.reevaluate_boundary_publications(database)
        for kinds in (RESPONSE_WORK_TYPES, DERIVED_WITHOUT_BUILDS, POPULATION_BUILD_WORK_TYPES):
            while processor.process_once(owner="reset", work_types=kinds, others=[]) is not None:
                pass
        board = story.served_board(day(4))
        if board is not None:
            break
    assert _ranked(board) == expected
    assert all(row["confidence"] == "confirmed" for row in board["entries"])
    story.run_worker()
    assert not story.unfinished_jobs()
    return [story.saved_day(tag, day(3)) for tag in expected]


def _day_writes(connection):
    """Exclude live versions and opponents' days written before the Reset jobs."""
    return connection.execute(
        """
        SELECT result.player_id, result.xmin::text, job.attempt_count
        FROM python_processing_jobs AS job
        JOIN ranked_day_versions AS result
          ON result.xmin = job.xmin AND result.player_id = (job.input_json ->> 'player_id')::bigint
         AND result.ranked_day_start = (job.input_json ->> 'ranked_day_start')::timestamptz
        WHERE job.work_type = 'reconcile_ranked_day' AND job.status = 'complete'
          AND (job.input_json ->> 'boundary_at')::timestamptz = %s AND result.ranked_day_start = %s
        """, (day(4), day(3)),
    ).fetchall()


def test_an_active_board_correction_accepts_another_day(database_url, archive_server, monkeypatch):
    """Two late attack credits can be proven while the same board is being rebuilt."""
    tags = ("#2PP", "#8PP")
    end = day(10)
    with domain_database(database_url) as info:
        story = _story(info, archive_server, monkeypatch, *tags)
        for player in story.players.values():
            player.battles = _even(day(8)) + _even(day(9)) + [Battle(end - timedelta(hours=3), 12, True)]
        for start in (day(8), day(9), end):
            story.reset(start, dict.fromkeys(tags, (5200, SEASON)))
        initial = story.served_board(end)
        story.wait(timedelta(hours=1))
        story.reads(end + timedelta(minutes=85), {tags[0]: 5212})
        story.run_round(skip=POPULATION_BUILD_WORK_TYPES)
        with psycopg.connect(info) as connection:
            active = connection.execute(
                "SELECT count(*) FROM boundary_publication_generations"
                " WHERE boundary_at = %s AND correction_state = 'active'", (end,),
            ).fetchone()
        story.reads(end + timedelta(minutes=90), {tags[1]: 5212})
        story.run_round(skip=POPULATION_BUILD_WORK_TYPES)
        story.wait(timedelta(hours=1))
        corrected = story.served_board(end)
        assert not story.unfinished_jobs()
    assert active == (1,)
    assert _ranked(initial) == _ranked(corrected) == dict.fromkeys(tags, 5212)
    assert [row["confidence"] for row in initial["entries"]] == ["uncertain", "uncertain"]
    assert [row["confidence"] for row in corrected["entries"]] == ["confirmed", "confirmed"]


def _continuous(processor, stop, done):
    settings = cli.build_parser().parse_args(["worker", "--run-forever", "--processes", "2",
                                             "--concurrency", "16", "--response-lanes", "12"])
    processor.claim_batch = settings.claim_batch_size
    worker.process_until_stopped(
        processor, concurrency=settings.concurrency, response_lanes=settings.response_lanes,
        lease_seconds=60, owner="reset", stop_requested=stop, idle_seconds=0.05,
        claims_ready=lambda: True, maintain=lambda _: None, on_result=done,
    )


def test_three_days_together_leave_the_fourth_lane_working(
    database_url, archive_server, monkeypatch, tmp_path,
):
    """The fourth calculation need not wait for the first three when maintenance is idle."""
    stop = Event()
    started = Event()
    overlapped = []
    complete = reconciliation_db.complete_days

    def hold_first_group(database, claims):
        started.set()
        overlapped.append(stop.wait(10))
        return complete(database, claims)

    with domain_database(database_url) as info:
        story = _story(info, archive_server, monkeypatch, "#2PP", "#8PP", "#9PP", "#2QQ")
        _, processor, expected = _prepare_reset(story, tmp_path)
        while processor.process_once(owner="responses", work_types=RESPONSE_WORK_TYPES) is not None:
            pass
        with psycopg.connect(info) as connection:
            jobs = {row[0] for row in connection.execute(
                "SELECT id FROM python_processing_jobs WHERE status = 'pending'"
                " AND work_type = 'reconcile_ranked_day' AND (input_json ->> 'boundary_at')::timestamptz = %s",
                (day(4),),
            )}
            assert len(jobs) == 4
            connection.execute(
                "UPDATE python_processing_jobs SET due_at = now() + interval '1 hour'"
                " WHERE status = 'pending' AND id <> ALL(%s)", (list(jobs),),
            )
        process = processor.process_once

        def start_with_days(**options):
            if options["work_types"] == POPULATION_BUILD_WORK_TYPES:
                started.wait(10)
            return process(**options)

        monkeypatch.setattr(processor, "process_once", start_with_days)
        monkeypatch.setattr(reconciliation_db, "complete_days", hold_first_group)
        _continuous(processor, stop, lambda result: stop.set() if result.job_id in jobs else None)
        with psycopg.connect(info) as connection:
            writes = [transaction for _, transaction, _ in _day_writes(connection)]
        story.run_worker()
        board = story.served_board(day(4))
    assert overlapped == [True]
    assert sorted(writes.count(key) for key in set(writes)) == [1, 3]
    assert _ranked(board) == expected


def test_eight_ended_days_share_one_commit_and_publish_the_same_results(
    database_url, archive_server, monkeypatch, tmp_path,
):
    """The first board, and the evidence behind it, must match the one-job worker."""
    tags = ["#" + _tag(3000 + index) for index in range(8)]
    results = []
    commits = []
    for batch in (1, 8):
        with domain_database(database_url) as info, monkeypatch.context() as patch:
            story = _story(info, archive_server, patch, *tags)
            results.append(_save_reset(story, tmp_path, batch))
            with psycopg.connect(info) as connection:
                rows = _day_writes(connection)
                commits.append((len(rows), len({transaction for _, transaction, _ in rows})))

    assert results[0] == results[1]
    assert commits == [(8, 8), (8, 1)]


def test_a_failed_day_group_publishes_each_result_once(
    database_url, archive_server, monkeypatch, tmp_path,
):
    """A failed grouped write must not leave partial results or spend another try."""
    written = []
    finish = claimed_jobs.finish_claims

    def fail_after_save(connection, claims, outcomes):
        finish(connection, claims, outcomes)
        if claims and claims[0].work_type == "reconcile_ranked_day":
            written.extend(player for player, _, _ in _day_writes(connection))
            connection.execute("SELECT 1 / 0")

    monkeypatch.setattr(claimed_jobs, "finish_claims", fail_after_save)
    with domain_database(database_url) as info:
        story = _story(info, archive_server, monkeypatch, "#2PP", "#8PP", "#9PP")
        _save_reset(story, tmp_path, 8)
        with psycopg.connect(info) as connection:
            saved = _day_writes(connection)
    assert len(written) == 3 and sorted(player for player, _, _ in saved) == sorted(written)
    assert [attempts for _, _, attempts in saved] == [1, 1, 1]


def test_running_worker_saves_eight_reset_answers_at_a_time(
    database_url, archive_server, monkeypatch, tmp_path,
):
    """The normal claim limit, not the number of response lanes, caps an available group."""
    tags = ["#" + _tag(5000 + index) for index in range(8)]
    with domain_database(database_url) as info:
        story = _story(info, archive_server, monkeypatch, *tags)
        _, processor, expected = _prepare_reset(story, tmp_path)
        writes = []
        for endpoint in ("profile", "battle_log"):
            with psycopg.connect(info) as connection:
                connection.execute(
                    "UPDATE python_processing_jobs SET due_at = now() + interval '1 hour' WHERE status = 'pending'"
                )
                pending = {row[0] for row in connection.execute(
                    "UPDATE python_processing_jobs SET due_at = now() WHERE status = 'pending'"
                    " AND endpoint = %s RETURNING id", (endpoint,),
                )}
            assert len(pending) == len(tags)
            stop = Event()

            def finished(result, pending=pending, stop=stop):
                pending.discard(result.job_id)
                if not pending:
                    stop.set()

            _continuous(processor, stop, finished)
            with psycopg.connect(info) as connection:
                writes.append(connection.execute(
                    """
                    SELECT count(*), count(DISTINCT saved.xmin::text)
                    FROM observation_processing_outcomes AS saved
                    JOIN collector_observations AS response ON response.id = saved.observation_id
                    WHERE response.endpoint = %s AND response.response_observed_at = %s
                    """, (endpoint, day(4) + READ_AFTER),
                ).fetchone())
        story.run_worker()
        board = story.served_board(day(4))
    assert writes == [(8, 1), (8, 1)]
    assert _ranked(board) == expected


def test_sixteen_reset_profiles_and_logs_each_share_a_commit(
    database_url, archive_server, monkeypatch, tmp_path,
):
    """Grouping Reset answers must not mix up evidence or expand the eight-day limit."""
    tags = ["#" + _tag(4000 + index) for index in range(16)]
    with domain_database(database_url) as info:
        story = _story(info, archive_server, monkeypatch, *tags)
        days = _save_reset(story, tmp_path, 16)
        with psycopg.connect(info) as connection:
            commits = [connection.execute(
                f"SELECT count(*), count(DISTINCT xmin::text) FROM {table} WHERE observed_at = %s",
                (day(4) + READ_AFTER,)).fetchone()
                for table in ("player_profile_effects", "battle_log_observations")]
            transactions = [transaction for _, transaction, _ in _day_writes(connection)]
    assert commits == [(16, 1), (16, 1)]
    assert sorted(transactions.count(key) for key in set(transactions)) == [8, 8]
    assert [(result["attacks"], result["defenses"]) for result in days] == [(1, 1)] * 16


def test_reclaimed_profile_and_rolled_back_logs_finish_once(
    database_url, archive_server, monkeypatch, tmp_path,
):
    """A stale response must not overwrite its new owner, even if its paired log needs recovery."""
    profiles = ingestion.complete_profiles
    finish = claimed_jobs.finish_claims
    released = []
    interrupted = []

    def take_first_profile(database, answers):
        claim, _ = answers[0]
        database.release_claims([claim])
        _, other = story._worker()
        other.process_job(claim.job_id, owner="replacement")
        released.append(claim.attempt_id)
        return profiles(database, answers)

    def interrupt_logs(connection, claims, outcomes):
        finish(connection, claims, outcomes)
        if claims and claims[0].endpoint == "battle_log":
            interrupted.extend(connection.execute(
                "SELECT observation_id FROM battle_log_observations WHERE xmin = pg_current_xact_id()::xid"
            ).fetchall())
            connection.execute("SELECT 1 / 0")

    monkeypatch.setattr(ingestion, "complete_profiles", take_first_profile)
    monkeypatch.setattr(claimed_jobs, "finish_claims", interrupt_logs)
    with domain_database(database_url) as info:
        story = _story(info, archive_server, monkeypatch, "#2PP", "#8PP", "#9PP")
        _save_reset(story, tmp_path, 8)
        with psycopg.connect(info) as connection:
            taken = connection.execute(
                """
                SELECT old.id FROM python_processing_attempts AS old
                JOIN python_processing_attempts AS new ON new.job_id = old.job_id
                JOIN observation_processing_outcomes AS saved ON saved.attempt_id = new.id
                WHERE old.state = 'stale' AND new.lease_owner = 'replacement' AND new.state = 'complete'
                """
            ).fetchall()
            logs = connection.execute(
                "SELECT observation_id FROM battle_log_observations WHERE observed_at = %s",
                (day(4) + READ_AFTER,),
            ).fetchall()
    assert len(released) == 1 and taken == [(released[0],)]
    assert len(interrupted) == 3 and sorted(interrupted) == sorted(logs)
