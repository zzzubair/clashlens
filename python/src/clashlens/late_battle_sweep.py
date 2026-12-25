"""Recalculate saved Legend days that miss a battle saved after their Reset.

The Clash API can serve a battle log cached for about 60 seconds, so a battle
in the last minute before the 05:00 UTC Reset can first be saved after its
Legend day's result was published. Once per Reset, after the Reset sweep has
finished and every response fetched before it finished has been processed,
this finds each player whose saved result for one of the previous 7 Legend
days misses such a report, still holds the old agreement flag for its battle,
or was built from an older version of the previous day than the current one.
For each such player, in one transaction, it recalculates and
publishes that day and then every later saved day, in order, with the existing
ranked-day recalculation. Their Reset board records wait until every day is
calculated, so the check holds no Reset's lock meanwhile: holding the older
Reset while it calculated a newer day sent another player's battle log for
that older day to retry. The live recalculation and Reset paths are
unchanged. It first takes the running day's lock, as a calculation of that
day not saved yet cannot be listed and would keep the result this corrects:
while one runs, the player waits for the next check.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from time import monotonic
from typing import Any

from . import ranked_day_inputs, reconciliation_db
from .db import DEFAULT_PARSER_VERSION, Database
from .domain import ranked_day_for
from .job_contracts import (
    ANALYTICS_RULE_VERSION,
    DOMAIN_RULE_VERSION,
    PROCESSING_VERSION,
)
from .ranked_day_inputs import PREVIOUS_DAY_VALUES
from .reconciliation import RECONCILIATION_RULE_VERSION

SWEEP_DELAY = timedelta(minutes=30)
CHECK_INTERVAL_SECONDS = 600
# Ended Legend days whose late battles are corrected. The recalculation
# supports only the current and previous Season, so older days are not read.
WINDOW = timedelta(days=7)

# Every kept battle in the window with a report saved within 5 minutes of its
# day's end or later is checked against each reporting player's latest saved
# result: their own report and the battle's current agreement flag must both
# be listed. A report saved that close before its day ended may have missed
# the live recalculation queued with it. A battle's Legend day is the day of
# its timestamp less domain.BATTLE_DAY_GRACE, 5 minutes, so its days are
# binned and windowed from 05:05 UTC. The late reports are read from their own
# index, whose condition this repeats. The database cannot tell how few reports are late,
# so OFFSET 0 keeps it looking up each late report's battle, reports and
# saved result one at a time instead of reading every battle and result. Days of a retired season cannot
# be recalculated and are skipped.
_STALE_DAYS = """
WITH late_battle AS (
    SELECT DISTINCT battle.id, battle.ranked_day_start,
           battle.attacker_player_id, battle.defender_player_id,
           battle.disagreement_state = 'disagreement' AS disagreement
    FROM battle_evidence AS evidence
    CROSS JOIN LATERAL (
        SELECT perspective.battle_id
        FROM battle_perspectives AS perspective
        WHERE perspective.evidence_id = evidence.id
        OFFSET 0
    ) AS perspective
    CROSS JOIN LATERAL (
        SELECT battle.id, battle.ranked_day_start,
               battle.attacker_player_id, battle.defender_player_id,
               battle.disagreement_state
        FROM legend_battles AS battle
        WHERE battle.id = perspective.battle_id
          AND battle.ranked_day_start >= %(window_start)s
          AND battle.ranked_day_start < %(boundary)s
        OFFSET 0
    ) AS battle
    WHERE date_bin('24 hours', evidence.created_at,
                   TIMESTAMPTZ '2000-01-01 04:55+00')
          > date_bin('24 hours', evidence.battle_timestamp,
                     TIMESTAMPTZ '2000-01-01 05:05+00')
      AND evidence.battle_timestamp >= %(window_start)s + interval '5 minutes'
      AND evidence.battle_timestamp < %(boundary)s + interval '5 minutes'
), pair AS (
    SELECT CASE perspective.perspective
               WHEN 'attacker' THEN battle.attacker_player_id
               ELSE battle.defender_player_id
           END AS player_id,
           battle.ranked_day_start,
           jsonb_agg(jsonb_build_object(
               'source_evidence_id', perspective.evidence_id,
               'disagreement', battle.disagreement
           )) AS expected
    FROM late_battle AS battle
    CROSS JOIN LATERAL (
        SELECT perspective.perspective, perspective.evidence_id
        FROM battle_perspectives AS perspective
        WHERE perspective.battle_id = battle.id
        OFFSET 0
    ) AS perspective
    GROUP BY 1, 2
)
SELECT pair.player_id, pair.ranked_day_start
FROM pair
CROSS JOIN LATERAL (
    SELECT log.ranked_day_version_id
    FROM api_player_daily_logs AS log
    WHERE log.player_id = pair.player_id
      AND log.ranked_day_start = pair.ranked_day_start
    ORDER BY log.version DESC
    LIMIT 1
) AS published
LEFT JOIN LATERAL (
    SELECT version.input_evidence -> 'contributions' AS contributions,
           version.official_season_id
    FROM ranked_day_versions AS version
    WHERE version.id = published.ranked_day_version_id
    OFFSET 0
) AS version ON true
WHERE NOT coalesce(version.contributions @> pair.expected, false)
  AND NOT EXISTS (
      SELECT 1 FROM season_detail_retirements AS retirement
      WHERE retirement.status IN ('finalized', 'retired')
        AND (
            retirement.official_season_id = version.official_season_id
            OR (pair.ranked_day_start >= retirement.season_start
                AND pair.ranked_day_start < retirement.season_end)
        )
  )
ORDER BY pair.player_id, pair.ranked_day_start
"""

# A saved day in the window, or today's saved day, whose latest result was
# built from values of the previous day other than the current result's, for
# example after a rolled-back correction whose first day an existing job then
# recalculated. Saved days are read player by player, so only the window is
# read however many days are kept. A day's version numbers are unique. Each
# latest result is first looked up by its version number joined to the
# previous day's current result: that pair is indexed, so a result built from
# the current one is found without unpacking its stored input. Only a result
# built from another one, as any result kept because the day before was saved
# again with the same values, has the result it was built from read and
# compared with the current one (``ranked_day_inputs.PREVIOUS_DAY_VALUES``).
_OUTDATED_DAYS = f"""
SELECT player.id, saved.ranked_day_start
FROM players AS player
CROSS JOIN LATERAL (
    SELECT DISTINCT log.ranked_day_start
    FROM api_player_daily_logs AS log
    WHERE log.player_id = player.id
      AND log.ranked_day_start >= %(window_start)s
) AS saved
CROSS JOIN LATERAL (
    SELECT version.version
    FROM ranked_day_versions AS version
    WHERE version.player_id = player.id
      AND version.ranked_day_start = saved.ranked_day_start
      AND version.reconciliation_rule_version = %(rule)s
    ORDER BY version.version DESC
    LIMIT 1
) AS built
CROSS JOIN LATERAL (
    SELECT version.id
    FROM ranked_day_versions AS version
    WHERE version.player_id = player.id
      AND version.ranked_day_start = saved.ranked_day_start - interval '24 hours'
      AND version.reconciliation_rule_version = %(rule)s
    ORDER BY version.version DESC
    LIMIT 1
) AS previous
LEFT JOIN LATERAL (
    SELECT true AS current
    FROM ranked_day_versions AS version
    WHERE version.player_id = player.id
      AND version.ranked_day_start = saved.ranked_day_start
      AND version.reconciliation_rule_version = %(rule)s
      AND version.version::text || ':'
          || (version.input_evidence -> 'previous_day' ->> 'version_id')
          = built.version::text || ':' || previous.id::text
    LIMIT 1
) AS built_from ON true
-- CASE reads the values only when the indexed match failed.
WHERE CASE WHEN built_from.current IS NULL THEN (
      SELECT ROW({PREVIOUS_DAY_VALUES}) FROM ranked_day_versions
      WHERE id = (
          SELECT (version.input_evidence -> 'previous_day' ->> 'version_id')::bigint
          FROM ranked_day_versions AS version
          WHERE version.player_id = player.id
            AND version.ranked_day_start = saved.ranked_day_start
            AND version.reconciliation_rule_version = %(rule)s
            AND version.version = built.version
      )
  ) IS DISTINCT FROM (
      SELECT ROW({PREVIOUS_DAY_VALUES}) FROM ranked_day_versions WHERE id = previous.id
  ) ELSE false END
"""


def reset_work_finished(connection: Any, boundary: datetime) -> bool:
    """Whether the Reset sweep at ``boundary`` has finished and every response
    fetched before it finished, other than settlement checks', has been
    processed."""
    sweep = connection.execute(
        """
        SELECT GREATEST(sweep.created_at, max(work.updated_at)),
               count(*) FILTER (WHERE work.status NOT IN (
                   'complete', 'failed', 'cancelled'
               ))
        FROM collector_reset_sweeps AS sweep
        LEFT JOIN collector_work AS work
          ON work.sweep_id = sweep.id AND work.kind = 'reset_baseline'
        WHERE sweep.boundary_at = %s
        GROUP BY sweep.id
        """,
        (boundary,),
    ).fetchone()
    if sweep is None or sweep[1] > 0:
        return False
    return not connection.execute(
        """
        SELECT EXISTS (
            SELECT 1 FROM python_processing_jobs_worker
            WHERE work_type IN ('process_observation', 'replay_observation')
              AND state IN (
                  'pending', 'leased', 'waiting_retry', 'waiting_dependency'
              )
              AND created_at <= %s
              AND deduplication_key NOT LIKE 'process-settlement:%%'
        )
        """,
        (sweep[0],),
    ).fetchone()[0]


def sweep_late_battles(database: Database, *, now: datetime) -> tuple[int, int] | None:
    """Correct each selected player, or return None while the Reset is not ready.

    Returns how many players were corrected and how many failed. A failed
    player's changes are rolled back and retried at the next run.
    """

    boundary = ranked_day_for(now).start
    if now < boundary + SWEEP_DELAY:
        return None
    with database.pool.connection() as connection, connection.transaction():
        if not reset_work_finished(connection, boundary):
            return None
        parameters = {
            "boundary": boundary,
            "window_start": boundary - WINDOW,
            "rule": RECONCILIATION_RULE_VERSION,
        }
        stale_days = connection.execute(_STALE_DAYS, parameters).fetchall()
        outdated_days = connection.execute(_OUTDATED_DAYS, parameters).fetchall()
    event = {"event": "late_battle_sweep", "boundary_at": boundary.isoformat()}
    first_days: dict[int, datetime] = {}
    for player_id, day_start in stale_days:
        first_days.setdefault(int(player_id), day_start)
    for player_id, day_start in outdated_days:
        first_days[int(player_id)] = min(
            first_days.get(int(player_id), day_start), day_start
        )
    failed = 0
    for player_id, first_day in first_days.items():
        saved_again: list[str | dict[str, Any]] = []
        try:
            with database.pool.connection() as connection, connection.transaction():
                reconciliation_db.limit_lock_waits(connection)
                ranked_day_inputs.lock_ranked_day(connection, player_id, ranked_day_for(now))
                saved_days = connection.execute(
                    """
                    SELECT DISTINCT ranked_day_start
                    FROM api_player_daily_logs
                    WHERE player_id = %s AND ranked_day_start >= %s
                    ORDER BY ranked_day_start
                    """,
                    (player_id, first_day),
                ).fetchall()
                members: list[dict[str, Any]] = []
                # Each day's result reads the day before it, so they are
                # recalculated oldest first.
                for (day_start,) in saved_days:
                    reconciliation_db.recalculate_ranked_day(
                        database,
                        connection,
                        player_id=player_id,
                        day_start=day_start,
                        parser_version=DEFAULT_PARSER_VERSION,
                        processing_version=PROCESSING_VERSION,
                        domain_rule_version=DOMAIN_RULE_VERSION,
                        analytics_rule_version=ANALYTICS_RULE_VERSION,
                        boundary_members=members,
                        trigger="late_battle_sweep",
                        saved_again=saved_again,
                    )
                reconciliation_db.record_boundary_members(database, connection, members)
            reconciliation_db.report_saved_again(saved_again)
        except Exception as error:  # noqa: BLE001 - rolled back, retried next run
            failed += 1
            print(
                json.dumps(
                    {
                        **event,
                        "status": "player_failed",
                        "player_id": player_id,
                        "error": repr(error)[:300],
                    }
                ),
                flush=True,
            )
    return len(first_days) - failed, failed


class SweepState(StrEnum):
    """Where the latest Reset's late-battle sweep is.

    - ``waiting``: before the Reset plus ``SWEEP_DELAY``, or its Reset work
      is unfinished (``reset_work_finished``); nothing is read.
    - ``retrying``: swept, and at least one player's correction failed and
      was rolled back; the next check selects again and retries them.
    - ``complete``: every selected player corrected. Recorded in
      ``late_battle_sweeps``, so a restarted worker skips the Reset, and a
      battle saved later waits for the next Reset's sweep.

    ``LateBattleSweep.run_when_due`` owns it, checking at most every
    ``CHECK_INTERVAL_SECONDS``. Only ``complete`` is saved: a restart while
    waiting or retrying sweeps again, which is safe as each correction
    recalculates days from what is saved. A check that fails to read or
    record logs ``failed`` and the next check tries again.
    """

    WAITING = "waiting"
    RETRYING = "retrying"
    COMPLETE = "complete"

    @classmethod
    def after(cls, result: tuple[int, int] | None) -> SweepState:
        """The state a ``sweep_late_battles`` result leaves the Reset in."""
        if result is None:
            return cls.WAITING
        return cls.COMPLETE if result[1] == 0 else cls.RETRYING


class LateBattleSweep:
    """Run the sweep from the worker loop until each Reset's corrections
    succeed; see ``SweepState``."""

    def __init__(self, database: Database) -> None:
        self.database = database
        self.next_check_at = float("-inf")
        # The Reset this worker last saw complete, so it reads nothing more.
        self.complete_boundary: datetime | None = None

    def run_when_due(self, now: datetime | None = None) -> None:
        if monotonic() < self.next_check_at:
            return
        self.next_check_at = monotonic() + CHECK_INTERVAL_SECONDS
        now = now or datetime.now(UTC)
        boundary = ranked_day_for(now).start
        if boundary == self.complete_boundary:
            return
        event = {"event": "late_battle_sweep", "boundary_at": boundary.isoformat()}
        try:
            with self.database.pool.connection() as connection:
                swept = connection.execute(
                    "SELECT EXISTS (SELECT 1 FROM late_battle_sweeps WHERE boundary_at = %s)",
                    (boundary,),
                ).fetchone()[0]
            if swept:
                self.complete_boundary = boundary
                return
            result = sweep_late_battles(self.database, now=now)
            state = SweepState.after(result)
            if state is SweepState.COMPLETE:
                with self.database.pool.connection() as connection:
                    connection.execute(
                        "INSERT INTO late_battle_sweeps (boundary_at) VALUES (%s)"
                        " ON CONFLICT DO NOTHING",
                        (boundary,),
                    )
        except Exception as error:  # noqa: BLE001 - retry at the next check
            print(
                json.dumps({**event, "status": "failed", "error": repr(error)[:300]}),
                flush=True,
            )
            return
        if result is None:
            return
        corrected, failed = result
        if state is SweepState.COMPLETE:
            self.complete_boundary = boundary
        print(
            json.dumps(
                {
                    **event,
                    "status": state.value,
                    "corrected_players": corrected,
                    "failed_players": failed,
                }
            ),
            flush=True,
        )
