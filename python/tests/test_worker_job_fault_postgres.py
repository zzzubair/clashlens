"""One job's unexpected error fails only that job, within its attempts,
while the worker's other lanes keep working through to the Daily board.

Issue #743: an error the worker did not expect, such as a KeyError while
saving a battle log, left its lane unless the job was a daily result and the
error an AssertionError, KeyError, TypeError or ValueError. Every lane of the
process then stopped claiming and the process exited, again on each retry of
the same job.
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
    reset_baselines,
)
from clashlens.db import Database
from clashlens.worker import process_until_stopped

A, B, FAULTY = "#2PP", "#8PP", "#2QQ"
UNFINISHED = "('pending', 'leased', 'waiting_retry', 'waiting_dependency')"
SAVING_AGAIN = "profile, again while saving its failure"


def _run_lanes(story: Story, abandoned: list[tuple[int, object]]) -> None:
    """Run the worker as ``worker --run-forever --concurrency 3`` does: two
    response lanes and one derived lane, beside a maintenance timer that
    recovers expired leases and, on the derived lane's turn, decides the
    weekly league record and runs the publication check. As time passing
    would, the timer makes each waiting job due at once and ends each lease
    in ``abandoned`` (job id and lease token). Stops once no job has been left
    to run for a second, or after two minutes; a failed queue check stops it
    too and is raised."""
    database, processor = _processor(story.connection_info, story.archive_server)
    timer = Database(story.connection_info)
    stop = Event()
    watch_errors: list[Exception] = []

    def maintain(derived_turns: Semaphore) -> None:
        with timer.pool.connection() as connection:
            for job_id, lease_token in list(abandoned):
                connection.execute(
                    "UPDATE python_processing_jobs SET lease_expires_at = now()"
                    " WHERE id = %s AND lease_token = %s",
                    (job_id, lease_token),
                )
            connection.execute(
                "UPDATE python_processing_jobs SET due_at = now()"
                f" WHERE status IN {UNFINISHED} AND due_at > now()"
            )
        timer.maintain_queue()
        if not derived_turns.acquire(blocking=False):
            return
        try:
            league_decider.decide_due(timer)
            boundary_publication.reevaluate_boundary_publications(timer)
        finally:
            derived_turns.release()

    def stop_when_idle() -> None:
        try:
            idle_since, deadline = None, monotonic() + 120
            while not stop.wait(0.2) and monotonic() < deadline:
                with psycopg.connect(story.connection_info) as connection:
                    busy = connection.execute(
                        f"SELECT count(*) FROM python_processing_jobs WHERE status IN {UNFINISHED}"
                    ).fetchone()[0]
                idle_since = None if busy else idle_since or monotonic()
                if idle_since is not None and monotonic() - idle_since >= 1:
                    break
        except Exception as error:  # noqa: BLE001 - raised on the test's own thread below
            watch_errors.append(error)
        finally:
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
    if watch_errors:
        raise watch_errors[0]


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


@pytest.mark.parametrize("faulty", ["reset battle log", "daily result", SAVING_AGAIN])
def test_one_jobs_unexpected_error_fails_only_that_job_and_the_board_publishes(
    database_url: str, archive_server, monkeypatch, faulty: str
) -> None:
    """Each player attacks once for 40 from 5,100 plus its place here, read
    at 04:50, and the Reset ends the day at that total. The worker runs only
    the first Reset's responses before its lanes. One of FAULTY's jobs meets
    an error its code did not expect: saving its Reset battle log, an error
    in a response job; calculating its daily result, an error outside the
    four types; or refreshing Reset evidence for its 04:50 profile, which
    fails again while the worker saves that job's failure, so the job keeps
    its lease until the lease runs out."""
    start, end = day(2), day(3)
    abandoned: list[tuple[int, object]] = []
    with domain_database(database_url) as info:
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

        claim_at = 0
        if faulty == "reset battle log":
            module, name, error = battle_ingestion, "complete_battle_log", KeyError

            def hit(claim) -> bool:
                return claim.normalized_tag == FAULTY and claim.observed_at == end + READ_AFTER
        elif faulty == "daily result":
            module, name, error = reconciliation_db, "complete_reconciliation", ZeroDivisionError

            def hit(claim) -> bool:
                return str(claim.input_json.get("player_id")) == str(faulty_id)
        else:
            module, name, error = reset_baselines, "_refresh_reset_baseline_evidence", KeyError
            claim_at = 1

            def hit(claim) -> bool:
                return (claim.normalized_tag == FAULTY
                        and claim.observed_at == end - timedelta(minutes=10))

        handler = getattr(module, name)

        def fault(database, *rest, **options):
            claim = rest[claim_at]
            if hit(claim):
                if options.get("failure_category") is not None:
                    abandoned.append((claim.job_id, claim.lease_token))
                raise error("a fault in the code")
            return handler(database, *rest, **options)

        monkeypatch.setattr(module, name, fault)
        _run_lanes(story, abandoned)
        unfinished = story.unfinished_jobs()
        failed = _failed_attempts(info)
        board = _ranked(story.served_board(end))

    category = "calculation_error"
    if faulty == "reset battle log":
        assert unfinished == [("process_observation", "failed", "calculation_error", "KeyError")]
        assert board == {FAULTY: 5142, B: 5141, A: 5140}
    elif faulty == "daily result":
        assert unfinished and set(unfinished) == {
            ("reconcile_ranked_day", "failed", "calculation_error", "ZeroDivisionError")}
        assert board == {B: 5141, A: 5140}
    else:
        category = "lease_expired"
        assert unfinished == [("process_observation", "failed", "lease_expired_max_attempts",
                               "lease expired after the configured attempt limit")]
        assert board == {FAULTY: 5142, B: 5141, A: 5140}
    assert len(failed) == len(unfinished)
    assert all(categories == [category] * attempts for categories, attempts in failed)
