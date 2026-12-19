"""Stored-data predicates for a player's first Legend day of the Season."""

from .domain import MAX_BATTLE_TROPHIES, SEASON_START_TROPHIES


def frozen_trophies_sql(player_id: str, reset_at: str) -> str:
    """A player's trophies on the published frozen final board of the day
    that ended at ``reset_at``, or NULL. A NULL ``reset_at`` matches nothing.
    Each use of this expression finds the board once, not once per player,
    when ``reset_at`` is a parameter: on 30 November 2026 the Live board found
    it again for each of about 11,000 players and timed out for four hours."""
    return f"""(
        SELECT frozen_entry.trophies
        FROM leaderboard_snapshot_entries AS frozen_entry
        WHERE frozen_entry.player_id = {player_id}
          AND frozen_entry.snapshot_id = ANY (ARRAY(
              SELECT frozen_board.id
              FROM leaderboard_snapshots AS frozen_board
              WHERE frozen_board.snapshot_kind = 'frozen'
                AND frozen_board.state = 'published'
                AND frozen_board.boundary_at = {reset_at}::timestamptz
          ))
    )"""


def opening_day_battles_sql(
    player_id: str, reset_at: str, eligibility_state: str | None = None
) -> str:
    """A Legend I player's recorded net trophy change and battle count on the
    Legend day starting at ``reset_at``, as a two-item array ([0, 0] with
    none recorded), or NULL for a player outside Legend I. Given
    ``eligibility_state``, an expression on the player's row, it uses that;
    without it, it looks the player's eligibility up."""
    if eligibility_state is None:
        eligibility_state = (
            f"(SELECT eligibility_state FROM players WHERE players.id = {player_id})"
        )
    return f"""(
        CASE WHEN {eligibility_state} = 'eligible'
        THEN COALESCE((
            SELECT ARRAY[
                COALESCE(day_log.net_trophy_change,
                         day_log.attack_gain - day_log.defense_loss, 0),
                COALESCE(day_log.attack_count, 0)
                    + COALESCE(day_log.defense_count, 0)
            ]
            FROM api_player_daily_logs AS day_log
            WHERE day_log.player_id = {player_id}
              AND day_log.ranked_day_start = {reset_at}::timestamptz
            ORDER BY day_log.version DESC
            LIMIT 1
        ), ARRAY[0, 0])
        END
    )"""


def season_reset_waiting_sql(player: str, trophies: str, reset_at: str) -> str:
    """SQL for the first-Legend-day half of ``awaits_season_reset``: trophies
    other than 5,000 that equal the frozen final board or, for a Legend I
    player, are not explained by that day's recorded battles. ``player`` is
    the alias of the player's ``players`` row. A NULL ``reset_at`` (any other
    day) gives false, never NULL."""
    gap = f"({trophies} - {SEASON_START_TROPHIES})"
    battles = opening_day_battles_sql(
        f"{player}.id", reset_at, f"{player}.eligibility_state"
    )
    return f"""COALESCE((
        SELECT {trophies} <> {SEASON_START_TROPHIES} AND (
            {trophies} = {frozen_trophies_sql(f"{player}.id", reset_at)}
            -- The day's net change and battle count from one lookup, made
            -- only when the frozen board leaves it to decide: copied into
            -- each use, it ran twice per player on 30 November 2026.
            OR (SELECT NOT (
                       {gap} = day.battles[1]
                       OR abs({gap}) <= {MAX_BATTLE_TROPHIES} * day.battles[2]
                   )
                FROM (SELECT {battles} AS battles OFFSET 0) AS day)
        )
        WHERE {reset_at}::timestamptz IS NOT NULL
    ), false)"""
