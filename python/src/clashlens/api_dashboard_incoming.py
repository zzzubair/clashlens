"""Tomorrow's incoming armies: which army types hit players near a player's
projected place on the newest counted Legend day.

A player's target rank is the projected place the website's Legend day card
shows, sent with the request so both cards name one place; else their live
leaderboard rank, else their place on that day's Daily board. Around that rank
we take a local band (plus or minus 100 places inside the Top 200, plus or
minus 200 places from rank 201 on) and smooth those counts with 40
pseudo-defenses of the league-wide army share for that same day so narrow
windows stay steady while real rank-band differences show through.

On a Season's last Legend day every place counts instead, with no target
rank, because everyone starts the next day on 5,000. For Day 1 of the Seasons
of 30 November and 28 December 2026 a player's old band foretold the armies
worse than the league-wide share did, in each of the four rank groups compared.

That day's defense counts by place are shared by every request through
SharedCopy, refreshed at most once every 10 minutes. On 29 December 2026
production's 93,000 defenses of a day took about a second to read.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Any, NamedTuple

from . import api_leaderboard, army_types
from .api_db import ApiDatabase
from .api_player_presentation import calendar_payload
from .domain import RANKED_DAY_DURATION, SEASON_DAY_COUNT, ranked_day_for
from .shared_copy import CopyBusy, SharedCopy

TOP_WINDOW_CUTOFF = 200
TOP_HALF_WINDOW = 100
MAIN_HALF_WINDOW = 200
SMOOTHING_DEFENSES = 40.0
MAX_ROWS = 5
LOOKBACK_DAYS = 7
REFRESH_SECONDS = 600
_UNNAMED = frozenset({army_types.OTHER, army_types.UNREADABLE})

_LATEST_COUNTED_BOARD_SQL = f"""
SELECT (publication.boundary_at - interval '1 day') AS day_start,
       publication.id,
       publication.season_day_number
FROM ({api_leaderboard._frozen_publications()}) AS publication
JOIN army_analytics_completed_days AS day
  ON day.ranked_day_start = publication.boundary_at - interval '1 day'
JOIN army_type_defense_counted_days AS counted
  ON counted.ranked_day_start = day.ranked_day_start
 AND counted.fact_input_hash = day.fact_input_hash
WHERE publication.source = 'v2'
  AND publication.boundary_at <= %s
  AND publication.boundary_at > %s
ORDER BY publication.boundary_at DESC, publication.version DESC,
         publication.generation DESC, publication.id DESC
LIMIT 1
"""

_DEFENSES_SQL = """
SELECT counts.population_player_id,
       COALESCE(label.type_id, %(other)s)::integer,
       SUM(counts.defenses)::integer
FROM army_package_defense_day_counts AS counts
LEFT JOIN army_package_types AS label
  ON label.exact_army_id = counts.exact_army_id
WHERE counts.ranked_day_start = %(day_start)s
GROUP BY 1, 2
"""

_BOARD_RANKS_SQL = """
SELECT player_id, position::integer
FROM leaderboard_snapshot_entries
WHERE snapshot_id = %s
"""


class _IncomingSnapshot(NamedTuple):
    day_start: datetime
    day_number: int
    total_players: int
    positions: list[int]
    counts_by_pos: list[Counter[int]]
    league_counts: Counter[int]
    player_ranks: dict[int, int]


class IncomingArmies(SharedCopy[_IncomingSnapshot | None]):
    """The newest counted Legend day's defense army mix by board rank, None
    without one or while the worker still labels the saved armies."""

    def __init__(self, **options: Any) -> None:
        super().__init__(
            _read_incoming,
            key=lambda now: ranked_day_for(now).start,
            seconds=REFRESH_SECONDS,
            longest=RANKED_DAY_DURATION.total_seconds(),
            name="dashboard_incoming_armies",
            first_wait=2,
            **options,
        )


def _read_incoming(database: ApiDatabase, now: datetime) -> _IncomingSnapshot | None:
    today = ranked_day_for(now).start
    with database.pool.connection() as connection, connection.transaction():
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        if not army_types.rules_ready(connection):
            return None
        board = connection.execute(
            _LATEST_COUNTED_BOARD_SQL,
            (today, today - timedelta(days=LOOKBACK_DAYS)),
        ).fetchone()
        if board is None:
            return None
        day_start, snapshot_id, day_number = board[0], int(board[1]), int(board[2])
        ranks = {
            int(player_id): int(position)
            for player_id, position in connection.execute(
                _BOARD_RANKS_SQL, (snapshot_id,)
            ).fetchall()
        }
        by_position: dict[int, Counter[int]] = {}
        league: Counter[int] = Counter()
        for player_id, type_id, defenses in connection.execute(
            _DEFENSES_SQL, {"day_start": day_start, "other": army_types.OTHER}
        ).fetchall():
            position = ranks.get(int(player_id))
            if position is None:
                continue
            by_position.setdefault(position, Counter())[int(type_id)] += int(defenses)
            league[int(type_id)] += int(defenses)
    if not league:
        return None
    positions = sorted(by_position)
    return _IncomingSnapshot(
        day_start=day_start,
        day_number=day_number,
        total_players=max(ranks.values()),
        positions=positions,
        counts_by_pos=[by_position[position] for position in positions],
        league_counts=league,
        player_ranks=ranks,
    )


def _current_rank(
    database: ApiDatabase,
    live_board: api_leaderboard.LiveBoardCache,
    snapshot: _IncomingSnapshot,
    tag: str,
    player_id: int,
    now: datetime,
) -> tuple[int | None, str | None]:
    """The player's live rank, else their place on the counted day's board."""
    try:
        live = live_board.current(database, now, within=0).positions([tag]).get(tag)
    except CopyBusy:
        live = None
    if live is not None:
        return live, "live"
    reset = snapshot.player_ranks.get(player_id)
    return reset, None if reset is None else "reset"


def _window(rank: int, players: int) -> dict[str, int] | None:
    """The places compared for ``rank`` on a board of ``players``, None when
    the board ends before them."""
    half = TOP_HALF_WINDOW if rank <= TOP_WINDOW_CUTOFF else MAIN_HALF_WINDOW
    first, last = max(1, rank - half), min(players, rank + half)
    return {"min": first, "max": last} if first <= last else None


def _forecast(
    snapshot: _IncomingSnapshot, window: dict[str, int] | None
) -> tuple[int, list[dict[str, Any]]]:
    """The window's defenses, and its most likely named army types; with no
    defenses there, the shares are the league's."""
    local: Counter[int] = Counter()
    if window is not None:
        first = bisect_left(snapshot.positions, window["min"])
        last = bisect_right(snapshot.positions, window["max"])
        for counts in snapshot.counts_by_pos[first:last]:
            local.update(counts)
    defenses, league_defenses = local.total(), snapshot.league_counts.total()

    rows = []
    for type_id, league_count in snapshot.league_counts.items():
        if type_id in _UNNAMED:
            continue
        league_share = league_count / league_defenses
        share = (local[type_id] + SMOOTHING_DEFENSES * league_share) / (
            defenses + SMOOTHING_DEFENSES
        )
        rows.append((-share, type_id, league_share))
    return defenses, [
        {
            "type_id": type_id,
            "name": army_types.TYPE_NAMES.get(type_id, f"Type {type_id}"),
            "share_percent": round(-100 * negative_share),
            "league_percent": round(100 * league_share),
            "defenses": local[type_id],
        }
        for negative_share, type_id, league_share in sorted(rows)[:MAX_ROWS]
        if round(-100 * negative_share) > 0
    ]


def incoming_payload(
    incoming: IncomingArmies,
    live_board: api_leaderboard.LiveBoardCache,
    database: ApiDatabase,
    tag: str,
    *,
    projected_rank: int | None,
    now: datetime,
) -> dict[str, Any] | None:
    """One player's predicted incoming army mix for tomorrow, or None for an
    unknown player tag. No rows without a counted day, or without a place on
    any day but a Season's last."""
    with database.pool.connection() as connection:
        row = connection.execute(
            "SELECT id FROM players WHERE normalized_tag = %s", (tag,)
        ).fetchone()
    if row is None:
        return None
    base: dict[str, Any] = {
        "tag": tag,
        "calendar": calendar_payload(now),
        "target_rank": None,
        "rank_source": None,
        "window": None,
        "day_start": None,
        "day_number": None,
        "window_defenses": 0,
        "rows": [],
    }
    snapshot = incoming.current(database, now)
    if snapshot is None:
        return base
    target_rank, rank_source = None, None
    window: dict[str, int] | None
    if ranked_day_for(now).day_number == SEASON_DAY_COUNT:
        window = {"min": 1, "max": snapshot.total_players}
    else:
        target_rank, rank_source = projected_rank, "projected"
        if target_rank is None:
            target_rank, rank_source = _current_rank(
                database, live_board, snapshot, tag, int(row[0]), now
            )
        if target_rank is None:
            return base
        window = _window(target_rank, snapshot.total_players)
    window_defenses, rows = _forecast(snapshot, window)
    return {
        **base,
        "target_rank": target_rank,
        "rank_source": rank_source,
        "window": window,
        "day_start": snapshot.day_start.astimezone(UTC).isoformat(),
        "day_number": snapshot.day_number,
        "window_defenses": window_defenses,
        "rows": rows,
    }
