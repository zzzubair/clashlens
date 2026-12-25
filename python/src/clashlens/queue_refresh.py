"""New evidence for a player queues a recheck of each ended day it can
change, of the current Season or, for a week after its end while it still
takes corrections, the Season before, in the day recheck lane
(``background_pacing``). A day usually waits in one recheck at most: new
evidence for a day whose recheck has not started adds nothing, as that
recheck reads the newest evidence when it runs; one already running may have
read too early, so the evidence queues one more. From 16:41 on 9 Oct 2026, 21,088
rechecks in 39 minutes were for 3,782 player days. A recheck of every active
player's last two ended days twice a day catches anything else, in the same
lane: about 25,000 at once at backfill priority held Season repair and the
Reset's day-end recalculations back for 6 to 7 hours a day (10 Oct 2026). So
each pass is queued in full with due times spread evenly over
``RECHECK_SPREAD`` and each created when due, and in the lane a recheck for
new evidence goes before it (``background_pacing``). Evidence merges only
into a recheck already due, which then goes first as evidence; one not yet
due still runs later.

A pass starts only while its lane has room and live work keeps up, and the
night one only before midnight, due by 03:00 at the latest: on 11 Oct 2026
the 23:00 pass queued about 17,500 rechecks into a lane finishing 5,800 to
8,250 an hour, and the work due rose from 5,314 at 23:40 to 20,405 at 04:00,
into the Reset. A pass with no room tries again at the next check; rechecks
for new evidence still run.

A settled day (``settled``) is not rechecked for a reading alone: a
profile or battle log processed, an unchanged battle-log check, the
twice-daily pass, or the day-end recalculation (``reconciliation_db``).
Its Reset total is proven once and no later reading takes that back; only
evidence that can change the answer reaches it: its battles, the next
day's start, an official total, the weekly league record or a repair. On
10 November 2026, 10,090 of about 13,070 players got a new day result
after the first board, and the calculated end changed for 1."""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from time import monotonic
from typing import Any

from psycopg.types.json import Jsonb

from . import day_recalculation, db, domain, job_contracts, reconcile_pass, reset_total
from .background_pacing import (
    DAY_RECHECK_PRIORITY,
    LIVE_LAG_MIN_JOBS,
    LIVE_LAG_PAUSE_SECONDS,
    LIVE_WORK_TYPES,
)
from .in_step import Ask, Save, Steps, stepped, steps_of
from .reading_rule import SETTLE_WINDOW
from .reconciliation import RECONCILIATION_RULE_VERSION
from .season_lifecycle import SEASON_CLOSE_WAIT

EVIDENCE_REFRESH_WINDOW = timedelta(days=7)
CHECK_INTERVAL_SECONDS = 600
RECHECK_SPREAD = timedelta(hours=4)
RESET_PROOF_WINDOW = timedelta(hours=1)
RECHECK_ROOM = 5000
NIGHT_PASS_DUE_BY = timedelta(hours=22)  # 03:00 UTC, counted from the Reset.
_VERSIONS = {
    "parser": db.DEFAULT_PARSER_VERSION, "processing": job_contracts.PROCESSING_VERSION,
    "domain": job_contracts.DOMAIN_RULE_VERSION, "analytics": job_contracts.ANALYTICS_RULE_VERSION,
    "rule": RECONCILIATION_RULE_VERSION,
}


def _seasons(at: datetime) -> dict[str, str | None]:
    """The Seasons whose days evidence seen at ``at`` may change: the current
    one, and the one before until ``SEASON_CLOSE_WAIT`` after it ended, when
    its corrections stop."""
    season_start = domain.ranked_day_for(at).season_start
    previous = domain.ranked_day_for(season_start - timedelta(days=1)).official_season_id
    return {"season": domain.ranked_day_for(at).official_season_id,
            "previous": previous if at < season_start + SEASON_CLOSE_WAIT else None}


def settled(player: str, day: str, read_at: str) -> str:
    """SQL, over the SQL expressions ``player``, ``day`` and ``read_at``:
    whether the player's day from ``day`` is settled for a reading taken at
    ``read_at``, so no reading from then on can change it. Its newest
    result is Complete, its Reset total proven (``reset_total``), its
    automatic loss confirmed or not applicable (``loss_rule``), and the
    reading taken after ``SETTLE_WINDOW`` past the day's end, as a reading
    inside it may still show the loss landing, even one processed later.
    Needs the query's ``%(rule)s``."""
    return f"""COALESCE((
        SELECT newest.state = 'Complete'
           AND newest.formula_components -> 'reset_total' ->> 'proven' = 'true'
           AND newest.automatic_defense_evidence_state IN ('confirmed', 'not_applicable')
           AND {read_at} >= newest.ranked_day_end
               + interval '{int(SETTLE_WINDOW.total_seconds())} seconds'
        FROM ranked_day_versions AS newest
        WHERE newest.player_id = {player} AND newest.ranked_day_start = {day}
          AND newest.reconciliation_rule_version = %(rule)s
        ORDER BY newest.version DESC LIMIT 1), false)"""


def _day_text(day_start: datetime) -> str:
    return f"{day_start.astimezone(UTC):%Y-%m-%dT%H:%M:%SZ}"


# The worker's database role reaches jobs through its view, the collector's
# only through the table, which names the state ``status``.
_WORKER_JOBS = ("python_processing_jobs_worker", "state")
_COLLECTOR_JOBS = ("python_processing_jobs", "status")


# What new evidence for a player's ended day finds in the day recheck
# lane, and what it does there. ``_queue_day`` decides it in one
# statement, the only place evidence queues a recheck:
#
# - ``absorbing``: a recheck of the day pending and due, not being
#   started (``_ABSORBING``). It reads the newest evidence when it runs,
#   so the evidence adds nothing; one from the twice-daily pass (trigger
#   ``recheck``) takes the evidence's trigger, so it goes first as
#   evidence does. It stays locked until the evidence's transaction ends,
#   so no worker starts it before the evidence is saved.
# - ``not_due``: one pending but due later, as the twice-daily pass
#   spreads its rechecks over ``RECHECK_SPREAD``: the evidence queues its
#   own, due now; both run.
# - ``calculating``: a worker has claimed it or is claiming it (its row
#   locked), or it failed and waits to retry: it may have read too early,
#   so the evidence queues one more.
# - ``none``: the evidence queues one.
#
# A recheck moves on as any job does: claimed, then complete, or failed
# and retried by the worker. Two saves committing at once can each queue
# one; both run. The twice-daily pass (``queue_recheck``) skips a day
# with a recheck pending or waiting to retry.

# The ``absorbing`` recheck of %(player)s's day %(day)s, as ``job``; the
# caller adds ``FOR UPDATE SKIP LOCKED``, so one a worker is starting is
# ``calculating``.
_ABSORBING = f"""
job.work_type = 'reconcile_ranked_day' AND job.{{state}} = 'pending'
AND job.priority = {DAY_RECHECK_PRIORITY}
AND job.due_at <= clock_timestamp()
AND job.input_json ->> 'player_id' = %(player)s
AND job.input_json ->> 'ranked_day_start' = %(day)s
"""


@stepped
def _queue_day(connection: Any, player_id: int, day_start: datetime, key: str,
               trigger: str = "evidence", only_if: str = "TRUE",
               jobs: tuple[str, str] = _WORKER_JOBS, **params: Any) -> Steps:
    """Queue a recheck unless a pending, due recheck can absorb its evidence."""
    day, (relation, state) = _day_text(day_start), jobs
    yield [Save(
        f"""
        WITH waiting AS MATERIALIZED (
            SELECT job.id FROM {relation} AS job
            WHERE {_ABSORBING.format(state=state)}
            LIMIT 1 FOR UPDATE SKIP LOCKED),
        upgraded AS (
            UPDATE {relation} AS job
            SET input_json = job.input_json || jsonb_build_object('trigger', %(trigger)s::text)
            FROM waiting WHERE job.id = waiting.id
              AND job.input_json ->> 'trigger' = 'recheck' AND {only_if})
        INSERT INTO {relation} (observation_id, work_type,
            deduplication_key, input_json, {state}, due_at, parser_version,
            processing_version, domain_rule_version, analytics_rule_version, priority)
        SELECT NULL, 'reconcile_ranked_day', %(key)s, %(input)s, 'pending',
               clock_timestamp(), %(parser)s, %(processing)s, %(domain)s, %(analytics)s,
               {DAY_RECHECK_PRIORITY}
        WHERE NOT EXISTS (SELECT FROM waiting) AND {only_if}
        ON CONFLICT (deduplication_key) DO NOTHING
        """,
        {**_VERSIONS, **params, "player": str(player_id), "day": day, "trigger": trigger,
         "key": f"{key}:{day}", "input": Jsonb({
             "player_id": int(player_id), "ranked_day_start": day, "trigger": trigger})},
    )]


_FIRST_COVERED = """COALESCE((
    SELECT min(profile.response_completed_at) FROM collector_observations AS profile
    WHERE profile.player_id = %(player)s AND profile.endpoint = 'profile'
      AND profile.http_status BETWEEN 200 AND 299
      AND profile.response_completed_at <= %(at)s
      AND profile.response_completed_at > GREATEST(%(at)s - %(window)s, (
          SELECT max(earlier.observed_at) FROM battle_log_observations AS earlier
          WHERE earlier.player_id = %(player)s AND earlier.parser_version = %(log_parser)s
            AND earlier.observed_at < %(at)s))), %(at)s)"""


@stepped
def queue_for_reading(connection: Any, player_id: int, evidence: str, at: datetime,
                      log_parser: str | None = None) -> Steps:
    """A profile or battle log read at ``at`` can judge the newest ended day,
    and its own day once that has ended, when it is processed late. So can
    one naming the Season of a day saved before any profile named it, as a
    first battle log processed before the first profile saves Day 1. Not a
    settled day (``settled``), for the profile, or for a battle log, saved
    under ``log_parser``, for each profile it first covers. ``own`` takes the
    player's days by their start: searched by their end, PostgreSQL could read
    every player's row of the day for each reading."""
    read_at = "%(at)s" if log_parser is None else _FIRST_COVERED
    by_log = {} if log_parser is None else {"log_parser": log_parser}
    [rows] = yield [Ask(
        f"""
        WITH own AS MATERIALIZED (
            SELECT ranked_day_start, ranked_day_end FROM ranked_day_versions
            WHERE player_id = %(player)s AND reconciliation_rule_version = %(rule)s
              AND official_season_id IN (%(season)s, %(previous)s, 'unknown')
              AND ranked_day_start > %(at)s - %(window)s - interval '24 hours'
              AND ranked_day_start <= %(at)s
        )
        SELECT day.ranked_day_start FROM (
            (SELECT ranked_day_start FROM own
             WHERE ranked_day_end <= %(at)s AND ranked_day_end > %(at)s - %(window)s
             ORDER BY ranked_day_start DESC LIMIT 1)
            UNION
            SELECT ranked_day_start FROM own
            WHERE ranked_day_end > %(at)s AND ranked_day_end <= clock_timestamp()
        ) AS day
        WHERE NOT {settled("%(player)s", "day.ranked_day_start", read_at)}
        """,
        "text, bigint, timestamptz, interval, text, text" + ", text" * len(by_log),
        {"rule": RECONCILIATION_RULE_VERSION, "player": player_id, "at": at,
         "window": EVIDENCE_REFRESH_WINDOW, **_seasons(at), **by_log},
    )]
    for (day_start,) in rows:
        yield from steps_of(
            _queue_day, connection, player_id, day_start, f"reconcile:{evidence}:{player_id}")


@stepped
def queue_for_next_day_start(connection: Any, player_id: int, day_start: datetime,
                             version_id: int) -> Steps:
    """A day saved proven from the other start (``reconciliation``'s
    ``reconcile_ranked_day``) says how the day before's automatic loss went
    (``loss_rule.next_day_landing``): queue the day before once for it."""
    yield from steps_of(
        _queue_day, connection, player_id, day_start - timedelta(days=1),
        f"reconcile:next-day-start:{player_id}:{version_id}", "next_day_start")


def queue_for_season_rule_start(connection: Any, player_id: int, day_start: datetime,
                                version_id: int) -> None:
    """A day saved starting at 5,000 by the Season rule, before the player's
    first Legend battle of the Season, ends the day before at 5,000 too once
    a battle log saved after it shows no battle (``reconciliation_db``):
    queue the day before once for it while its newest saved result has no
    end. A player who has not logged in since the Season opened may have no
    Reset reading to end each day, so each such day back to Day 1 ends in
    turn."""
    before = day_start - timedelta(days=1)
    _queue_day(connection, player_id, before,
               f"reconcile:season-rule-start:{player_id}:{version_id}", "next_day_start",
               only_if="""(SELECT next_start_trophies IS NULL FROM ranked_day_versions
                   WHERE player_id = %(id)s AND ranked_day_start = %(before)s
                     AND reconciliation_rule_version = %(rule)s
                   ORDER BY version DESC LIMIT 1)""",
               id=player_id, before=before)


def queue_for_check(connection: Any, check: Any) -> None:
    """A successful unchanged battle-log check (``collector_db``) saves no log
    yet covers each profile read since the last check and the latest Reset:
    queue the day that ended there, which the worker calculates if saved,
    unless it is settled for each of those profiles (``settled``)."""
    if check.player_id is None:
        return
    reset = domain.ranked_day_for(check.response_completed_at).start
    _queue_day(
        connection, check.player_id, reset - timedelta(days=1),
        f"reconcile:check:{check.player_id}:{check.response_completed_at}",
        "battle_log_check",
        jobs=_COLLECTOR_JOBS,
        only_if=f"""EXISTS (SELECT 1 FROM collector_observations AS profile
            WHERE profile.player_id = %(reader)s AND profile.endpoint = 'profile'
              AND profile.http_status BETWEEN 200 AND 299
              AND profile.response_completed_at <= %(at)s
              AND profile.response_completed_at > GREATEST((
                  SELECT last_success_at FROM collector_response_state
                  WHERE scope = %(scope)s AND identity_key = %(identity)s
                    AND endpoint = 'battle_log'), %(reset)s)
              AND NOT {settled("%(reader)s", "%(ended)s",
                               "profile.response_completed_at")})""",
        at=check.response_completed_at, reader=check.player_id,
        scope=check.scope, identity=check.identity_key, reset=reset,
        ended=reset - timedelta(days=1),
    )
    queue_for_reset_proof(
        connection, check.player_id,
        f"reconcile:reset-proof:check:{check.player_id}:{check.response_completed_at}",
        check.response_completed_at, jobs=_COLLECTOR_JOBS)


def queue_for_battles(connection: Any, observation_id: int, corrected_ids: Iterable[int],
                      at: datetime) -> None:
    """Each battle whose report log ``observation_id`` added, or changed from
    that side's report before it, in time, length, stars, destruction or
    trophies, or whose agreement it corrected: recalculate its ended day and
    the day before, which reads its battles, for both players. Not a settled
    day before (``settled``) for a battle first reported by this log
    ``SETTLE_WINDOW`` or more into its own day, with none of the player's
    profile readings from the battle on taken before the newest result was
    saved: every reading that result rests on, for its Reset total and its
    automatic loss, was taken before the battle, so none can show or lag
    it, and the result cannot change. Any reading from the battle on can,
    as a 06:25 reading lagging a 06:20 defense first reported at 06:40,
    whether it proved the total, confirmed the loss or only showed it, so
    the day is still recalculated. From
    3 to 4 December 2026, 706 of 710 sampled recalculations of a day before
    for a battle report were of such a day, and none saved a new result."""
    rows = connection.execute(
        f"""
        WITH changed AS (
            SELECT evidence.battle_id,
                   evidence.battle_timestamp AS reported_at,
                   NOT EXISTS (SELECT FROM battle_evidence AS other
                       WHERE other.battle_id = evidence.battle_id
                         AND other.id < evidence.id) AS first_report
            FROM battle_evidence AS evidence
            LEFT JOIN battle_source_rows AS source ON source.id = evidence.source_row_id
            LEFT JOIN LATERAL (
                SELECT earlier.battle_timestamp, earlier.stars, earlier.destruction_percentage,
                       earlier.attacker_gain, earlier.defender_loss,
                       earlier_source.source_json ->> 'battleTime' AS battle_time
                FROM battle_evidence AS earlier
                LEFT JOIN battle_source_rows AS earlier_source
                  ON earlier_source.id = earlier.source_row_id
                WHERE earlier.battle_id = evidence.battle_id
                  AND earlier.perspective = evidence.perspective
                  AND earlier.id < evidence.id
                ORDER BY earlier.id DESC LIMIT 1
            ) AS before ON true
            WHERE evidence.observation_id = %(observation)s AND evidence.battle_id IS NOT NULL
              AND (before.stars IS NULL
                   OR (before.battle_timestamp, before.stars, before.destruction_percentage,
                       before.attacker_gain, before.defender_loss)
                      <> (evidence.battle_timestamp, evidence.stars,
                          evidence.destruction_percentage, evidence.attacker_gain,
                          evidence.defender_loss)
                   OR before.battle_time IS DISTINCT FROM source.source_json ->> 'battleTime')
            UNION ALL SELECT unnest(%(corrected)s::bigint[]), NULL, false
        ), battles AS (
            SELECT battle_id, bool_and(first_report) AS first_report,
                   min(reported_at) AS reported_at
            FROM changed GROUP BY battle_id
        )
        SELECT DISTINCT day.player_id, day.ranked_day_start FROM battles
        JOIN legend_battles AS battle ON battle.id = battles.battle_id
        JOIN ranked_day_versions AS day
          ON day.player_id IN (battle.attacker_player_id, battle.defender_player_id)
         AND day.ranked_day_start IN (battle.ranked_day_start,
                                      battle.ranked_day_start - interval '1 day')
        WHERE day.reconciliation_rule_version = %(rule)s
          AND day.official_season_id IN (%(season)s, %(previous)s)
          AND day.ranked_day_end <= %(at)s
          AND NOT (day.ranked_day_start < battle.ranked_day_start
                   AND battles.first_report
                   AND battles.reported_at >= battle.ranked_day_start + %(window)s
                   AND NOT EXISTS (
                       SELECT FROM collector_observations AS reading
                       WHERE reading.player_id = day.player_id
                         AND reading.endpoint = 'profile'
                         AND reading.response_completed_at >= battles.reported_at
                         AND reading.response_completed_at <= (
                             SELECT newest.created_at FROM ranked_day_versions AS newest
                             WHERE newest.player_id = day.player_id
                               AND newest.ranked_day_start = day.ranked_day_start
                               AND newest.reconciliation_rule_version = %(rule)s
                             ORDER BY newest.version DESC LIMIT 1))
                   AND {settled("day.player_id", "day.ranked_day_start", "%(at)s")})
        """,
        {**_VERSIONS, "observation": observation_id, "corrected": sorted(corrected_ids),
         "at": at, "window": SETTLE_WINDOW, **_seasons(at)},
    ).fetchall()
    for player_id, day_start in rows:
        _queue_day(connection, int(player_id), day_start,
                   f"reconcile:report:{observation_id}:{player_id}")


def queue_for_attack_ends(connection: Any, observation_id: int, at: datetime) -> None:
    """Each attacker's report log ``observation_id`` saved of a defense
    reported in the last ``reset_total.ATTACK_ENDS_WITHIN`` before its day's
    end Reset says whether the attack ended before that Reset, and so the
    Reset total the defender's ended day stores (``reset_total``):
    recalculate that day at its own priority, as the Reset's day results
    go, not in the day recheck lane, which waits until the Reset's board
    publishes (``background_pacing``). On 13 November 2026 such reports for
    five players, saved from 05:09:49 to 05:29:11, waited there until 06:28,
    after both of the Reset's board builds."""
    rows = connection.execute(
        """
        SELECT DISTINCT battle.defender_player_id, battle.ranked_day_start
        FROM battle_evidence AS attacker
        JOIN legend_battles AS battle ON battle.id = attacker.battle_id
        JOIN battle_perspectives AS side
          ON side.battle_id = battle.id AND side.perspective = 'defender'
        JOIN battle_evidence AS defender ON defender.id = side.evidence_id
        WHERE attacker.observation_id = %(observation)s
          AND attacker.perspective = 'attacker'
          AND defender.battle_timestamp
              >= battle.ranked_day_start + interval '1 day' - %(within)s
          AND battle.ranked_day_start + interval '1 day' <= %(at)s
          AND EXISTS (SELECT FROM ranked_day_versions AS day
              WHERE day.player_id = battle.defender_player_id
                AND day.ranked_day_start = battle.ranked_day_start
                AND day.reconciliation_rule_version = %(rule)s
                AND day.official_season_id IN (%(season)s, %(previous)s))
        """,
        {**_VERSIONS, "observation": observation_id, "at": at,
         "within": reset_total.ATTACK_ENDS_WITHIN, **_seasons(at)},
    ).fetchall()
    for player_id, day_start in rows:
        day_recalculation.request(
            connection, int(player_id), day_start, observation_id,
            key=f"reconcile:attack-end:{observation_id}:{player_id}:{_day_text(day_start)}",
            trigger="attack_end", later_days=False)


RESET_PROOF_ROUNDS = 60


@stepped
def queue_for_reset_proof(connection: Any, player_id: int, key: str, at: datetime,
                          observation_id: int | None = None,
                          jobs: tuple[str, str] = _WORKER_JOBS) -> Steps:
    """A profile read at ``at``, or a battle log or unchanged check then that
    covers the readings before it, may prove the Reset total the newest
    result of the day the latest Reset ended stores unproven
    (``reset_total``); a reading after the player's latest log proves
    nothing until one covers it (``reading_rule``). Not while that result
    is Live, saved before the day ended, nor for the Reset's own responses,
    ``observation_id``: the Reset's day calculation reads them. Within
    ``RESET_PROOF_WINDOW`` of that Reset, recalculate the day at its own
    priority, as the Reset's day results go, not in the day recheck lane,
    which waits until the Reset's board publishes (``background_pacing``),
    so the board pins the result holding the proof. On 15 November 2026
    #PL0Q0UVLC's 05:19:33 reading proved its total, which the board's first
    build at 05:34 confirmed from that reading itself, but the result
    storing it saved only at 06:38:32.

    Readings of one day share one recalculation while it waits, pending
    or deferred by a busy lock, which rolled back and read nothing: it
    reads the newest readings when it runs, so a reading adds nothing. It
    stays locked until the reading's transaction ends, so no worker starts
    it before the reading is saved, even an older round deferred while a
    newer one runs. One a worker is starting or has started may have read
    too early, so with none waiting the reading queues the next round. On
    4 December 2026 189 such recalculations for 87 players waited out the
    board's freeze 428 times. The rounds' keys name the day, so a reading of
    a newer result joins one queued for an older; each key is taken under a
    lock tried once, never waited for, so a reading never waits on another's
    transaction.

    After the last of ``RESET_PROOF_ROUNDS`` rounds each reading queues its
    own, as every reading did before. A round moves on only when no round
    waits unclaimed and unlocked, as when a worker has started each, or
    another reading's transaction holds one, so within ``RESET_PROOF_WINDOW``
    a day reaches 60 only with a reading, log or check a minute. One
    statement finds the rounds by their unique keys, as no index finds a
    day's Reset-proof work."""
    reset = domain.ranked_day_for(at).start
    if at >= reset + RESET_PROOF_WINDOW:
        return
    day_start, (relation, state) = reset - timedelta(days=1), jobs
    day = _day_text(day_start)
    reset_response = "" if observation_id is None else """
          AND NOT EXISTS (SELECT FROM reset_baseline_evidence AS pair
              WHERE pair.boundary_at = %(reset)s AND pair.player_id = %(player)s
                AND %(observation)s IN (pair.profile_observation_id,
                                        pair.battle_log_observation_id))"""
    params = {**_VERSIONS, "priority": db.ended_day_priority(day_start),
              "input": Jsonb({"player_id": int(player_id), "ranked_day_start": day,
                              "trigger": "reset_proof"})}
    response = {} if observation_id is None else {"reset": reset, "observation": observation_id}
    [unproven] = yield [Ask(
        f"""
        SELECT FROM (
            SELECT state, formula_components FROM ranked_day_versions
            WHERE player_id = %(player)s AND ranked_day_start = %(day)s
              AND reconciliation_rule_version = %(rule)s
            ORDER BY version DESC LIMIT 1) AS newest
        WHERE newest.state <> 'Live'
          AND newest.formula_components -> 'reset_total' ->> 'proven' = 'false'{reset_response}
        """,
        "bigint, timestamptz, text" + (", timestamptz, bigint" if response else ""),
        {"player": player_id, "day": day_start, "rule": RECONCILIATION_RULE_VERSION, **response},
    )]
    if not unproven:
        return
    rounds = [f"reconcile:reset-proof:{player_id}:{day}:{n}" for n in range(RESET_PROOF_ROUNDS)]
    queued = {round_key: waiting for round_key, waiting in connection.execute(
        f"SELECT deduplication_key, {state} IN ('pending', 'waiting_dependency')"
        f" FROM {relation} WHERE deduplication_key = ANY(%s)", (rounds,))}
    latest = max((n for n, round_key in enumerate(rounds) if round_key in queued), default=-1)
    for round_key in reversed(rounds[:latest + 1]):
        if queued.get(round_key) and connection.execute(
            "SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 0))", (round_key,)
        ).fetchone()[0] and connection.execute(
            f"SELECT {state} IN ('pending', 'waiting_dependency') FROM {relation}"
            " WHERE deduplication_key = %s FOR UPDATE SKIP LOCKED", (round_key,),
        ).fetchone() == (True,):
            return
    for round_key in (*rounds[latest + 1:], f"{key}:{day}"):
        if connection.execute(
            "SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 0))", (round_key,)
        ).fetchone()[0] and connection.execute(
            f"""
            INSERT INTO {relation} (observation_id, work_type,
                deduplication_key, input_json, {state}, due_at, parser_version,
                processing_version, domain_rule_version, analytics_rule_version, priority)
            VALUES (NULL, 'reconcile_ranked_day', %(key)s, %(input)s, 'pending',
                    clock_timestamp(), %(parser)s, %(processing)s, %(domain)s,
                    %(analytics)s, %(priority)s)
            ON CONFLICT (deduplication_key) DO NOTHING
            RETURNING 1
            """,
            {**params, "key": round_key},
        ).fetchone() is not None:
            return


def queue_recheck(database: db.Database, slot: str, boundary: datetime,
                  spread: timedelta = RECHECK_SPREAD) -> int:
    """Queue each active player's saved days ending at ``boundary`` and the
    Reset before, once per ``slot``, unless already waiting or settled
    (``settled``), due evenly over ``spread`` from now; count them. Each is created when it falls
    due, so the backlog metrics count it from then."""
    with database.pool.connection() as connection, connection.transaction():
        return connection.execute(
            f"""
            INSERT INTO python_processing_jobs_worker (observation_id, work_type,
                deduplication_key, input_json, state, due_at, created_at, parser_version,
                processing_version, domain_rule_version, analytics_rule_version, priority)
            SELECT NULL, 'reconcile_ranked_day',
                   concat_ws(':', 'reconcile:recheck', %(slot)s::text, player_id, day_text),
                   jsonb_build_object('player_id', player_id, 'trigger', 'recheck',
                                      'ranked_day_start', day_text),
                   'pending', due_at, due_at,
                   %(parser)s, %(processing)s, %(domain)s, %(analytics)s, %(priority)s
            FROM (
                SELECT player_id, day_text, clock_timestamp() + %(spread)s::interval
                    * (row_number() OVER (ORDER BY player_id, day_text) - 1)
                    / count(*) OVER () AS due_at
                FROM (
                    SELECT DISTINCT saved.player_id, saved.ranked_day_start, to_char(
                        saved.ranked_day_start AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'
                    ) AS day_text
                    FROM ranked_day_versions AS saved
                    JOIN players AS player ON player.id = saved.player_id AND player.active
                    WHERE saved.ranked_day_start IN (%(last)s, %(before)s)
                      AND saved.reconciliation_rule_version = %(rule)s
                ) AS day
                WHERE NOT {settled("day.player_id", "day.ranked_day_start", "clock_timestamp()")}
                  AND NOT EXISTS (
                    SELECT 1 FROM python_processing_jobs_worker AS job
                    WHERE job.work_type = 'reconcile_ranked_day'
                      AND job.state IN ('pending', 'waiting_retry')
                      AND job.input_json ->> 'player_id' = day.player_id::text
                      AND job.input_json ->> 'ranked_day_start' = day.day_text)
            ) AS spread
            ON CONFLICT (deduplication_key) DO NOTHING
            """,
            {**_VERSIONS, "priority": DAY_RECHECK_PRIORITY, "slot": slot,
             "spread": spread, "last": boundary - timedelta(days=1),
             "before": boundary - timedelta(days=2)},
        ).rowcount


def _room(connection: Any) -> bool:
    """Whether fewer than ``RECHECK_ROOM`` rechecks are due and live work
    keeps up, as ``background_pacing`` counts late live work."""
    due, late = connection.execute(
        f"""
        SELECT (SELECT count(*) FROM (
                    SELECT FROM python_processing_jobs_worker AS job
                    WHERE job.state = 'pending' AND job.priority = {DAY_RECHECK_PRIORITY}
                      AND job.work_type = 'reconcile_ranked_day'
                      AND job.due_at <= clock_timestamp()
                    LIMIT %(room)s) AS due),
               (SELECT count(*) FROM (
                    SELECT FROM python_processing_jobs_worker AS job
                    WHERE job.state = 'pending' AND job.priority IN ({db.PYTHON_LIVE_PRIORITY},
                                                                   {db.PYTHON_RESET_PRIORITY})
                      AND job.work_type = ANY(%(live)s)
                      AND job.due_at <= clock_timestamp() - %(lag)s * interval '1 second'
                    LIMIT %(late)s) AS late)
        """,
        {"room": RECHECK_ROOM, "lag": LIVE_LAG_PAUSE_SECONDS, "late": LIVE_LAG_MIN_JOBS,
         "live": list(LIVE_WORK_TYPES)},
    ).fetchone()
    return due < RECHECK_ROOM and late < LIVE_LAG_MIN_JOBS


def due_recheck_slot(
    connection: Any, now: datetime
) -> tuple[str, datetime, timedelta] | None:
    """The recheck due at ``now``, its Reset and spread: the morning one once
    no day-end recheck waits, the night one from 23:00 to midnight, due by
    03:00; none from midnight to 07:00, nor while ``_room`` says no."""
    boundary = domain.ranked_day_for(now).start
    if now.astimezone(UTC).hour < 7:
        return None
    if now >= boundary.replace(hour=23):
        spread = min(RECHECK_SPREAD, boundary + NIGHT_PASS_DUE_BY - now)
        return (f"{boundary:%Y-%m-%d}:night", boundary, spread) if _room(connection) else None
    waiting = connection.execute(
        """SELECT EXISTS (SELECT 1 FROM python_processing_jobs_worker
            WHERE work_type = 'reconcile_ranked_day'
              AND deduplication_key LIKE 'reconcile:day-end:%%'
              AND input_json ->> 'ranked_day_start' = %s
              AND state IN ('pending', 'leased', 'waiting_retry'))""",
        (_day_text(boundary - timedelta(days=1)),),
    ).fetchone()[0]
    if waiting or not _room(connection):
        return None
    return f"{boundary:%Y-%m-%d}:morning", boundary, RECHECK_SPREAD


class DailyRecheck:
    """Run the twice-daily recheck from the worker loop, logging its count,
    and queue the reconcile pass (``reconcile_pass``) after each."""

    def __init__(self, database: db.Database) -> None:
        self.database, self.next_check_at, self.done = database, float("-inf"), set()

    def run_when_due(self, now: datetime | None = None) -> None:
        if monotonic() < self.next_check_at:
            return
        self.next_check_at = monotonic() + CHECK_INTERVAL_SECONDS
        with self.database.pool.connection() as connection:
            due = due_recheck_slot(connection, now or datetime.now(UTC))
        if due is None or due[0] in self.done:
            return
        try:
            result = {"status": "queued", "days": queue_recheck(self.database, *due),
                      "reconcile_pass": reconcile_pass.queue_pass(self.database, due[0])}
            self.done.add(due[0])
        except Exception as error:  # noqa: BLE001 - retry at the next check
            result = {"status": "failed", "error": repr(error)[:300]}
        print(json.dumps({"event": "daily_recheck", "slot": due[0], **result}), flush=True)
