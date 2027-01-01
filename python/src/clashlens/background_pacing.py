"""When background work may start.

Background work is every job at backfill priority: army re-decodes, Season
repair and day-end recalculations, first battle logs, league histories, and
the nightly re-check (``reconcile_pass``) and the recalculations it queues.
On 9 Oct 2026 six re-decodes each held about 103 battle locks for 5 to 14
seconds, 568 jobs were leased at once beside Season repair, and live
responses fell to about 8,000 players over 2 minutes late. So however many
worker processes run, at most ``BACKGROUND_JOB_LIMIT`` background jobs hold
a lease at once, and none but one daily result of each priority starts
while live data is behind. Background work claims come last, so it still
runs whenever live work leaves room.

A day's recheck after new evidence, or in the twice-daily recheck
(``queue_refresh``), is background work in its own lane, at
``DAY_RECHECK_PRIORITY``, with its own limit: from 16:41 on 9 Oct 2026 about
530 a minute were queued, two at a time finished about 350, and Season
repair would have waited behind them, or they behind it. In that lane a
recheck for evidence goes before the twice-daily pass, which fills what
evidence leaves: from 11:30 to 16:50 on 11 Oct 2026, with the pass taken
in the order it came due, evidence waited 55 minutes to 2 hours on average
behind pass rechecks due before it, against 1 to 15 minutes the day before.
The claim finds evidence through its own index (migration 0100), however
many pass rechecks came due first.

Both limits are settings, so more can run while live work keeps up, and each
halves, rounded up, as soon as live work strains: live jobs waiting
``LIVE_STRAIN_SECONDS``, about twice the 14 seconds 9 in 10 live responses
waited on 9 Oct 2026, or a worker statement waiting ``LOCK_STRAIN_SECONDS``
on a lock. Live work is still claimed first, and background work fills only
what the claim has left, each kind up to its own room, the kind using less
of its limit first, ties going at random in proportion to the limits, so a
worker with one free background thread still runs both. A claim that found
no live work waits up to ``PERMIT_WAIT`` for another claim's permit. On 9 Oct
2026 a claim gave up at once, took one background job and the older kind
first, and its thread slept the 1 second poll: raising the limits from 2 and
4 to 6 and 6 cut background work from about 217 jobs a minute to 178, with
rechecks averaging 0.05 running against 2.6 other background jobs.

Live work is behind, or strains, when enough of it has waited that long:
at least ``LIVE_LAG_MIN_JOBS`` jobs and ``LIVE_LAG_SHARE`` of the live work
waiting, counting at most ``LIVE_COUNT_CAP`` jobs in each waiting state, so
a count stays cheap during a Reset. One late job is not enough: from 16:00
to 18:00 on 9 Oct 2026 about 120 saved responses waited 2 to 7 minutes for
their first try while 9 in 10 waited under 14 seconds, and stopping for any
one of them stopped background work 32% of the time. Replayed every 5
seconds, this rule stops it 0.6% of that time and halves it 3.2%, and still
stops it 39% of 05:00 to 06:20, when up to 21,800 live jobs waited.

Pausing is not stopping, though. A claim that finds live work late still
takes one daily result of a background priority with none running, ahead
of its live work (``background_floor``), except on a Reset turn, while a
live or Reset daily result runs. From
06:16 on 12 Oct 2026 live daily results waited hours and the pause never lifted: by 09:42
none of about 50,000 background jobs had run, among them the day-end
results of the day the Reset ended and the 23:00 recheck pass. Army
re-decodes stay paused, as their battle locks are what held live work up.

From each swept Reset until its Daily board publishes, and never past
``RESET_FIRST_CAP`` after it, no background job starts, and lanes that
claim no responses take Reset work first on every claim; response lanes
keep taking it first on every other claim (``reset_first_claim``, owner
decision, 13 Oct 2026). On 13 Oct the Reset's day results got 52% of those
lanes, live day results 41% and background work 7%, and the board published
at 05:46. The cap means a board that never publishes holds live day results
and background work back for at most 45 minutes. Until ``RESET_RUSH_CAP``,
05:30, response lanes take it first on 3 claims in 4 instead, so the
Reset's battle logs finish sooner (owner decision, 10 Nov 2026): on 10 Nov
the last finished at 05:34. Only the sweep's own responses are Reset work,
so the 05:20 settlement checks and live updates share the fourth claim.
"""

from __future__ import annotations

import json
import math
import os
import random
from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from threading import Lock
from typing import Any, NamedTuple

from psycopg import ClientCursor
from psycopg.errors import LockNotAvailable

BACKGROUND_PERMIT_KEY = "background-work-permit"
# Under the second a worker statement may wait on a lock before live work
# counts as strained, so waiting for the permit never halves the limits.
PERMIT_WAIT = "500ms"
BACKGROUND_JOB_LIMIT = int(os.environ.get("CLASHLENS_BACKGROUND_JOB_LIMIT", "2"))
DAY_RECHECK_PRIORITY = 26
DAY_RECHECK_JOB_LIMIT = int(os.environ.get("CLASHLENS_DAY_RECHECK_JOB_LIMIT", "4"))
# Claim alias ``job``: a recheck in the twice-daily pass, which ranks below
# evidence, and one for evidence, written exactly as migration 0100's index
# condition. Its claim probe overlaps the lane's, so an id found twice counts once.
RECHECK_PASS = f"job.priority = {DAY_RECHECK_PRIORITY} AND job.input_json ->> 'trigger' = 'recheck'"
EVIDENCE_RECHECK = (f"job.priority = {DAY_RECHECK_PRIORITY}"
                    " AND job.input_json ->> 'trigger' IS DISTINCT FROM 'recheck'")
# No background job starts while enough live responses and daily results have
# been due this long, well before the website's delayed-updates notice at 15 minutes.
LIVE_LAG_PAUSE_SECONDS = 120
LIVE_STRAIN_SECONDS = 30
LIVE_LAG_MIN_JOBS = 5
LIVE_LAG_SHARE = 0.05
LIVE_COUNT_CAP = 200
LOCK_STRAIN_SECONDS = 1
LIVE_WORK_TYPES = ("process_observation", "replay_observation", "reconcile_ranked_day")
RESET_FIRST_CAP = timedelta(minutes=45)
RESET_RUSH_CAP = timedelta(minutes=30)
_open_window: list[datetime] = []
_window_lock = Lock()


class BackgroundMode(StrEnum):
    """How much background work one claim may start.

    ``RESET_FIRST``: the newest Reset was swept and its Daily board has not
    published, for at most ``RESET_FIRST_CAP``: none starts. ``NORMAL``:
    live work keeps up: each background priority fills up to its limit.
    ``REDUCED``: live work strains: each limit halves, rounded up.
    ``PAUSED``: live work is behind: none starts but the floor, one daily
    result of a background priority with none running (``background_floor``).
    ``PERMIT_BUSY``: another claim held the background permit past the
    wait: this claim starts none.

    Nothing stores it. ``claim_background`` derives it inside each claim's
    transaction from the newest Reset's publication, the clock, queue ages,
    lock waits and leased-job counts (``pacing_mode``), so the next claim
    after live work catches up is ``NORMAL`` again, and a restart changes
    nothing. A claim that fails rolls back, giving back the permit with it.
    """

    RESET_FIRST = "reset_first"
    NORMAL = "normal"
    REDUCED = "reduced"
    PAUSED = "paused"
    PERMIT_BUSY = "permit_busy"


class Lane(NamedTuple):
    priority: int
    room: int


@dataclass(frozen=True, slots=True)
class Allowance:
    mode: BackgroundMode
    lanes: tuple[Lane, ...] = ()


def pacing_mode(*, late: int, strained: int, lock_wait: bool, waiting: int) -> BackgroundMode:
    """``PAUSED``, ``REDUCED`` or ``NORMAL`` from the live jobs waiting
    ``LIVE_LAG_PAUSE_SECONDS`` (``late``), ``LIVE_STRAIN_SECONDS``
    (``strained``) and at all (``waiting``), and a long lock wait."""
    threshold = max(LIVE_LAG_MIN_JOBS, LIVE_LAG_SHARE * waiting)
    if late >= threshold:
        return BackgroundMode.PAUSED
    if strained >= threshold or lock_wait:
        return BackgroundMode.REDUCED
    return BackgroundMode.NORMAL


def claim_background(
    connection: Any, jobs_relation: str, rows: list[Any], limit: int,
    claim: Callable[..., list[Any]], *, held: bool, planned: bool,
    work_types: Collection[str] | None, reset_first: bool | None,
) -> list[Any]:
    """``rows``, the claim's live work, with the background work its mode allows.

    A claim of planned jobs, or one live work filled with no floor to
    apply, asks for none. ``held`` and ``reset_first`` are
    ``reset_first_claim``'s.
    """
    from .job_contracts import SUPPORTED_WORK_TYPES

    floor = not reset_first and "reconcile_ranked_day" in (work_types or SUPPORTED_WORK_TYPES)
    if planned or (len(rows) >= limit and not floor):
        return rows
    allowance = (Allowance(BackgroundMode.RESET_FIRST) if held else background_allowance(
        connection, jobs_relation, wait=not rows))
    if allowance.mode is BackgroundMode.PAUSED:
        return background_floor(connection, jobs_relation, rows, limit, claim) if floor else rows
    for lane in allowance.lanes:
        rows += claim(min(lane.room, limit - len(rows)), backfill=(lane.priority,))
    return rows


def _now() -> datetime:
    return datetime.now(UTC)


def reset_first_claim(
    connection: Any, work_types: Collection[str] | None, reset_first: bool | None,
    *, rush: bool = False,
) -> tuple[bool, bool | None]:
    """Whether this claim holds background work back, and its ``reset_first``:
    in the Reset-first window, True for a lane that claims no responses, and
    for a ``rush`` turn under ``RESET_RUSH_CAP`` after the Reset."""
    from .job_contracts import RESPONSE_WORK_TYPES

    if not reset_first_window(connection):
        return False, reset_first
    now = _now()
    rushed = rush and now < _newest_reset(now) + RESET_RUSH_CAP
    return True, reset_first or rushed or not (
        set(work_types or RESPONSE_WORK_TYPES) & set(RESPONSE_WORK_TYPES))


def _newest_reset(now: datetime) -> datetime:
    """The newest 05:00 UTC Reset at ``now``."""
    boundary = now.replace(hour=5, minute=0, second=0, microsecond=0)
    return boundary - (timedelta(days=1) if boundary > now else timedelta(0))


def reset_first_window(connection: Any) -> bool:
    """Whether the newest 05:00 UTC Reset was swept, has never published its
    Daily board and is under ``RESET_FIRST_CAP`` old. Logs once a process
    when it sees a window start and end."""
    now = _now()
    boundary = _newest_reset(now)
    is_open = now < boundary + RESET_FIRST_CAP and connection.execute(
        """
        SELECT EXISTS (SELECT FROM collector_reset_sweeps WHERE boundary_at = %(at)s)
           AND NOT EXISTS (SELECT FROM boundary_publication_generations
                           WHERE boundary_at = %(at)s AND snapshot_state = 'published')
           AND NOT EXISTS (SELECT FROM boundary_publication_events WHERE boundary_at = %(at)s)
        """,
        {"at": boundary},
    ).fetchone()[0]
    with _window_lock:
        seen = _open_window[0] if _open_window else None
        if is_open == (seen == boundary):
            return is_open
        _open_window[:] = [boundary] if is_open else []
    event = {"event": "reset_first_window", "status": "started", "boundary_at": boundary.isoformat()}
    if not is_open:
        event.update(status="ended", boundary_at=seen.isoformat(),
                     reason="cap" if now >= seen + RESET_FIRST_CAP else "published")
    print(json.dumps(event), flush=True)
    return is_open


def background_floor(
    connection: Any, jobs_relation: str, rows: list[Any], limit: int,
    claim: Callable[..., list[Any]],
) -> list[Any]:
    """Up to ``limit`` jobs: one daily result ``claim`` finds of a
    background priority with no job leased, then ``rows``, the claim's live work.

    For a claim that holds the permit and found live work late, so
    background work holds at most one lane of each priority. It takes one
    only while a live or Reset daily result is leased, and a claim of one
    gives up its live job only while one of that job's priority is:
    Reset-first turns keep Reset work running, and live work at 100 keeps
    a lane of its own. The priorities go in random order in proportion to
    their limits, so one-job claims run both. Holding the permit, it counts
    every background claim committed before this one.
    """
    from .db import PYTHON_LIVE_PRIORITY
    from .job_contracts import PYTHON_BACKFILL_PRIORITY

    priorities = [PYTHON_BACKFILL_PRIORITY, DAY_RECHECK_PRIORITY]
    if random.random() * (BACKGROUND_JOB_LIMIT + DAY_RECHECK_JOB_LIMIT) >= BACKGROUND_JOB_LIMIT:
        priorities.reverse()
    leased = {row[0] for row in connection.execute(
        f"SELECT DISTINCT priority FROM {jobs_relation} WHERE state = 'leased' AND (priority = ANY(%s)"
        " OR work_type = 'reconcile_ranked_day' AND priority >= %s)", (priorities, PYTHON_LIVE_PRIORITY))}
    running = {priority for priority in leased if priority >= PYTHON_LIVE_PRIORITY}
    if limit == 1 and rows:
        running &= {connection.execute(
            f"SELECT priority FROM {jobs_relation} WHERE id = %s",
            (rows[0]["job_id"],),
        ).fetchone()[0]}
    ahead: list[Any] = []
    for priority in priorities:
        ahead += [] if priority in leased else claim(
            int(bool(running)) - len(ahead), backfill=(priority,), work_types=["reconcile_ranked_day"])
    return ahead + rows[:limit - len(ahead)]


def background_allowance(
    connection: Any, jobs_relation: str, *, wait: bool = False,
) -> Allowance:
    """This claim's mode and, unless ``PAUSED``, each background priority
    with room, the one using less of its limit first, ties at random in
    proportion to the limits; but for ``PERMIT_BUSY``, this claim holds the
    permit. With ``wait`` it waits up to ``PERMIT_WAIT`` for the permit.

    Only live work this worker can claim counts, so a newer contract's never
    pauses background work for good. Late live work counts while it waits,
    under each waiting state's own attempt rule and claim index. A leased job,
    live or background, counts until it leaves its lease, even past expiry or
    on its last attempt: its transaction can still be running, and queue
    maintenance moves dead ones out. The count is its own statement, so it
    reads every background claim committed before this one took the permit.

    Most claims find few live jobs strained, and late ones are strained too,
    so under ``LIVE_LAG_MIN_JOBS`` strained neither lag rule can apply and
    the waiting and late jobs go uncounted. One pass over the leased jobs
    answers every question about them: dead entries of finished jobs make
    each pass slow. Strained and late stop at ``decisive``, the highest the
    threshold can be, so counting further cannot change the mode.
    """
    from .db import PYTHON_LIVE_PRIORITY, PYTHON_RESET_PRIORITY
    from .job_contracts import PYTHON_BACKFILL_PRIORITY, supported_job_filter

    supported_filter, params = supported_job_filter("job", claim=True)
    live = f"""job.priority = ANY(%(live_priorities)s::integer[])
        AND job.work_type = ANY(%(live_work_types)s::text[]) AND {supported_filter}"""
    decisive = math.ceil(max(LIVE_LAG_MIN_JOBS, LIVE_LAG_SHARE * (3 * LIVE_COUNT_CAP)))

    def due(seconds: int) -> str:
        return f"job.due_at <= statement_timestamp() - {seconds} * interval '1 second'"

    def queued(seconds: int, cap: int) -> str:
        return " + ".join(f"""(SELECT count(*) FROM (
            SELECT FROM {jobs_relation} AS job WHERE {state} AND {due(seconds)} AND {live}
            LIMIT {cap}) AS capped)""" for state in (
            "job.state IN ('pending', 'waiting_retry') AND job.attempt_count < job.max_attempts",
            "job.state = 'waiting_dependency'",
        ))
    if not _take_permit(connection, wait):
        return Allowance(BackgroundMode.PERMIT_BUSY)
    # Only the worker's own sessions show what they wait on. The lock table,
    # which says when each wait began, is read only once one of them has run
    # that long and is waiting on a lock.
    since = "statement_timestamp() - %(lock_strain)s * interval '1 second'"
    # Its values never change, so they are written into it: from its sixth
    # run on a connection psycopg prepares it and PostgreSQL keeps its plan,
    # 0.4 ms a run instead of about 15 ms planning it with the permit held.
    bulk, rechecks, waiting, strained, late, lock_wait = connection.execute(ClientCursor(
        connection).mogrify(f"""
        WITH leased AS MATERIALIZED (
            SELECT count(*) FILTER (WHERE job.priority = %(backfill_priority)s) AS bulk,
                   count(*) FILTER (WHERE job.priority = %(recheck_priority)s) AS rechecks,
                   count(*) FILTER (WHERE {due(0)} AND {live}) AS waiting,
                   count(*) FILTER (WHERE {due(LIVE_STRAIN_SECONDS)} AND {live}) AS strained,
                   count(*) FILTER (WHERE {due(LIVE_LAG_PAUSE_SECONDS)} AND {live}) AS late
            FROM {jobs_relation} AS job WHERE job.state = 'leased'
        ), strain AS MATERIALIZED (
            SELECT least(strained, {decisive}) + {queued(LIVE_STRAIN_SECONDS, decisive)} AS jobs
            FROM leased
        )
        SELECT bulk, rechecks,
               CASE WHEN strain.jobs >= {LIVE_LAG_MIN_JOBS}
               THEN least(waiting, {LIVE_COUNT_CAP}) + {queued(0, LIVE_COUNT_CAP)} ELSE 0 END,
               strain.jobs,
               CASE WHEN strain.jobs >= {LIVE_LAG_MIN_JOBS}
               THEN least(late, {decisive}) + {queued(LIVE_LAG_PAUSE_SECONDS, decisive)} ELSE 0 END,
               CASE WHEN EXISTS (
                   SELECT FROM pg_stat_activity
                   WHERE datname = current_database() AND usename = current_user
                     AND wait_event_type = 'Lock' AND query_start <= {since})
               THEN EXISTS (
                   SELECT FROM pg_locks AS blocked
                   JOIN pg_stat_activity AS session ON session.pid = blocked.pid
                   WHERE session.datname = current_database()
                     AND session.usename = current_user
                     AND NOT blocked.granted AND blocked.waitstart <= {since})
               ELSE false END
        FROM leased, strain
        """,
        {
            **params,
            "backfill_priority": PYTHON_BACKFILL_PRIORITY,
            "recheck_priority": DAY_RECHECK_PRIORITY,
            "live_priorities": [PYTHON_LIVE_PRIORITY, PYTHON_RESET_PRIORITY],
            "lock_strain": LOCK_STRAIN_SECONDS,
            "live_work_types": list(LIVE_WORK_TYPES),
        },
    )).fetchone()
    mode = pacing_mode(late=late, strained=strained, lock_wait=lock_wait, waiting=waiting)
    if mode is BackgroundMode.PAUSED:
        return Allowance(mode)
    lanes = sorted(
        (
            leased / cap,
            -random.random() ** (1 / cap),
            Lane(priority, cap - leased),
        )
        for priority, leased, limit in (
            (PYTHON_BACKFILL_PRIORITY, bulk, BACKGROUND_JOB_LIMIT),
            (DAY_RECHECK_PRIORITY, rechecks, DAY_RECHECK_JOB_LIMIT),
        )
        for cap in [(limit + 1) // 2 if mode is BackgroundMode.REDUCED else limit]
        if leased < cap
    )
    return Allowance(mode, tuple(lane for *_, lane in lanes))


def _take_permit(connection: Any, wait: bool) -> bool:
    """Take the permit for this transaction; with ``wait``, wait up to
    ``PERMIT_WAIT`` for the claim that holds it to commit."""

    from .db import lock_wait

    take = "SELECT pg_{}advisory_xact_lock(hashtextextended(%s, 0))"
    if connection.execute(take.format("try_"), (BACKGROUND_PERMIT_KEY,)).fetchone()[0]:
        return True
    if not wait:
        return False
    try:
        # The savepoint keeps a timed-out wait from ending the claim.
        with connection.transaction(), lock_wait(connection, PERMIT_WAIT):
            connection.execute(take.format(""), (BACKGROUND_PERMIT_KEY,))
    except LockNotAvailable:
        return False
    return True
