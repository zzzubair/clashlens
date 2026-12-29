"""The game's own final standings of each finished Season, exactly as published.

Nothing here is worked out from Clash Lens's own days or boards. While the
Season list switch is off, no Season counts as published.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from . import season_lists
from .api_db import ApiDatabase
from .api_players import linked_players
from .domain import SEASON_DURATION, ranked_day_for


def _identifier(end: datetime) -> str:
    return str(int((end - SEASON_DURATION).timestamp()))


def _finished_ends(now: datetime) -> list[datetime]:
    """Every finished Season the lists can cover, newest first."""
    latest = ranked_day_for(now).season_start
    count = (latest - season_lists.FIRST_END) // SEASON_DURATION + 1
    return [latest - offset * SEASON_DURATION for offset in range(count)]


def _published_ends(connection: Any) -> set[datetime]:
    if not season_lists.enabled():
        return set()
    return {
        row[0].astimezone(UTC)
        for row in connection.execute(
            "SELECT season_end FROM season_list_pages WHERE page_number = 1"
        )
    }


def _season(end: datetime, published: set[datetime]) -> dict[str, Any]:
    return {
        "official_season_id": _identifier(end),
        "season_start": (end - SEASON_DURATION).isoformat(),
        "season_end": end.isoformat(),
        "published": end in published,
    }


def _search(connection: Any, end: datetime, query: str) -> dict[str, Any]:
    """Finishers anywhere in the Season's list whose name contains the query,
    or whose tag it is. Exact names come first: a short name sits inside
    hundreds of longer ones, and only 20 are shown."""
    query = query.strip()
    escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    rows = connection.execute(
        """
        SELECT placement, normalized_tag, name, trophies FROM season_list_finishes
        WHERE season_end = %(end)s
          AND (name ILIKE %(pattern)s ESCAPE '\\' OR normalized_tag = %(tag)s)
        ORDER BY normalized_tag = %(tag)s DESC,
                 lower(name) = lower(%(query)s) DESC, placement
        LIMIT 21
        """,
        {
            "end": end, "query": query, "pattern": f"%{escaped}%",
            "tag": "#" + query.removeprefix("#").upper(),
        },
    ).fetchall()
    return {
        "has_more": len(rows) > 20,
        "results": [
            {"rank": rank, "tag": tag, "name": name, "trophies": trophies}
            for rank, tag, name, trophies in rows[:20]
        ],
    }


def get_season_finals(
    database: ApiDatabase, *, season_id: str | None, page: int, page_size: int,
    now: datetime, query: str | None = None,
) -> dict[str, Any] | None:
    """One page of a finished Season's final standings, or None when that
    Season has not finished, the lists cannot cover it, or it has no such page.

    A page is a range of ranks, not a count of rows: the game skips some ranks
    (705 of 169,717 in April 2026), and a rank must always sit on its own page.

    `has_page` says Clash Lens already has a profile of the player. Opening any
    other player's page looks them up in the game and can start tracking them,
    which following a list of 169,012 finishers must never do.
    """
    ends = _finished_ends(now)
    with database.pool.connection() as connection:
        published = _published_ends(connection)
        newest = next((end for end in ends if end in published), None)
        selected = newest
        if season_id is not None:
            selected = next((end for end in ends if _identifier(end) == season_id), None)
            if selected is None:
                return None
        last_rank, rows, search = 0, [], None
        if selected in published:
            if query is not None:
                search = _search(connection, selected, query)
            last_rank = connection.execute(
                "SELECT max(placement) FROM season_list_finishes WHERE season_end = %s",
                (selected,),
            ).fetchone()[0]
            first = (page - 1) * page_size + 1
            rows = connection.execute(
                """
                SELECT finish.placement, finish.normalized_tag, finish.name, finish.trophies,
                       player.current_profile_version_id IS NOT NULL
                FROM season_list_finishes AS finish
                LEFT JOIN players AS player USING (normalized_tag)
                WHERE finish.season_end = %s AND finish.placement BETWEEN %s AND %s
                ORDER BY finish.placement
                """,
                (selected, first, first + page_size - 1),
            ).fetchall()
    page_count = max(1, (last_rank + page_size - 1) // page_size)
    if page > page_count:
        return None
    return {
        "seasons": [
            _season(end, published) for end in ends if newest is not None and end <= newest
        ],
        "season": None if selected is None else _season(selected, published),
        "last_rank": last_rank,
        "page": page,
        "page_size": page_size,
        "page_count": page_count,
        "entries": [
            {"rank": rank, "tag": tag, "name": name, "trophies": trophies, "has_page": has_page}
            for rank, tag, name, trophies, has_page in rows
        ],
        "search": search,
    }


def get_account_finals(
    database: ApiDatabase, account_id: int, season_id: str, *, now: datetime
) -> dict[str, Any] | None:
    """The account's own linked players in one Season's list, matched by tag.

    A player with no rank is absent from a list that was published. When the
    list itself is missing, `players` is None: nothing is known about anyone.
    """
    end = next((end for end in _finished_ends(now) if _identifier(end) == season_id), None)
    if end is None:
        return None
    with database.pool.connection() as connection:
        players = None
        if end in _published_ends(connection):
            linked = linked_players(connection, account_id, None)
            finishes = {
                tag: (rank, trophies)
                for tag, rank, trophies in connection.execute(
                    """
                    SELECT normalized_tag, placement, trophies FROM season_list_finishes
                    WHERE season_end = %s AND normalized_tag = ANY(%s)
                    """,
                    (end, [tag for _id, tag, *_ in linked]),
                )
            }
            players = [
                {"tag": tag, "name": name, "rank": rank, "trophies": trophies}
                for _id, tag, name, *_ in linked
                for rank, trophies in [finishes.get(tag, (None, None))]
            ]
            players.sort(key=lambda player: (player["rank"] is None, player["rank"] or 0))
    return {"official_season_id": season_id, "players": players}
