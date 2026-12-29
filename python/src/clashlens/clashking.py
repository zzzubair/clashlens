"""Read saved ClashKing finishes for the player page, never for daily totals.

The original labels, unlike some stored IDs, identify the correct Season.
ClashKing's permission to show these results requires a link with credit.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from . import season_lists
from .domain import SEASON_DURATION, DomainRuleError, validate_legend_season_start
from .season_history import page_history_rows

# ClashKing's v2 label is a week before the Season END. Confirmed against
# official history for three players on 2026-10-05. Dated copies name that
# same end; YYYY-MM rows retain the old calendar-month season labels.
_V2_LABEL = re.compile(r"v2-(\d{4}-\d{2}-\d{2})T05:00:00Z")
_DATED_LABEL = re.compile(r"\d{4}-\d{2}-\d{2}")
_MONTH_LABEL = re.compile(r"(\d{4})-(\d{2})")
_V2_OFFSET = timedelta(days=7)
_LEGEND_TIER_IDS = frozenset({105000034, 105000035, 105000036})
# ClashKing repeats the last calendar-month result as the first 28-day Season.
_LAST_MONTH_SEASON = "2025-09"
_FIRST_SEASON_ID = str(
    int((datetime(2025, 10, 6, 5, tzinfo=UTC) - SEASON_DURATION).timestamp())
)
_FIRST_SHOWN = datetime(2025, 1, 1, tzinfo=UTC)


@dataclass(frozen=True, slots=True)
class SeasonFinish:
    season_id: str
    season_start: datetime | None
    source_season: str
    trophies: int | None
    global_rank: int | None

    @property
    def season_end(self) -> datetime | None:
        if self.season_start is None:
            return None
        return self.season_start + SEASON_DURATION


def parse_season_finishes(items: list[Any], *, now: datetime) -> list[SeasonFinish]:
    """Prefer v2 over dated copies and omit the repeated September 2025 result."""
    chosen: dict[str, tuple[bool, SeasonFinish]] = {}
    for item in items:
        try:
            mapped = _map_row(item, now=now)
        except (OverflowError, ValueError):
            mapped = None  # a date outside what Python can hold
        if mapped is None:
            continue
        from_v2, finish = mapped
        existing = chosen.get(finish.season_id)
        if existing is None or (from_v2 and not existing[0]):
            chosen[finish.season_id] = (from_v2, finish)
    last_month = chosen.get(_LAST_MONTH_SEASON)
    first_season = chosen.get(_FIRST_SEASON_ID)
    if (
        last_month is not None
        and first_season is not None
        and (last_month[1].trophies, last_month[1].global_rank)
        == (first_season[1].trophies, first_season[1].global_rank)
    ):
        del chosen[_FIRST_SEASON_ID]
    return sorted(
        (finish for _, finish in chosen.values()), key=_sort_key, reverse=True
    )


def _map_row(item: Any, *, now: datetime) -> tuple[bool, SeasonFinish] | None:
    if not isinstance(item, dict):
        return None
    label = item.get("season")
    trophies = item.get("trophies")
    rank = item.get("rank")
    tier = item.get("leagueTier")
    if not isinstance(label, str) or not _is_int(trophies) or trophies < 0:
        return None
    if (
        isinstance(tier, dict)
        and tier.get("id") not in _LEGEND_TIER_IDS
        and not str(tier.get("name", "")).startswith("Legend League")
    ):
        return None
    global_rank = rank if _is_int(rank) and rank >= 1 else None
    if match := _MONTH_LABEL.fullmatch(label):
        year, month = int(match[1]), int(match[2])
        if not 1 <= month <= 12 or datetime(year, month, 1, tzinfo=UTC) > now:
            return None
        return False, SeasonFinish(label, None, label, trophies, global_rank)
    v2 = _V2_LABEL.fullmatch(label)
    if v2 is None and not _DATED_LABEL.fullmatch(label):
        return None
    end = _reset_on(label if v2 is None else v2[1])
    if end is not None and v2 is not None:
        end += _V2_OFFSET
    if end is None or end > now:
        return None
    start = end - SEASON_DURATION
    season_id = str(int(start.timestamp()))
    try:
        validate_legend_season_start(season_id, observed_at=now)
    except DomainRuleError:
        return None
    return v2 is not None, SeasonFinish(season_id, start, label, trophies, global_rank)


def _reset_on(day: str) -> datetime | None:
    try:
        return datetime.strptime(day, "%Y-%m-%d").replace(hour=5, tzinfo=UTC)
    except ValueError:
        return None


def _is_int(value: Any) -> bool:
    # Also fits the database's integer columns.
    return isinstance(value, int) and not isinstance(value, bool) and value < 2**31


def _sort_key(finish: SeasonFinish) -> datetime:
    if finish.season_end is not None:
        return finish.season_end
    year, month = finish.season_id.split("-")
    return datetime(int(year), int(month), 1, tzinfo=UTC)


def get_past_seasons(
    database: Any, normalized_tag: str, *, now: datetime
) -> dict[str, Any] | None:
    with database.pool.connection() as connection:
        return read_past_seasons(connection, normalized_tag, now=now)


def read_past_seasons(
    connection: Any,
    normalized_tag: str,
    *,
    now: datetime,
    history: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """``history`` is the player's ``page_history_rows`` when already read."""
    rows = connection.execute(
        """
        SELECT fetches.fetched_at, finish.source_season, finish.trophies,
               finish.global_rank
        FROM players AS player
        LEFT JOIN clashking_history_fetches AS fetches
            ON fetches.player_id = player.id
        LEFT JOIN clashking_season_finishes AS finish
            ON finish.player_id = player.id
        WHERE player.normalized_tag = %s
        """,
        (normalized_tag,),
    ).fetchall()
    if not rows:
        return None
    fetched_at = rows[0][0]
    if history is None:
        history = page_history_rows(connection, normalized_tag)
    finishes = parse_season_finishes(
        [
            {"season": label, "trophies": trophies, "rank": rank}
            for _, label, trophies, rank in rows
            if label is not None
        ],
        now=now,
    )
    show_source = season_lists.enabled()
    by_season = {finish.season_id: finish for finish in finishes}
    for row in history:
        if row["season_end"] <= now:
            by_season[row["official_season_id"]] = SeasonFinish(
                row["official_season_id"],
                row["season_start"],
                "",
                row["eod_trophies"],
                row["final_placement"],
            )
    finishes = sorted(by_season.values(), key=_sort_key, reverse=True)
    finishes = [finish for finish in finishes if _sort_key(finish) >= _FIRST_SHOWN]
    return {
        "tag": normalized_tag,
        "fetched_at": fetched_at,
        "seasons": [
            {
                "season_id": finish.season_id,
                "season_start": finish.season_start,
                "season_end": finish.season_end,
                "trophies": finish.trophies,
                "global_rank": finish.global_rank,
                **({"source": "clashking" if finish.source_season else "game"} if show_source else {}),
            }
            for finish in finishes
        ],
    }
