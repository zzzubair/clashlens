"""What the Dashboard's Rivals and Watchlist cards show of each player, for all at once."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from . import api_leaderboard, live_board, missing_profiles
from .api_dashboard_facts import rival_season
from .api_player_presentation import daily_log, screen_daily_log_with_events
from .api_players import SEASON_WEEKS_JOIN, current_season, weekly_records
from .db_rows import text_value
from .domain import (
    RANKED_DAY_DURATION,
    SEASON_DAY_COUNT,
    awaits_season_reset,
    ranked_day_for,
    season_opening_reset,
)
from .season_history import official_history_by_tag
from .season_reset_sql import frozen_trophies_sql, opening_day_battles_sql
from .season_summaries import reset_board_position_sql

RIVAL_LIMIT = 20
_TODAY_FIELDS = (
    "attack_count", "attack_three_star_count", "attack_gain", "defense_count", "defense_loss",
)


def read_rival_facts(connection: Any, tags: list[str], now: datetime) -> list[dict[str, Any]]:
    """Each player's name, trophies, day so far and Season rates, as their own
    page works them out, in four reads whatever the number of players. A player
    whose page answers 404 is left out. ``connection`` holds one snapshot."""
    today = ranked_day_for(now)
    season = live_board.season_params(now)
    opening = season_opening_reset(now)
    unplayed = {
        text_value(tag): (name, trophies)
        for tag, name, trophies in connection.execute(
            api_leaderboard.UNPLAYED_PROFILES_SQL, {**season, "tags": tags}
        ).fetchall()
    }
    players = {}
    for tag, tracked, eligibility, name, trophies, season_id, frozen, battles, *weeks in connection.execute(
        f"""
        SELECT player.normalized_tag, {missing_profiles.TRACKED}, player.eligibility_state,
               profile.name, profile.trophies, profile.current_league_season_id,
               {frozen_trophies_sql("player.id", "%s")},
               {opening_day_battles_sql("player.id", "%s")},
               weeks.starts, weeks.leagues, weeks.entries, weeks.decided
        FROM players AS player
        LEFT JOIN player_profile_versions AS profile
            ON profile.id = player.current_profile_version_id
           AND profile.source_contract_state = 'accepted'
        {SEASON_WEEKS_JOIN}
        WHERE player.normalized_tag = ANY(%s)
        """,
        (opening, opening, season["season_start"], season["season_end"], tags),
    ).fetchall():
        tag = text_value(tag)
        if tag in unplayed:
            name, trophies = unplayed[tag]
        elif name is None:
            continue
        elif awaits_season_reset(text_value(season_id), int(trophies), frozen, battles, now):
            trophies = None
        players[tag] = {
            "tag": tag,
            "name": text_value(name),
            "trophies": None if trophies is None else int(trophies),
            "outside_legend_i": not tracked and text_value(eligibility) == "ineligible",
        }, weekly_records(*weeks)
    saved: dict[str, list[Any]] = {tag: [] for tag in players}
    for tag, *day in connection.execute(
        f"""
        SELECT player.normalized_tag, daily.ranked_day_start, daily.ranked_day_end,
               daily.official_season_id, daily.season_day_number,
               daily.version, daily.state, daily.coverage, daily.confidence,
               daily.attack_count, daily.attack_three_star_count,
               daily.attack_gain, daily.defense_count,
               daily.defense_three_star_count, daily.defense_loss,
               daily.net_trophy_change, daily.adjustments,
               -- Only an ended day of 8 attacks and 8 defenses can have its
               -- net change worked out from its battles instead.
               CASE WHEN daily.attack_count = 8 AND daily.defense_count = 8
                     AND (daily.net_trophy_change IS NULL OR daily.coverage <> 'complete')
                    THEN daily.battles END,
               daily.partial_reasons, NULL, NULL, daily.published_at,
               CASE WHEN daily.ranked_day_start = %(yesterday)s THEN (
                   SELECT board.position FROM (
                       {reset_board_position_sql("player.id", "daily.ranked_day_end")}
                   ) AS board
               ) END
        FROM players AS player
        CROSS JOIN generate_series(
            %(first)s::timestamptz, %(today)s::timestamptz, interval '24 hours'
        ) AS day (start)
        CROSS JOIN LATERAL (
            SELECT * FROM api_player_daily_logs
            WHERE player_id = player.id AND ranked_day_start = day.start
            ORDER BY version DESC
            LIMIT 1
        ) AS daily
        WHERE player.normalized_tag = ANY(%(tags)s)
        ORDER BY daily.ranked_day_start DESC
        """,
        {
            "tags": list(players),
            "first": today.start - (SEASON_DAY_COUNT - 1) * RANKED_DAY_DURATION,
            "yesterday": today.start - RANKED_DAY_DURATION,
            "today": today.start,
        },
    ).fetchall():
        saved[text_value(tag)].append(day)
    official = official_history_by_tag(connection, list(players))
    return [
        {**players[tag][0], **_facts(saved[tag], official.get(tag, []), players[tag][1], now)}
        for tag in tags
        if tag in players
    ]


def _facts(
    saved: list[Any], official: list[Any], weeks: list[Any], now: datetime
) -> dict[str, Any]:
    days = []
    for row in saved:
        day = {**daily_log(row), "battles_complete": False}
        if day["battles"]:
            day = screen_daily_log_with_events(day, "high", now)
        days.append({**day, "reset_rank": row[21]})
    current = next(
        (index for index, row in enumerate(saved) if row[1] is not None and row[0] <= now < row[1]),
        None,
    )
    context, conflict = current_season(
        official, weeks, now.astimezone(UTC),
        None if current is None else (*saved[current][:1], *saved[current][2:4], saved[current][20]),
    )
    return {
        "today": None if current is None else {
            **{field: days[current][field] for field in _TODAY_FIELDS},
            "published_at": saved[current][20].astimezone(UTC).isoformat(),
        },
        "season": rival_season(
            None if context is None or conflict
            else {**context, "start": context["start"].isoformat()},
            days, [], None,
        ),
    }
