"""A Refresh must read only the asking player's own collector work.

When none of a player's interactive work is waiting,
clashlens_enqueue_interactive answers a Refresh with the player's newest
interactive work that finished within the cooldown, before it asks the game
again. No index covered that lookup, so each call read every collector_work
row: in production, with 2.75 million rows, it averaged 2.18 seconds, and on
19 December 2026 the API's calls to it ran past the 10-second statement limit
and failed.
"""

from __future__ import annotations

import psycopg
from domain_test_support import as_api_role, domain_database

PLAYERS = 2_000
REFRESHES = 10
DISCOVERY_CHECKS = 10
COOLDOWN_SECONDS = 30


def _seed_finished_work(connection_info: str) -> None:
    """Give each player REFRESHES finished Refreshes and DISCOVERY_CHECKS finished
    discovery checks, an hour apart and all older than the cooldown."""
    with psycopg.connect(connection_info, autocommit=True) as connection:
        connection.execute(
            """
            INSERT INTO players (normalized_tag, active)
            SELECT '#' || translate(lpad(n::text, 6, '0'), '0123456789', '0289PYLQGR'),
                   false
            FROM generate_series(1, %s) AS n
            """,
            (PLAYERS,),
        )
        connection.execute(
            """
            INSERT INTO collector_work (
                kind, lane, scope, player_id, normalized_tag, due_at,
                coalescing_key, status, profile_status, battle_log_status,
                league_history_status, completed_at, created_at, updated_at
            )
            SELECT 'live_refresh', 'interactive', 'player', player.id,
                   player.normalized_tag, finished.at,
                   'interactive:' || player.normalized_tag, 'complete',
                   'observed', 'observed', 'not_applicable',
                   finished.at, finished.at, finished.at
            FROM players AS player
            CROSS JOIN generate_series(1, %s) AS hours_ago
            CROSS JOIN LATERAL (
                SELECT clock_timestamp() - hours_ago * interval '1 hour' AS at
            ) AS finished
            """,
            (REFRESHES,),
        )
        connection.execute(
            """
            INSERT INTO collector_work (
                kind, lane, scope, player_id, normalized_tag, due_at,
                coalescing_key, status, profile_status, battle_log_status,
                league_history_status, completed_at, created_at, updated_at
            )
            SELECT 'discovery_profile', 'ordinary', 'player', player.id,
                   player.normalized_tag, finished.at,
                   'discovery-profile:' || player.id || ':' || hours_ago,
                   'complete', 'observed', 'not_applicable', 'not_applicable',
                   finished.at, finished.at, finished.at
            FROM players AS player
            CROSS JOIN generate_series(1, %s) AS hours_ago
            CROSS JOIN LATERAL (
                SELECT clock_timestamp() - hours_ago * interval '1 hour' AS at
            ) AS finished
            """,
            (DISCOVERY_CHECKS,),
        )


def _refresh(connection_info: str, tag: str) -> tuple[int, str, int]:
    """Ask for a Refresh as the website API does, and count the collector_work
    rows PostgreSQL read for it, from its own counters for the transaction."""
    with psycopg.connect(as_api_role(connection_info)) as connection:
        work_id, outcome = connection.execute(
            "SELECT work_id, outcome FROM clashlens_enqueue_interactive('live_refresh', %s, %s)",
            (tag, COOLDOWN_SECONDS),
        ).fetchone()
        rows_read = connection.execute(
            "SELECT seq_tup_read + idx_tup_fetch FROM pg_stat_xact_user_tables"
            " WHERE relid = 'collector_work'::regclass"
        ).fetchone()[0]
    return work_id, outcome, rows_read


def test_refresh_reads_only_the_asking_players_work(database_url: str) -> None:
    """Of the PLAYERS * (REFRESHES + DISCOVERY_CHECKS) saved work rows, a Refresh
    may read at most its own player's REFRESHES finished Refreshes."""
    with domain_database(database_url) as connection_info:
        _seed_finished_work(connection_info)
        with psycopg.connect(connection_info, autocommit=True) as connection:
            recent, earlier = (
                row[0] for row in connection.execute(
                    "SELECT normalized_tag FROM players ORDER BY id LIMIT 2"
                )
            )
            finished = connection.execute(
                """
                UPDATE collector_work
                SET completed_at = clock_timestamp() - interval '10 seconds'
                WHERE id = (
                    SELECT work.id FROM collector_work AS work
                    JOIN players AS player ON player.id = work.player_id
                    WHERE player.normalized_tag = %s AND work.lane = 'interactive'
                    ORDER BY work.completed_at DESC LIMIT 1
                )
                RETURNING id
                """,
                (recent,),
            ).fetchone()[0]
            connection.execute("ANALYZE collector_work, players")

        within_cooldown = _refresh(connection_info, recent)
        after_cooldown = _refresh(connection_info, earlier)

    assert within_cooldown[:2] == (finished, "cooldown_hit")
    assert after_cooldown[1] == "created"
    assert within_cooldown[2] <= REFRESHES
    assert after_cooldown[2] <= REFRESHES
