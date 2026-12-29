"""The player page's four answers at one instant, including across Reset."""

from __future__ import annotations

from datetime import datetime
from time import monotonic
from typing import Any

from psycopg.errors import LockNotAvailable, QueryCanceled

from . import api_player_lookup, api_players, clashking
from .api_db import ApiDatabase
from .season_history import official_history_rows, page_history_rows

VIEW_SECONDS = 4.5
PAST_SEASONS_SECONDS = 2.0


def _remaining(until: float) -> float:
    remaining = until - monotonic()
    if remaining < 0.001:
        raise TimeoutError
    return remaining


def get_player_view(
    database: ApiDatabase,
    normalized_tag: str,
    *,
    arrived: float,
    now: datetime,
    freshness_seconds: int,
    battle_details: bool,
) -> dict[str, Any]:
    """Bound the whole read below the website's five seconds, including time
    queued for a thread and a connection. Leave half a second to cancel the
    optional history statement without losing the rest of the transaction."""
    until = arrived + VIEW_SECONDS
    with database.pool.connection(timeout=_remaining(until)) as connection:
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        connection.execute(
            "SELECT set_config('transaction_timeout', %s, true)",
            (f"{int(_remaining(until) * 1000)}ms",),
        )
        official = official_history_rows(connection, normalized_tag)
        page = api_players.read_player_page(
            connection, normalized_tag, now=now, freshness_seconds=freshness_seconds,
            battle_details=battle_details, official=official,
        )
        history = page_history_rows(connection, normalized_tag, official=official)
        view = {
            "kind": "player-view",
            "tag": normalized_tag,
            "player": page,
            "lookup": api_player_lookup.read_lookup(connection, normalized_tag, now),
            "seasons": {
                "tag": normalized_tag,
                "seasons": api_players.read_player_seasons(connection, normalized_tag, history),
            },
            "past_seasons": None,
        }
        left = min(PAST_SEASONS_SECONDS, until - monotonic() - 0.5)
        if left >= 0.001:
            connection.execute(f"SET LOCAL statement_timeout = {int(left * 1000)}")
            try:
                view["past_seasons"] = clashking.read_past_seasons(
                    connection, normalized_tag, now=now, history=history
                )
            except (QueryCanceled, LockNotAvailable):
                connection.rollback()
        return view
