"""End-to-end: the Reset's own work goes first until its Daily board publishes.

From each swept Reset until its Daily board publishes, and never past
05:45 UTC, worker threads that process no saved responses take the Reset's
day results ahead of the new day's live ones on every claim, and no
background recheck starts (owner decision, 13 Oct 2026). On 13 Oct the
Reset's day results got about half of those threads' jobs and the board
published at 05:46. See ``background_pacing.reset_first_claim``.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta

import psycopg
import pytest
from domain_test_support import domain_database
from reconciliation_postgres_support import _processor
from reset_scenarios_postgres_support import (
    SEASON,
    Story,
    _ranked,
    _story,
    attacks,
    day,
    defenses,
)

from clashlens import (
    background_pacing,
    boundary,
    boundary_publication,
    day_recalculation,
    db,
    queue_refresh,
    ranked_day_inputs,
    reconciliation_db,
    reset_baselines,
    snapshots,
)
from clashlens.archive import SpoolFirstReader
from clashlens.db import Database
from clashlens.in_step import stepped
from clashlens.job_contracts import POPULATION_BUILD_WORK_TYPES, RESPONSE_WORK_TYPES
from clashlens.worker import (
    DERIVED_WITHOUT_BUILDS,
    ObservationProcessor,
    process_until_stopped,
)
from clashlens.worker_claims import ClaimStage

TAGS = ("#2PP", "#8PP", "#9PP", "#PPP")
ABOVE = {"#2PP": 20, "#8PP": 0, "#9PP": 30, "#PPP": 10}
BOARD = [("#9PP", 5360), ("#2PP", 5350), ("#PPP", 5340), ("#8PP", 5330)]
RESET = day(4)


def _at_the_reset(story: Story, monkeypatch, clock: list[datetime]) -> None:
    """Days 2 and 3 saved as on any day; then Day 4's Reset, read at 05:04,
    with each player's first Day 4 attack, at 05:06, read at 05:08, while the worker's
    clock says ``clock[0]``. The Reset queues each player's Day 3 result at
    Reset priority, and their live Day 4 result waits. ``ABOVE`` is how far
    each player is above the lowest: the board has one right order."""
    for tag in TAGS:
        story.players[tag].battles = (
            attacks(day(2), 40, 40) + defenses(day(2), 30, 30)
            + attacks(day(3), 40) + defenses(day(3), 30)
            + attacks(RESET - timedelta(minutes=54), 40)
        )
    story.reset(day(2), {tag: (5300 + ABOVE[tag], SEASON) for tag in TAGS})
    story.reset(day(3), {tag: (5320 + ABOVE[tag], SEASON) for tag in TAGS})
    monkeypatch.setattr(background_pacing, "_now", lambda: clock[0])
    monkeypatch.setattr(background_pacing, "_open_window", [])

    def ended_day_priority(start: datetime) -> int:
        ended = start + timedelta(days=1)
        return db.PYTHON_RESET_PRIORITY if ended <= clock[0] < ended + timedelta(days=1) \
            else db.PYTHON_LIVE_PRIORITY

    for module in (boundary, snapshots, reset_baselines, day_recalculation, reconciliation_db):
        monkeypatch.setattr(module, "ended_day_priority", ended_day_priority)
    story.reset(RESET, {tag: (5330 + ABOVE[tag], SEASON) for tag in TAGS}, run=False)
    for tag in TAGS:
        story.read(tag, RESET + timedelta(minutes=8))
    # The live Day 4 result each 05:08 battle log queues in production; the
    # database's clock is past Day 4, so it queues none here itself.
    with psycopg.connect(story.connection_info) as connection:
        connection.execute(
            """
            INSERT INTO python_processing_jobs_worker (observation_id, work_type,
                deduplication_key, input_json, state, due_at, parser_version,
                processing_version, domain_rule_version, analytics_rule_version, priority)
            SELECT NULL, 'reconcile_ranked_day', 'reconcile:live:' || player.id, jsonb_build_object(
                       'player_id', player.id, 'ranked_day_start', %s::text,
                       'trigger', 'live_battle_projection'),
                   'pending', clock_timestamp(), job.parser_version, job.processing_version,
                   job.domain_rule_version, job.analytics_rule_version, %s
            FROM players AS player, (SELECT * FROM python_processing_jobs_worker
                                     WHERE work_type = 'reconcile_ranked_day' LIMIT 1) AS job
            WHERE player.normalized_tag = ANY(%s)
            """,
            (RESET.strftime("%Y-%m-%dT%H:%M:%SZ"), db.PYTHON_LIVE_PRIORITY, list(TAGS)),
        )


def _lane(processor, kinds: tuple[str, ...], claims: int | None = None) -> list[tuple]:
    """One worker thread claiming ``kinds`` until idle, or ``claims`` jobs:
    each finished job's priority and type."""
    done: list[tuple] = []
    while claims is None or len(done) < claims:
        result = processor.process_once(owner="story.lane-9", work_types=kinds)
        if result is None:
            break
        with processor.database.pool.connection() as connection:
            done.append(connection.execute(
                "SELECT priority, work_type FROM python_processing_jobs WHERE id = %s",
                (result.job_id,)).fetchone())
    return done


def _days(done: list[tuple]) -> list[int]:
    return [priority for priority, kind in done if kind == "reconcile_ranked_day"]


def _published(connection_info: str) -> bool:
    with psycopg.connect(connection_info) as connection:
        return connection.execute(
            "SELECT EXISTS (SELECT FROM boundary_publication_generations"
            " WHERE boundary_at = %s AND snapshot_state = 'published')", (RESET,)).fetchone()[0]


def _board(story: Story) -> list[tuple[str, int]]:
    """The served board's players and trophies, first place first."""
    return list(_ranked(story.served_board(RESET)).items())


def _windows(capsys) -> list[dict]:
    return [line for line in map(json.loads, (
        text for text in capsys.readouterr().out.splitlines() if text.startswith("{")))
        if line.get("event") == "reset_first_window"]


def test_reset_day_results_go_first_and_rechecks_wait_for_the_board(
    database_url: str, archive_server, monkeypatch, capsys
) -> None:
    """At 05:10 the day-result thread takes all 4 of the Reset's day results
    before any of the new day's, and no recheck until the board publishes;
    once it has, the thread runs the rechecks."""
    clock = [RESET + timedelta(minutes=10)]
    with domain_database(database_url) as connection_info:
        story = _story(connection_info, archive_server, monkeypatch, *TAGS)
        _at_the_reset(story, monkeypatch, clock)
        database, processor = _processor(connection_info, archive_server)
        try:
            queue_refresh.queue_recheck(database, "story", day(3), spread=timedelta(0))
            capsys.readouterr()
            _lane(processor, RESPONSE_WORK_TYPES)
            before_board = _lane(processor, DERIVED_WITHOUT_BUILDS)
            for _ in range(20):
                boundary_publication.reevaluate_boundary_publications(database)
                if _published(connection_info) or not _lane(processor, POPULATION_BUILD_WORK_TYPES):
                    break
            published = _published(connection_info)
            after_board = _lane(processor, DERIVED_WITHOUT_BUILDS)
        finally:
            database.close()
        windows = _windows(capsys)

    days = _days(before_board)
    assert days.count(db.PYTHON_RESET_PRIORITY) == len(TAGS)
    assert days.count(db.PYTHON_LIVE_PRIORITY) >= len(TAGS)
    assert days == sorted(days, reverse=True), "a live day result went before the Reset's"
    assert queue_refresh.DAY_RECHECK_PRIORITY not in days
    assert published
    assert _days(after_board).count(queue_refresh.DAY_RECHECK_PRIORITY) >= len(TAGS)
    assert [(line["status"], line.get("reason")) for line in windows] == [
        ("started", None), ("ended", "published")]
    assert windows[0]["boundary_at"] == RESET.isoformat()


def test_a_stuck_board_holds_live_results_and_rechecks_only_until_0545(
    database_url: str, archive_server, monkeypatch, capsys
) -> None:
    """The board never builds. Until 05:45 the day-result thread takes the
    Reset's day results first; from 05:45 it takes turns with the new day's
    live results again, and rechecks run, although the board has not
    published."""
    clock = [RESET + timedelta(minutes=10)]
    with domain_database(database_url) as connection_info:
        story = _story(connection_info, archive_server, monkeypatch, *TAGS)
        _at_the_reset(story, monkeypatch, clock)
        database, processor = _processor(connection_info, archive_server)
        try:
            queue_refresh.queue_recheck(database, "story", day(3), spread=timedelta(0))
            capsys.readouterr()
            _lane(processor, RESPONSE_WORK_TYPES)
            before_cap = _lane(processor, DERIVED_WITHOUT_BUILDS, claims=2)
            clock[0] = RESET + background_pacing.RESET_FIRST_CAP
            after_cap = _lane(processor, DERIVED_WITHOUT_BUILDS)
            published = _published(connection_info)
        finally:
            database.close()
        windows = _windows(capsys)

    assert _days(before_cap) == [db.PYTHON_RESET_PRIORITY] * 2
    days = _days(after_cap)
    assert sorted(days[:2]) == [db.PYTHON_LIVE_PRIORITY, db.PYTHON_RESET_PRIORITY]
    assert days.count(queue_refresh.DAY_RECHECK_PRIORITY) >= len(TAGS)
    assert not published
    assert [(line["status"], line.get("reason")) for line in windows] == [
        ("started", None), ("ended", "cap")]


# Claims one response thread makes before the board is checked: enough for
# all 8 of the Reset's responses on 3 claims in 4, not on every other claim.
RESPONSE_BUDGET = 10


@contextmanager
def _reset_responses_wait(
    database_url: str, archive_server, monkeypatch, clock: list[datetime],
) -> Iterator[Story]:
    """At ``clock[0]``, each player's Reset profile and battle log wait at Reset
    priority, beside their live profile and battle log read at 05:08 and
    05:09: 16 responses."""
    with domain_database(database_url) as connection_info:
        story = _story(connection_info, archive_server, monkeypatch, *TAGS)
        _at_the_reset(story, monkeypatch, clock)
        for tag in TAGS:
            story.read(tag, RESET + timedelta(minutes=9), trophies=5370 + ABOVE[tag])
        # The collector queues a sweep's own responses at Reset priority.
        with psycopg.connect(connection_info) as connection:
            connection.execute(
                """
                UPDATE python_processing_jobs SET priority = %s
                WHERE observation_id IN (
                    SELECT unnest(ARRAY[work.profile_observation_id,
                                        work.battle_log_observation_id])
                    FROM collector_work AS work
                    JOIN collector_reset_sweeps AS sweep ON sweep.id = work.sweep_id
                    WHERE sweep.boundary_at = %s)
                """,
                (db.PYTHON_RESET_PRIORITY, RESET),
            )
        yield story


def _board_after_a_response_budget(
    database_url: str, archive_server, monkeypatch, at: datetime, batch: int,
    budget: int = RESPONSE_BUDGET,
) -> tuple[list[int], bool, list[tuple[str, int]] | None, list[tuple[str, int]]]:
    """The response thread takes ``budget`` of the waiting responses, alone
    or, when ``batch`` is over 1, through a continuous worker's batched
    claims, then the day-result and build threads run until idle. Returns the responses'
    priorities in claim order, whether the board published, the board then
    served, and the board served once all the work is done."""
    with _reset_responses_wait(database_url, archive_server, monkeypatch, [at]) as story:
        connection_info = story.connection_info
        database, processor = _processor(connection_info, archive_server)
        processor.claim_batch = batch
        try:
            responses = [priority for priority, _ in _lane(
                processor, RESPONSE_WORK_TYPES, claims=budget)]
            processor.release_batched_claims()
            for _ in range(20):
                boundary_publication.reevaluate_boundary_publications(database)
                if _published(connection_info) or not (
                        _lane(processor, DERIVED_WITHOUT_BUILDS)
                        + _lane(processor, POPULATION_BUILD_WORK_TYPES)):
                    break
            published = _published(connection_info)
            first = _board(story) if published else None
        finally:
            database.close()
        story.run_worker()
        return responses, published, first, _board(story)


@pytest.mark.parametrize("batch", [1, 2])
def test_reset_battle_logs_take_three_claims_in_four_until_0530(
    database_url: str, archive_server, monkeypatch, batch: int,
) -> None:
    """At 05:10, with the board waiting, the response thread takes the
    Reset's responses first on 3 claims in 4: all 8 within 10 claims, so
    the board publishes, with the members, trophies and order it has once
    every job is done, and 2 live responses still go through. Before, it
    took them on every other claim, 5 of 10, and the board waited."""
    responses, published, first, final = _board_after_a_response_budget(
        database_url, archive_server, monkeypatch, RESET + timedelta(minutes=10), batch)

    assert published, f"{responses.count(db.PYTHON_RESET_PRIORITY)} of the Reset's 8 responses"
    assert first == final == BOARD
    assert responses.count(db.PYTHON_RESET_PRIORITY) == 2 * len(TAGS)
    assert responses.count(db.PYTHON_LIVE_PRIORITY) == RESPONSE_BUDGET - 2 * len(TAGS)


@pytest.mark.parametrize("batch", [1, 2])
def test_from_0530_reset_battle_logs_take_every_other_claim_again(
    database_url: str, archive_server, monkeypatch, batch: int,
) -> None:
    """At 05:30, though the board still waits, the response thread takes
    the Reset's responses first on every other claim again: 4 of 8, and
    the board waits for the rest."""
    responses, published, _, final = _board_after_a_response_budget(
        database_url, archive_server, monkeypatch, RESET + timedelta(minutes=30), batch,
        budget=8)

    assert responses.count(db.PYTHON_RESET_PRIORITY) == 4
    assert not published
    assert final == BOARD


@contextmanager
def _worker_running(story: Story, *, owner: str = "worker", batch: int, lease_seconds: int = 60,
                    idle_seconds: float = 0.05,
                    prepare: Callable = lambda _database, _processor: None) -> Iterator[None]:
    """A continuous worker of 2 response and 3 day-result threads, one of
    which also builds, with one connection each, and its publication checks
    and returns on connections of their own; stopped at the end."""
    database, processor = _processor(story.connection_info, story.archive_server)
    database.pool.resize(1, 5)
    maintenance = processor.release_database = Database(story.connection_info, max_size=2)
    processor.claim_batch = batch
    prepare(database, processor)
    stop = threading.Event()
    worker = threading.Thread(target=process_until_stopped, args=(processor,), kwargs={
        "concurrency": 5, "response_lanes": 2, "owner": owner, "lease_seconds": lease_seconds,
        "stop_requested": stop, "idle_seconds": idle_seconds, "claims_ready": lambda: True,
        "maintain": lambda _turns: boundary_publication.reevaluate_boundary_publications(maintenance),
        "on_result": lambda _result: None})
    worker.start()
    try:
        yield
    finally:
        stop.set()
        worker.join(30)
        database.close()
        maintenance.close()
    assert not worker.is_alive()


def _until(reached: Callable[[], bool], seconds: float = 60) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if reached():
            return True
        time.sleep(0.05)
    return False


def _query(story: Story, query: str, *params: object) -> list[tuple]:
    with psycopg.connect(story.connection_info) as connection:
        return connection.execute(query, params).fetchall()


def _responses_completed(story: Story) -> list[int]:
    """How many times each of the 16 responses completed."""
    return [row[0] for row in _query(
        story, """
        SELECT count(attempt.id) FILTER (WHERE attempt.state::text = 'complete')
        FROM python_processing_jobs AS job
        JOIN collector_observations AS observation ON observation.id = job.observation_id
        LEFT JOIN python_processing_attempts AS attempt ON attempt.job_id = job.id
        WHERE observation.response_observed_at >= %s GROUP BY job.id
        """, RESET)]


def _assert_nothing_lost(story: Story) -> None:
    """Every response completed once, no job ran to completion twice, none
    failed or is still leased, and the board shows every player's end in order."""
    assert _responses_completed(story) == [1] * 16
    assert _query(story, "SELECT job_id FROM python_processing_attempts"
                         " WHERE state::text = 'complete' GROUP BY job_id HAVING count(*) > 1") == []
    assert _query(story, "SELECT id FROM python_processing_jobs"
                         " WHERE status::text IN ('failed', 'leased')") == []
    assert _board(story) == BOARD


def _hold_a_batch(story: Story, lease_seconds: int) -> tuple:
    """A worker that finished one response of a batch of 8, has a second
    running and holds six more for its busy threads. Returns its database,
    its processor and the seven jobs it leases."""
    database, processor = _processor(story.connection_info, story.archive_server)
    processor.claim_batch = 8
    first = processor.process_once(owner="first", lease_seconds=lease_seconds,
                                   work_types=RESPONSE_WORK_TYPES)
    assert first is not None and first.outcome == "processed"
    running = processor._claim_next(owner="first", lease_seconds=lease_seconds,
                                    work_types=RESPONSE_WORK_TYPES)
    leased = [row[0] for row in _query(
        story, "SELECT id FROM python_processing_jobs WHERE status = 'leased'")]
    assert running.job_id in leased
    assert processor.claims.held(RESPONSE_WORK_TYPES)[ClaimStage.BUFFERED] == 6
    assert len(leased) == 7
    return database, processor, leased


def test_busy_threads_pick_full_batches_until_the_board_publishes(
    database_url: str, archive_server, monkeypatch,
) -> None:
    """At 05:10 responses are picked four at a time, though only two threads
    run them, until the Reset's last one is picked: the board cannot publish
    sooner. It publishes with every player and all 16 are finished. Before, a busy worker picked one job at a time: on 22 Dec 2026
    that took 14,711 seconds of its threads' time from 05:03:40 to 05:37."""
    picked: list[list[int]] = []

    def count_picks(database, _processor) -> None:
        claim_jobs = database.claim_jobs

        def counted(**options):
            claims = claim_jobs(**options)
            if claims and options["work_types"] == RESPONSE_WORK_TYPES:
                picked.append([claim.job_id for claim in claims])
            return claims

        database.claim_jobs = counted

    with _reset_responses_wait(
            database_url, archive_server, monkeypatch, [RESET + timedelta(minutes=10)]) as story:
        reset = {row[0] for row in _query(
            story, "SELECT id FROM python_processing_jobs WHERE status = 'pending'"
                   " AND work_type = 'process_observation' AND priority = %s",
            db.PYTHON_RESET_PRIORITY)}
        with _worker_running(story, batch=4, prepare=count_picks):
            assert _until(lambda: _published(story.connection_info))
            assert _until(lambda: sum(_responses_completed(story)) == 16)
        _assert_nothing_lost(story)
    last = max(n for n, jobs in enumerate(picked) if reset.intersection(jobs))
    assert len(reset) == 2 * len(TAGS)
    assert [len(jobs) for jobs in picked[:last + 1]] == [4] * (last + 1)


def test_a_killed_workers_batch_is_finished_once_after_a_restart(
    database_url: str, archive_server, monkeypatch,
) -> None:
    """The worker is killed with one response running and six more leased for
    its busy threads. Once their leases run out the restarted worker finishes
    each once, and the board has every player."""
    with _reset_responses_wait(
            database_url, archive_server, monkeypatch, [RESET + timedelta(minutes=10)]) as story:
        database, _killed, leased = _hold_a_batch(story, lease_seconds=60)
        database.close()
        with psycopg.connect(story.connection_info) as connection:
            connection.execute(
                "UPDATE python_processing_jobs SET lease_expires_at = clock_timestamp()"
                " WHERE id = ANY(%s)", (leased,))
        with _worker_running(story, owner="restarted", batch=8):
            assert _until(lambda: _published(story.connection_info))
            assert _until(lambda: sum(_responses_completed(story)) == 16)
        _assert_nothing_lost(story)
        assert _query(story, "SELECT DISTINCT split_part(lease_owner, '.', 1)"
                             " FROM python_processing_attempts WHERE job_id = ANY(%s)"
                             " AND state::text = 'complete'", leased) == [("restarted",)]


def test_a_job_on_its_last_try_never_waits_for_a_busy_thread(
    database_url: str, archive_server, monkeypatch,
) -> None:
    """Every second waiting response has used 2 of its 3 tries. A worker is
    killed with a batch waiting for its busy threads: a last try among them
    would fail for good though no thread started it."""
    with _reset_responses_wait(
            database_url, archive_server, monkeypatch, [RESET + timedelta(minutes=10)]) as story:
        with psycopg.connect(story.connection_info) as connection:
            connection.execute("""
                UPDATE python_processing_jobs AS job SET attempt_count = 2
                FROM (SELECT job.id, row_number() OVER (ORDER BY job.id) AS n
                      FROM python_processing_jobs AS job
                      JOIN collector_observations AS observation ON observation.id = job.observation_id
                      WHERE observation.response_observed_at >= %s) AS waiting
                WHERE job.id = waiting.id AND waiting.n %% 2 = 0
                """, (RESET,))
        database, processor = _processor(story.connection_info, story.archive_server)
        processor.claim_batch = 8
        assert processor.process_once(
            owner="first", lease_seconds=60, work_types=RESPONSE_WORK_TYPES).outcome == "processed"
        waiting = processor.claims.held(RESPONSE_WORK_TYPES)[ClaimStage.BUFFERED]
        database.close()
        with psycopg.connect(story.connection_info) as connection:
            expired = connection.execute(
                "UPDATE python_processing_jobs SET lease_expires_at = clock_timestamp()"
                " WHERE status = 'leased'").rowcount
        with _worker_running(story, owner="restarted", batch=8):
            assert _until(lambda: _published(story.connection_info))
            assert _until(lambda: sum(_responses_completed(story)) == 16)
        assert waiting == expired > 0
        _assert_nothing_lost(story)


def test_batches_are_one_job_a_free_thread_from_0545_on(
    database_url: str, archive_server, monkeypatch,
) -> None:
    """The first pick at 05:44 takes eight jobs for one thread. From 05:45,
    though the board still waits, no pick takes more than the thread can
    start, whether from the newest-first plan or not."""
    clock = [RESET + timedelta(minutes=44)]
    with _reset_responses_wait(database_url, archive_server, monkeypatch, clock) as story:
        database, processor = _processor(story.connection_info, story.archive_server)
        processor.claim_batch = 8
        waiting = []
        try:
            for finished in range(16):
                if finished == 8:
                    clock[0] = RESET + background_pacing.RESET_FIRST_CAP
                assert processor.process_once(
                    owner="first", lease_seconds=60, work_types=RESPONSE_WORK_TYPES) is not None
                waiting.append(processor.claims.held(RESPONSE_WORK_TYPES)[ClaimStage.BUFFERED])
        finally:
            database.close()
    assert waiting == [7, 6, 5, 4, 3, 2, 1, 0] + [0] * 8


def test_a_worker_drops_the_batch_another_worker_took_over(
    database_url: str, archive_server, monkeypatch,
) -> None:
    """A worker's threads stall until the leases of its batch run out, and a
    second worker finishes those jobs and publishes the board. The first then
    goes on: it drops all six and runs none again."""
    with _reset_responses_wait(
            database_url, archive_server, monkeypatch, [RESET + timedelta(minutes=10)]) as story:
        database, stalled, leased = _hold_a_batch(story, lease_seconds=2)
        try:
            with _worker_running(story, owner="second", batch=8):
                assert _until(lambda: _published(story.connection_info))
                assert _until(lambda: sum(_responses_completed(story)) == 16)
            assert stalled.claims.held(RESPONSE_WORK_TYPES)[ClaimStage.BUFFERED] == 6
            assert stalled.process_once(
                owner="first", lease_seconds=2, work_types=RESPONSE_WORK_TYPES) is None
            assert stalled.claims.held(RESPONSE_WORK_TYPES)[ClaimStage.BUFFERED] == 0
        finally:
            database.close()
        _assert_nothing_lost(story)
        assert _query(story, "SELECT DISTINCT split_part(lease_owner, '.', 1)"
                             " FROM python_processing_attempts WHERE job_id = ANY(%s)"
                             " AND state::text = 'complete'", leased) == [("second",)]


@pytest.mark.parametrize("idle_seconds", [0.05, 5])
def test_jobs_leased_for_stuck_threads_are_given_back_with_no_try_used(
    database_url: str, archive_server, monkeypatch, idle_seconds: float,
) -> None:
    """All five threads are stuck in the database, each holding a connection,
    with more jobs leased for them. Half a lease later another worker can take
    every job no thread started, and none has used one of its 3 tries, as it
    would have once its lease ran out, even when idle threads wait 5 seconds,
    longer than the 4-second lease."""
    stuck, go_on = [], threading.Event()

    def stick(database, processor) -> None:
        process = processor._process_claim

        def stuck_job(claim, **options):
            if not go_on.is_set():
                with database.connection():
                    stuck.append(claim.job_id)
                    assert go_on.wait(60)
            return process(claim, **options)

        processor._process_claim = stuck_job

    def leased() -> list[int]:
        return sorted(row[0] for row in _query(
            story, "SELECT id FROM python_processing_jobs WHERE status = 'leased'"))

    with _reset_responses_wait(
            database_url, archive_server, monkeypatch, [RESET + timedelta(minutes=10)]) as story:
        try:
            with _worker_running(story, batch=8, lease_seconds=4, idle_seconds=idle_seconds,
                                 prepare=stick):
                assert _until(lambda: len(stuck) == 5, 10)
                assert len(leased()) > 5
                assert _until(lambda: leased() == sorted(stuck), 3.5)
                given_back = _query(
                    story, "SELECT DISTINCT status::text, attempt_count FROM python_processing_jobs"
                           " WHERE id IN (SELECT job_id FROM python_processing_attempts"
                           " WHERE failure_category = 'claim_released')")
                go_on.set()
                assert _until(lambda: _published(story.connection_info))
                assert _until(lambda: sum(_responses_completed(story)) == 16)
        finally:
            go_on.set()
        assert given_back == [("pending", 0)]
        _assert_nothing_lost(story)


def _run_one_lane(
    story: Story, archive_server, spool_root, batch: int, lanes: tuple[tuple[str, ...], ...] = (
        RESPONSE_WORK_TYPES, DERIVED_WITHOUT_BUILDS, POPULATION_BUILD_WORK_TYPES),
) -> None:
    """One worker thread takes ``batch`` jobs at a time, responses, then
    results, then builds, or only ``lanes``, until idle. It reads responses
    from this machine's disk, as production's worker does."""
    database, processor = _processor(story.connection_info, story.archive_server)
    processor.claim_batch = batch
    processor.archive = SpoolFirstReader(
        processor.archive, spool_root=str(spool_root), validate_database=False)
    for key, body in archive_server[3].objects.items():
        processor.archive.spool.publish(body, key.rsplit("/", 1)[1])
    try:
        finished = True
        while finished:
            boundary_publication.reevaluate_boundary_publications(database)
            finished = False
            for kinds in lanes:
                while processor.process_once(
                        owner="story.lane-9", work_types=kinds, others=[]) is not None:
                    finished = True
    finally:
        database.close()


def _saved_together(story: Story, table: str, only: str) -> int:
    """The most of these rows one transaction saved."""
    return _query(story, f"SELECT count(*) AS n FROM {table} WHERE {only}"
                         " GROUP BY xmin ORDER BY n DESC LIMIT 1")[0][0]


def _without_ids(value):
    """A saved result less what names its rows: IDs, hashes of them and times
    they were saved."""
    if isinstance(value, dict):
        return {key: _without_ids(part) for key, part in value.items()
                if not key.endswith((
                    "id", "ids", "hash", "created_at", "version", "identity", "identities", "evidence_key"))}
    return [_without_ids(part) for part in value] if isinstance(value, list | tuple) else value


def _saved_results(story: Story) -> dict[str, list[tuple]]:
    """What the Reset left behind, with no database IDs or times: its board,
    each player's newest day results with the evidence saved for them, their
    battles, their Reset readings and every job with how it ended."""
    newest_days = """
        SELECT DISTINCT ON (player.normalized_tag, day.ranked_day_start)
               player.normalized_tag, day.ranked_day_start::text,
               to_jsonb(day)
        FROM ranked_day_versions AS day JOIN players AS player ON player.id = day.player_id
        ORDER BY player.normalized_tag, day.ranked_day_start, day.version DESC"""
    battles = """
        SELECT battle.ranked_day_start::text, attacker.normalized_tag, defender.normalized_tag,
               battle.disagreement_state::text,
               (SELECT array_agg(side.perspective::text ORDER BY side.perspective::text)
                FROM battle_perspectives AS side WHERE side.battle_id = battle.id),
               (SELECT count(*) FROM battle_army_decodes AS army
                WHERE army.battle_id = battle.id AND army.is_active)
        FROM legend_battles AS battle
        JOIN players AS attacker ON attacker.id = battle.attacker_player_id
        JOIN players AS defender ON defender.id = battle.defender_player_id
        ORDER BY 1, 2, 3, 4, 5"""
    readings = """
        SELECT player.normalized_tag, pair.boundary_at::text, pair.state::text, pair.failure_reasons
        FROM reset_baseline_evidence AS pair JOIN players AS player ON player.id = pair.player_id
        WHERE pair.version = (SELECT max(version) FROM reset_baseline_evidence AS later
                              WHERE later.collector_work_id = pair.collector_work_id)
        ORDER BY 1, 2"""
    jobs = """
        SELECT job.work_type::text, job.input_json ->> 'trigger', job.input_json ->> 'ranked_day_start',
               source.endpoint::text, player.normalized_tag, job.status::text, job.outcome::text,
               job.failure_category, count(*)
        FROM python_processing_jobs AS job
        LEFT JOIN collector_observations AS source ON source.id = job.observation_id
        LEFT JOIN players AS player
          ON player.id = COALESCE((job.input_json ->> 'player_id')::bigint, source.player_id)
        GROUP BY 1, 2, 3, 4, 5, 6, 7, 8 ORDER BY 1, 2, 3, 4, 5, 6, 7, 8"""
    return {"board": _board(story), "days": _without_ids(_query(story, newest_days)),
            "battles": _query(story, battles), "readings": _query(story, readings),
            "jobs": _query(story, jobs)}


def _reset_saved_by(database_url: str, archive_server, monkeypatch, spool_root, batch: int,
                    alter: Callable[[Story], None] = lambda _story: None) -> tuple:
    """The Reset's saved results with ``batch`` jobs claimed at a time, and
    how many players' profiles, battle logs and ended days one transaction
    saved."""
    with _reset_responses_wait(
            database_url, archive_server, monkeypatch, [RESET + timedelta(minutes=10)]) as story:
        alter(story)
        _run_one_lane(story, archive_server, spool_root, batch)
        assert _published(story.connection_info)
        _assert_nothing_lost(story)
        together = [_saved_together(story, table, only) for table, only in (
            ("player_profile_effects", f"observed_at = '{RESET + timedelta(minutes=4)}'"),
            ("battle_log_observations", f"observed_at = '{RESET + timedelta(minutes=4)}'"),
            ("ranked_day_versions", f"ranked_day_start = '{day(3)}'"))]
        story.run_worker()
        return _saved_results(story), together


def test_a_reset_saved_together_is_the_reset_saved_one_by_one(
    database_url: str, archive_server, monkeypatch, tmp_path,
) -> None:
    """The Reset's 4 ended days are worked out together, all 4 players' rows
    saved by one transaction, and leave the board, day results, battles and
    Reset readings they leave when each job runs alone."""
    alone, one = _reset_saved_by(database_url, archive_server, monkeypatch, tmp_path, batch=1)
    together, several = _reset_saved_by(database_url, archive_server, monkeypatch, tmp_path, batch=8)

    assert (one, several) == ([1, 1, 1], [1, 1, 4])
    assert together == alone
    assert alone["board"] == BOARD


def test_one_players_error_undoes_no_other_players_reset(
    database_url: str, archive_server, monkeypatch, tmp_path, capsys,
) -> None:
    """Working out one player's ended day fails the first time, once other
    players' results are written in the same transaction: those are undone,
    each player is then saved on its own, and nothing is lost or saved twice.
    A player keeps its claim however long it waits for those before it."""
    calculate, worked_out, undone = reconciliation_db.recalculate_ranked_day, [], []
    run_alone, waiting_leases = ObservationProcessor._process_claim, []

    @stepped
    def fail_the_third(database, connection, **day_of):
        result = yield from calculate.steps(database, connection, **day_of)
        worked_out.append(day_of["day_start"])
        if worked_out.count(day(3)) == 3 and not undone:
            undone.extend(connection.execute(
                "SELECT player_id FROM ranked_day_versions WHERE ranked_day_start = %s"
                " AND player_id <> %s AND xmin = pg_current_xact_id()::xid",
                (day(3), day_of["player_id"])).fetchall())
            raise RuntimeError("one player's error")
        return result

    def slowly(story, processor, claim, **lease):
        with psycopg.connect(story.connection_info, autocommit=True) as connection:
            waiting_leases.extend(row[0] for row in connection.execute(
                "UPDATE python_domain.python_processing_jobs_worker AS job"
                " SET lease_expires_at = clock_timestamp() + interval '10 seconds'"
                " FROM python_domain.python_processing_jobs_worker AS before"
                " WHERE job.state = 'leased' AND job.id <> %s AND before.id = job.id"
                " AND job.input_json ->> 'ranked_day_start' = %s"
                " RETURNING extract(epoch FROM before.lease_expires_at - clock_timestamp())",
                (claim.job_id, claim.input_json.get("ranked_day_start"))))
        return run_alone(processor, claim, **lease)

    def alter(story: Story) -> None:
        monkeypatch.setattr(reconciliation_db, "recalculate_ranked_day", fail_the_third)
        monkeypatch.setattr(ObservationProcessor, "_process_claim",
                            lambda *claim, **lease: slowly(story, *claim, **lease))

    after_error, together = _reset_saved_by(
        database_url, archive_server, monkeypatch, tmp_path, batch=8, alter=alter)
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()
             if line.startswith("{")]

    assert len(undone) >= 2 and after_error["board"] == BOARD
    assert together == [1, 1, 1]
    assert min(waiting_leases) > 14
    assert [line["error"] for line in lines if line.get("event") == "jobs_in_step"] == ["RuntimeError"]


def test_jobs_out_of_time_together_lose_no_try(
    database_url: str, archive_server, monkeypatch, tmp_path,
) -> None:
    """The database's time limit stops the 4 ended days' shared transaction,
    perhaps after their claims ran out: they are handed back to run later,
    with no try used, and the board is then published."""
    calculate, stopped = reconciliation_db.recalculate_ranked_day, []

    @stepped
    def out_of_time_once(database, connection, **day_of):
        if not stopped:
            stopped.append(day_of["player_id"])
            raise psycopg.errors.QueryCanceled("canceling statement due to statement timeout")
        return (yield from calculate.steps(database, connection, **day_of))

    handed_back = """python_processing_jobs_worker
        WHERE state = 'waiting_dependency' AND failure_category = 'database_timeout'"""
    with _reset_responses_wait(
            database_url, archive_server, monkeypatch, [RESET + timedelta(minutes=10)]) as story:
        monkeypatch.setattr(reconciliation_db, "recalculate_ranked_day", out_of_time_once)
        _run_one_lane(story, archive_server, tmp_path, batch=8)
        tries = _query(story, f"SELECT attempt_count - dependency_deferral_count FROM {handed_back}")
        with psycopg.connect(story.connection_info) as connection:
            connection.execute("SET search_path = python_domain")
            connection.execute(handed_back.replace(
                "python_processing_jobs_worker", "UPDATE python_processing_jobs_worker SET due_at = now()", 1))
        _run_one_lane(story, archive_server, tmp_path, batch=8)
        assert tries == [(0,)] * 4
        assert _published(story.connection_info)
        _assert_nothing_lost(story)


@pytest.mark.parametrize("batch", [1, 8])
def test_a_day_calculated_while_the_day_before_is_saved_starts_from_its_result(
    database_url: str, archive_server, monkeypatch, tmp_path, batch: int,
) -> None:
    """One worker calculating Day 4 has just read that Day 3 has no result
    when another saves each player's Day 3 at its Reset. Neither sees what the
    other saves, yet every day ends as it does when Day 3 is saved first."""
    usual, _ = _reset_saved_by(database_url, archive_server, monkeypatch, tmp_path, batch=batch)
    read, day_3_saved, before = ranked_day_inputs.load_previous_day, threading.Event(), []

    @stepped
    def slow_after_reading(connection, player_id, ranked_day):
        previous = yield from read.steps(connection, player_id, ranked_day)
        if threading.current_thread() is not threading.main_thread() and not before:
            before.append((ranked_day.start, previous))
            assert day_3_saved.wait(60)
        return previous

    with _reset_responses_wait(
            database_url, archive_server, monkeypatch, [RESET + timedelta(minutes=10)]) as story:

        def later(which: str) -> None:
            with psycopg.connect(story.connection_info) as connection:
                connection.execute(
                    f"""UPDATE python_processing_jobs_worker
                    SET due_at = now() + ({which})::integer * interval '1 day'
                    WHERE work_type = 'reconcile_ranked_day' AND state IN ('pending', 'waiting_retry')""",
                    {"day_3": f"{day(3):%Y-%m-%dT%H:%M:%SZ}"})

        _run_one_lane(story, archive_server, tmp_path, batch, lanes=(RESPONSE_WORK_TYPES,))
        later("input_json ->> 'ranked_day_start' = %(day_3)s")
        monkeypatch.setattr(ranked_day_inputs, "load_previous_day", slow_after_reading)
        other = threading.Thread(target=_run_one_lane, args=(story, archive_server, tmp_path, batch),
                                 kwargs={"lanes": (DERIVED_WITHOUT_BUILDS,)})
        other.start()
        assert _until(lambda: bool(before))
        later("input_json ->> 'ranked_day_start' <> %(day_3)s")
        _run_one_lane(story, archive_server, tmp_path, batch, lanes=(DERIVED_WITHOUT_BUILDS,))
        day_3_saved.set()
        other.join(60)
        assert not other.is_alive()
        later("FALSE")
        _run_one_lane(story, archive_server, tmp_path, batch)
        story.run_worker()
        saved = _saved_results(story)
        _assert_nothing_lost(story)

    assert before == [(RESET, None)]
    assert saved["days"] == usual["days"]
    assert saved["board"] == usual["board"] == BOARD
