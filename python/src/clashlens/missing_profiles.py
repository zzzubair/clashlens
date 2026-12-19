"""Pause collection without changing the weekly league record.

The worker alone can change players.active. An inactive player with a
next_due_at and a not-found record is waiting for a daily profile, unlike a
player who left Legend I (no due time). The collector also checks the cutoff when
claiming and freezing: a player can cross it between worker passes.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from typing import Any

from .stage_metrics import Counts

HEALTH = Counts()
ABSENCE = timedelta(days=30)
RECHECK = timedelta(days=1)
PAUSED = "NOT player.active AND player.next_due_at IS NOT NULL AND profile.last_not_found_at IS NOT NULL"
PROFILE_KEY = """profile.scope = 'player' AND profile.identity_key = player.normalized_tag
                 AND profile.endpoint = 'profile'"""
PROFILE_JOIN = f"LEFT JOIN collector_response_state AS profile ON {PROFILE_KEY}"

# On player pages and in accounts, tracking is the weekly decision. A pause
# must not replace the saved history and not-found warning with a demotion.
TRACKED = f"""(player.active OR (player.next_due_at IS NOT NULL AND (
    SELECT profile.last_not_found_at FROM collector_response_state AS profile
    WHERE {PROFILE_KEY}
) IS NOT NULL))"""


def enabled() -> bool:
    return os.environ.get("CLASHLENS_PAUSE_MISSING_PLAYERS", "true") == "true"


# A fresh 404 cannot establish a month of absence by itself. With no success
# on record, look for an old 404 through the profile-by-player time index.
# Once paused, a provider error or expiry of that old proof is not a return.
def pause_sql(cutoff: str, *, paused: str = PAUSED) -> str:
    return f"""CASE
        WHEN profile.last_not_found_at IS NULL
          OR profile.last_success_at >= profile.last_not_found_at
          OR profile.last_success_at > {cutoff} THEN false
        WHEN {paused} THEN true
        WHEN profile.last_seen_at <> profile.last_not_found_at THEN false
        WHEN profile.last_success_at IS NOT NULL THEN true
        ELSE EXISTS (
            SELECT 1 FROM collector_observations AS prior
            WHERE prior.player_id = profile.player_id AND prior.endpoint = 'profile'
              AND prior.response_completed_at <= {cutoff} AND prior.http_status = 404
        ) END"""


def refresh_missing_profiles(connection: Any, now: datetime) -> tuple[int, int]:
    """Return pauses and restorations. A repeated 404 must not move the next check."""
    changed = connection.execute(
        f"""
        WITH changed AS (
            SELECT player.id, player.active, profile.last_not_found_at
            FROM players AS player {PROFILE_JOIN}
            WHERE (player.active OR ({PAUSED}))
              AND profile.last_not_found_at IS NOT NULL
              AND player.active = (%(enabled)s AND {pause_sql('%(cutoff)s')})
            FOR NO KEY UPDATE OF player SKIP LOCKED
        )
        UPDATE players AS player
        SET active = NOT changed.active,
            next_due_at = CASE WHEN changed.active THEN changed.last_not_found_at + %(day)s
                               ELSE %(now)s END,
            updated_at = clock_timestamp()
        FROM changed WHERE player.id = changed.id
        RETURNING player.active
        """,
        {"enabled": enabled(), "cutoff": now - ABSENCE, "day": RECHECK, "now": now},
    ).fetchall()
    restored = sum(active for (active,) in changed)
    return len(changed) - restored, restored


def admit_discovery_profiles(connection: Any, now: datetime) -> None:
    """Both admission paths must leave paused players to the daily schedule."""
    connection.execute("SELECT clashlens_admit_discovery_profiles(%s)", (now,))
    if not enabled():
        return
    # A repeated 404 points to an older observation. Weekly selection can
    # therefore add another check, and ordinary admission can retry it.
    # Cancel those before commit, not the daily check or a user's Refresh.
    # As in 0147, use the two waiting indexes, not the entire Reset queue.
    connection.execute(
        f"""
        WITH waiting AS MATERIALIZED (
            SELECT id, player_id FROM collector_work
            WHERE eligibility_recheck AND status IN ('pending', 'waiting_retry')
            UNION ALL
            SELECT id, player_id FROM collector_work
            WHERE kind = 'discovery_profile' AND NOT eligibility_recheck
              AND status IN ('pending', 'waiting_retry')
              AND coalescing_key LIKE 'discovery-profile:%'
        )
        UPDATE collector_work AS work SET status = 'cancelled', updated_at = clock_timestamp()
        FROM waiting JOIN players AS player ON player.id = waiting.player_id
        {PROFILE_JOIN}
        WHERE work.id = waiting.id AND work.status IN ('pending', 'waiting_retry')
          AND {PAUSED}
        """
    )


def schedule_rechecks(connection: Any, now: datetime) -> None:
    """Use the existing profile-only queue. A requested check counts too."""
    # Share the admission lock and 500 waiting checks with ordinary discovery
    # (clashlens_admit_due_eligibility). A full queue leaves the due time intact.
    if not connection.execute(
        "SELECT pg_try_advisory_xact_lock(hashtextextended('discovery-queue', 0))"
    ).fetchone()[0]:
        return
    connection.execute(
        f"""
        WITH due AS (
            SELECT player.id, player.normalized_tag
            FROM players AS player {PROFILE_JOIN}
            WHERE {PAUSED} AND player.next_due_at <= %(now)s
              AND profile.last_seen_at <= %(before)s
              AND NOT EXISTS (
                  SELECT 1 FROM collector_work AS work
                  WHERE work.player_id = player.id AND work.status IN ('pending', 'waiting_retry')
                    AND work.kind IN ('discovery_profile', 'initial_collection', 'live_refresh')
              )
            ORDER BY player.next_due_at, player.id
            LIMIT (SELECT greatest(0, least(100, 500 - count(*))) FROM collector_work
                   WHERE kind = 'discovery_profile' AND NOT eligibility_recheck
                     AND status IN ('pending', 'waiting_retry'))
            FOR NO KEY UPDATE OF player SKIP LOCKED
        ), queued AS (
            INSERT INTO collector_work (
                kind, lane, scope, player_id, normalized_tag, due_at,
                coalescing_key, battle_log_status
            )
            SELECT 'discovery_profile', 'ordinary', 'player', id, normalized_tag, %(now)s,
                   'missing-profile:' || id || ':' || %(cycle)s, 'not_applicable'
            FROM due ON CONFLICT DO NOTHING RETURNING player_id
        )
        UPDATE players AS player SET next_due_at = %(next)s
        FROM queued WHERE player.id = queued.player_id
        """,
        {"now": now, "before": now - RECHECK, "next": now + RECHECK,
         "cycle": now.astimezone(UTC).date().isoformat()},
    )
