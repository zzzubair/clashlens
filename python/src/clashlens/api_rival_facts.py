"""What the Dashboard's Rivals card shows of each player, for all at once."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from . import api_leaderboard, live_board
from .api_dashboard_facts import rival_season
from .api_players import SEASON_WEEKS_JOIN, current_season, weekly_records
from .db_rows import text_value
from .domain import RANKED_DAY_DURATION, SEASON_DAY_COUNT, ranked_day_for
from .season_history import official_history_by_tag
from .season_summaries import reset_board_position_sql

RIVAL_LIMIT = 20
_DAY_FIELDS = (
    "attack_count", "attack_three_star_count", "attack_gain", "defense_count", "defense_loss",
)


def read_rival_facts(connection: Any, tags: list[str], now: datetime) -> list[dict[str, Any]]:
    """Each player's day so far and Season rates, as their own page works them
    out, in three reads whatever the number of players and without reading a
    battle. A player whose page answers 404 is left out. ``connection`` holds
    one snapshot."""
    today = ranked_day_for(now)
    season = live_board.season_params(now)
    weeks = {}
    for tag, accepted, *columns in connection.execute(
        f"""
        SELECT player.normalized_tag, profile.source_contract_state = 'accepted',
               weeks.starts, weeks.leagues, weeks.entries, weeks.decided
        FROM players AS player
        LEFT JOIN player_profile_versions AS profile
            ON profile.id = player.current_profile_version_id
        {SEASON_WEEKS_JOIN}
        WHERE player.normalized_tag = ANY(%s)
        """,
        (season["season_start"], season["season_end"], tags),
    ).fetchall():
        tag = text_value(tag)
        if accepted or connection.execute(
            api_leaderboard.UNPLAYED_PROFILE_SQL, {**season, "tag": tag}
        ).fetchone():
            weeks[tag] = weekly_records(*columns)
    saved: dict[str, list[Any]] = {tag: [] for tag in weeks}
    for tag, *day in connection.execute(
        f"""
        SELECT player.normalized_tag, daily.ranked_day_start, daily.official_season_id,
               daily.season_day_number, daily.published_at, daily.ranked_day_end,
               CASE WHEN daily.ranked_day_start = %(yesterday)s THEN (
                   SELECT board.position FROM (
                       {reset_board_position_sql("player.id", "daily.ranked_day_end")}
                   ) AS board
               ) END,
               {", ".join(f"daily.{field}" for field in _DAY_FIELDS)}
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
            "tags": list(weeks),
            "first": today.start - (SEASON_DAY_COUNT - 1) * RANKED_DAY_DURATION,
            "yesterday": today.start - RANKED_DAY_DURATION,
            "today": today.start,
        },
    ).fetchall():
        saved[text_value(tag)].append(day)
    official = official_history_by_tag(connection, list(weeks))
    return [
        _facts(tag, saved[tag], official.get(tag, []), weeks[tag], now)
        for tag in tags
        if tag in weeks
    ]


def _facts(
    tag: str, saved: list[Any], official: list[Any], weeks: list[Any], now: datetime
) -> dict[str, Any]:
    days = [
        {
            "ranked_day_start": row[0].astimezone(UTC).isoformat(),
            "reset_rank": row[5],
            **dict(zip(_DAY_FIELDS, row[6:], strict=True)),
        }
        for row in saved
    ]
    current = next(
        (index for index, row in enumerate(saved) if row[4] is not None and row[0] <= now < row[4]),
        None,
    )
    context, conflict = current_season(
        official, weeks, now.astimezone(UTC), None if current is None else saved[current]
    )
    return {
        "tag": tag,
        "today": None if current is None else {
            **{field: days[current][field] for field in _DAY_FIELDS},
            "published_at": saved[current][3].astimezone(UTC).isoformat(),
        },
        "season": rival_season(
            None if context is None or conflict
            else {**context, "start": context["start"].isoformat()},
            days, [], None, nets=False,
        ),
    }
