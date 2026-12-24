"""The player page's reads as one answer, on one connection."""

from __future__ import annotations

from datetime import datetime
from time import monotonic
from typing import Any

from psycopg import errors

from . import api_player_lookup, api_players, clashking
from .season_history import official_history_rows, page_history_rows

VIEW_SECONDS = 4.0
PAST_SEASONS_SECONDS = 2.0


def read_player_view(
    connection: Any,
    normalized_tag: str,
    *,
    now: datetime,
    freshness_seconds: int,
    battle_details: bool,
) -> dict[str, Any]:
    """What the player's page, lookup, Seasons and past Seasons each answer on
    their own, or None where they answer 404: a player with no page, or one
    never heard of. ``connection`` holds one read-only snapshot. The page does
    not need the past Seasons, so they are read last and left out as None once
    they take ``PAST_SEASONS_SECONDS`` or the whole view ``VIEW_SECONDS``: the
    website waits 5 seconds for the answer."""
    started = monotonic()
    official = official_history_rows(connection, normalized_tag)
    page, lookup = api_players.read_page_with_lookup(
        connection,
        normalized_tag,
        now=now,
        freshness_seconds=freshness_seconds,
        battle_details=battle_details,
        official=official,
    ) or (None, None)
    history = page_history_rows(connection, normalized_tag, official=official)
    view = {
        "kind": "player-view",
        "tag": normalized_tag,
        "player": page,
        "lookup": api_player_lookup.read_lookup(
            connection, normalized_tag, now, page=lookup
        ),
        "seasons": {
            "tag": normalized_tag,
            "seasons": api_players.read_player_seasons(connection, normalized_tag, history),
        },
        "past_seasons": None,
    }
    left = min(PAST_SEASONS_SECONDS, VIEW_SECONDS - (monotonic() - started))
    if left < 0.001:
        return view
    try:
        connection.execute(f"SET LOCAL statement_timeout = {int(left * 1000)}")
        view["past_seasons"] = clashking.read_past_seasons(
            connection, normalized_tag, now=now, history=history
        )
    except errors.QueryCanceled:
        connection.rollback()
    return view
