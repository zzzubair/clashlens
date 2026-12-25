from __future__ import annotations

import ctypes
import json
import subprocess
import sys
import threading
from collections import deque
from collections.abc import Callable
from contextlib import nullcontext, suppress
from dataclasses import dataclass
from enum import StrEnum
from threading import Event, Lock, Semaphore
from time import monotonic
from typing import Any

from psycopg.errors import (
    DataError,
    DeadlockDetected,
    Error,
    IdleInTransactionSessionTimeout,
    IntegrityError,
    LockNotAvailable,
    QueryCanceled,
    RaiseException,
    SerializationFailure,
    TransactionTimeout,
)
from psycopg_pool import PoolTimeout, TooManyRequests

from . import (
    analytics,
    army_ingestion,
    army_rank_bands,
    army_types,
    battle_ingestion,
    boundary_publication,
    claimed_jobs,
    ingestion,
    late_battle_sweep,
    league_decider,
    league_tiers,
    live_board,
    newest_profiles,
    projected_place,
    queue_refresh,
    reconciliation_db,
    snapshots,
)
from .archive import ArchiveReadError, S3ArchiveReader
from .battle import (
    BattleLogParseError,
    parse_battle_log,
)
from .db import (
    PYTHON_RESET_PRIORITY,
    Claim,
    Database,
    LeaseLost,
)
from .domain import DomainRuleError
from .evidence_recovery import read_saved_evidence
from .job_contracts import (
    DATABASE_CONFLICT_RETRIES,
    JOB_CONTRACTS,
    POPULATION_BUILD_WORK_TYPES,
    RESPONSE_WORK_TYPES,
    SUPPORTED_WORK_TYPES,
    claim_contract_error,
)
from .league_history import (
    LeagueHistoryParseError,
    complete_league_history,
    parse_league_history,
)
from .maintenance_permit import MaintenancePermit
from .operating import WORKER_JOB_STAGES
from .profile import ProfileParseError, parse_profile
from .rankings import (
    RankingParseError,
    parse_global_player_rankings,
)
from .stage_metrics import StageMetrics
from .worker_claims import ClaimLedger
from .worker_liveness import touch_progress_file

MAX_CONCURRENCY = 32
# Each worker process runs its own Python interpreter, which runs one thread
# at a time: on 8 Oct 2026 one process used about one core and processed 894
# responses a minute however many lanes it had.
MAX_PROCESSES = 2
# Keep current leaderboard evidence moving during a backlog while reserving
# claims for daily results and other derived work.
NEWEST_PLAN_SIZE = 5000
NEWEST_PLAN_MAX_AGE_SECONDS = 30.0
NEWEST_PLAN_EMPTY_RETRY_SECONDS = 1.0
OLDEST_FIRST_CLAIM_EVERY = 4
# Every other job each lane claims takes Reset-priority work first while any
# waits, and the rest take other due work first, so the previous day's board
# and live pages each get at least half of every lane's claims while both
# wait. On 8 Oct 2026 the rest went by waiting time, which Reset work wins for
# 20 minutes, and live responses waited 21 minutes behind the Reset backlog.
# Until the Reset's board publishes, or 05:45 UTC, derived lanes always do (background_pacing).
RESET_FIRST_CLAIM_EVERY = 2
# Until the Reset's board publishes, or 05:30 UTC, response lanes take Reset
# work first on every claim but one in this many (background_pacing). On
# 10 Nov 2026 the Reset's battle logs got about 440 of the worker's 1,040
# responses a minute from 05:17, the last finished at 05:34, and the first
# board published after 05:30.
RESET_RUSH_OTHER_EVERY = 4
# A continuous worker with two or more lanes keeps about two thirds of them
# (8 of 12) for responses unless told how many. The rest run derived work:
# daily results, builds, redecodes and nightly re-check steps. Only one of
# them may run a population build, and the timer's Reset publication checks
# and correction sweep take one of their turns.
DERIVED_WITHOUT_BUILDS = tuple(
    work_type
    for work_type in SUPPORTED_WORK_TYPES
    if work_type not in RESPONSE_WORK_TYPES + POPULATION_BUILD_WORK_TYPES
)


@dataclass(frozen=True, slots=True)
class ProcessResult:
    job_id: int
    outcome: str
    category: str | None = None


def lane_owner(owner: str, lane_index: int) -> str:
    """Stable unique lease owner for one execution lane.

    The lane owner is derived from the configured owner so every concurrent
    lease in the queue is attributable to one container lane, and the same
    lane always claims under the same owner for the life of the process.
    """
    if not owner:
        raise ValueError("lease owner is required")
    if lane_index < 1:
        raise ValueError("lane index must be positive")
    return f"{owner}.lane-{lane_index}"


# Errors PostgreSQL raises when it refuses one job's writes: a trigger's
# check, a constraint or a bad value. Lost connections are not among them.
DATABASE_REJECTIONS = (RaiseException, IntegrityError, DataError)

# The shared connection pool had no free connection in time. Only the lane
# that waited is affected: it retries its claim, or its job, later.
POOL_BUSY = (PoolTimeout, TooManyRequests)

# Time limits that end the database session, rolling back its open
# transaction. The pool replaces the closed connection on its next use.
SESSION_ENDED = (IdleInTransactionSessionTimeout, TransactionTimeout)

# Connections for the maintenance timer, kept apart from the lanes' pool so a
# slow round never holds a connection a lane is waiting for.
MAINTENANCE_POOL_SIZE = 2
# A stopping worker's longest wait for each, in turn: the claims' return, the
# timer's step, the league week thread's step. One still running is abandoned:
# the process exits and its transaction rolls back. On 24 Oct 2026 waiting for
# one held a stop until systemd killed the worker at 70 s.
MAINTENANCE_STOP_SECONDS = 5.0
MAX_WORKER_POOL_SIZE = 16
# Connections all worker processes together may open: each process's lane
# pool, maintenance pool and maintenance permit.
WORKER_CONNECTION_BUDGET = 38


def check_connection_budget(processes: int, pool_size: int, lanes: int = 1) -> None:
    total = processes * (pool_size + MAINTENANCE_POOL_SIZE + 1)
    if pool_size > MAX_WORKER_POOL_SIZE or total > WORKER_CONNECTION_BUDGET or pool_size < lanes:
        raise ValueError(
            f"worker processes may have at most {MAX_WORKER_POOL_SIZE} database connections"
            f" each and {WORKER_CONNECTION_BUDGET} in all, and one a lane, so no job waits for one"
        )


def response_lane_count(concurrency: int, response_lanes: int | None = None) -> int:
    """Response-only lanes in a continuous worker of ``concurrency`` lanes.

    ``response_lanes`` sets the share; at least one lane stays for derived work.
    """
    if concurrency < 2:
        return 0
    if response_lanes is not None:
        if not 1 <= response_lanes < concurrency:
            raise ValueError("response lanes must leave at least one derived lane")
        return response_lanes
    return max(1, min(concurrency - 1, round(concurrency * 2 / 3)))


def lane_work_types(
    lane_index: int, concurrency: int, response_lanes: int | None = None
) -> tuple[tuple[str, ...], ...] | None:
    """The work one continuous lane claims, tried in order; None means any."""
    responses = response_lane_count(concurrency, response_lanes)
    if responses == 0:
        return None
    if lane_index <= responses:
        return (RESPONSE_WORK_TYPES,)
    if lane_index == responses + 1:
        return (POPULATION_BUILD_WORK_TYPES, DERIVED_WITHOUT_BUILDS)
    return (DERIVED_WITHOUT_BUILDS,)


class PublicationTurn(StrEnum):
    """What one maintenance tick does with the publication checks.

    ``NOT_DUE``: under 10 seconds since the last decision. ``STANDBY``:
    another process holds the maintenance permit (``maintenance_permit``),
    so this one looks again in 10 seconds. ``WAITING_FOR_LANE``: this
    process holds the permit but every derived lane's turn is taken, so
    the checks stay due and the next tick tries again. ``RUN``: the checks
    run now on a derived lane's turn, given back when they end, and are
    next due 10 seconds after they started.

    ``TimedMaintenance._publication_turn`` alone decides it. A failed run
    raises to the timer, which logs its type and tries again next tick;
    a stop sets ``stopping``, which ends the league week thread, and closes
    the permit. After a restart the checks are due at once, and the permit
    goes to whichever process takes it first.
    """

    NOT_DUE = "not_due"
    STANDBY = "standby"
    WAITING_FOR_LANE = "waiting_for_lane"
    RUN = "run"


class TimedMaintenance:
    """Reset publication checks and queue maintenance, each every 10 seconds.

    The publication checks also count the newest leaderboard's army rank-band
    totals, army types and the dashboard's projected-place examples once
    missing or stale, and every five minutes recount the Season's attacks the
    Live Leaderboard orders equal trophies by. They save the newest profile
    readings of tracked players who have none saved (``newest_profiles``).
    They run only in the worker process holding the maintenance permit.

    Given ``derived_turns``, the publication checks and correction sweep run
    only after taking a derived lane's turn, and stay due without one; queue
    maintenance does not wait for a turn. Their first run starts the weekly
    league record's decider on a thread of its own (``league_decider``), which
    ``close`` stops.

    ``progress`` is called before each task, each Reset and queue maintenance,
    so the health check's 60 minutes cover one of them: on 24 Dec 2026 a slow
    database took whole rounds past them, and Podman killed a working worker
    three times.
    """

    def __init__(
        self,
        database: Database,
        stage_metrics: StageMetrics,
        progress: Callable[[], None] = lambda: None,
    ) -> None:
        self.database = database
        self.stage_metrics = stage_metrics
        self.progress = progress
        self.late_battles = late_battle_sweep.LateBattleSweep(database)
        self.daily_recheck = queue_refresh.DailyRecheck(database)
        self.next_reevaluation_at = float("-inf")
        self.next_queue_maintenance_at = float("-inf")
        self.league_weeks: threading.Thread | None = None
        self.stopping = Event()
        self.permit = MaintenancePermit(database.pool.conninfo)

    def close(self) -> None:
        self.stopping.set()
        if self.league_weeks is not None:
            self.league_weeks.join(MAINTENANCE_STOP_SECONDS)
        self.permit.close()

    def leads(self) -> bool:
        """Whether this process runs the shared publication maintenance."""
        return self.permit.acquire()

    def reevaluate(self) -> None:
        boundary_publication.reevaluate_boundary_publications(self.database, self.progress)

    def _publication_turn(
        self, current_time: float, derived_turns: Semaphore | None
    ) -> PublicationTurn:
        if current_time < self.next_reevaluation_at:
            return PublicationTurn.NOT_DUE
        if not self.leads():
            self.next_reevaluation_at = current_time + 10
            return PublicationTurn.STANDBY
        if derived_turns is not None and not derived_turns.acquire(blocking=False):
            return PublicationTurn.WAITING_FOR_LANE
        self.next_reevaluation_at = current_time + 10
        return PublicationTurn.RUN

    def run_due(self, derived_turns: Semaphore | None = None) -> PublicationTurn:
        current_time = monotonic()
        turn = self._publication_turn(current_time, derived_turns)
        if turn is PublicationTurn.RUN:
            try:
                if self.league_weeks is None:
                    self.league_weeks = threading.Thread(
                        target=league_decider.decide_until, args=(self.database, self.stopping),
                        name="clashlens-worker-league-week", daemon=True)
                    self.league_weeks.start()
                # Each operation commits its own transaction. Keep publication
                # first so derived refreshes see its committed board when it
                # succeeds; they can still use the last board if it fails.
                tasks = (
                    ("publication", self.reevaluate),
                    ("late_battles", self.late_battles.run_when_due),
                    ("daily_recheck", self.daily_recheck.run_when_due),
                    ("army_rank_bands", lambda: army_rank_bands.refresh_rank_band_totals(self.database)),
                    ("army_types", lambda: army_types.refresh_army_types(self.database)),
                    ("projected_place", lambda: projected_place.refresh_remaining_changes(self.database)),
                    ("live_attacks", lambda: analytics.refresh_live_attack_tallies(self.database)),
                    ("live_unplayed", lambda: live_board.refresh_live_unplayed(self.database)),
                    ("newest_profiles", lambda: newest_profiles.save_missing(self.database)),
                )
                for name, task in tasks:
                    self.progress()
                    try:
                        task()
                    except Exception as error:  # noqa: BLE001 - independent maintenance task
                        print(json.dumps({"event": "worker_maintenance", "status": "failed",
                                          "task": name, "error": type(error).__name__}), flush=True)
            finally:
                if derived_turns is not None:
                    derived_turns.release()
        if current_time >= self.next_queue_maintenance_at:
            self.next_queue_maintenance_at = current_time + 10
            maintenance_started_at = monotonic()
            self.progress()
            self.database.maintain_queue(max_jobs=100)
            self.stage_metrics.record(
                "python_queue_maintenance", monotonic() - maintenance_started_at
            )
        return turn


def _run_lanes(concurrency: int, claim_loop: Callable[[int, Event], None]) -> None:
    """Run ``claim_loop(lane_index, stop_claiming)`` on ``concurrency`` threads.

    An unexpected exception escaping one lane is isolated: ``stop_claiming``
    is set so other lanes finish their in-flight job and make no further
    claims, and a sanitized ``RuntimeError`` is raised after all lanes have
    stopped so no job details or credentials cross this boundary.
    """
    first_failure: Exception | None = None
    failure_lock = threading.Lock()
    stop_claiming = Event()

    def lane(lane_index: int) -> None:
        nonlocal first_failure
        try:
            claim_loop(lane_index, stop_claiming)
        except Exception as error:  # noqa: BLE001 - lane isolation boundary
            with failure_lock:
                if first_failure is None:
                    first_failure = error
            stop_claiming.set()

    threads = [
        threading.Thread(
            target=lane,
            args=(lane_index,),
            name=f"clashlens-worker-lane-{lane_index}",
            daemon=True,
        )
        for lane_index in range(1, concurrency + 1)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    if first_failure is not None:
        raise RuntimeError("worker lane failed; job details are not available")


def worker_process_commands(arguments: Any) -> list[list[str]]:
    """One command per worker process: the same worker, with its own owner.

    Each process numbers its own health-check progress file and snapshot
    files, so the health check sees a stuck process even while another works.
    """
    commands = []
    for index in range(1, arguments.processes + 1):
        command = [sys.executable, "-m", "clashlens.cli", *arguments.argv,
                   "--process-index", str(index),
                   "--owner", f"{arguments.owner}.process-{index}"]
        for option in ("operating_snapshot_file", "terminal_snapshot_file"):
            if getattr(arguments, option, ""):
                command += [f"--{option.replace('_', '-')}",
                            f"{getattr(arguments, option)}.{index}"]
        commands.append(command)
    return commands


def start_processes(
    arguments: Any, pool_size: int, on_signals: Callable[[Event], None]
) -> int | None:
    """Check the worker's settings and, as the parent of several, run them.

    Returns their exit status, or None when this process is itself a worker:
    the only one, or one of several its parent started.
    """
    response_lane_count(arguments.concurrency, getattr(arguments, "response_lanes", None))
    processes = getattr(arguments, "processes", 1)
    check_connection_budget(processes, pool_size, arguments.concurrency)
    if processes == 1 or getattr(arguments, "process_index", 0):
        return None
    if not arguments.run_forever:
        raise ValueError("several worker processes need --run-forever")
    stop_requested = Event()
    on_signals(stop_requested)
    return run_processes(worker_process_commands(arguments), stop_requested)


def run_processes(commands: list[list[str]], stop_requested: Event) -> int:
    """Run one worker process per command until a stop or any one exits.

    Then each still running is asked to stop as on a shutdown signal: it
    finishes its current jobs and gives back batched claims. Exit status 0
    only for a requested stop that every process finished cleanly, so the
    container restarts them all when one fails.
    """
    # Each process's health-check file exists from the start, so one stuck
    # before its first job still ages into a failed health check.
    for index in range(1, len(commands) + 1):
        touch_progress_file(index)
    processes: list[subprocess.Popen[bytes]] = []
    try:
        for command in commands:
            processes.append(subprocess.Popen(command))
        while not stop_requested.is_set() and all(
            process.poll() is None for process in processes
        ):
            stop_requested.wait(1)
    finally:
        for process in processes:
            if process.poll() is None:
                process.terminate()
        codes = [process.wait() for process in processes]
    for index, code in enumerate(codes, start=1):
        print(json.dumps({"event": "worker_process", "process": index, "exit_code": code}),
              flush=True)
    clean = stop_requested.is_set() and len(codes) == len(commands)
    return 0 if clean and not any(codes) else 1


def _validate_lanes(concurrency: int, owner: str, lease_seconds: int) -> None:
    if concurrency < 1 or concurrency > MAX_CONCURRENCY:
        raise ValueError(f"concurrency must be between 1 and {MAX_CONCURRENCY}")
    if not owner:
        raise ValueError("lease owner is required")
    if lease_seconds <= 0:
        raise ValueError("lease duration must be positive")


def process_concurrently(
    processor: ObservationProcessor,
    *,
    concurrency: int,
    owner: str,
    max_jobs: int,
    lease_seconds: int = 30,
    stop_requested: Event | None = None,
) -> list[ProcessResult]:
    """Process up to ``max_jobs`` jobs across up to ``concurrency`` lanes.

    Lanes are in-process threads that share the processor, the database pool,
    and the archive pool. The database claim transaction (``FOR UPDATE SKIP
    LOCKED`` plus lease owner/token fencing) and the archive pool bound the
    work: at most ``concurrency`` jobs run at once and at most ``max_jobs``
    jobs are claimed per call. A lane stops at the first empty claim, or when
    no database connection comes free for its claim. When
    ``stop_requested`` is set, lanes finish their current job and do not
    claim another; the call then waits for the bounded in-flight set and
    returns its results. Lane failures are isolated as in ``_run_lanes``.
    """
    _validate_lanes(concurrency, owner, lease_seconds)
    if max_jobs < 0:
        raise ValueError("max jobs must not be negative")
    if max_jobs == 0:
        return []
    results: list[ProcessResult] = []
    results_lock = threading.Lock()
    jobs_remaining = max_jobs
    jobs_lock = threading.Lock()

    def claim_loop(lane_index: int, stop_claiming: Event) -> None:
        nonlocal jobs_remaining
        while not stop_claiming.is_set():
            if stop_requested is not None and stop_requested.is_set():
                return
            with jobs_lock:
                if jobs_remaining == 0:
                    return
                jobs_remaining -= 1
            try:
                result = processor.process_once(
                    owner=lane_owner(owner, lane_index),
                    lease_seconds=lease_seconds,
                )
            except POOL_BUSY:
                # No connection for this claim: end this lane's batch as if
                # the queue were empty; the next batch claims again.
                return
            if result is None:
                return
            with results_lock:
                results.append(result)

    _run_lanes(concurrency, claim_loop)
    return results


def process_until_stopped(
    processor: ObservationProcessor,
    *,
    concurrency: int,
    owner: str,
    lease_seconds: int,
    stop_requested: Event,
    idle_seconds: float,
    claims_ready: Callable[[], bool],
    maintain: Callable[[Semaphore], None],
    on_result: Callable[[ProcessResult], None],
    progress: Callable[[], None] = lambda: None,
    response_lanes: int | None = None,
) -> bool:
    """Keep ``concurrency`` lanes claiming until ``stop_requested`` is set.

    Returns whether every claim no lane started is known to be given back.

    There is no batch: a lane that finds the queue empty, ``claims_ready``
    false, or no free database connection, waits ``idle_seconds`` and claims
    again, so one long job never leaves the other lanes idle. Queue
    maintenance runs on its own timer thread, calling ``maintain`` every
    ``idle_seconds`` while ``claims_ready`` holds, so it never waits for a
    lane and no lane waits for it. A maintenance failure is reported by type
    only, never its message, and a later tick tries again. Each result goes to
    ``on_result`` as its job finishes, one at a time. Lane failures are
    isolated as in ``_run_lanes``. The call returns once every lane has
    stopped, then waiting claims are given back, then the timer has stopped;
    it waits at most ``MAINTENANCE_STOP_SECONDS`` for each of the last two.

    With two or more lanes, ``lane_work_types`` reserves ``response_lanes``
    for responses so long derived work can never hold them all. Each derived
    lane takes a turn from a shared semaphore, one per derived lane, before it
    claims, and ``maintain`` receives the same semaphore for its heavy work.
    A batch of claims is never larger than the lanes of its kind not running
    a job, but in the Reset-first window, when batches are full. Claims no
    lane started are given back after half their lease, and at once on a stop,
    by a thread of their own: every lane may be stuck, or finishing a long job.
    It looks at least eight times a lease, however long ``idle_seconds`` is.

    Each lane and the timer call ``progress`` every time round their loops;
    the health check tracks each thread, so a stuck lane shows even while the
    other lanes and maintenance keep going.
    """
    _validate_lanes(concurrency, owner, lease_seconds)
    report_lock = threading.Lock()
    responses = response_lane_count(concurrency, response_lanes)
    derived_turns = Semaphore(max(1, concurrency - responses))
    batch_lanes = getattr(processor, "batch_lanes", None)
    if isinstance(batch_lanes, dict) and responses:
        # Less the derived lane's turn the maintenance timer may hold.
        batch_lanes.update({RESPONSE_WORK_TYPES: responses,
                            DERIVED_WITHOUT_BUILDS: concurrency - responses - 1})

    release = getattr(processor, "release_batched_claims", None)
    lanes_done, all_returned = Event(), Event()

    def give_back(waited_seconds: float | None = None) -> bool:
        try:
            if callable(release):
                release(waited_seconds)
            return True
        except (Error, *POOL_BUSY) as error:
            # The next call tries again: see ``release_batched_claims``.
            print(json.dumps({"event": "worker_claim", "status": "release_failed",
                              "error": type(error).__name__}), flush=True)
            return False

    def give_back_timer() -> None:
        while not lanes_done.wait(min(idle_seconds, lease_seconds / 8)):
            give_back(0 if stop_requested.is_set() else lease_seconds / 2)
        if give_back():
            all_returned.set()

    def maintenance_timer() -> None:
        while not stop_requested.is_set():
            progress()
            if claims_ready() and not stop_requested.is_set():
                try:
                    maintain(derived_turns)
                except Exception as error:  # noqa: BLE001 - retried next tick
                    print(
                        json.dumps(
                            {
                                "event": "worker_maintenance",
                                "status": "failed",
                                "error": type(error).__name__,
                            }
                        ),
                        flush=True,
                    )
            stop_requested.wait(idle_seconds)

    def claim_loop(lane_index: int, stop_claiming: Event) -> None:
        def stopped() -> bool:
            return stop_claiming.is_set() or stop_requested.is_set()

        work_type_order = lane_work_types(lane_index, concurrency, response_lanes)
        limits = [{"work_types": kinds} for kinds in work_type_order or ()] or [{}]
        takes_turns = work_type_order not in (None, (RESPONSE_WORK_TYPES,))
        others: list[ProcessResult] = []
        if isinstance(batch_lanes, dict):
            limits = [{**limit, "others": others} for limit in limits]
        while not stopped():
            others.clear()
            progress()
            if takes_turns and not derived_turns.acquire(timeout=idle_seconds):
                continue
            try:
                ready = claims_ready()
                if stopped():
                    return
                result = None
                for limit in limits if ready else ():
                    result = processor.process_once(
                        owner=lane_owner(owner, lane_index),
                        lease_seconds=lease_seconds,
                        **limit,
                    )
                    if result is not None:
                        break
            except POOL_BUSY as error:
                # No connection for this lane's claim. It waits like an empty
                # queue and claims again; the other lanes keep working.
                print(
                    json.dumps(
                        {
                            "event": "worker_claim",
                            "status": "pool_busy",
                            "lane": lane_index,
                            "error": type(error).__name__,
                        }
                    ),
                    flush=True,
                )
            finally:
                if takes_turns:
                    derived_turns.release()
            if result is None:
                stop_requested.wait(idle_seconds)
                continue
            with report_lock:
                for one in (result, *others):
                    on_result(one)

    timer = threading.Thread(
        target=maintenance_timer, name="clashlens-worker-maintenance", daemon=True
    )
    timer.start()
    returns = threading.Thread(
        target=give_back_timer, name="clashlens-worker-give-back", daemon=True
    )
    returns.start()
    try:
        _run_lanes(concurrency, claim_loop)
    finally:
        stop_requested.set()
        lanes_done.set()
        returns.join(MAINTENANCE_STOP_SECONDS)
        timer.join(MAINTENANCE_STOP_SECONDS)
    return all_returned.is_set()


class ObservationProcessor:
    def __init__(
        self,
        database: Database,
        archive: S3ArchiveReader,
        stage_metrics: StageMetrics | None = None,
        claim_batch: int = 1,
    ) -> None:
        if claim_batch < 1:
            raise ValueError("claim batch must be positive")
        self.database = database
        self.release_database = database
        self._unreturned: list[Claim] = []
        self.tier_names = league_tiers.WorkerNames(database)
        self.archive = archive
        self.stage_metrics = stage_metrics
        self.database.stage_metrics = stage_metrics
        self._plan: deque[int] = deque()
        self._plan_lock = Lock()
        self._plan_refreshed_at: float | None = None
        self._plan_refreshing = False
        self._claim_count = 0
        self._lane_claims: dict[str, int] = {}
        # Response lanes, and derived lanes outside builds, share one batch of
        # claims per kind: one transaction leases up to ``claim_batch`` jobs
        # (``_claim_batch``), and whichever lane frees up first takes the
        # next. A build is never batched. ``claims`` owns whether each claim
        # is buffered or running.
        self.claim_batch = claim_batch
        self.claims = ClaimLedger((RESPONSE_WORK_TYPES, DERIVED_WITHOUT_BUILDS))
        self._batch_turns = dict.fromkeys((RESPONSE_WORK_TYPES, DERIVED_WITHOUT_BUILDS), 0)
        # Process n of N plans only jobs whose number leaves n - 1 divided by
        # N, so processes never race for the same newest jobs.
        self.plan_share = (1, 1)

    @property
    def batch_lanes(self) -> dict[tuple[str, ...], int]:
        return self.claims.lanes

    def _record_stage(self, stage: str, started_at: float) -> None:
        if self.stage_metrics is not None:
            self.stage_metrics.record(stage, monotonic() - started_at)

    def process_once(
        self,
        *,
        owner: str,
        lease_seconds: int = 30,
        work_types: tuple[str, ...] | None = None,
        others: list[ProcessResult] | None = None,
    ) -> ProcessResult | None:
        """Claim and run one job. With ``others``, it may run several in step
        and adds the rest's results there."""
        started_at = monotonic()
        # A claim counts against its kind's lanes from the moment a lane holds
        # it: a batched claim as it leaves its batch, any other before it is
        # made. The build lane is one of the derived lanes, so it claims no
        # build while claims leased for the free lanes wait for one.
        kind = DERIVED_WITHOUT_BUILDS if work_types == POPULATION_BUILD_WORK_TYPES else work_types
        batched = self.claim_batch > 1 and work_types in self.claims
        counted = kind in self.claims
        if counted and not batched and not self.claims.start_alone(kind):
            return None
        claim = None
        try:
            claim = self._claim_next(
                owner=owner, lease_seconds=lease_seconds, work_types=work_types
            )
            self._record_stage("python_claim", started_at)
            if claim is None:
                return None
            if others is not None and batched:
                first, *rest = self._process_in_step([claim, *self.claims.take_alike(
                    kind, claim, self._can_go_in_step, lease_seconds=lease_seconds)], lease_seconds)
                others.extend(rest)
                return first
            return self._process_claim(claim, lease_seconds=lease_seconds)
        finally:
            if counted and (claim is not None or not batched):
                self.claims.finish(kind)

    def _claim_next(
        self,
        *,
        owner: str,
        lease_seconds: int,
        work_types: tuple[str, ...] | None = None,
    ) -> Claim | None:
        if self.claim_batch > 1 and work_types in self.claims:
            assert work_types is not None
            return self.claims.take(
                work_types, lease_seconds=lease_seconds,
                fill=lambda free: self._claim_batch(owner, lease_seconds, work_types, free),
                renew=lambda claim: self.database.renew_claim(claim, lease_seconds=lease_seconds))
        # The newest-first plan holds only responses, so derived lanes skip it.
        limit = {} if work_types is None else {"work_types": work_types}
        with self._plan_lock:
            turn = self._lane_claims.get(owner, 0)
        reset_turn = turn % RESET_FIRST_CLAIM_EVERY == 0
        # The board's build and checks always go before a slower army build.
        limit["reset_first"] = reset_turn or work_types == POPULATION_BUILD_WORK_TYPES
        limit["reset_rush"] = turn % RESET_RUSH_OTHER_EVERY != RESET_RUSH_OTHER_EVERY - 1
        planned = False
        if work_types is None or "process_observation" in work_types:
            with self._plan_lock:
                self._claim_count += 1
                planned = self._claim_count % OLDEST_FIRST_CLAIM_EVERY != 0
        claim = None
        if planned:
            for attempt in range(NEWEST_PLAN_SIZE):
                if attempt == 0:
                    job_id = self._next_planned_job()
                else:
                    with self._plan_lock:
                        job_id = self._plan.popleft() if self._plan else None
                if job_id is None:
                    break
                # Only on a Reset turn does the newest live response yield.
                claim = self.database.claim_job(
                    owner=owner,
                    lease_seconds=lease_seconds,
                    job_id=job_id,
                    planned=reset_turn,
                    **limit,
                )
                if claim is not None:
                    break
        if claim is None:
            claim = self.database.claim_job(
                owner=owner, lease_seconds=lease_seconds, **limit
            )
        if claim is not None:
            with self._plan_lock:
                self._lane_claims[owner] = turn + 1
        return claim

    def _claim_batch(
        self, owner: str, lease_seconds: int, work_types: tuple[str, ...], free: int
    ) -> list[Claim]:
        """One batch of claims, taking turns like a lane's single claims do.

        Every other batch takes Reset-priority work first, three in four
        until the Reset's board publishes or 05:30 UTC, every derived one in
        the Reset-first window, and three batches of responses in four start
        from the newest-first plan; see ``_claim_next``.

        A batch leases no more jobs than its kind's ``free`` lanes, so none waits
        out its lease behind a long job. In the Reset-first window it is full
        however busy the lanes are: no background job, the long kind, starts
        then, and busy lanes picking one job each queued behind one another.
        """
        turn = self._batch_turns[work_types]
        self._batch_turns[work_types] = turn + 1
        reset_turn = turn % RESET_FIRST_CLAIM_EVERY == 0
        size = min(self.claim_batch, free)
        limit = {"owner": owner, "lease_seconds": lease_seconds, "limit": size,
                 "ahead": self.claim_batch - size,
                 "work_types": work_types, "reset_first": reset_turn,
                 "reset_rush": turn % RESET_RUSH_OTHER_EVERY != RESET_RUSH_OTHER_EVERY - 1}
        claims: list[Claim] = []
        if work_types == RESPONSE_WORK_TYPES and turn % OLDEST_FIRST_CLAIM_EVERY != 0:
            planned = self._next_planned_job()
            if planned is not None:
                def job_ids(count: int) -> list[int]:
                    with self._plan_lock:
                        return [planned, *(self._plan.popleft() for _ in range(
                            min(count - 1, len(self._plan))))]

                # Only on a Reset turn do the newest live responses yield.
                claims = self.database.claim_jobs(
                    job_ids=job_ids, planned=reset_turn, **limit
                )
        return claims or self.database.claim_jobs(**limit)

    def release_batched_claims(self, waited_seconds: float | None = None) -> int:
        """Give back batched claims no lane started, or only those that waited
        this long; each is claimable at once.

        ``release_database`` is the worker's maintenance connections: lanes
        stuck in the database hold every connection of their own. Claims
        whose return failed are given back again by the next call, even past
        their lease: a job another worker has taken since stays theirs.
        """
        self._unreturned += (self.claims.release() if waited_seconds is None
                             else self.claims.give_back(waited_seconds))
        returned = (self.release_database.release_claims(self._unreturned)
                    if self._unreturned else 0)
        self._unreturned = []
        return returned

    def _next_planned_job(self) -> int | None:
        plan_source = getattr(self.database, "newest_job_plan", None)
        if plan_source is None:
            return None
        with self._plan_lock:
            now = monotonic()
            age = (
                None
                if self._plan_refreshed_at is None
                else now - self._plan_refreshed_at
            )
            due = age is None or age >= (
                NEWEST_PLAN_MAX_AGE_SECONDS
                if self._plan
                else NEWEST_PLAN_EMPTY_RETRY_SECONDS
            )
            # One lane refreshes; the others keep using the current plan, or
            # the oldest-first order when it is empty.
            if not due or self._plan_refreshing:
                return self._plan.popleft() if self._plan else None
            self._plan_refreshing = True
        try:
            share, shares = self.plan_share
            plan = [job_id for job_id in plan_source(limit=NEWEST_PLAN_SIZE)
                    if job_id % shares == share - 1]
        finally:
            with self._plan_lock:
                self._plan_refreshing = False
                self._plan_refreshed_at = monotonic()
        with self._plan_lock:
            self._plan = deque(plan)
            return self._plan.popleft() if self._plan else None

    def process_job(
        self,
        job_id: int,
        *,
        owner: str,
        lease_seconds: int = 30,
    ) -> ProcessResult | None:
        started_at = monotonic()
        claim = self.database.claim_job(
            owner=owner, lease_seconds=lease_seconds, job_id=job_id
        )
        self._record_stage("python_claim", started_at)
        if claim is None:
            return None
        return self._process_claim(claim, lease_seconds=lease_seconds)

    def _can_go_in_step(self, claims: list[Claim]) -> bool:
        """Whether each claim is a different player's work: one day each, or
        Reset profiles and battle logs. Only a worker that reads responses
        from this machine's disk, not from the archive, runs any together."""
        return getattr(self.archive, "spool", None) is not None and (
            reconciliation_db.are_single_days(claims)
            or len({(claim.endpoint, claim.normalized_tag) for claim in claims}) == len(claims)
            and all(claim.work_type == "process_observation" and claim.priority == PYTHON_RESET_PRIORITY
                    and claim.endpoint in {"profile", "battle_log"} and claim.response_hash is not None
                    and claim.normalized_tag is not None and claim.observed_at is not None
                    and claim.http_status is not None and 200 <= claim.http_status < 300
                    and claim_contract_error(claim) is None for claim in claims))

    def _process_in_step(self, claims: list[Claim], lease_seconds: int) -> list[ProcessResult]:
        """Run claims ``_can_go_in_step`` allows together, profiles before
        battle logs. An error undoes its whole group: each job in it then
        runs on its own, which handles its own fault. A time limit may have
        outlasted the group's leases, so it hands them back instead, using
        none of their tries."""
        results: dict[int, ProcessResult] = {}
        for endpoint in (None, "profile", "battle_log") if len(claims) > 1 else ():
            together = [claim for claim in claims if claim.endpoint == endpoint]
            if len(together) < 2:
                continue
            try:
                with (self.stage_metrics.measure(WORKER_JOB_STAGES[together[0].work_type], len(together))
                      if self.stage_metrics is not None else nullcontext()):
                    results.update(self._complete_together(endpoint, together))
            except Exception as error:  # noqa: BLE001 - each job meets it again on its own
                timed_out = isinstance(error, (QueryCanceled, *SESSION_ENDED, *POOL_BUSY))
                print(json.dumps({"event": "jobs_in_step", "status": "handed_back" if timed_out else "run_one_by_one",
                                  "jobs": len(together), "error": type(error).__name__}), flush=True)
                if timed_out:
                    results.update((claim.job_id, self._hand_back(claim, "database_timeout")) for claim in together)
        return [results.get(claim.job_id) or self._process_waiting(claims[place:], lease_seconds)
                for place, claim in enumerate(claims)]

    def _process_waiting(self, claims: list[Claim], lease_seconds: int) -> ProcessResult:
        """Run the first of ``claims`` on its own, having renewed the leases
        of those that wait for it: it can wait 10 seconds for a busy Reset."""
        for waiting in claims[1:]:
            with suppress(LeaseLost, Error):
                self.database.renew_claim(waiting, lease_seconds=lease_seconds)
        return self._process_claim(claims[0], lease_seconds=lease_seconds)

    def _complete_together(
        self, endpoint: str | None, claims: list[Claim]
    ) -> dict[int, ProcessResult]:
        """The result of each claim done together; the rest must run alone."""
        if endpoint is None:
            live = reconciliation_db.complete_days(self.database, claims)
            outcomes = dict.fromkeys((claim.job_id for claim in claims), "processed")
        else:
            read = []
            for claim in claims:
                started_at = monotonic()
                body = self.archive.spool.verify(claim.response_hash)
                self._record_stage("python_archive_local_verify", started_at)
                if body is not None:
                    read.append((claim, self._parse_player_response(claim, body)))
            complete = (ingestion.complete_profiles if endpoint == "profile"
                        else battle_ingestion.complete_battle_logs)
            live = complete(self.database, read)
            outcomes = {claim.job_id: "processed_with_gaps" if getattr(
                response, "has_row_gap", False) else "processed" for claim, response in read}
        kept = {claim.job_id for claim in live}
        return {job_id: ProcessResult(job_id, outcome if job_id in kept else "lease_lost")
                for job_id, outcome in outcomes.items()}

    def _parse_player_response(self, claim: Claim, body: bytes) -> Any:
        """``claim``'s saved profile or battle log."""
        started_at = monotonic()
        scope: dict[str, Any] = {
            "expected_tag": claim.normalized_tag, "observed_at": claim.observed_at,
            "endpoint_version": claim.endpoint_version, "parser_version": claim.parser_version}
        parsed: Any = (parse_profile(body, tier_names=self.tier_names, **scope)
                       if claim.endpoint == "profile" else parse_battle_log(body, **scope))
        self._record_stage(f"python_parse_{claim.endpoint}", started_at)
        return parsed

    def _process_claim(self, claim: Claim, *, lease_seconds: int) -> ProcessResult:
        stage = WORKER_JOB_STAGES.get(claim.work_type)
        timing = (
            self.stage_metrics.measure(stage)
            if self.stage_metrics is not None and stage is not None
            else nullcontext()
        )
        with timing:
            return self._process_claim_with_retries(claim, lease_seconds=lease_seconds)

    def _process_claim_with_retries(
        self, claim: Claim, *, lease_seconds: int
    ) -> ProcessResult:
        # PostgreSQL rolls back only one side of a deadlock. Rerun that job under
        # the same claim so it neither stops the worker nor uses up an attempt.
        reason = "database_deadlock"
        try:
            for _ in range(DATABASE_CONFLICT_RETRIES):
                try:
                    return self._process_claim_once(claim, lease_seconds=lease_seconds)
                except (DeadlockDetected, SerializationFailure):
                    continue
            return self._fail(claim, "database_deadlock", retryable=True)
        except (DeadlockDetected, SerializationFailure):
            pass
        except DATABASE_REJECTIONS as error:
            # PostgreSQL refused this job's writes, such as a Reset evidence
            # row its check rejects: keep its reason without the row values.
            return self._fail_within_attempts(
                claim, "database_rejected", error.diag.message_primary or type(error).__name__)
        except LockNotAvailable:
            # A short lock wait limit, such as a battle log's on a busy Reset,
            # gave up and its transaction rolled back.
            reason = "database_lock_busy"
        except QueryCanceled:
            # The worker's statement deadline cancelled stuck work and its
            # transaction rolled back.
            reason = "database_timeout"
        except SESSION_ENDED:
            # The session ended mid-transaction, even while committing. Trust
            # the job's saved attempt, not the error: a commit that landed
            # stays done and is never run again.
            reason = "database_session_timeout"
            saved = self._saved_result(claim, reason)
            if saved is not None:
                return saved
        except POOL_BUSY:
            # No pool connection came free in time, so this job's next write
            # never started.
            reason = "database_pool_timeout"
        except Error:
            # Losing the database still stops the worker for a restart.
            raise
        except Exception as error:  # noqa: BLE001 - one job's fault stays in that job
            # Raised, it would stop every lane on each of the job's tries. Keep
            # only its type: its message can carry the job's data.
            return self._fail_within_attempts(claim, "calculation_error", type(error).__name__)
        finally:
            if claim.work_type in POPULATION_BUILD_WORK_TYPES:
                # Return freed build buffers to the OS instead of retaining them.
                try:
                    ctypes.CDLL("libc.so.6").malloc_trim(ctypes.c_size_t(0))
                except (OSError, AttributeError):
                    pass  # glibc or malloc_trim is unavailable on this platform.
        return self._hand_back(claim, reason)

    def _hand_back(self, claim: Claim, reason: str) -> ProcessResult:
        # The failed or cancelled transaction recorded no outcome: hand the
        # job back without using an attempt. It is lost only if another
        # worker or maintenance took it.
        try:
            claimed_jobs.release_conflicted(self.database, claim, reason)
        except LeaseLost:
            return ProcessResult(claim.job_id, "lease_lost")
        return ProcessResult(claim.job_id, "retrying", reason)

    def _process_claim_once(self, claim: Claim, *, lease_seconds: int) -> ProcessResult:
        error = claim_contract_error(claim)
        if error is not None:
            return self._fail(claim, error, retryable=False)
        handler = JOB_CONTRACTS[claim.work_type].handler
        if handler == "reconcile":
            try:
                self.database.renew_claim(claim, lease_seconds=lease_seconds)
                reconciliation_db.complete_reconciliation(self.database, claim)
            except LeaseLost:
                return ProcessResult(claim.job_id, "lease_lost")
            except DomainRuleError as error:
                return self._complete_retired(claim, error)
            return ProcessResult(claim.job_id, "processed")
        if handler in {"snapshot", "analytics"}:
            try:
                self.database.renew_claim(claim, lease_seconds=lease_seconds)
                if handler == "snapshot":
                    snapshots.complete_snapshot(self.database, claim)
                else:
                    boundary_publication.complete_analytics(self.database, claim)
            except LeaseLost:
                return ProcessResult(claim.job_id, "lease_lost")
            except DomainRuleError as error:
                return self._complete_retired(claim, error)
            except (KeyError, TypeError, ValueError) as error:
                return self._fail(
                    claim,
                    "dependency_not_ready"
                    if "dependency" in str(error)
                    else "invalid_work_input",
                    detail=str(error),
                    retryable=False,
                )
            return ProcessResult(claim.job_id, "processed")
        if handler in {"army_analytics", "army_redecode"}:
            try:
                self.database.renew_claim(claim, lease_seconds=max(lease_seconds, 300))
                if handler == "army_analytics":
                    army_ingestion.complete_army_analytics(self.database, claim)
                else:
                    army_ingestion.complete_army_redecode(self.database, claim)
            except LeaseLost:
                return ProcessResult(claim.job_id, "lease_lost")
            except DomainRuleError as error:
                return self._complete_retired(claim, error)
            except (KeyError, TypeError, ValueError) as error:
                is_dependency = (
                    "dependency" in str(error).lower()
                    or "not completed" in str(error).lower()
                    or "pending" in str(error).lower()
                )
                return self._fail(
                    claim,
                    "dependency_not_ready" if is_dependency else "invalid_work_input",
                    detail=str(error),
                    retryable=is_dependency,
                )
            return ProcessResult(claim.job_id, "processed")
        if handler == "reconcile_pass": return ProcessResult(claim.job_id, queue_refresh.reconcile_pass.run_step(self.database, claim))
        assert claim.endpoint_version is not None

        uses_local_spool = (
            claim.work_type == "process_observation"
            and getattr(self.archive, "spool", None) is not None
        )
        if claim.response_hash is None or (
            not uses_local_spool and claim.archive_reference is None
        ):
            return self._fail(claim, "missing_archive_metadata", retryable=False)

        if (
            claim.endpoint == "profile"
            and claim.http_status is not None
            and 200 <= claim.http_status < 300
        ):
            try:
                if ingestion.supersede_profile(self.database, claim):
                    return ProcessResult(claim.job_id, "superseded")
            except LeaseLost:
                return ProcessResult(claim.job_id, "lease_lost")

        def renew_lease() -> None:
            # Heartbeat from the reader: keeps the renewed lease window
            # ahead of the bounded remote retry wall time. Lease loss
            # raises and discards any partial fallback result.
            self.database.renew_claim(claim, lease_seconds=lease_seconds, always=True)

        try:
            # Renew before a remote read, which can retry for a bounded time. A
            # local spool read skips this unless the saved copy is gone. The second
            # checks the claim before parsing; it writes a new lease once half is used.
            if not uses_local_spool:
                renewal_started_at = monotonic()
                self.database.renew_claim(claim, lease_seconds=lease_seconds, always=True)
                self._record_stage("python_lease_renew", renewal_started_at)
            archive_started_at = monotonic()
            try:
                if uses_local_spool:
                    archived = read_saved_evidence(self.database, self.archive, claim, renew_lease)
                else:
                    archived = self.archive.read_verified(
                        claim.archive_reference,
                        claim.response_hash,
                        heartbeat=renew_lease,
                    )
            finally:
                self._record_stage(
                    "python_archive_local_verify"
                    if uses_local_spool
                    else "python_archive_get_verify",
                    archive_started_at,
                )
            renewal_started_at = monotonic()
            self.database.renew_claim(claim, lease_seconds=lease_seconds)
            self._record_stage("python_lease_renew", renewal_started_at)
        except ArchiveReadError as error:
            try:
                state = claimed_jobs.fail_claim(
                    self.database,
                    claim,
                    category=error.category,
                    detail=str(error),
                    retryable=error.retryable,
                )
            except LeaseLost:
                return ProcessResult(claim.job_id, "lease_lost")
            return ProcessResult(
                claim.job_id,
                "retrying"
                if state in {"waiting_retry", "waiting_dependency"}
                else "failed",
                error.category,
            )
        except LeaseLost:
            return ProcessResult(claim.job_id, "lease_lost")

        if claim.http_status is None:
            return self._fail(claim, "missing_http_status", retryable=False)
        if claim.http_status < 200 or claim.http_status >= 300:
            try:
                claimed_jobs.complete_classified(
                    self.database, claim, outcome="source_non_success"
                )
            except LeaseLost:
                return ProcessResult(claim.job_id, "lease_lost")
            return ProcessResult(claim.job_id, "classified", "non_success")

        if claim.observed_at is None:
            return self._fail(claim, "missing_observation_time", retryable=False)

        try:
            if claim.endpoint == "profile":
                if claim.normalized_tag is None or claim.endpoint_version is None:
                    return self._fail(claim, "missing_player_scope", retryable=False)
                profile = self._parse_player_response(claim, archived.body)
                domain_started_at = monotonic()
                ingestion.complete_profile(self.database, claim, profile)
                self._record_stage("python_domain_profile", domain_started_at)
                outcome = "processed"
            elif claim.endpoint == "battle_log":
                if claim.normalized_tag is None or claim.endpoint_version is None:
                    return self._fail(claim, "missing_player_scope", retryable=False)
                battle_log = self._parse_player_response(claim, archived.body)
                if battle_ingestion.supersede_battle_log(
                    self.database, claim, battle_log
                ):
                    return ProcessResult(claim.job_id, "superseded")
                domain_started_at = monotonic()
                battle_ingestion.complete_battle_log(self.database, claim, battle_log)
                self._record_stage("python_domain_battle_log", domain_started_at)
                outcome = (
                    "processed_with_gaps" if battle_log.has_row_gap else "processed"
                )
            elif claim.endpoint == "league_history":
                if claim.normalized_tag is None:
                    return self._fail(claim, "missing_player_scope", retryable=False)
                parse_started_at = monotonic()
                history = parse_league_history(
                    archived.body,
                    expected_tag=claim.normalized_tag,
                    observed_at=claim.observed_at,
                    parser_version=claim.parser_version,
                )
                self._record_stage("python_parse_league_history", parse_started_at)
                domain_started_at = monotonic()
                complete_league_history(self.database, claim, history)
                self._record_stage("python_domain_league_history", domain_started_at)
                outcome = "processed_with_gaps" if history.has_row_gap else "processed"
            else:
                parse_started_at = monotonic()
                rankings = parse_global_player_rankings(
                    archived.body,
                    endpoint_version=claim.endpoint_version,
                    parser_version=claim.parser_version,
                )
                self._record_stage("python_parse_rankings", parse_started_at)
                domain_started_at = monotonic()
                ingestion.complete_rankings(self.database, claim, rankings)
                self._record_stage("python_domain_rankings", domain_started_at)
                outcome = "processed"
        except (
            ProfileParseError,
            BattleLogParseError,
            RankingParseError,
            LeagueHistoryParseError,
        ) as error:
            return self._fail(claim, error.category, detail=str(error), retryable=False)
        except DomainRuleError as error:
            return self._complete_retired(claim, error)
        except LeaseLost:
            return ProcessResult(claim.job_id, "lease_lost")
        return ProcessResult(claim.job_id, outcome)

    def _fail_within_attempts(self, claim: Claim, category: str, detail: str) -> ProcessResult:
        try:
            return self._fail(claim, category, detail=detail, retryable=True)
        except SESSION_ENDED:
            saved = self._saved_result(claim, category)
            if saved is not None:
                return saved
        except (
            *DATABASE_REJECTIONS,
            DeadlockDetected,
            SerializationFailure,
            QueryCanceled,
            LockNotAvailable,
            *POOL_BUSY,
        ):
            pass
        except Error:
            raise
        except Exception:  # noqa: BLE001, S110 - saving the failure met the job's fault again
            pass
        # Saving the failure was refused, conflicted, timed out or met the
        # job's fault again. Leave the lease to run out so queue maintenance
        # retries the job or fails its last try.
        return ProcessResult(claim.job_id, "retrying", category)

    def _saved_result(self, claim: Claim, reason: str) -> ProcessResult | None:
        try:
            saved = self.database.finished_attempt(claim)
        except (*SESSION_ENDED, QueryCanceled, *POOL_BUSY):
            # Unknown: leave the lease to run out; maintenance recovers
            # the job only if it is still unfinished.
            return ProcessResult(claim.job_id, "retrying", reason)
        if saved is None:
            return None
        state, outcome, category = saved
        if state == "stale":
            return ProcessResult(claim.job_id, "lease_lost")
        if state != "complete":
            return ProcessResult(
                claim.job_id,
                "retrying"
                if state in {"waiting_retry", "waiting_dependency"}
                else "failed",
                category,
            )
        if outcome == "superseded":
            return ProcessResult(claim.job_id, "superseded")
        if outcome == "source_non_success":
            return ProcessResult(claim.job_id, "classified", "non_success")
        if outcome == "season_detail_retired":
            return ProcessResult(claim.job_id, outcome, outcome)
        gaps = outcome == "processed_with_gaps" or (
            claim.endpoint == "league_history" and outcome == "official_partial"
        )
        return ProcessResult(
            claim.job_id, "processed_with_gaps" if gaps else "processed"
        )

    def _complete_retired(self, claim: Claim, error: DomainRuleError) -> ProcessResult:
        if error.category != "season_detail_retired":
            raise error
        try:
            claimed_jobs.complete_terminal(
                self.database, claim, outcome="season_detail_retired"
            )
        except LeaseLost:
            return ProcessResult(claim.job_id, "lease_lost")
        return ProcessResult(claim.job_id, "season_detail_retired", error.category)

    def _fail(
        self,
        claim: Claim,
        category: str,
        *,
        detail: str | None = None,
        retryable: bool,
    ) -> ProcessResult:
        try:
            state = claimed_jobs.fail_claim(
                self.database,
                claim,
                category=category,
                detail=detail or category,
                retryable=retryable,
            )
        except LeaseLost:
            return ProcessResult(claim.job_id, "lease_lost")
        return ProcessResult(
            claim.job_id,
            "retrying"
            if state in {"waiting_retry", "waiting_dependency"}
            else "failed",
            category,
        )

    def process_until_idle(
        self,
        *,
        owner: str,
        max_jobs: int = 100,
        lease_seconds: int = 30,
        stop_requested: Event | None = None,
        progress: Callable[[], None] = lambda: None,
    ) -> list[ProcessResult]:
        results: list[ProcessResult] = []
        for _ in range(max_jobs):
            progress()
            if stop_requested is not None and stop_requested.is_set():
                break
            try:
                result = self.process_once(owner=owner, lease_seconds=lease_seconds)
            except POOL_BUSY:
                break
            if result is None:
                break
            results.append(result)
        return results
