from __future__ import annotations

import heapq
import math
import time
from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime, timedelta
from typing import Any, NamedTuple

from psycopg import Connection
from psycopg.pq import TransactionStatus

from . import (
    api_leaderboard,
    api_player_lookup,
    live_board,
    missing_profiles,
    season_lists,
)
from .api_dashboard_facts import (
    dashboard_goal,
    dashboard_season,
    dashboard_windows,
    rival_season,
)
from .api_db import ApiDatabase
from .api_player_presentation import (
    PLAYER_SCREEN_READY_VERSION,
    calendar_payload,
    daily_log,
    historical_season_summary,
    json_array,
    player_confidence,
    screen_daily_log_with_events,
    screen_events,
    summary_bounds_payload,
    withhold_unsupported_entries,
)
from .api_player_season_facts import historical_facts, player_facts
from .army_decoder import SIEGE_TROOP_IDS, DecodedArmy, decode_army_share_code
from .catalog import unit_label
from .db_rows import text_value
from .domain import (
    SEASON_DAY_COUNT,
    SEASON_DURATION,
    SEASON_START_TROPHIES,
    awaits_season_reset,
    ranked_day_for,
    season_opening_reset,
)
from .season_history import official_history_rows, page_history_rows
from .season_reset_sql import (
    frozen_trophies_sql,
    opening_day_battles_sql,
    season_reset_waiting_sql,
)
from .season_summaries import (
    reset_board_position_sql,
    reset_board_ranks,
    season_final_rank,
)
from .shared_copy import SharedCopy


def _official_history_payload(history: dict[str, Any]) -> dict[str, Any]:
    return {
        "source": "official_league_history",
        "observed_at": history["observed_at"].isoformat(),
        "eod_trophies": history["eod_trophies"],
        "final_placement": history["final_placement"],
    }


def _current_history_season(
    rows: list[dict[str, Any]], now: datetime
) -> dict[str, Any] | None:
    if not rows:
        return None
    latest = max(rows, key=lambda item: item["season_start"])
    now_utc = now.astimezone(UTC)
    first_possible_current = latest["season_end"]
    if now_utc < first_possible_current:
        return None
    elapsed_seasons = (now_utc - first_possible_current) // SEASON_DURATION
    season_start = first_possible_current + elapsed_seasons * SEASON_DURATION
    return {
        "id": str(int(season_start.timestamp())),
        "current_day_number": int((now_utc - season_start) // timedelta(days=1)) + 1,
        "start": season_start,
        "end": season_start + SEASON_DURATION,
        "anchor_source": "official_league_history",
        "anchor_observed_at": latest["observed_at"],
    }


_SEASON_WEEKS_JOIN = """
    CROSS JOIN LATERAL (
        SELECT array_agg(week_start ORDER BY week_start) AS starts,
               array_agg(league ORDER BY week_start) AS leagues,
               array_agg(entry ORDER BY week_start) AS entries,
               array_agg(decided_at ORDER BY week_start) AS decided
        FROM player_league_weeks
        WHERE player_id = player.id AND week_start >= %s AND week_start < %s
    ) AS weeks
"""


def _season_weeks(
    connection: Any, player_id: int, season_start: datetime
) -> list[dict[str, Any]]:
    return _weeks(*connection.execute(
        f"SELECT weeks.* FROM players AS player {_SEASON_WEEKS_JOIN} WHERE player.id = %s",
        (season_start, season_start + SEASON_DURATION, player_id),
    ).fetchone())


def _weeks(*columns: list[Any] | None) -> list[dict[str, Any]]:
    """The weekly league record's rows for one Season, oldest first."""
    return [
        {
            "week_start": week_start.astimezone(UTC),
            "league": text_value(league),
            "entry": None if entry is None else text_value(entry),
            "decided_at": decided_at.astimezone(UTC),
        }
        for week_start, league, entry, decided_at in zip(
            *(column or [] for column in columns), strict=True
        )
    ]


def _add_battle_details(connection: Any, requests: list[tuple[int | None, dict]]) -> None:
    """One batch per response, using each published event's own frozen report,
    not the opponent's report or a later version of the same battle."""
    ids = {source for source, _ in requests if source is not None}
    details = {}
    if ids:
        details = {source: (seconds, town_hall) for source, seconds, town_hall in connection.execute(
            "SELECT id, battle_time, opponent_town_hall_level FROM api_battle_details "
            "WHERE id = ANY(%s::bigint[])", (list(ids),)
        )}
    for source, event in requests:
        event["battle_time"], event["opponent_town_hall_level"] = details.get(source, (None, None))


def _latest_days(
    connection: Any,
    normalized_tag: str,
    since: datetime | None = None,
    until: datetime | None = None,
) -> list[Any]:
    """The newest copy of each of the player's 28 latest saved days, or of
    the latest starting from ``since`` up to ``until``, with their place on
    the frozen board of the Reset that ended it. The days come from the index
    alone, so older copies and their battles are never read."""
    return connection.execute(
        f"""
        SELECT daily.ranked_day_start, daily.ranked_day_end,
               daily.official_season_id, daily.season_day_number,
               daily.version, daily.state, daily.coverage, daily.confidence,
               daily.attack_count, daily.attack_three_star_count,
               daily.attack_gain, daily.defense_count,
               daily.defense_three_star_count, daily.defense_loss,
               daily.net_trophy_change, daily.adjustments, daily.battles,
               daily.partial_reasons, ranked_day.start_trophies,
               ranked_day.input_evidence
                   #>> '{{start_baseline_evidence,start_trophies_source}}'
                   AS start_trophies_source,
               daily.published_at, board.position
        FROM players AS player
        CROSS JOIN LATERAL (
            SELECT DISTINCT saved.ranked_day_start
            FROM api_player_daily_logs AS saved
            WHERE saved.player_id = player.id
              AND saved.ranked_day_start >= COALESCE(%(since)s::timestamptz, '-infinity')
              AND saved.ranked_day_start < COALESCE(%(until)s::timestamptz, 'infinity')
            ORDER BY saved.ranked_day_start DESC
            LIMIT %(days)s
        ) AS day
        CROSS JOIN LATERAL (
            SELECT ranked_day_start, ranked_day_end, official_season_id,
                   season_day_number, version, state, coverage, confidence,
                   attack_count, attack_three_star_count, attack_gain,
                   defense_count, defense_three_star_count, defense_loss,
                   net_trophy_change, adjustments, battles, partial_reasons,
                   ranked_day_version_id, published_at
            FROM api_player_daily_logs AS saved
            WHERE saved.player_id = player.id
              AND saved.ranked_day_start = day.ranked_day_start
            ORDER BY saved.version DESC
            LIMIT 1
        ) AS daily
        LEFT JOIN ranked_day_versions AS ranked_day
            ON ranked_day.id = daily.ranked_day_version_id
        LEFT JOIN LATERAL (
            {reset_board_position_sql("player.id", "daily.ranked_day_end")}
        ) AS board ON true
        WHERE player.normalized_tag = %(tag)s
        ORDER BY daily.ranked_day_start DESC
        """,
        {"tag": normalized_tag, "since": since, "until": until, "days": SEASON_DAY_COUNT},
    ).fetchall()


def read_player_page(
    connection: Any,
    normalized_tag: str,
    *,
    now: datetime,
    freshness_seconds: int,
    battles: bool = True,
    battle_details: bool = False,
    goal_rank: int | None = None,
    dashboard: bool = False,
) -> dict[str, Any] | None:
    """A player's page. Without ``battles``, each day keeps its totals but
    lists none of its battles, and no army is named. Only ``dashboard``,
    or a ``goal_rank``, adds the Dashboard's Season, window and rival facts.
    On a database connection that has read nothing yet, every part is of one
    moment."""
    if (
        isinstance(connection, Connection)
        and connection.info.transaction_status is TransactionStatus.IDLE
    ):
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
    read = read_page_with_lookup(
        connection, normalized_tag, now=now, freshness_seconds=freshness_seconds,
        battles=battles, battle_details=battle_details, goal_rank=goal_rank,
        dashboard=dashboard,
    )
    return None if read is None else read[0]


def read_page_with_lookup(
    connection: Any,
    normalized_tag: str,
    *,
    now: datetime,
    freshness_seconds: int,
    battles: bool = True,
    battle_details: bool = False,
    goal_rank: int | None = None,
    dashboard: bool = False,
    official: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], api_player_lookup.PageLookup] | None:
    """``read_player_page`` and what it read of the player's lookup.
    ``official`` is their ``official_history_rows`` when already read."""
    dashboard = dashboard or goal_rank is not None
    metadata_join, metadata_columns = _current_profile_metadata()
    daily_rows = _latest_days(connection, normalized_tag)
    season = live_board.season_params(now)
    # A battle this week answers the search below, which counts them from the
    # Season's start or the player's promotion, never later than this week.
    unplayed = None if any(
        season["week_start"] <= day[0] < season["season_end"] and day[16]
        for day in daily_rows
    ) else connection.execute(
        api_leaderboard.UNPLAYED_PROFILE_SQL, {**season, "tag": normalized_tag}
    ).fetchone()
    unplayed_id = None if unplayed is None else int(unplayed[0])
    row = connection.execute(
        f"""
        SELECT player.normalized_tag, {missing_profiles.TRACKED}, player.eligibility_state,
               profile.name, profile.trophies,
               player.current_observed_at,
               {metadata_columns},
               profile.profile_json -> 'clan' ->> 'name',
               player.current_profile_confirmed_at,
               profile.current_league_season_id,
               {frozen_trophies_sql("player.id", "%s")},
               {opening_day_battles_sql("player.id", "%s")},
               player.id,
               -- The Live Leaderboard's rule: a profile check newer than
               -- the last good one said the game has no such player.
               (SELECT checked.last_not_found_at
                FROM collector_response_state AS checked
                WHERE checked.scope = 'player'
                  AND checked.identity_key = player.normalized_tag
                  AND checked.endpoint = 'profile'
                  AND (checked.last_success_at IS NULL
                       OR checked.last_not_found_at > checked.last_success_at)),
               profile.profile_json -> 'clan' ->> 'tag',
               weeks.starts, weeks.leagues, weeks.entries, weeks.decided,
               player.current_profile_version_id IS NULL,
               EXISTS (SELECT 1 FROM league_week_dirty AS mark
                       WHERE mark.player_id = player.id AND mark.failed_at IS NULL),
               COALESCE(profile.source_contract_state = 'accepted'
                        AND profile.eligibility_state <> 'uncertain'
                        AND profile.id = {api_player_lookup.LAST_SIGHTED_PROFILE_SQL},
                        false)
        FROM players AS player
        JOIN player_profile_versions AS profile
            ON profile.id = COALESCE(%s::bigint, player.current_profile_version_id)
        {metadata_join}
        {_SEASON_WEEKS_JOIN}
        WHERE player.normalized_tag = %s
          AND (profile.source_contract_state = 'accepted'
               OR profile.id = %s::bigint)
        """,
        (season_opening_reset(now), season_opening_reset(now), unplayed_id,
         season["season_start"], season["season_end"], normalized_tag, unplayed_id),
    ).fetchone()
    if row is None:
        return None
    observed_at = (
        max(row[5], row[11] or row[5]) if unplayed is None else unplayed[1]
    ).astimezone(UTC)
    not_found_at = None if row[16] is None else row[16].astimezone(UTC)
    season_reset_pending = unplayed_id is None and awaits_season_reset(
        text_value(row[12]), int(row[4]), row[13], row[14], now
    )
    age_seconds = max(0, int((now.astimezone(UTC) - observed_at).total_seconds()))
    history_updated_at = max(
        (day[20].astimezone(UTC) for day in daily_rows), default=None
    )
    public_confidence = player_confidence(bool(row[1]), text_value(row[2]))
    # Events keep only the army_share_code: the page draws each army
    # from it, with army_units naming every unit once per page.
    detail_requests = [] if battles and battle_details else None
    screen_days = [
        screen_daily_log_with_events(day, public_confidence, now, detail_requests)
        for day in map(daily_log, daily_rows)
    ]
    now_utc = now.astimezone(UTC)
    current_day_pair = next(
        (
            (raw_day, screen_day)
            for raw_day, screen_day in zip(daily_rows, screen_days, strict=True)
            if raw_day[1] is not None
            and raw_day[0].astimezone(UTC) <= now_utc < raw_day[1].astimezone(UTC)
        ),
        None,
    )
    current_day_raw = None if current_day_pair is None else current_day_pair[0]
    current_day = None if current_day_pair is None else current_day_pair[1]
    if official is None:
        official = official_history_rows(connection, normalized_tag)
    season_context = _current_history_season(official, now_utc)
    season_anchor_conflict = False
    if season_context is not None and current_day_raw is not None:
        season_anchor_conflict = (
            current_day_raw[2] is None
            or current_day_raw[3] is None
            or text_value(current_day_raw[2]) != season_context["id"]
            or int(current_day_raw[3]) != season_context["current_day_number"]
        )
    calendar = ranked_day_for(now_utc)
    season_weeks = _weeks(*row[18:22])
    newest_legend_week = max(
        (week for week in season_weeks if week["league"] == "legend_i"),
        key=lambda week: week["week_start"],
        default=None,
    )
    if season_context is None and current_day_raw is None and newest_legend_week:
        # A player who left Legend I before finishing any Season there has
        # no league history row and no Legend day now. The weekly league
        # record still says this Season held their Legend I days.
        season_context = {
            "id": calendar.official_season_id,
            "current_day_number": calendar.day_number,
            "start": calendar.season_start,
            "end": calendar.season_end,
            "anchor_source": "weekly_league_record",
            "anchor_observed_at": newest_legend_week["decided_at"],
        }
    if season_context is None and (
        current_day_raw is not None
        and current_day_raw[2] is not None
        and current_day_raw[3] is not None
    ):
        season_start = current_day_raw[0].astimezone(UTC) - timedelta(
            days=int(current_day_raw[3]) - 1
        )
        season_context = {
            "id": text_value(current_day_raw[2]),
            "current_day_number": int(current_day_raw[3]),
            "start": season_start,
            "end": season_start + SEASON_DURATION,
            "anchor_source": "daily_publication",
            "anchor_observed_at": current_day_raw[20].astimezone(UTC),
        }
    season_rows = []
    if season_context is not None and not season_anchor_conflict:
        # The 28 latest days hold every day from the oldest of them on. Only a
        # page of a Season that ended (a late Discord alert) has older ones.
        season_days = daily_rows if (
            len(daily_rows) < SEASON_DAY_COUNT or daily_rows[-1][0] <= season_context["start"]
        ) else _latest_days(
            connection, normalized_tag, season_context["start"], season_context["end"]
        )
        season_rows = sorted(
            (
                day
                for day in season_days
                if season_context["start"] <= day[0] < season_context["end"]
                and text_value(day[2]) == season_context["id"]
            ),
            key=lambda day: (day[3] is not None, day[3] or 0, day[0]),
            reverse=True,
        )
    # Send each day once: the Season's days are almost always among the
    # recent ones, so the response lists their starts instead. Each has its
    # Clash Lens rank on the frozen board saved at its closing Reset; unknown
    # until that board exists or when it omits the player.
    days = {}
    for daily_row, day in zip(daily_rows, screen_days, strict=True):
        days[day["ranked_day_start"]] = day
        day["reset_rank"] = None if daily_row[21] is None else int(daily_row[21])
    season_day_starts = []
    for season_row in season_rows:
        start = season_row[0].astimezone(UTC).isoformat()
        if start not in days:
            days[start] = screen_daily_log_with_events(
                daily_log(season_row), public_confidence, now, detail_requests
            )
            days[start]["reset_rank"] = None if season_row[21] is None else int(season_row[21])
        season_day_starts.append(start)
    if detail_requests:
        _add_battle_details(connection, detail_requests)
    data_quality = []
    if age_seconds > freshness_seconds:
        data_quality.append(
            {
                "code": "stale",
                "label": "Stale saved profile",
                "detail": "The collector has not confirmed this player profile within the current freshness limit.",
            }
        )
    if current_day is None:
        data_quality.append(
            {
                "code": "unavailable",
                "label": "Missing current ranked-day data",
                "detail": "No ranked-day publication covers the current UTC time.",
            }
        )
    elif current_day["completeness"]["state"] != "complete":
        data_quality.append(
            {
                "code": current_day["completeness"]["state"],
                "label": "Incomplete ranked-day data",
                "detail": current_day["completeness"]["reason"],
            }
        )
    if not_found_at is not None:
        data_quality.append(
            {
                "code": "unavailable",
                "label": "Player not found",
                "detail": "Clash of Clans did not find this player at its latest check, so they are left off the Live Leaderboard. The trophies shown are from the last check that found them, and saved Legend days stay as recorded.",
            }
        )
    if season_reset_pending:
        data_quality.append(
            {
                "code": "uncertain",
                "label": "Waiting for this player's Season reset",
                "detail": "The latest profile still shows trophies from the previous Season. The new total appears once the game reports this player's Season reset.",
            }
        )
    if season_anchor_conflict:
        data_quality.append(
            {
                "code": "uncertain",
                "label": "Season boundary conflict",
                "detail": "The official league history and ranked-day publication disagree, so season days are withheld.",
            }
        )
    result = {
        "tag": text_value(row[0]),
        "name": text_value(row[3]),
        "trophies": int(row[4]),
        "season_reset_pending": season_reset_pending,
        "current_league_season_id": text_value(row[12]),
        "eligibility": text_value(row[2]),
        "active": bool(row[1]),
        "freshness": "fresh" if age_seconds <= freshness_seconds else "stale",
        "age_seconds": age_seconds,
        "coverage": "ranked_days" if daily_rows else "profile_only",
        "observed_at": observed_at.isoformat(),
        "battle_history_updated_at": (
            None if history_updated_at is None else history_updated_at.isoformat()
        ),
        "source_http_status": int(row[6]),
        "endpoint_version": text_value(row[7]),
        "schema_version": text_value(row[8]),
        "parser_version": text_value(row[9]),
        "clan": None if row[10] is None else text_value(row[10]),
        "clan_tag": None if row[17] is None else text_value(row[17]),
        # A missing player's saved profile is not current; saved days
        # keep their own confidence.
        "public_confidence": "uncertain" if not_found_at else public_confidence,
        "profile_not_found_at": (
            None if not_found_at is None else not_found_at.isoformat()
        ),
        "screen_ready": {
            "calendar": calendar_payload(now),
            "days": sorted(
                days.values(), key=lambda day: day["ranked_day_start"], reverse=True
            ),
            "current_day_start": None
            if current_day is None
            else current_day["ranked_day_start"],
            "current_day_published_at": None
            if current_day_raw is None
            else current_day_raw[20].astimezone(UTC).isoformat(),
            "recent_day_starts": [day["ranked_day_start"] for day in screen_days],
            "season_day_starts": season_day_starts,
            # The calendar Season's weeks the weekly league record has
            # decided: a partial Season reads its Legend I weeks here.
            "season_weeks": [
                {
                    "week_start": week["week_start"].isoformat(),
                    "league": week["league"],
                    "entry": week["entry"],
                }
                for week in season_weeks
            ],
            "season": None
            if season_context is None or season_anchor_conflict
            else {
                "id": season_context["id"],
                "day_count": SEASON_DAY_COUNT,
                "initial_trophies": SEASON_START_TROPHIES,
                "current_day_number": season_context["current_day_number"],
                "start": season_context["start"].isoformat(),
                "end": season_context["end"].isoformat(),
                "anchor_source": season_context["anchor_source"],
                "anchor_observed_at": season_context[
                    "anchor_observed_at"
                ].isoformat(),
            },
            "data_quality": data_quality,
            "army_units": army_units(
                event.get("army_share_code")
                for day in days.values()
                for event in (*day["offense_events"], *day["defense_events"])
            )
            if battles
            else {},
            "provenance": {
                "source": "api_player_daily_logs",
                "observed_at": observed_at.isoformat(),
                "freshness": "fresh"
                if age_seconds <= freshness_seconds
                else "stale",
                "confidence": (
                    "uncertain" if not_found_at else public_confidence
                ),
                "coverage": (
                    "missing"
                    if current_day is None
                    else "partial"
                    if current_day["completeness"]["state"] == "uncertain"
                    else current_day["completeness"]["state"]
                ),
                "version": PLAYER_SCREEN_READY_VERSION,
            },
        },
    }

    recent, season, current = player_facts(result, now, battles=battles)
    ready = result["screen_ready"]
    if dashboard:
        ready["rival_season"] = rival_season(ready["season"], recent, season, current)
    if battles and dashboard:
        ready["dashboard_season"] = dashboard_season(ready["season"], recent, season, current)
        if ready["dashboard_season"] is not None:
            dashboard_ends = {day["start"]: day["end_trophies"] for day in ready["dashboard_season"]["days"]}
            for day in ready["days"]:
                if day["ranked_day_start"] in dashboard_ends:
                    day["display_end"]["dashboard"] = dashboard_ends[day["ranked_day_start"]]
        ready["dashboard_windows"] = dashboard_windows(ready["dashboard_season"])
    elif battles:
        for day in ready["days"]:
            day["display_end"].pop("dashboard", None)
    if battles and goal_rank is not None:
        ready["dashboard_goal"] = dashboard_goal(connection, result, goal_rank)
    if not battles:
        for day in ready["days"]:
            day["offense_events"], day["defense_events"] = [], []
            for key in ("display_start", "display_start_by_reference", "display_end", "presentation"):
                day.pop(key, None)
    return result, api_player_lookup.PageLookup(
        int(row[15]), bool(row[1]), text_value(row[2]), *map(bool, row[22:25])
    )


def read_saved_day_battles(
    connection: Any, normalized_tag: str, day: date, *, battle_details: bool = False
) -> dict[str, Any] | None:
    """The attacks and defenses saved for the Legend day starting on ``day``,
    which an ended Season's day list loads when that day opens. They come
    from the day's newest saved copy, checked, ordered and stripped of
    repeats as the player page's log does. None for an unknown player."""
    player = connection.execute(
        "SELECT id FROM players WHERE normalized_tag = %s", (normalized_tag,)
    ).fetchone()
    if player is None:
        return None
    start = datetime(day.year, day.month, day.day, 5, tzinfo=UTC)
    saved = connection.execute(
        """
        SELECT battles
        FROM api_player_daily_logs
        WHERE player_id = %s AND ranked_day_start = %s
        ORDER BY version DESC
        LIMIT 1
        """,
        (int(player[0]), start),
    ).fetchone()
    detail_requests = [] if battle_details else None
    offense, defense = screen_events(None if saved is None else saved[0], detail_requests)
    if detail_requests:
        _add_battle_details(connection, detail_requests)
    return {
        "tag": normalized_tag,
        "day": day.isoformat(),
        "offense_events": offense,
        "defense_events": defense,
        "army_units": army_units(
            event.get("army_share_code") for event in (*offense, *defense)
        ),
    }


def army_units(codes: Iterable[str | None]) -> dict[str, dict[str, Any]]:
    """Each unit in these Copy army codes' armies, by its saved id: its name
    and whether the army shows it as a siege machine, as the decoder sorts
    them."""
    ids: set[str] = set()
    for code in codes:
        army = decode_army_share_code(code)
        if not isinstance(army, DecodedArmy):
            continue
        for fact in (*army.home_troops, *army.cc_troops, *army.spells, *army.siege):
            ids.add(fact.typed_id)
        for hero in army.heroes:
            ids.update((hero.hero_typed_id, *hero.equipment_typed_ids))
            if hero.pet_typed_id is not None:
                ids.add(hero.pet_typed_id)
    return {
        typed_id: {"name": unit_label(typed_id), "siege": typed_id in SIEGE_TROOP_IDS}
        for typed_id in sorted(ids)
    }


def left_legend_i(
    connection: Any, player_ids: list[int], now: datetime
) -> dict[int, dict[str, Any]]:
    """For each player who left Legend I this Season, at the Monday Reset
    after their newest Legend I day the weekly league record put them below
    it: that Reset, their last Legend I day's number and the total it ended
    on, which no weekly raise follows."""
    if not player_ids:
        return {}
    season = ranked_day_for(now.astimezone(UTC))
    return {
        int(player_id): {
            "left_at": left_at.astimezone(UTC).isoformat(),
            "last_day_number": None if day_number is None else int(day_number),
            "trophies": None if trophies is None else int(trophies),
        }
        for player_id, left_at, day_number, trophies in connection.execute(
            """
            SELECT left_day.*
            FROM unnest(%(players)s::bigint[]) AS wanted (player_id)
            CROSS JOIN LATERAL (
                -- From each player's few weeks: joined the other way,
                -- PostgreSQL read every player's weekly record.
                SELECT day.player_id, day.ranked_day_end, day.season_day_number,
                       version.final_trophies_before_reset
                FROM player_league_weeks AS week
                JOIN api_player_daily_logs AS day
                    ON day.player_id = week.player_id
                   AND day.ranked_day_end = week.week_start
                LEFT JOIN ranked_day_versions AS version
                    ON version.id = day.ranked_day_version_id
                WHERE week.player_id = wanted.player_id
                  AND week.league = 'below_legend_i'
                  AND week.week_start > %(season_start)s AND week.week_start <= %(now)s
                  AND day.ranked_day_start >= %(season_start)s
                ORDER BY day.ranked_day_start DESC, day.version DESC
                LIMIT 1
            ) AS left_day
            """,
            {"players": player_ids, "season_start": season.season_start, "now": now},
        ).fetchall()
    }


# What ``player_cards`` takes for each player, from ``players AS player``
# joined to NEWEST_PROFILE_JOIN.
PLAYER_ROW_COLUMNS = (
    "player.id, player.normalized_tag, profile.name, profile.clan, profile.league"
)
# The player's newest saved name, clan and league. Profile parsing validates
# the tag and name apart from Legend Season and tier evidence, so a player
# outside Legend still has a name; an uncertain newest profile names no league.
# Legend I is named so whatever the game calls it: since 16 November 2026 the
# game says "Legend League I", and the website checks for "Legend I".
NEWEST_PROFILE_JOIN = f"""
    LEFT JOIN LATERAL (
        SELECT version.name, version.profile_json -> 'clan' ->> 'name' AS clan,
               CASE version.eligibility_state
                    WHEN 'eligible' THEN 'Legend I'
                    WHEN 'ineligible' THEN version.league_tier_name END AS league,
               version.player_id
        FROM player_profile_versions AS version
        WHERE version.id = {api_player_lookup.newest_profile_id_sql(
            "version.normalized_tag = player.normalized_tag")}
        -- One indexed lookup per player: without this, a list of 100 could
        -- read every player's saved profiles instead.
        OFFSET 0
    ) AS profile ON profile.player_id = player.id
"""


def player_row(row: Any) -> tuple[int, str, str | None, str | None, str | None]:
    """One PLAYER_ROW_COLUMNS row as ``player_cards`` takes it."""
    return (int(row[0]), text_value(row[1]), *(
        None if value is None else text_value(value) for value in row[2:5]
    ))


def player_cards(
    connection: Any,
    players: list[tuple[int, str, str | None, str | None, str | None]],
    *,
    now: datetime,
    ranks: bool = True,
) -> list[dict[str, Any]]:
    """Each player's current trophies, Live Leaderboard position and today's
    battles so far, each read for all of them at once. Without ``ranks`` the caller fills
    the positions with ``rank_cards``.

    ``players`` holds (player id, tag, name, clan, league). Every card carries the
    lookup state and reason its own page explains, and the player's Live
    Leaderboard position whenever it is on the board, and the league its newest
    saved profile names. For a player outside Legend I, trophies come from its
    newest saved profile. Otherwise trophies and today come only from an
    accepted current profile. While a newer profile goes unaccepted they stay
    unknown, so a Legend I player's Season 0 trophies stay on its page alone.
    """
    ids = [player[0] for player in players]
    profiles = {
        int(row[0]): row[1:]
        for row in connection.execute(
            f"""
            SELECT player.id, profile.trophies, profile.current_league_season_id,
                   {frozen_trophies_sql("player.id", "%s")},
                   {opening_day_battles_sql("player.id", "%s")}
            FROM players AS player
            JOIN player_profile_versions AS profile
                ON profile.id = player.current_profile_version_id
            WHERE player.id = ANY(%s) AND profile.source_contract_state = 'accepted'
            """,
            (season_opening_reset(now), season_opening_reset(now), ids),
        ).fetchall()
    }
    today = {
        int(row[0]): screen_daily_log_with_events(daily_log(row[1:]), "high", now)
        for row in connection.execute(
            """
            SELECT DISTINCT ON (player_id)
                   player_id, ranked_day_start, ranked_day_end, official_season_id,
                   season_day_number, version, state, coverage, confidence,
                   attack_count, attack_three_star_count, attack_gain,
                   defense_count, defense_three_star_count, defense_loss,
                   net_trophy_change, adjustments, battles, partial_reasons, NULL, NULL
            FROM api_player_daily_logs
            WHERE player_id = ANY(%s) AND ranked_day_start = %s
            ORDER BY player_id, version DESC
            """,
            (ids, ranked_day_for(now).start),
        ).fetchall()
    }
    found = api_player_lookup.read_lookups(connection, [player[1] for player in players], now)
    lookups = [found[player[1]] for player in players]
    outside = {
        player[0] for player, lookup in zip(players, lookups, strict=True)
        if lookup["state"] in ("not_in_legend", "uncertain")
    }
    left = left_legend_i(connection, sorted(outside), now)
    cards = []
    for (player_id, tag, name, clan, league), lookup in zip(players, lookups, strict=True):
        profile = profiles.get(player_id)
        reason = lookup.get("reason")
        if lookup["state"] == "tracking" and reason is None and profile is None:
            reason = "pending"
        card: dict[str, Any] = {
            "tag": tag,
            "name": name,
            "clan": clan,
            "state": lookup["state"],
            "reason": reason,
            "trophies": None,
            "season_reset_pending": False,
            "rank": None,
            "league": league,
            "today": None,
        }
        if lookup["state"] in ("not_in_legend", "uncertain"):
            # Off the board, the newest saved profile's trophies, as on its page.
            card["trophies"] = lookup["profile"]["trophies"]
            card["left_legend_i"] = left.get(player_id)
        elif reason is None and profile is not None:
            pending = awaits_season_reset(
                text_value(profile[1]), int(profile[0]), profile[2], profile[3], now
            )
            card["trophies"] = None if pending else int(profile[0])
            card["season_reset_pending"] = pending
            day = today.get(player_id)
            if day is not None:
                card["today"] = {
                    # The live day has no net change until it ends; the
                    # player page shows its battles' sum only once every
                    # battle so far is recorded.
                    "net": day["attack_gain"] - day["defense_loss"]
                    if day["battles_complete"]
                    else None,
                    "attacks": day["attack_count"],
                    "defenses": day["defense_count"],
                }
        cards.append(card)
    if ranks:
        rank_cards(
            cards, lambda tags: api_leaderboard.live_positions(connection, tags, now=now)
        )
    return cards


def rank_cards(
    cards: list[dict[str, Any]], positions: Callable[[list[str]], dict[str, int]]
) -> None:
    """Each card's Live Leaderboard rank from ``positions``, asked only for
    the players tracked in Legend I now, and not at all without one: only
    they are on the board, and a rank read before a player left stays off."""
    tags = [card["tag"] for card in cards if card["state"] == "tracking"]
    found = positions(tags) if tags else {}
    for card in cards:
        card["rank"] = found.get(card["tag"])


def list_player_seasons(
    database: ApiDatabase, normalized_tag: str
) -> list[dict[str, Any]]:
    with database.pool.connection() as connection:
        return read_player_seasons(
            connection, normalized_tag, page_history_rows(connection, normalized_tag)
        )


def read_player_seasons(
    connection: Any, normalized_tag: str, history_rows: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """List compact summaries plus official history-only seasons, which are
    the player's ``page_history_rows``."""
    rows = connection.execute(
        """
        SELECT summary.official_season_id, summary.coverage_state,
               summary.days_observed, summary.days_missing,
               summary.start_trophies, summary.end_trophies,
               summary.published_at, summary.season_start,
               summary.daily_entries, summary.season_end
        FROM player_season_summaries AS summary
        JOIN players AS player ON player.id = summary.player_id
        WHERE player.normalized_tag = %s
        """,
        (normalized_tag,),
    ).fetchall()
    seasons = {
        text_value(row[0]): {
            "official_season_id": text_value(row[0]),
            "coverage_state": text_value(row[1]),
            "days_observed": int(row[2]),
            "days_missing": int(row[3]),
            "start_trophies": None if row[4] is None else int(row[4]),
            "end_trophies": None
            if row[5] is None
            or SEASON_DAY_COUNT in withhold_unsupported_entries(json_array(row[8]))
            else int(row[5]),
            "published_at": row[6].astimezone(UTC).isoformat(),
            "source": "tracked_summary",
            "official_history": None,
            "_sort_start": row[7],
            **summary_bounds_payload(text_value(row[0]), row[7], row[9]),
        }
        for row in rows
    }
    for history in history_rows:
        season_id = history["official_season_id"]
        if season_id in seasons:
            seasons[season_id]["official_history"] = _official_history_payload(
                history
            )
            continue
        seasons[season_id] = {
            "official_season_id": season_id,
            "coverage_state": "partial",
            "days_observed": 0,
            "days_missing": SEASON_DAY_COUNT,
            "start_trophies": None,
            "end_trophies": history["eod_trophies"],
            "published_at": None,
            "source": "official_league_history",
            **({"show_finish": True} if season_lists.enabled() else {}),
            "official_history": _official_history_payload(history),
            "_sort_start": history["season_start"],
            **summary_bounds_payload(
                season_id, history["season_start"], history["season_end"]
            ),
        }
    ordered = sorted(
        seasons.values(),
        key=lambda season: (
            season["_sort_start"] is None,
            season["_sort_start"] or datetime.max.replace(tzinfo=UTC),
            season["official_season_id"],
        ),
    )
    for season in ordered:
        del season["_sort_start"]
    return ordered


def get_player_season_summary(
    database, normalized_tag: str, official_season_id: str
) -> dict[str, Any] | None:
    """Read tracked detail when retained, with honest official fallback.

    A summary stored before EOD movement was kept reports that movement
    and its evidence states as unknown.
    """
    with database.pool.connection() as connection:
        cursor = connection.execute(
            """
            SELECT player.normalized_tag, summary.player_id, summary.official_season_id,
                   summary.season_start, summary.season_end, summary.start_trophies,
                   summary.end_trophies, summary.final_rank, summary.attack_count,
                   summary.attack_gain, summary.attack_three_star_count,
                   summary.defense_count, summary.defense_loss,
                   summary.defense_three_star_count, summary.net_trophy_change,
                   summary.attack_star_0, summary.attack_star_1, summary.attack_star_2,
                   summary.attack_star_3, summary.attack_star_unknown,
                   summary.defense_star_0, summary.defense_star_1, summary.defense_star_2,
                   summary.defense_star_3, summary.defense_star_unknown,
                   summary.days_observed, summary.days_missing, summary.missing_days,
                   summary.coverage_state, summary.unresolved_flags, summary.daily_entries,
                   summary.projection_version, summary.published_at
            FROM player_season_summaries AS summary
            JOIN players AS player ON player.id = summary.player_id
            WHERE player.normalized_tag = %s
              AND summary.official_season_id = %s
            """,
            (normalized_tag, official_season_id),
        )
        row = cursor.fetchone()
        history_rows = page_history_rows(
            connection, normalized_tag, season_id=official_season_id
        )
        history = history_rows[0] if history_rows else None
        if row is not None:
            columns = [d.name for d in cursor.description]
            record = dict(zip(columns, row))
            result = historical_season_summary(record)
            ranks = reset_board_ranks(
                connection,
                int(record["player_id"]),
                [
                    entry["ranked_day_end"]
                    for entry in result["daily_entries"]
                    if entry.get("ranked_day_end")
                ],
            )
            for entry in result["daily_entries"]:
                for key in ("eod_state", "eod_change", "eod_change_state"):
                    entry.setdefault(key, None)
                end = entry.get("ranked_day_end")
                entry["reset_rank"] = None if not end else ranks.get(datetime.fromisoformat(end))
            # Summaries can be written before the Season's newest final board
            # is published; that board's rank wins once it exists.
            result["final_rank"] = season_final_rank(
                connection,
                int(record["player_id"]),
                record["season_end"],
                official_season_id,
                without_board=result["final_rank"],
            )
            result["source"] = "tracked_summary"
            result["official_history"] = (
                None if history is None else _official_history_payload(history)
            )
            result["season_weeks"] = [
                {
                    "week_start": week["week_start"].isoformat(),
                    "league": week["league"],
                    "entry": week["entry"],
                }
                for week in _season_weeks(
                    connection,
                    int(record["player_id"]),
                    datetime.fromtimestamp(int(official_season_id), UTC),
                )
            ]
            historical_facts(result)
            return result
        if history is None:
            return None
        player_id = connection.execute(
            "SELECT id FROM players WHERE normalized_tag = %s", (normalized_tag,)
        ).fetchone()[0]
        final_rank = season_final_rank(connection, int(player_id), history["season_end"])
        result = {
            "kind": "player-season-summary",
            "tag": normalized_tag,
            "official_season_id": official_season_id,
            **summary_bounds_payload(
                official_season_id, history["season_start"], history["season_end"]
            ),
            "start_trophies": None,
            "end_trophies": history["eod_trophies"],
            "final_rank": final_rank,
            "attack_count": None,
            "attack_gain": None,
            "attack_three_star_count": None,
            "defense_count": None,
            "defense_loss": None,
            "defense_three_star_count": None,
            "net_trophy_change": None,
            "attack_stars": {str(star): None for star in range(4)},
            "attack_stars_unknown": None,
            "defense_stars": {str(star): None for star in range(4)},
            "defense_stars_unknown": None,
            "days_observed": 0,
            "days_missing": SEASON_DAY_COUNT,
            "missing_days": list(range(1, SEASON_DAY_COUNT + 1)),
            "coverage_state": "partial",
            "unresolved_flags": ["tracked_day_detail_unavailable"],
            "daily_entries": [],
            "projection_version": "official-league-history-fallback-v1",
            "published_at": None,
            "source": "official_league_history",
            "official_history": _official_history_payload(history),
        }

        historical_facts(result)
        return result


# Scalar subqueries stop after one row and cannot become a hashed EXISTS
# subplan that reads the entire history table. The smallest history first,
# checked in this order: on 8 November 2026 league history settled 15,475 of
# 15,553 players no longer tracked from a 12 MB index, where the daily logs
# read 15,109 scattered pages of 8.6 GB for them.
_SEARCHABLE = f"""({missing_profiles.TRACKED}
               OR (SELECT true FROM player_league_history_entries AS history
                   WHERE history.player_id = player.id LIMIT 1)
               OR (SELECT true FROM player_season_summaries AS history
                   WHERE history.player_id = player.id LIMIT 1)
               OR (SELECT true FROM api_player_daily_logs AS history
                   WHERE history.player_id = player.id
                     AND (NOT history.partial_reasons @> '["player_not_eligible"]'::jsonb
                          OR jsonb_array_length(history.battles) > 0)
                   LIMIT 1))"""


def _known_players_sql(opening_reset: datetime | None, name_filter: str) -> str:
    """Every known player a name search can find, matched by ``name_filter``."""
    # Off a Season's first Legend day no profile awaits its Season reset for
    # its trophies alone, so those per-player reads are left out.
    opening = (
        f"""{frozen_trophies_sql("player.id", "%(opening_reset)s")}
                   AS frozen_trophies,
               {opening_day_battles_sql("player.id", "%(opening_reset)s")}
                   AS day_battles,
               {season_reset_waiting_sql(
                   "player", "profile.trophies", "%(opening_reset)s"
               )} AS opening_day_waiting"""
        if opening_reset is not None
        else """NULL::integer AS frozen_trophies, NULL::integer[] AS day_battles,
               false AS opening_day_waiting"""
    )
    return f"""
        -- Match current names before checking history. Without this boundary,
        -- PostgreSQL can scan and decode every player's daily battle JSON.
        WITH matches AS MATERIALIZED (
            SELECT player.id, player.normalized_tag, profile.name,
                   profile.trophies, player.current_observed_at,
                   player.eligibility_state, player.active, player.next_due_at,
                   profile.profile_json -> 'clan' ->> 'name' AS clan,
                   profile.current_league_season_id, {opening}
            FROM players AS player
            JOIN LATERAL (
                SELECT name, trophies, source_contract_state, profile_json,
                       current_league_season_id
                FROM player_profile_versions
                WHERE id = player.current_profile_version_id
                -- Keep indexed current-profile reads as old versions grow.
                OFFSET 0
            ) AS profile ON true
            WHERE player.current_profile_version_id IS NOT NULL{name_filter}
              AND profile.source_contract_state = 'accepted'
        )
        SELECT player.normalized_tag, player.name, player.trophies,
               player.current_observed_at, player.eligibility_state, player.clan,
               player.current_league_season_id, player.frozen_trophies,
               player.day_battles, player.opening_day_waiting
        FROM matches AS player
        WHERE {_SEARCHABLE}
    """


def _known_members_sql(opening_reset: datetime | None) -> str:
    """Every player a name search can find, with their current profile's
    version but none of it, so only profiles not yet held need reading."""
    opening = (
        f"""{frozen_trophies_sql("player.id", "%(opening_reset)s")},
               {opening_day_battles_sql("player.id", "%(opening_reset)s")}"""
        if opening_reset is not None
        else "NULL::integer, NULL::integer[]"
    )
    return f"""
        SELECT player.normalized_tag, player.current_profile_version_id,
               player.current_observed_at, player.eligibility_state, {opening}
        FROM players AS player
        WHERE player.current_profile_version_id IS NOT NULL
          AND {_SEARCHABLE}
    """


def _lower(name: str) -> str:
    """``name`` lower-cased one character at a time, as PostgreSQL's lower()
    and ILIKE do: a capital sigma always becomes σ, never ς, and İ becomes i."""
    return "".join(character.lower()[0] for character in name)


class KnownNames(NamedTuple):
    """The header search's copy: the Season it was read in, each player a
    name search can find, and every current profile read so far by its
    version, None when not accepted. A saved profile version never changes,
    so a reread reads only the profiles saved since."""

    season_id: str
    rows: list[tuple[Any, ...]]
    profiles: dict[int, tuple[Any, ...] | None]


def _read_known_players(
    database: ApiDatabase, now: datetime, held: KnownNames | None = None
) -> KnownNames:
    """The Season ``now`` is in, and every player a name search can find,
    each with its place in name order and its name lower-cased, reading only
    the current profiles ``held`` lacks."""
    opening_reset = season_opening_reset(now)
    saved = {} if held is None else held.profiles
    with database.pool.connection() as connection:
        members = connection.execute(
            _known_members_sql(opening_reset), {"opening_reset": opening_reset}
        ).fetchall()
        versions = {int(member[1]) for member in members}
        profiles = {version: saved[version] for version in versions & saved.keys()}
        unread = sorted(versions - saved.keys())
        if unread:
            # Read in table order, many pages ahead: with nothing cached,
            # 30,516 profiles took 1.1 s this way, against 5.1 s one index
            # lookup at a time (production-sized copy, 30 November 2026).
            connection.execute("SET LOCAL enable_indexscan = off")
            connection.execute("SET LOCAL effective_io_concurrency = 128")
            for version, accepted, *profile in connection.execute(
                """
                SELECT id, source_contract_state = 'accepted', name, trophies,
                       profile_json -> 'clan' ->> 'name', current_league_season_id
                FROM player_profile_versions
                WHERE id = ANY(%s)
                """,
                (unread,),
            ).fetchall():
                profiles[int(version)] = tuple(profile) if accepted else None
        known = [
            (member[0], profile[0], profile[1], member[2], member[3], *profile[2:],
             *member[4:])
            for member in members
            if (profile := profiles.get(int(member[1]))) is not None
        ]
        # The database's own name order, which the search without a copy uses.
        places = [0] * len(known)
        for place, (index,) in enumerate(
            connection.execute(
                """
                SELECT known.n
                FROM unnest(%s::text[], %s::text[]) WITH ORDINALITY
                     AS known(name, tag, n)
                ORDER BY lower(known.name), known.tag
                """,
                ([row[1] for row in known], [row[0] for row in known]),
            ).fetchall(),
            start=1,
        ):
            places[index - 1] = place
    return KnownNames(
        ranked_day_for(now).official_season_id,
        [
            (*row, place, _lower(text_value(row[1])))
            for row, place in zip(known, places, strict=True)
        ],
        profiles,
    )


# With no copy to serve, as after a restart, a search waits this long for the
# background read under way, then is refused as busy. That read took 2.2 to
# 2.6 s with nothing cached on a production-sized copy, and the website gives
# up on the API after 5 seconds.
KNOWN_NAMES_FIRST_WAIT_SECONDS = 4


class KnownPlayerNames(SharedCopy[KnownNames]):
    """Every player the header search can find, held so a search reads no
    database: read again in the background after a minute, reading only the
    profiles saved since, and still served, across Resets too, while those
    reads fail or run late, but never past a day. No search reads it: a
    search with no copy to serve starts the read in the background and waits
    up to ``first_wait`` seconds for it. After a read fails the
    next waits a minute, doubling up to five minutes."""

    def __init__(
        self,
        seconds: float = 60,
        *,
        clock: Callable[[], float] = time.monotonic,
        start: Callable[[Callable[[], None]], None] | None = None,
        first_wait: float = KNOWN_NAMES_FIRST_WAIT_SECONDS,
    ) -> None:
        super().__init__(
            self._reread,
            # One key for every Legend day: a search hides the trophies of a
            # copy read in an earlier Season instead of waiting for a new one.
            key=lambda _now: None,
            seconds=seconds,
            longest=24 * 60 * 60,
            name="known_player_names_copy",
            clock=clock,
            start=start,
            first_wait=first_wait,
        )

    def _reread(self, database: ApiDatabase, now: datetime) -> KnownNames:
        with self._lock:
            held = None if self._copy is None else self._copy[2]
        return _read_known_players(database, now, held)


def _waits(row: tuple[Any, ...], now: datetime, earlier_season: bool) -> bool:
    """Whether a known player's trophies wait for their Season reset. Every
    one held from a copy read before this Season's opening Reset does: that
    copy cannot show whose Season reset has come."""
    return earlier_season or awaits_season_reset(
        text_value(row[6]), int(row[2]), row[7], row[8], now
    )


def search_known_players(
    database: ApiDatabase,
    query: str,
    *,
    now: datetime,
    freshness_seconds: int,
    limit: int = 50,
    names: KnownPlayerNames | None = None,
) -> list[dict[str, Any]]:
    if not 1 <= limit <= 50:
        raise ValueError("known player search limit is outside the supported range")
    season_id = ranked_day_for(now).official_season_id
    earlier_season = False
    if names is None:
        opening_reset = season_opening_reset(now)
        escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        name_filter = "\n              AND profile.name ILIKE %(pattern)s ESCAPE '\\'"
        with database.pool.connection() as connection:
            rows = connection.execute(
                f"""{_known_players_sql(opening_reset, name_filter)}
                -- An exact name match first, then the strongest players.
                ORDER BY lower(player.name) = lower(%(query)s) DESC,
                         CASE WHEN player.current_league_season_id = %(season_id)s
                                   AND NOT player.opening_day_waiting
                              THEN player.trophies END DESC NULLS LAST,
                         lower(player.name), player.normalized_tag
                LIMIT %(limit)s
                """,
                {
                    "pattern": f"%{escaped}%",
                    "query": query,
                    "season_id": season_id,
                    "opening_reset": opening_reset,
                    "limit": limit,
                },
            ).fetchall()
    else:
        needle = _lower(query)
        copy = names.current(database, now)
        earlier_season = copy.season_id != season_id

        def order(row: tuple[Any, ...]) -> tuple[Any, ...]:
            ranked = row[2] is not None and not _waits(row, now, earlier_season)
            return (row[10] != needle, -row[2] if ranked else math.inf, row[9])

        rows = heapq.nsmallest(
            limit, (row for row in copy.rows if needle in row[10]), key=order
        )
    results = []
    for row in rows:
        observed_at = row[3].astimezone(UTC)
        age_seconds = max(0, int((now.astimezone(UTC) - observed_at).total_seconds()))
        pending = _waits(row, now, earlier_season)
        results.append(
            {
                "tag": text_value(row[0]),
                "name": text_value(row[1]),
                "clan": None if row[5] is None else text_value(row[5]),
                "trophies": None if pending else int(row[2]),
                "season_reset_pending": pending,
                "freshness": "fresh" if age_seconds <= freshness_seconds else "stale",
                "age_seconds": age_seconds,
                "observed_at": observed_at.isoformat(),
                "public_confidence": player_confidence(True, text_value(row[4])),
            }
        )
    return results


def _current_profile_metadata() -> tuple[str, str]:
    return (
        """
            LEFT JOIN LATERAL (
                SELECT effect.source_http_status, effect.endpoint_version,
                       effect.schema_version, effect.parser_version
                FROM player_profile_effects AS effect
                WHERE effect.profile_version_id = profile.id
                  AND effect.effect_kind = 'current_profile'
                ORDER BY effect.observed_at DESC, effect.id DESC
                LIMIT 1
            ) AS current_effect ON true
        """,
        (
            "COALESCE(current_effect.source_http_status, profile.source_http_status), "
            "COALESCE(current_effect.endpoint_version, profile.endpoint_version), "
            "COALESCE(current_effect.schema_version, profile.schema_version), "
            "COALESCE(current_effect.parser_version, profile.parser_version)"
        ),
    )


PUBLIC_PLAYER_LIMIT = 500

# Trophies come only from accepted Legend statistics. The name comes from the
# accepted current profile, or else from the newest saved profile, whose name
# is validated separately from Legend season/tier evidence.
MEMBER_JOINS = """
    LEFT JOIN players AS player ON player.id = member.player_id
    LEFT JOIN player_profile_versions AS accepted
        ON accepted.id = player.current_profile_version_id
       AND accepted.source_contract_state = 'accepted'
    LEFT JOIN LATERAL (
        SELECT name, player_id FROM player_profile_versions
        WHERE accepted.id IS NULL AND normalized_tag = player.normalized_tag
        ORDER BY observed_at DESC, id DESC LIMIT 1
    ) AS latest ON latest.player_id = player.id
"""




def group_player(
    connection: Any, row: Any, now: datetime, lookup: dict[str, Any] | None = None
) -> dict[str, Any]:
    """``row`` as an answer. ``lookup`` is the player's when already read."""
    tag, active, name, trophies, season_id, frozen_trophies, day_battles = row
    pending = trophies is not None and awaits_season_reset(
        None if season_id is None else text_value(season_id),
        int(trophies),
        frozen_trophies,
        day_battles,
        now,
    )
    return {
        "tag": text_value(tag),
        "name": None if name is None else text_value(name),
        "trophies": None if trophies is None or pending else int(trophies),
        "season_reset_pending": pending,
        "state": "tracking"
        if active
        else (lookup or api_player_lookup.read_lookup(connection, text_value(tag)))["state"],
    }


def linked_players(
    connection: Any, account_id: int, limit: int | None = PUBLIC_PLAYER_LIMIT
) -> list[tuple[int, str, str | None, str | None, str | None]]:
    """Each verified player's id, tag, and newest saved name, clan and league,
    the first `limit` by tag, or all of them when it is None."""
    rows = connection.execute(
        f"""
        SELECT {PLAYER_ROW_COLUMNS}
        FROM verified_player_links AS link
        JOIN players AS player ON player.id = link.player_id
        {NEWEST_PROFILE_JOIN}
        WHERE link.account_id = %s
        ORDER BY player.normalized_tag
        LIMIT %s
        """,
        (account_id, limit),
    ).fetchall()
    return [player_row(row) for row in rows]


def verified_players(
    connection: Any, account_id: int, limit: int | None = 500
) -> list[dict[str, Any]]:
    return [
        {"tag": tag, "name": name}
        for _id, tag, name, _clan, _league in linked_players(connection, account_id, limit)
    ]



def verified_player_owner(connection: Any, normalized_tag: str) -> Any:
    """Lock the verified link against transfer until the caller commits."""
    return connection.execute(
        """
        SELECT link.player_id, link.account_id
        FROM verified_player_links AS link
        JOIN players AS player ON player.id = link.player_id
        WHERE player.normalized_tag = %s
        FOR SHARE OF link
        """,
        (normalized_tag,),
    ).fetchone()
