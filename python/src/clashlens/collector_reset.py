"""Reset collection work: the 05:00 UTC sweep and its delayed settlement check.

At each Reset the sweep freezes membership from tracking and the latest
profile replies. Between worker passes a long absence can exclude a still-active
player, and a successful reply can include a still-inactive returning player.
The sweep schedules two pieces of work per member in one transaction: the
Reset pair and one settlement check, due 20 minutes later. A Season-opening Reset
also adds one league-history refresh each, due 20 minutes later
(``league_history_refresh``). The Reset pair holds
ordinary collection until it finishes; the settlement check never does. It
fetches a fresh profile, then the battle log that must cover it, and stops
making requests 23h55m after the Reset.

The Reset pair reads every profile in the minutes after the Reset when no
battle is running: at all 11 Resets from 29 September to 9 October 2026 the
last battle of the ended day ended by 05:03:38 and the first of the new day
started at 05:07:20 or later, and the automatic defense loss showed in no
profile before 05:07:38. So profiles go out from ``PROFILE_PASS_FROM`` and
battle logs, which only need to come after their profile, from
``BATTLE_LOG_PASS_FROM``, behind any profile still owed.

Within each pass the ended day's board members go first: until its deadline
(``board_deadline``) the Daily board waits for them, and the worker takes Reset
responses in the order they arrive. A player the weekly league record already
put below Legend I for the ended day's week is on no board
(``boundary_members``) and goes last, in the same sweep. ``pending_intents``
follows the order the pairs are inserted in, for a due retry too.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from . import missing_profiles
from .collector_liveness import BULK_STATEMENT_TIMEOUT
from .domain import RANKED_DAY_DURATION, RESET_COLLECTION_WINDOW, is_season_boundary
from .league_history_refresh import REFRESH_DELAY, schedule_refresh
from .league_week import week_start

SETTLEMENT_DELAY = timedelta(minutes=20)
PROFILE_PASS_FROM = timedelta(minutes=3, seconds=40)
BATTLE_LOG_PASS_FROM = timedelta(minutes=7, seconds=20)


def begin_reset(connection: Any, boundary_at: datetime) -> int | None:
    """Freeze the Reset's members once and schedule their work; return the sweep."""
    utc_boundary = boundary_at.astimezone(UTC)
    if (
        utc_boundary.hour,
        utc_boundary.minute,
        utc_boundary.second,
        utc_boundary.microsecond,
    ) != (5, 0, 0, 0):
        raise ValueError("Reset boundary must be 05:00 UTC")
    # A season-ending Reset adds one league-history fetch per member.
    league_history_status = (
        "pending" if is_season_boundary(utc_boundary) else "not_applicable"
    )
    with connection.transaction():
        connection.execute("SET LOCAL lock_timeout = '3s'")
        connection.execute(f"SET LOCAL statement_timeout = '{BULK_STATEMENT_TIMEOUT}'")
        older_boundary = connection.execute(
            """
            SELECT sweep.boundary_at
            FROM collector_reset_sweeps AS sweep
            WHERE sweep.boundary_at < %s
              AND EXISTS (
                  SELECT 1 FROM collector_work AS work
                  WHERE work.sweep_id = sweep.id
                    AND work.kind = 'reset_baseline'
                    AND work.status IN ('pending', 'waiting_retry')
              )
            ORDER BY sweep.boundary_at
            LIMIT 1
            FOR NO KEY UPDATE
            """,
            (utc_boundary,),
        ).fetchone()
        if older_boundary is not None:
            return None
        sweep_row = connection.execute(
            """
            INSERT INTO collector_reset_sweeps (boundary_at)
            VALUES (%s)
            ON CONFLICT DO NOTHING
            RETURNING id
            """,
            (utc_boundary,),
        ).fetchone()
        first_capture = sweep_row is not None
        if sweep_row is None:
            sweep_row = connection.execute(
                "SELECT id FROM collector_reset_sweeps WHERE boundary_at = %s FOR NO KEY UPDATE",
                (utc_boundary,),
            ).fetchone()
        assert sweep_row is not None
        sweep_id = int(sweep_row[0])
        if first_capture:
            member_ids = connection.execute(
                f"""
                SELECT COALESCE(array_agg(player.id ORDER BY player.id), '{{}}'::bigint[])
                FROM players AS player {missing_profiles.PROFILE_JOIN}
                WHERE (player.active OR ({missing_profiles.PAUSED}))
                  AND NOT (%(enabled)s AND {missing_profiles.pause_sql('%(cutoff)s')})
                """,
                {"enabled": missing_profiles.enabled(), "cutoff": utc_boundary - missing_profiles.ABSENCE},
            ).fetchone()[0]
            connection.execute(
                """
                UPDATE collector_reset_sweeps
                SET member_ids = %s,
                    membership_captured_at = clock_timestamp()
                WHERE id = %s
                """,
                (member_ids, sweep_id),
            )
            # Only the sweep's first capture schedules settlement checks, so a
            # sweep an older release captured never gets them hours late.
            _schedule_settlement_checks(connection, sweep_id, utc_boundary, member_ids)
            if is_season_boundary(utc_boundary):
                schedule_refresh(
                    connection,
                    utc_boundary,
                    due_at=utc_boundary + REFRESH_DELAY,
                    player_ids=member_ids,
                )
        else:
            member_ids = connection.execute(
                "SELECT member_ids FROM collector_reset_sweeps WHERE id = %s FOR NO KEY UPDATE",
                (sweep_id,),
            ).fetchone()[0]
        connection.execute(
            """
            INSERT INTO collector_work (
                kind, lane, scope, player_id, normalized_tag, due_at,
                coalescing_key, sweep_id, profile_status,
                battle_log_status, league_history_status
            )
            SELECT 'reset_baseline', 'reset', 'player', player.id,
                   player.normalized_tag, %s,
                   'reset:' || %s || ':' || player.id, %s, 'pending',
                   'pending', %s
            FROM unnest(%s::bigint[]) AS member(player_id)
            JOIN players AS player ON player.id = member.player_id
            WHERE NOT EXISTS (
                SELECT 1 FROM collector_work AS existing
                WHERE existing.coalescing_key = 'reset:' || %s || ':' || player.id
            )
            ORDER BY EXISTS (
                SELECT 1 FROM player_league_weeks AS week
                WHERE week.player_id = player.id AND week.week_start = %s
                  AND week.league = 'below_legend_i'
            ), player.id
            """,
            (
                utc_boundary + PROFILE_PASS_FROM,
                sweep_id,
                sweep_id,
                league_history_status,
                member_ids,
                sweep_id,
                week_start(utc_boundary - RANKED_DAY_DURATION),
            ),
        )
    return sweep_id


def _schedule_settlement_checks(
    connection: Any, sweep_id: int, boundary_at: datetime, member_ids: list[int]
) -> None:
    """Add one settlement check per frozen member."""
    connection.execute(
        """
        INSERT INTO collector_work (
            kind, lane, scope, player_id, normalized_tag, due_at,
            coalescing_key, sweep_id, profile_status,
            battle_log_status, league_history_status
        )
        SELECT 'reset_settlement', 'ordinary', 'player', player.id,
               player.normalized_tag, %(due)s,
               'reset-settlement:' || %(sweep)s || ':' || player.id, %(sweep)s,
               'pending', 'pending', 'not_applicable'
        FROM unnest(%(members)s::bigint[]) AS member(player_id)
        JOIN players AS player ON player.id = member.player_id
        ON CONFLICT DO NOTHING
        """,
        {"due": boundary_at + SETTLEMENT_DELAY, "sweep": sweep_id, "members": member_ids},
    )


def profile_pass(
    kind: str, boundary_at: datetime | None, now: datetime, *, first_try: bool
) -> bool:
    """Whether Reset pair work fetches only its profile now: before
    ``BATTLE_LOG_PASS_FROM``, or on the first try for its profile, its battle
    log and any league history wait. A log fetched together with a late
    profile would go ahead of every board member whose profile is saved. After
    a failed or unusable answer they are fetched together, so a profile that
    keeps failing neither costs the pair its log nor escapes the retry limit."""
    return kind == "reset_baseline" and (
        first_try
        or (boundary_at is not None and now < boundary_at + BATTLE_LOG_PASS_FROM)
    )


def reset_ready(connection: Any, sweep_id: int) -> bool:
    """Whether every Reset pair of the sweep has finished; settlement checks never count."""
    if sweep_id < 1:
        raise ValueError("Reset sweep ID must be positive")
    return connection.execute(
        "SELECT NOT EXISTS (SELECT 1 FROM collector_work WHERE sweep_id = %s AND kind = 'reset_baseline' AND status IN ('pending', 'waiting_retry'))",
        (sweep_id,),
    ).fetchone()[0]


def expire_settlement_checks(
    connection: Any, now: datetime, *, batch: int = 1000
) -> int:
    """Fail up to ``batch`` unfinished checks whose window closed by ``now``.

    The collector's scheduling loop calls this from 04:55 until none
    expire, so each Reset's checks expire before the next Reset without a
    request. Responses already saved keep their work
    reference and are still processed.
    """
    with connection.transaction():
        return connection.execute(
            """
            UPDATE collector_work AS work
            SET status = 'failed', failure_category = 'settlement_expired',
                failure_detail = 'no complete check within 23h55m of the Reset',
                updated_at = clock_timestamp()
            WHERE work.id IN (
                SELECT unfinished.id
                FROM collector_work AS unfinished
                JOIN collector_reset_sweeps AS sweep
                  ON sweep.id = unfinished.sweep_id
                WHERE unfinished.lane = 'ordinary'
                  AND unfinished.status IN ('pending', 'waiting_retry')
                  AND unfinished.kind = 'reset_settlement'
                  AND sweep.boundary_at + %s <= %s
                ORDER BY unfinished.id
                LIMIT %s
                FOR NO KEY UPDATE OF unfinished
            )
            """,
            (RESET_COLLECTION_WINDOW, now, batch),
        ).rowcount
