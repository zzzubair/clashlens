"""Validated official past-Season results shared by player-history readers."""

from __future__ import annotations

from datetime import UTC
from typing import Any

from . import season_lists
from .db_rows import text_value
from .domain import SEASON_DURATION, DomainRuleError, validate_legend_season_start

_LEGEND_I_TIER_ID = 105000036


def official_history_rows(
    connection: Any,
    normalized_tag: str,
    *,
    season_id: str | None = None,
) -> list[dict[str, Any]]:
    filters = ["player.normalized_tag = %s", "history.league_tier_id = %s"]
    parameters: list[Any] = [normalized_tag, _LEGEND_I_TIER_ID]
    if season_id is not None:
        if not (season_id.isascii() and season_id.isdigit()):
            return []
        filters.append("history.league_season_id = %s")
        parameters.append(
            str(int(season_id) + int(SEASON_DURATION.total_seconds()))
        )
    rows = connection.execute(
        f"""
        SELECT history.league_season_id, history.observed_at,
               history.league_trophies, history.placement
        FROM player_league_history_entries AS history
        JOIN players AS player ON player.id = history.player_id
        WHERE {" AND ".join(filters)}
        ORDER BY history.league_season_id DESC
        """,
        parameters,
    ).fetchall()
    return _valid_rows(rows)


def official_history_by_tag(
    connection: Any, normalized_tags: list[str]
) -> dict[str, list[dict[str, Any]]]:
    """``official_history_rows`` of several players, in one read."""
    rows: dict[str, list[Any]] = {}
    for tag, *row in connection.execute(
        """
        SELECT player.normalized_tag, history.league_season_id, history.observed_at,
               history.league_trophies, history.placement
        FROM player_league_history_entries AS history
        JOIN players AS player ON player.id = history.player_id
        WHERE player.normalized_tag = ANY(%s) AND history.league_tier_id = %s
        ORDER BY history.league_season_id DESC
        """,
        (normalized_tags, _LEGEND_I_TIER_ID),
    ).fetchall():
        rows.setdefault(text_value(tag), []).append(row)
    return {tag: _valid_rows(found) for tag, found in rows.items()}


def _valid_rows(rows: list[Any]) -> list[dict[str, Any]]:
    valid = []
    for row in rows:
        observed_at = row[1].astimezone(UTC)
        # League history names a Season by the Reset that ended it, which is
        # the next Season's start: the row for 5 Oct 2026 05:00 holds the
        # results of the Season that started 7 Sep 2026.
        try:
            season_end = validate_legend_season_start(
                row[0].decode("utf-8") if isinstance(row[0], bytes) else row[0],
                observed_at=observed_at,
            )
        except DomainRuleError:
            continue
        season_start = season_end - SEASON_DURATION
        trophies = None if row[2] is None else int(row[2])
        placement = None if row[3] is None else int(row[3])
        valid.append(
            {
                "official_season_id": str(int(season_start.timestamp())),
                "observed_at": observed_at,
                "season_start": season_start,
                "season_end": season_end,
                "eod_trophies": trophies
                if trophies is not None and trophies >= 0
                else None,
                "final_placement": (
                    placement if placement is not None and placement >= 1 else None
                ),
            }
        )
    return valid


def page_history_rows(
    connection: Any,
    normalized_tag: str,
    *,
    season_id: str | None = None,
    official: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Only player pages can fill gaps from a list. Never use it as a Season anchor.

    The sweep still decides conflicts. A list includes players we don't track,
    so it must not by itself make an unknown player's history addressable.
    ``official`` is the swept history when the caller has read it already.
    """
    rows = [dict(row) for row in official] if official is not None else (
        official_history_rows(connection, normalized_tag, season_id=season_id)
    )
    if not season_lists.enabled():
        return rows
    swept = {row["official_season_id"]: row for row in rows}
    finishes = connection.execute(
        """
        SELECT finish.season_end, page.completed_at, finish.trophies, finish.placement
        FROM season_list_finishes AS finish
        JOIN players AS player USING (normalized_tag)
        JOIN season_list_pages AS page USING (season_end, page_number)
        WHERE finish.normalized_tag = %s
        """,
        (normalized_tag,),
    )
    for end, observed, trophies, placement in finishes:
        end = end.astimezone(UTC)
        start = end - SEASON_DURATION
        identifier = str(int(start.timestamp()))
        if season_id is not None and identifier != season_id:
            continue
        if identifier in swept:
            row = swept[identifier]
            if row["eod_trophies"] in (None, trophies) and row["final_placement"] in (None, placement):
                row["eod_trophies"] = trophies
                row["final_placement"] = placement
            continue
        rows.append({
            "official_season_id": identifier,
            "observed_at": observed.astimezone(UTC),
            "season_start": start,
            "season_end": end,
            "eod_trophies": trophies,
            "final_placement": placement,
        })
    return rows
