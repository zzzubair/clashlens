"""Tomorrow's incoming armies: which army types hit players near a player's
projected Reset rank on the newest counted Legend day.

A player's target rank comes from their live projected place when available,
else their live leaderboard rank, else their place on the newest Daily board.
Around that rank we take a local band (plus or minus 100 places inside the
Top 200, plus or minus 200 places from rank 201 on) and smooth those counts
with 40 pseudo-defenses of the league-wide army share for that same day so
narrow windows stay steady while real rank-band differences show through.

The newest finished Legend day's rank-indexed defense counts are shared by
every request through SharedCopy, refreshed at most once an hour.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any, NamedTuple

from . import api_dashboard, api_leaderboard, army_types
from .api_db import ApiDatabase
from .api_player_presentation import calendar_payload
from .db_rows import text_value
from .domain import RANKED_DAY_DURATION, ranked_day_for
from .shared_copy import CopyBusy, SharedCopy

TOP_WINDOW_CUTOFF = 200
TOP_HALF_WINDOW = 100
MAIN_HALF_WINDOW = 200
SMOOTHING_DEFENSES = 40.0
MAX_ROWS = 5
LOOKBACK_DAYS = 7
REFRESH_SECONDS = 3600
_UNNAMED = frozenset({army_types.OTHER, army_types.UNREADABLE})

_LATEST_COUNTED_BOARD_SQL = f"""
SELECT (publication.boundary_at - interval '1 day') AS day_start,
       publication.id,
       publication.season_day_number
FROM ({api_leaderboard._frozen_publications()}) AS publication
JOIN army_type_defense_counted_days AS counted
  ON counted.ranked_day_start = publication.boundary_at - interval '1 day'
WHERE publication.source = 'v2'
  AND publication.boundary_at <= %s
  AND publication.boundary_at > %s
ORDER BY publication.boundary_at DESC, publication.version DESC,
         publication.generation DESC, publication.id DESC
LIMIT 1
"""

_RANK_DEFENSES_SQL = """
SELECT entry.position::integer,
       entry.player_id,
       COALESCE(label.type_id, %(other)s)::integer,
       SUM(counts.defenses)::integer
FROM leaderboard_snapshot_entries AS entry
JOIN army_package_defense_day_counts AS counts
  ON counts.ranked_day_start = %(day_start)s
 AND counts.population_player_id = entry.player_id
LEFT JOIN army_package_types AS label
  ON label.exact_army_id = counts.exact_army_id
WHERE entry.snapshot_id = %(snapshot_id)s
GROUP BY entry.position, entry.player_id, COALESCE(label.type_id, %(other)s)
ORDER BY entry.position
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
    counts_by_pos: list[dict[int, int]]
    league_counts: dict[int, int]
    league_total: int
    player_ranks: dict[int, int]


class IncomingArmies(SharedCopy[_IncomingSnapshot | None]):
    """The newest counted Legend day's defense army mix by board rank,
    shared across dashboard requests and refreshed at most once an hour."""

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
        board = connection.execute(
            _LATEST_COUNTED_BOARD_SQL,
            (today, today - timedelta(days=LOOKBACK_DAYS)),
        ).fetchone()
        if board is None:
            return None
        day_start, snapshot_id, day_number = board[0], int(board[1]), int(board[2])
        player_ranks = {
            int(pid): int(pos)
            for pid, pos in connection.execute(
                _BOARD_RANKS_SQL, (snapshot_id,)
            ).fetchall()
        }
        if not player_ranks:
            return None
        total_players = max(player_ranks.values())
        per_pos: dict[int, dict[int, int]] = defaultdict(dict)
        league_counts: dict[int, int] = defaultdict(int)
        league_total = 0
        for pos, _pid, type_id, count in connection.execute(
            _RANK_DEFENSES_SQL,
            {"day_start": day_start, "snapshot_id": snapshot_id, "other": army_types.OTHER},
        ).fetchall():
            p_int = int(pos)
            t_int = int(type_id)
            c_int = int(count)
            per_pos[p_int][t_int] = per_pos[p_int].get(t_int, 0) + c_int
            league_counts[t_int] += c_int
            league_total += c_int
        if league_total <= 0:
            return None
        positions = sorted(per_pos)
        counts_by_pos = [per_pos[pos] for pos in positions]
    return _IncomingSnapshot(
        day_start=day_start,
        day_number=day_number,
        total_players=total_players,
        positions=positions,
        counts_by_pos=counts_by_pos,
        league_counts=dict(league_counts),
        league_total=league_total,
        player_ranks=player_ranks,
    )


def _resolve_target_rank(
    database: ApiDatabase,
    board_cache: api_dashboard.DashboardBoard,
    live_board: api_leaderboard.LiveBoardCache,
    snapshot: _IncomingSnapshot,
    tag: str,
    player_id: int,
    now: datetime,
) -> tuple[int | None, str | None]:
    board = board_cache.current(database, now, wait=0)
    if board is not None and tag in board.ends:
        projection = board_cache.projection(now, tag, wait=0)
        projected = api_dashboard.projected_rank(board, projection, tag)
        if projected is not None:
            return projected, "projected"
    try:
        rows = live_board.current(database, now, wait=0).rows
        for index, row in enumerate(rows, start=1):
            if text_value(row[0]) == tag:
                return index, "live"
    except Exception:  # noqa: BLE001 - fall back to latest frozen board rank
        reset_rank = snapshot.player_ranks.get(player_id)
        return (None, None) if reset_rank is None else (reset_rank, "reset")
    reset_rank = snapshot.player_ranks.get(player_id)
    if reset_rank is not None:
        return reset_rank, "reset"
    return None, None


def _forecast_for_rank(
    snapshot: _IncomingSnapshot, target_rank: int
) -> tuple[dict[str, int], int, list[dict[str, Any]]]:
    clamped = min(snapshot.total_players, max(1, target_rank))
    half = TOP_HALF_WINDOW if clamped <= TOP_WINDOW_CUTOFF else MAIN_HALF_WINDOW
    rank_min = max(1, clamped - half)
    rank_max = min(snapshot.total_players, clamped + half)
    lo = bisect_left(snapshot.positions, rank_min)
    hi = bisect_right(snapshot.positions, rank_max)

    local_counts: dict[int, int] = defaultdict(int)
    window_total = 0
    for idx in range(lo, hi):
        for type_id, count in snapshot.counts_by_pos[idx].items():
            local_counts[type_id] += count
            window_total += count

    denom = float(window_total) + SMOOTHING_DEFENSES
    scored: list[tuple[float, int, int, int]] = []
    for type_id, league_count in snapshot.league_counts.items():
        if type_id in _UNNAMED:
            continue
        local_count = local_counts.get(type_id, 0)
        league_share = league_count / snapshot.league_total
        smoothed = (local_count + SMOOTHING_DEFENSES * league_share) / denom
        scored.append((smoothed, local_count, round(100.0 * league_share), type_id))

    scored.sort(key=lambda item: (-item[0], -item[1], item[3]))
    rows = [
        {
            "type_id": type_id,
            "name": army_types.TYPE_NAMES.get(type_id, f"Type {type_id}"),
            "share_percent": round(100.0 * smoothed),
            "league_percent": league_pct,
            "defenses": local_count,
        }
        for smoothed, local_count, league_pct, type_id in scored[:MAX_ROWS]
        if round(100.0 * smoothed) > 0
    ]
    return {"min": rank_min, "max": rank_max}, window_total, rows


def incoming_payload(
    incoming: IncomingArmies,
    board_cache: api_dashboard.DashboardBoard,
    live_board: api_leaderboard.LiveBoardCache,
    database: ApiDatabase,
    tag: str,
    *,
    now: datetime,
) -> dict[str, Any] | None:
    """One player's predicted incoming army mix for tomorrow, or None for an
    unknown player tag."""
    with database.pool.connection() as connection:
        row = connection.execute(
            "SELECT id FROM players WHERE normalized_tag = %s", (tag,)
        ).fetchone()
    if row is None:
        return None
    player_id = int(row[0])
    try:
        snapshot = incoming.current(database, now)
    except CopyBusy:
        snapshot = None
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
    if snapshot is None:
        return base
    target_rank, rank_source = _resolve_target_rank(
        database, board_cache, live_board, snapshot, tag, player_id, now
    )
    if target_rank is None:
        return base
    window, window_total, rows = _forecast_for_rank(snapshot, target_rank)
    return {
        **base,
        "target_rank": target_rank,
        "rank_source": rank_source,
        "window": window,
        "day_start": snapshot.day_start.astimezone(UTC).isoformat(),
        "day_number": snapshot.day_number,
        "window_defenses": window_total,
        "rows": rows,
    }
