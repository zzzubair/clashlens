"""One job's unexpected error fails only that job, within its attempts,
while the worker's other lanes keep working through to the Daily board.

Issue #743: the worker kept an error inside its job only for a daily
result, and only an AssertionError, KeyError, TypeError or ValueError. Any
other error left its lane, every lane of the process stopped claiming and
the process exited, again on each retry of the same job.
"""

from __future__ import annotations

import threading
from datetime import timedelta
from threading import Event, Semaphore
from time import monotonic

import psycopg
import pytest
from domain_test_support import domain_database, text
from reconciliation_postgres_support import _processor
from reset_scenarios_postgres_support import (
    READ_AFTER,
    SEASON,
    Story,
    _ranked,
    _story,
    attacks,
    day,
)

from clashlens import (
    battle_ingestion,
    boundary_publication,
    league_decider,
    reconciliation_db,
)
from clashlens.db import Database
from clashlens.worker import process_until_stopped

A, B, FAULTY = "#2PP", "#8PP", "#2QQ"
UNFINISHED = "('pending', 'leased', 'waiting_retry', 'waiting_dependency')"


def _run_lanes(story: Story) -> None:
    """Run the worker as ``worker --run-forever --concurrency 3`` does: two
    response lanes and one derived lane, beside a maintenance timer that
    decides the weekly league record and runs the publication check on the
    derived lane's turn. The timer also makes each waiting job due at once,
    as time passing would. Stops once no job has been left to run for a
    second, or after two minutes."""
    database, processor = _processor(story.connection_info, story.archive_server)
    timer = Database(story.connection_info)
    stop = Event()

    def maintain(derived_turns: Semaphore) -> None:
        if not derived_turns.acquire(blocking=False):
            return
        try:
            league_decider.decide_due(timer)
            boundary_publication.reevaluate_boundary_publications(timer)
            with timer.pool.connection() as connection:
                connection.execute(
                    "UPDATE python_processing_jobs SET due_at = now()"
                    f" WHERE status IN {UNFINISHED} AND due_at > now()"
                )
        finally:
            derived_turns.release()

    def stop_when_idle() -> None:
        idle_since, deadline = None, monotonic() + 120
        while not stop.wait(0.2) and monotonic() < deadline:
            with psycopg.connect(story.connection_info) as connection:
                busy = connection.execute(
                    f"SELECT count(*) FROM python_processing_jobs WHERE status IN {UNFINISHED}"
                ).fetchone()[0]
            idle_since = None if busy else idle_since or monotonic()
            if idle_since is not None and monotonic() - idle_since >= 1:
                break
        stop.set()

    watcher = threading.Thread(target=stop_when_idle, daemon=True)
    watcher.start()
    try:
        process_until_stopped(
            processor, concurrency=3, owner="lanes", lease_seconds=60,
            stop_requested=stop, idle_seconds=0.05, claims_ready=lambda: True,
            maintain=maintain, on_result=lambda _result: None,
        )
    finally:
        stop.set()
        watcher.join(10)
        database.close()
        timer.close()


def _failed_attempts(connection_info: str) -> list[tuple[list[str], int]]:
    """Each job failed for good: its attempts' failure categories, in order,
    and how many attempts it had."""
    with psycopg.connect(connection_info) as connection:
        return [
            ([text(category) for category in categories], max_attempts)
            for categories, max_attempts in connection.execute(
                """
                SELECT array_agg(attempt.failure_category ORDER BY attempt.attempt_number),
                       job.max_attempts
                FROM python_processing_jobs AS job
                JOIN python_processing_attempts AS attempt ON attempt.job_id = job.id
                WHERE job.status = 'failed'
                GROUP BY job.id, job.max_attempts ORDER BY job.id
                """
            ).fetchall()
        ]


@pytest.mark.parametrize("faulty", ["reset battle log", "daily result"])
def test_one_jobs_unexpected_error_fails_only_that_job_and_the_board_publishes(
    database_url: str, archive_server, monkeypatch, faulty: str
) -> None:
    start, end = day(2), day(3)
    with domain_database(database_url) as info:
        # Each player attacks once for 40 from 5,100 plus its place here,
        # read at 04:50, and the Reset ends the day at that total. The
        # worker runs only the first Reset's responses before its lanes.
        story = _story(info, archive_server, monkeypatch, A, B, FAULTY)
        first = {A: 5100, B: 5101, FAULTY: 5102}
        for tag in first:
            story.players[tag].battles = attacks(start, 40)
        story.reset(start, {tag: (trophies, SEASON) for tag, trophies in first.items()})
        story.reads(end - timedelta(minutes=10), {tag: first[tag] + 40 for tag in first})
        story.reset(end, {tag: (first[tag] + 40, SEASON) for tag in first}, run=False)
        with psycopg.connect(info) as connection:
            faulty_id = connection.execute(
                "SELECT id FROM players WHERE normalized_tag = %s", (FAULTY,)
            ).fetchone()[0]

        if faulty == "reset battle log":
            # A response job: every error it raised left its lane.
            module, name, error = battle_ingestion, "complete_battle_log", KeyError

            def hit(claim) -> bool:
                return claim.normalized_tag == FAULTY and claim.observed_at == end + READ_AFTER
        else:
            # A daily result: only the four error types stayed inside it.
            module, name, error = reconciliation_db, "complete_reconciliation", ZeroDivisionError

            def hit(claim) -> bool:
                return str(claim.input_json.get("player_id")) == str(faulty_id)

        handler = getattr(module, name)

        def fault(database, claim, *rest):
            if hit(claim):
                raise error("a fault in the code")
            return handler(database, claim, *rest)

        monkeypatch.setattr(module, name, fault)
        _run_lanes(story)
        unfinished = story.unfinished_jobs()
        failed = _failed_attempts(info)
        board = _ranked(story.served_board(end))

    if faulty == "reset battle log":
        assert unfinished == [("process_observation", "failed", "calculation_error", "KeyError")]
        assert board == {FAULTY: 5142, B: 5141, A: 5140}
    else:
        assert unfinished and set(unfinished) == {
            ("reconcile_ranked_day", "failed", "calculation_error", "ZeroDivisionError")}
        assert board == {B: 5141, A: 5140}
    assert len(failed) == len(unfinished)
    assert all(categories == ["calculation_error"] * attempts for categories, attempts in failed)
