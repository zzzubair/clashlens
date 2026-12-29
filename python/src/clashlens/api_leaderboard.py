from __future__ import annotations

import time
from bisect import bisect_left
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from threading import Lock
from typing import Any, NamedTuple
from weakref import WeakKeyDictionary

from .analytics import (
    tie_order_sql,
)
from .api_db import ApiDatabase
from .api_player_presentation import (
    calendar_payload,
    heatmap_kind,
    json_array,
    net_so_far,
    player_confidence,
    public_snapshot_confidence,
    shown_total,
)
from .api_player_season_facts import heatmap_day_numbers
from .db_rows import text_value
from .domain import (
    RANKED_DAY_DURATION,
    SEASON_DURATION,
    SEASON_START_TROPHIES,
    ranked_day_for,
)
from .live_board import (
    CURRENT_PROFILE_JOINS,
    UNPLAYED_CANDIDATE_SQL,
    UNPLAYED_SEARCH_SQL,
    season_params,
    unplayed_seen_sql,
)
from .shared_copy import SharedCopy

_LIVE_FRESHNESS_SECONDS = 600
_FOCUS_NEIGHBORS = 5
RECENT_DAYS = 7
_FROZEN_META_CACHE_CAPACITY = 256
_frozen_meta_caches: WeakKeyDictionary[
    ApiDatabase, tuple[Lock, OrderedDict[tuple[str, int], Any]]
] = WeakKeyDictionary()
_frozen_meta_caches_lock = Lock()


def _frozen_meta_cache(
    database: ApiDatabase,
) -> tuple[Lock, OrderedDict[tuple[str, int], Any]]:
    with _frozen_meta_caches_lock:
        entry = _frozen_meta_caches.get(database)
        if entry is None:
            entry = (Lock(), OrderedDict())
            _frozen_meta_caches[database] = entry
        return entry


def _frozen_meta_get(database: ApiDatabase, key: tuple[str, int]) -> Any:
    lock, cache = _frozen_meta_cache(database)
    with lock:
        if key not in cache:
            return None
        cache.move_to_end(key)
        return cache[key]


def _frozen_meta_put(database: ApiDatabase, key: tuple[str, int], value: Any) -> None:
    lock, cache = _frozen_meta_cache(database)
    with lock:
        cache[key] = value
        cache.move_to_end(key)
        while len(cache) > _FROZEN_META_CACHE_CAPACITY:
            cache.popitem(last=False)


def _live_candidates_sql(
    players: str = "players",
    saved: str = "live_unplayed_profiles",
    tallies: str = "live_attack_tallies",
) -> str:
    """Each tracked player the Live board may rank, from ``players``, the
    saved 5,000 profiles ``saved`` and the attack counts ``tallies``: the
    tables, or copies of the rows the board can use."""
    return f"""
SELECT player.normalized_tag, COALESCE(unplayed.name, profile.name) AS name,
       COALESCE(unplayed.trophies, profile.trophies) AS trophies,
       CASE WHEN unplayed.player_id IS NULL
            THEN greatest(player.current_observed_at, player.current_profile_confirmed_at)
            ELSE {unplayed_seen_sql(
                "unplayed.sighted_at", "unplayed.profile_version_id",
                "unplayed.observation_id, unplayed.sighting_observation_id",
            )} END AS observed_at,
       player.eligibility_state,
       CASE WHEN unplayed.player_id IS NULL
            THEN profile.profile_json -> 'clan' ->> 'name'
            ELSE unplayed.clan END AS clan,
       current.season_current OR unplayed.player_id IS NOT NULL AS season_current,
       tally.attacks, tally.destruction
FROM {players} AS player
{CURRENT_PROFILE_JOINS}
-- The same profile as the worker last found it (refresh_live_unplayed), with
-- the parts the board shows: the search above reads about 16 scattered pages
-- per player, 8 s for 1,365 players on 11 October 2026, too slow for every
-- board read. A player whose current profile now ranks them at another total
-- leaves at once; one who starts qualifying, plays or changes profile waits
-- for the next refresh.
LEFT JOIN {saved} AS unplayed
  ON unplayed.player_id = player.id
 AND unplayed.official_season_id = %(season_id)s
 AND {UNPLAYED_CANDIDATE_SQL}
LEFT JOIN {tallies} AS tally
  ON tally.player_id = player.id AND tally.official_season_id = %(season_id)s
WHERE player.active = true
  AND (profile.name IS NOT NULL OR unplayed.name IS NOT NULL)
  -- Still tracked while only unconfirmed profiles prove the drop
  -- (league_days.track), but out of Legend I: on 26 October 2026, 2,047 of
  -- that Reset's 2,079 dropped players stayed on the board at their last
  -- Legend I trophies.
  AND NOT EXISTS (
      SELECT 1 FROM player_league_weeks AS week
      WHERE week.player_id = player.id
        AND week.week_start = %(week_start)s
        AND week.league = 'below_legend_i'
  )
  AND NOT EXISTS (
      SELECT 1 FROM collector_response_state AS checked
      WHERE checked.scope = 'player'
        AND checked.identity_key = player.normalized_tag
        AND checked.endpoint = 'profile'
        AND checked.last_not_found_at IS NOT NULL
        AND (checked.last_success_at IS NULL
             OR checked.last_not_found_at > checked.last_success_at)
  )
"""


_LIVE_CANDIDATES_SQL = _live_candidates_sql()
_LIVE_PLAYERS_SQL = f"""
SELECT * FROM ({_LIVE_CANDIDATES_SQL}) AS candidate WHERE season_current
"""
UNPLAYED_PROFILE_SQL = f"""
SELECT unplayed.id, unplayed.observed_at
FROM players AS player
{CURRENT_PROFILE_JOINS}JOIN LATERAL ({UNPLAYED_SEARCH_SQL}) AS unplayed ON true
WHERE player.normalized_tag = %(tag)s
"""

_LIVE_ORDER_VERSION = "tracked-trophies-attack-destruction-v2"
_LIVE_ORDER_SQL = (
    f"trophies DESC, {tie_order_sql('attacks', 'destruction', 'normalized_tag')}"
)
_LIVE_RANKED_SQL = f"""
SELECT *, row_number() OVER (ORDER BY {_LIVE_ORDER_SQL}) AS position
FROM ({_LIVE_PLAYERS_SQL}) AS live
"""


def search_live_leaderboard(
    database: ApiDatabase,
    query: str,
    *,
    now: datetime,
    cache: LiveBoardCache | None = None,
) -> dict[str, Any]:
    """Filter the ranked board the focused Live Leaderboard page reads."""
    query = query.strip()
    if not query or len(query) > 80:
        raise ValueError("invalid leaderboard search")
    tag = "#" + query.removeprefix("#").upper()
    board = _live_board(database, now, cache)
    exact_idx = board.index_by_tag.get(tag) if query.startswith("#") else None
    if exact_idx is not None:
        row = board.rows[exact_idx]
        return {
            "exact_tag": tag,
            "has_more": False,
            "results": [
                {
                    "tag": text_value(row.normalized_tag),
                    "name": text_value(row.name),
                    "trophies": int(row.trophies),
                    "rank": exact_idx + 1,
                }
            ],
        }
    needle = query.casefold()
    found: list[tuple[int, _LiveEntry]] = []
    for index, (row, folded_name) in enumerate(zip(board.rows, board.search_names), start=1):
        if row.normalized_tag == tag or needle in folded_name:
            found.append((index, row))
            if len(found) > 20:
                break
    return {
        "exact_tag": None,
        "has_more": len(found) > 20,
        "results": [
            {
                "tag": text_value(row.normalized_tag),
                "name": text_value(row.name),
                "trophies": int(row.trophies),
                "rank": rank,
            }
            for rank, row in found[:20]
        ],
    }


def live_positions(connection: Any, tags: list[str], *, now: datetime) -> dict[str, int]:
    """Each tag's Live Leaderboard position; a tag off the board is left out."""
    if not tags:
        return {}
    rows = connection.execute(
        f"""
        SELECT normalized_tag, position FROM ({_LIVE_RANKED_SQL}) AS ranked
        WHERE normalized_tag = ANY(%(tags)s)
        """,
        {"tags": tags, **season_params(now)},
    ).fetchall()
    return {text_value(row[0]): int(row[1]) for row in rows}


def live_freshness_metrics(database: ApiDatabase, *, now: datetime) -> dict[str, Any]:
    """Measure the whole Live Leaderboard, without sorting or fetching a page."""
    with database.pool.connection() as connection:
        row = connection.execute(
            f"""
            WITH selected AS ({_LIVE_PLAYERS_SQL}), ages AS (
                SELECT CASE WHEN observed_at IS NOT NULL
                            THEN greatest(0, extract(epoch FROM %(now)s - observed_at))
                       END AS age
                FROM selected
            )
            SELECT count(*), count(*) - count(age),
                   percentile_disc(0.5) WITHIN GROUP (ORDER BY age),
                   percentile_disc(0.95) WITHIN GROUP (ORDER BY age), max(age),
                   count(*) FILTER (WHERE age > %(fresh)s)
            FROM ages
            """,
            {
                "now": now,
                "fresh": _LIVE_FRESHNESS_SECONDS,
                **season_params(now),
            },
        ).fetchone()
    return {
        "sample_timestamp_seconds": now.timestamp(),
        "entries": int(row[0]),
        "age_missing_entries": int(row[1]),
        "age_p50_seconds": None if row[2] is None else float(row[2]),
        "age_p95_seconds": None if row[3] is None else float(row[3]),
        "age_max_seconds": None if row[4] is None else float(row[4]),
        "older_than_10_minutes": int(row[5]),
    }


class _LiveEntry(NamedTuple):
    normalized_tag: str
    name: str
    trophies: int
    observed_at: datetime | None
    eligibility_state: str
    clan: str | None


@dataclass(frozen=True)
class _LiveBoard:
    tracked_population: int
    season_reset_pending: int
    rows: list[_LiveEntry]
    reset_board: tuple[str, int] | None
    index_by_tag: dict[str, int] = field(init=False, repr=False)
    search_names: tuple[str, ...] = field(init=False, repr=False)
    sorted_observed_at: tuple[datetime, ...] = field(init=False, repr=False)
    oldest_observed_at: datetime | None = field(init=False, repr=False)
    newest_observed_at: datetime | None = field(init=False, repr=False)

    def __post_init__(self) -> None:
        index_by_tag: dict[str, int] = {}
        search_names: list[str] = []
        observed: list[datetime] = []
        for idx, row in enumerate(self.rows):
            index_by_tag[text_value(row.normalized_tag)] = idx
            search_names.append(text_value(row.name).casefold())
            if row.observed_at is not None:
                observed.append(row.observed_at.astimezone(UTC))
        observed.sort()
        object.__setattr__(self, "index_by_tag", index_by_tag)
        object.__setattr__(self, "search_names", tuple(search_names))
        object.__setattr__(self, "sorted_observed_at", tuple(observed))
        object.__setattr__(self, "oldest_observed_at", observed[0] if observed else None)
        object.__setattr__(self, "newest_observed_at", observed[-1] if observed else None)

    def tied(self, index: int) -> bool:
        """Whether the row at ``index`` shares its trophies with a neighbor."""
        trophies = self.rows[index].trophies
        return any(
            0 <= other < len(self.rows) and self.rows[other].trophies == trophies
            for other in (index - 1, index + 1)
        )

    def positions(self, tags: list[str]) -> dict[str, int]:
        """Each tag's position on this board; a tag off it is left out."""
        found: dict[str, int] = {}
        for tag in tags:
            idx = self.index_by_tag.get(tag)
            if idx is not None:
                found[tag] = idx + 1
        return found


def _read_live_board(connection: Any, now: datetime) -> _LiveBoard:
    rows = connection.execute(
        f"""
        -- Each table read once, not once per player: on 26 October 2026
        -- the board read the players twice, and looked up 13,027 players'
        -- saved 5,000 profiles and attack counts one by one, 68,562 pages
        -- for 965 profiles and 13,010 counts.
        WITH tracked AS MATERIALIZED (
            SELECT id, normalized_tag, active, current_profile_version_id,
                   current_observed_at, current_profile_confirmed_at,
                   eligibility_state
            FROM players WHERE active
        ), saved AS MATERIALIZED (
            SELECT * FROM live_unplayed_profiles
            WHERE official_season_id = %(season_id)s
        ), tallies AS MATERIALIZED (
            SELECT * FROM live_attack_tallies
            WHERE official_season_id = %(season_id)s
        ), candidates AS MATERIALIZED (
            {_live_candidates_sql("tracked", "saved", "tallies")}
        ), totals AS (
            SELECT count(*)::bigint AS tracked_population,
                   (SELECT count(*) FROM candidates WHERE NOT season_current)
                       AS season_reset_pending
            FROM tracked
        )
        SELECT totals.tracked_population, totals.season_reset_pending,
               live.normalized_tag, live.name, live.trophies, live.observed_at,
               live.eligibility_state, live.clan
        FROM totals LEFT JOIN (
            SELECT * FROM candidates WHERE season_current
        ) AS live ON true
        ORDER BY {_LIVE_ORDER_SQL}
        """,
        season_params(now),
    ).fetchall()
    return _LiveBoard(
        tracked_population=int(rows[0][0]),
        season_reset_pending=int(rows[0][1]),
        rows=[_LiveEntry(*row[2:]) for row in rows if row[2] is not None],
        reset_board=_reset_board(connection, now),
    )


LIVE_BOARD_READ_TIMEOUT = "60s"
LIVE_BOARD_FIRST_WAIT_SECONDS = 4
LIVE_BOARD_LONGEST_SECONDS = 10 * 60


def _read_live_board_from(database: ApiDatabase, now: datetime) -> _LiveBoard:
    with database.pool.connection() as connection:
        return _read_live_board(connection, now)


def _read_shared_live_board(database: ApiDatabase, now: datetime) -> _LiveBoard:
    """The board for ``LiveBoardCache``, given ``LIVE_BOARD_READ_TIMEOUT``
    instead of the API's 10 seconds until the read's transaction ends."""
    with database.pool.connection() as connection:
        connection.execute(
            "SELECT set_config('statement_timeout', %s, true)",
            (LIVE_BOARD_READ_TIMEOUT,),
        )
        return _read_live_board(connection, now)


class LiveBoardCache(SharedCopy[_LiveBoard]):
    """The ranked Live Leaderboard shared by every page of it, the home page's
    top players, public profiles' ranks and the dashboard's board for the
    Next Reset range and base comparisons: read again in the background
    once 20 seconds old, still served while those reads fail or run late but
    never once ``LIVE_BOARD_LONGEST_SECONDS`` old, and read anew for each
    Legend day, so never across a Reset or into a new Season.

    No page reads it: a page with no copy to serve starts the one background
    read and waits up to ``LIVE_BOARD_FIRST_WAIT_SECONDS`` for it, inside the
    website's 5 seconds. That read may run for ``LIVE_BOARD_READ_TIMEOUT``.
    From 05:07 to 09:21 UTC on 30 November 2026, under Season-end worker
    load, every read of the board ran past the API's 10 seconds, the copy
    expired after 30 seconds, and Live and Home showed no standings."""

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        start: Callable[[Callable[[], None]], None] | None = None,
    ) -> None:
        super().__init__(
            _read_shared_live_board,
            key=lambda now: ranked_day_for(now).start,
            seconds=20,
            longest=LIVE_BOARD_LONGEST_SECONDS,
            name="live_board_copy",
            clock=clock,
            start=start,
            first_wait=LIVE_BOARD_FIRST_WAIT_SECONDS,
        )


def _live_board(
    database: ApiDatabase, now: datetime, cache: LiveBoardCache | None
) -> _LiveBoard:
    if cache is not None:
        return cache.current(database, now)
    return _read_live_board_from(database, now)


def get_live_leaderboard(
    database: ApiDatabase,
    *,
    limit: int,
    offset: int = 0,
    now: datetime,
    focus_tag: str | None = None,
    cache: LiveBoardCache | None = None,
) -> dict[str, Any] | None:
    if offset < 0 or offset % limit:
        raise ValueError("offset must be non-negative and aligned to limit")
    board = _live_board(database, now, cache)
    rows = board.rows
    total_entries = len(rows)
    first, last = offset + 1, offset + limit
    if focus_tag is not None:
        focus_idx = board.index_by_tag.get(focus_tag)
        if focus_idx is None:
            return None
        focus_position = focus_idx + 1
        offset = (focus_position - 1) // limit * limit
        first = min(offset + 1, focus_position - _FOCUS_NEIGHBORS)
        last = max(offset + limit, focus_position + _FOCUS_NEIGHBORS)
    if offset and offset >= total_entries:
        return None
    stale_before = now.astimezone(UTC) - timedelta(seconds=_LIVE_FRESHNESS_SECONDS)
    stale_count = bisect_left(board.sorted_observed_at, stale_before)
    oldest_observed_at = board.oldest_observed_at
    newest_observed_at = board.newest_observed_at
    entries = []
    first = max(first, 1)
    for position, row in enumerate(rows[first - 1 : last], start=first):
        observed_at = row.observed_at.astimezone(UTC)
        age = max(0.0, (now.astimezone(UTC) - observed_at).total_seconds())
        age_seconds = int(age)
        freshness = "fresh" if age <= _LIVE_FRESHNESS_SECONDS else "stale"
        entries.append(
            {
                "position": position,
                "tag": text_value(row.normalized_tag),
                "name": text_value(row.name),
                "trophies": int(row.trophies),
                "observed_at": observed_at.isoformat(),
                "age_seconds": age_seconds,
                "freshness": freshness,
                "confidence": text_value(row.eligibility_state),
                "public_confidence": player_confidence(
                    True, text_value(row.eligibility_state)
                ),
                "clan": None if row.clan is None else text_value(row.clan),
                "official_rank": None,
                "tied": board.tied(position - 1),
            }
        )
    with database.pool.connection() as connection:
        at_reset = _reset_entries(
            connection, [entry["tag"] for entry in entries], now, board.reset_board
        )
    for entry in entries:
        (
            entry["reset_position"],
            entry["today_change"],
            entry["recent_days"],
        ) = at_reset[entry["tag"]]
    page_count = (total_entries + limit - 1) // limit
    page = offset // limit + 1
    return {
        "kind": "live",
        "focus_neighbors": _FOCUS_NEIGHBORS,
        "ordering_rule_version": _LIVE_ORDER_VERSION,
        "generated_at": now.astimezone(UTC).isoformat(),
        "calendar": calendar_payload(now),
        "tracked_population": board.tracked_population,
        "total_entries": total_entries,
        "season_reset_pending": board.season_reset_pending,
        "page": page,
        "page_size": limit,
        "page_count": page_count,
        "has_previous": page > 1,
        "has_next": page < page_count,
        "coverage": {
            "state": "partial",
            "tracked_players": board.tracked_population,
            "measured_percent": (
                100.0 * total_entries / board.tracked_population
                if board.tracked_population
                else 0.0
            ),
            "note": "Tracked-player publication; complete Legend I coverage is not claimed.",
        },
        "provenance": {
            "source": "current accepted player profiles",
            "observed_at": (
                None
                if newest_observed_at is None
                else newest_observed_at.astimezone(UTC).isoformat()
            ),
            "freshness": "stale" if stale_count else "fresh",
            "confidence": "partial",
            "coverage": "partial",
            "version": _LIVE_ORDER_VERSION,
        },
        "source_observations": {
            "oldest_observed_at": (
                None
                if oldest_observed_at is None
                else oldest_observed_at.astimezone(UTC).isoformat()
            ),
            "newest_observed_at": (
                None
                if newest_observed_at is None
                else newest_observed_at.astimezone(UTC).isoformat()
            ),
            "stale_count": stale_count,
        },
        "quality_states": ["partial"] + (["stale"] if stale_count else []),
        "entries": entries,
    }


def _frozen_publications() -> str:
    """Every published Daily board, legacy and v2, as SQL giving (source, id,
    boundary_at, version, generation, official_season_id, season_day_number).
    A board no saved Legend day names is left out, as it has no Season day
    to be read by."""
    legacy_publications = """
        SELECT 'legacy'::text AS source, leaderboard.id,
               leaderboard.boundary_at, leaderboard.version, 0 AS generation,
               selector.official_season_id, selector.season_day_number
        FROM api_frozen_leaderboards AS leaderboard
        JOIN LATERAL (
            SELECT day.official_season_id, day.season_day_number
            FROM ranked_day_versions AS day
            WHERE day.ranked_day_end = leaderboard.boundary_at
            ORDER BY day.id DESC LIMIT 1
        ) AS selector ON true
    """
    v2_publications = """
        SELECT 'v2'::text AS source, snapshot.id, snapshot.boundary_at,
               snapshot.version, COALESCE(generation.generation, 0) AS generation,
               COALESCE(generation_day.official_season_id, source_day.official_season_id) AS official_season_id,
               COALESCE(generation_day.season_day_number, source_day.season_day_number) AS season_day_number
        FROM leaderboard_snapshots AS snapshot
        LEFT JOIN ranked_day_versions AS source_day
          ON source_day.id = snapshot.source_ranked_day_version_id
        LEFT JOIN boundary_publication_generations AS generation
          ON generation.snapshot_id = snapshot.id
         AND generation.boundary_at = snapshot.boundary_at
        LEFT JOIN LATERAL (
            -- A proof frozen since 0081 records its newest ranked day;
            -- an older one stores all its rows, so they give it.
            SELECT ranked.official_season_id, ranked.season_day_number
            FROM boundary_publication_manifests AS manifest
            JOIN ranked_day_versions AS ranked
              ON ranked.id = COALESCE(
                  manifest.newest_ranked_day_version_id,
                  (SELECT member.ranked_day_version_id
                   FROM boundary_publication_manifest_rows AS member
                   WHERE member.manifest_id = manifest.id
                     AND member.ranked_day_version_id IS NOT NULL
                   ORDER BY member.ranked_day_version_id DESC LIMIT 1))
            WHERE manifest.id = generation.snapshot_manifest_id
        ) AS generation_day ON true
        WHERE snapshot.snapshot_kind = 'frozen' AND snapshot.state = 'published'
          AND (generation.id IS NULL OR generation.snapshot_state <> 'superseded')
          AND COALESCE(generation_day.official_season_id, source_day.official_season_id) IS NOT NULL
          AND COALESCE(generation_day.season_day_number, source_day.season_day_number) IS NOT NULL
    """
    return v2_publications + " UNION ALL " + legacy_publications


def _reset_board_sql() -> str:
    """The newest Daily board published at Reset ``%(reset)s`` for Season
    ``%(season_id)s``, as (source, id). A Season's first Legend day has none:
    the board at its Reset is the Season before's."""
    return f"""
        SELECT source, id FROM ({_frozen_publications()}) AS publication
        WHERE boundary_at = %(reset)s AND official_season_id = %(season_id)s
        ORDER BY (source = 'v2') DESC, version DESC, generation DESC, id DESC
        LIMIT 1
    """


def _reset_board(connection: Any, now: datetime) -> tuple[str, int] | None:
    """The newest Daily board published at the last Reset for this Season
    (``_reset_board_sql``), never looked for on the Season's first Legend
    day, which has none."""
    day = ranked_day_for(now)
    if day.day_number == 1:
        return None
    row = connection.execute(
        _reset_board_sql(), {"reset": day.start, "season_id": day.official_season_id}
    ).fetchone()
    return None if row is None else (text_value(row[0]), int(row[1]))


_RESET_PLACE_SQL = """
    LEFT JOIN LATERAL (
        SELECT position FROM leaderboard_snapshot_entries
        WHERE {source} = 'v2' AND snapshot_id = {board}
          AND player_id = player.id
        UNION ALL
        SELECT position FROM api_frozen_leaderboard_entries
        WHERE {source} = 'legacy' AND leaderboard_id = {board}
          AND player_id = player.id
    ) AS place ON true
"""


def _reset_place(
    board: tuple[str, int] | None, *, search: bool = False
) -> tuple[str, str, dict[str, Any]]:
    """The ``WITH`` clause, joins and parameters by which each ``player`` row
    gets its ``place.position`` on ``board``, or none off it or with no
    board. ``search`` finds the board (``_reset_board_sql``) in the same read
    instead, from ``%(reset)s`` and ``%(season_id)s``."""
    if search:
        return (
            f"WITH reset_board AS ({_reset_board_sql()})",
            _RESET_PLACE_SQL.format(
                source="(SELECT source FROM reset_board)",
                board="(SELECT id FROM reset_board)",
            ),
            {},
        )
    source, board_id = board or (None, None)
    return (
        "",
        _RESET_PLACE_SQL.format(
            source="%(board_source)s::text", board="%(board_id)s::bigint"
        ),
        {"board_source": source, "board_id": board_id},
    )


def linked_season_days(
    connection: Any, tags: list[str], now: datetime, live: _LiveBoard | None = None
) -> list[dict[str, Any]]:
    """What a public profile's player cards add to their numbers, for every
    tag at once in a fixed number of reads: each player's place on the newest
    Daily board published at the last Reset (none on a Season's first Legend
    day, as on the Live board), this Season's weekly league records, and each
    Legend day saved so far this Season, today's included, oldest first.

    Each day is its newest saved log, read as the player page's Daily Legend
    log shows it, and is only what its Season heat map draws, as ``[Season
    day, attacks, defenses, result, unplayed, listed]``, so 500 players' full
    Seasons stay well under the website's 2 MiB response limit. ``unplayed``
    is a day known to be 5,000 to 5,000 with no battles; ``listed`` is false
    for a day outside Legend I that the player page's log leaves out. Its
    battles are never read. The board is ``live``'s when given, and is
    otherwise found in the same read."""
    if not tags:
        return []
    with_board, place, board_params = _reset_place(
        None if live is None else live.reset_board, search=live is None
    )
    day = ranked_day_for(now)
    rows = connection.execute(
        f"""
        {with_board}
        SELECT player.id, player.normalized_tag, place.position,
               daily.ranked_day_start, daily.attack_count, daily.defense_count,
               daily.net_trophy_change, daily.coverage, daily.partial_reasons,
               ranked_day.start_trophies
        FROM players AS player
        {place}
        LEFT JOIN LATERAL (
            SELECT DISTINCT ON (saved.ranked_day_start)
                   saved.ranked_day_start, saved.attack_count, saved.defense_count,
                   saved.net_trophy_change, saved.coverage, saved.partial_reasons,
                   saved.ranked_day_version_id
            FROM api_player_daily_logs AS saved
            WHERE saved.player_id = player.id
              AND saved.ranked_day_start BETWEEN %(first)s AND %(reset)s
            ORDER BY saved.ranked_day_start DESC, saved.version DESC
        ) AS daily ON true
        LEFT JOIN ranked_day_versions AS ranked_day
            ON ranked_day.id = daily.ranked_day_version_id
        WHERE player.normalized_tag = ANY(%(tags)s)
        ORDER BY player.normalized_tag, daily.ranked_day_start
        """,
        {
            "first": day.season_start,
            "reset": day.start,
            "season_id": day.official_season_id,
            "tags": tags,
            **board_params,
        },
    ).fetchall()
    players: dict[int, dict[str, Any]] = {}
    for row in rows:
        player = players.setdefault(int(row[0]), {
            "tag": text_value(row[1]),
            "reset_position": None if row[2] is None else int(row[2]),
            "season_weeks": [],
            "days": [],
        })
        if row[3] is None:
            continue
        attacks = None if row[4] is None else int(row[4])
        defenses = None if row[5] is None else int(row[5])
        reasons = json_array(row[8])
        result = shown_total(row[6], text_value(row[7]), attacks, defenses, reasons)
        player["days"].append([
            (row[3] - day.season_start) // RANKED_DAY_DURATION + 1,
            attacks,
            defenses,
            result,
            attacks == 0 and defenses == 0 and result == 0
            and row[9] == SEASON_START_TROPHIES,
            "player_not_eligible" not in reasons or "not_enrolled" in reasons
            or bool(attacks) or bool(defenses),
        ])
    for player_id, week_start, league, entry in connection.execute(
        """
        SELECT player_id, week_start, league, entry FROM player_league_weeks
        WHERE player_id = ANY(%s) AND week_start >= %s AND week_start < %s
        ORDER BY player_id, week_start
        """,
        (list(players), day.season_start, day.season_start + SEASON_DURATION),
    ).fetchall():
        players[int(player_id)]["season_weeks"].append({
            "week_start": week_start.astimezone(UTC).isoformat(),
            "league": text_value(league),
            "entry": None if entry is None else text_value(entry),
        })
    for player in players.values():
        player["heatmap_day_kinds"] = "".join(heatmap_kind(kept[1], kept[2], kept[3])[0] for kept in player["days"])
        player["heatmap_day_numbers"] = heatmap_day_numbers(
            day.season_start, day.day_number, player["season_weeks"], player["days"]
        )
    return list(players.values())


def _reset_entries(
    connection: Any, tags: list[str], now: datetime, board: tuple[str, int] | None
) -> dict[str, tuple[int | None, int | None, list[dict[str, Any]]]]:
    """Each tag's place on ``board``, the newest Daily board published at
    the last Reset (``_reset_board``), its net so far today, and each of the
    last 7 finished Legend days by its start, oldest first, with that day's
    result or None.

    Today's net and each day's result come from the day's newest saved log,
    as the dashboard's Legend day card and the player page's Daily Legend
    log show them, so neither counts the automatic defense loss a Reset
    reading was taken before: today starts from the day's settled start.
    Only the current Season counts: on its first Legend day there is no
    place to compare with and no finished day. One read, of only these
    tags' rows."""
    if not tags:
        return {}
    _, place, board_params = _reset_place(board)
    day = ranked_day_for(now)
    window = [
        start
        for back in range(RECENT_DAYS, 0, -1)
        if (start := day.start - back * RANKED_DAY_DURATION) >= day.season_start
    ]
    rows = connection.execute(
        f"""
        SELECT player.normalized_tag, place.position, daily.ranked_day_start,
               daily.attack_count, daily.attack_gain, daily.defense_count,
               daily.defense_loss, daily.net_trophy_change, daily.coverage,
               daily.partial_reasons
        FROM players AS player
        {place}
        LEFT JOIN LATERAL (
            SELECT DISTINCT ON (saved.ranked_day_start)
                   saved.ranked_day_start, saved.attack_count, saved.attack_gain,
                   saved.defense_count, saved.defense_loss,
                   saved.net_trophy_change, saved.coverage, saved.partial_reasons
            FROM api_player_daily_logs AS saved
            WHERE saved.player_id = player.id
              AND saved.ranked_day_start BETWEEN %(first)s AND %(reset)s
            ORDER BY saved.ranked_day_start DESC, saved.version DESC
        ) AS daily ON true
        WHERE player.normalized_tag = ANY(%(tags)s)
        """,
        {
            "first": window[0] if window else day.start,
            "reset": day.start,
            "tags": tags,
            **board_params,
        },
    ).fetchall()
    places: dict[str, int] = {}
    logs: dict[tuple[str, datetime], Any] = {}
    for row in rows:
        if row[1] is not None:
            places[text_value(row[0])] = int(row[1])
        if row[2] is not None:
            logs[text_value(row[0]), row[2]] = row
    result: dict[str, tuple[int | None, int | None, list[dict[str, Any]]]] = {}
    for tag in tags:
        today = logs.get((tag, day.start))
        days = []
        for start in window:
            log = logs.get((tag, start))
            days.append({
                "ranked_day_start": start.isoformat(),
                "net_trophy_change": None if log is None else shown_total(
                    log[7], text_value(log[8]), log[3], log[5], json_array(log[9])),
            })
        result[tag] = (
            places.get(tag),
            None if today is None else net_so_far(*today[3:7], json_array(today[9])),
            days,
        )
    return result


def get_frozen_leaderboard(
    database: ApiDatabase,
    *,
    limit: int,
    offset: int = 0,
    official_season_id: str | None = None,
    season_day_number: int | None = None,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    if offset < 0 or offset % limit:
        raise ValueError("offset must be non-negative and aligned to limit")
    if (official_season_id is None) != (season_day_number is None):
        raise ValueError("season and day must be supplied together")
    now = datetime.now(UTC) if now is None else now
    with database.pool.connection() as connection:
        publications = _frozen_publications()
        locator = connection.execute(
            f"""
            WITH publications AS ({publications}), selected AS (
                SELECT * FROM publications
                WHERE (%s::text IS NULL OR
                       (official_season_id = %s AND season_day_number = %s))
                ORDER BY boundary_at DESC, (source = 'v2') DESC,
                         version DESC, generation DESC, id DESC LIMIT 1
            )
            SELECT selected.source, selected.id,
                   (SELECT json_build_object(
                               'official_season_id', p.official_season_id,
                               'season_day_number', p.season_day_number)
                    FROM publications p WHERE p.boundary_at < selected.boundary_at
                    ORDER BY p.boundary_at DESC, (p.source = 'v2') DESC,
                             p.version DESC, p.generation DESC, p.id DESC LIMIT 1),
                   (SELECT json_build_object(
                               'official_season_id', p.official_season_id,
                               'season_day_number', p.season_day_number)
                    FROM publications p WHERE p.boundary_at > selected.boundary_at
                    ORDER BY p.boundary_at, (p.source = 'v2') DESC,
                             p.version DESC, p.generation DESC, p.id DESC LIMIT 1)
            FROM selected
            """,
            (official_season_id, official_season_id, season_day_number),
        ).fetchone()
        if locator is None:
            return None
        snapshot = None
        if text_value(locator[0]) == "v2":
            snap_id = int(locator[1])
            cached_meta = _frozen_meta_get(database, ("v2", snap_id))
            max_observed_sql = (
                "NULL::timestamptz"
                if cached_meta is not None
                else """(SELECT max(entry.profile_observed_at)
                         FROM leaderboard_snapshot_entries AS entry
                         WHERE entry.snapshot_id = snapshot.id)"""
            )
            snapshot_query = f"""
                SELECT snapshot.id, snapshot.boundary_at, snapshot.version,
                       snapshot.ordering_rule_version,
                       snapshot.freshness_rule_version,
                       snapshot.measured_coverage,
                       snapshot.eligible_population_count,
                       snapshot.included_entry_count, snapshot.stale_entry_count,
                       snapshot.fresh_entry_count, snapshot.excluded_missing_count,
                       snapshot.excluded_invalid_count,
                       snapshot.excluded_malformed_count,
                       snapshot.excluded_conflicting_count,
                       COALESCE(generation_day.official_season_id, source_day.official_season_id) AS official_season_id,
                       COALESCE(generation_day.season_day_number, source_day.season_day_number) AS season_day_number,
                       {max_observed_sql}
                FROM leaderboard_snapshots AS snapshot
                LEFT JOIN ranked_day_versions AS source_day
                  ON source_day.id = snapshot.source_ranked_day_version_id
                LEFT JOIN boundary_publication_generations AS generation
                  ON generation.snapshot_id = snapshot.id
                LEFT JOIN LATERAL (
                    -- A proof frozen since 0081 records its newest ranked day;
                    -- an older one stores all its rows, so they give it.
                    SELECT ranked.official_season_id, ranked.season_day_number
                    FROM boundary_publication_manifests AS manifest
                    JOIN ranked_day_versions AS ranked
                      ON ranked.id = COALESCE(
                          manifest.newest_ranked_day_version_id,
                          (SELECT member.ranked_day_version_id
                           FROM boundary_publication_manifest_rows AS member
                           WHERE member.manifest_id = manifest.id
                             AND member.ranked_day_version_id IS NOT NULL
                           ORDER BY member.ranked_day_version_id DESC LIMIT 1))
                    WHERE manifest.id = generation.snapshot_manifest_id
                ) AS generation_day ON true
                WHERE snapshot.id = %s
                  AND (generation.id IS NULL OR generation.snapshot_state <> 'superseded')
                ORDER BY generation.generation DESC NULLS LAST
                LIMIT 1
            """
            snapshot = connection.execute(snapshot_query, (snap_id,)).fetchone()
            assert snapshot is not None
            if cached_meta is None:
                newest_input_at = snapshot[16]
                _frozen_meta_put(database, ("v2", snap_id), (newest_input_at,))
            else:
                newest_input_at = cached_meta[0]
            snapshot = (*snapshot[:16], newest_input_at, locator[2], locator[3])
        if snapshot is None:
            legacy_id = int(locator[1])
            cached_legacy = _frozen_meta_get(database, ("legacy", legacy_id))
            legacy_row = connection.execute(
                """
                SELECT leaderboard.id, leaderboard.public_id,
                       leaderboard.boundary_at, leaderboard.version,
                       leaderboard.ordering_rule_version, leaderboard.coverage,
                       selector.official_season_id, selector.season_day_number
                FROM api_frozen_leaderboards AS leaderboard
                JOIN LATERAL (
                    SELECT day.official_season_id, day.season_day_number
                    FROM ranked_day_versions AS day
                    WHERE day.ranked_day_end = leaderboard.boundary_at
                    ORDER BY day.id DESC LIMIT 1
                ) AS selector ON true
                WHERE leaderboard.id = %s
                """,
                (legacy_id,),
            ).fetchone()
            assert legacy_row is not None
            if cached_legacy is None:
                agg = connection.execute(
                    """
                    SELECT count(*),
                           count(*) FILTER (WHERE freshness = 'stale'),
                           max(observed_at)
                    FROM api_frozen_leaderboard_entries
                    WHERE leaderboard_id = %s
                    """,
                    (legacy_id,),
                ).fetchone()
                assert agg is not None
                cached_legacy = (int(agg[0]), int(agg[1]), agg[2])
                _frozen_meta_put(database, ("legacy", legacy_id), cached_legacy)
            legacy = (*legacy_row[:8], locator[2], locator[3], *cached_legacy)
            total_entries = int(legacy[10])
            if offset and offset >= total_entries:
                return None
            rows = connection.execute(
                """
                SELECT entry.position, player.normalized_tag, profile.name,
                       profile.profile_json -> 'clan' ->> 'name',
                       entry.trophies, entry.observed_at, entry.freshness,
                       entry.confidence, entry.official_rank,
                       EXISTS (
                           SELECT FROM api_frozen_leaderboard_entries AS other
                           WHERE other.leaderboard_id = entry.leaderboard_id
                             AND other.position IN (entry.position - 1,
                                                    entry.position + 1)
                             AND other.trophies = entry.trophies
                       )
                FROM (
                    SELECT leaderboard_id, position, player_id, trophies,
                           observed_at, freshness, confidence, official_rank
                    FROM api_frozen_leaderboard_entries
                    WHERE leaderboard_id = %s
                    ORDER BY position LIMIT %s OFFSET %s
                ) AS entry
                JOIN players AS player ON player.id = entry.player_id
                LEFT JOIN player_profile_versions AS profile
                  ON profile.id = player.current_profile_version_id
                ORDER BY entry.position
                """,
                (legacy[0], limit, offset),
            ).fetchall()
            coverage = dict(legacy[5])
            return _daily_board_response(
                snapshot_id=str(legacy[1]), boundary_at=legacy[2],
                season_id=text_value(legacy[6]), day_number=int(legacy[7]),
                previous=legacy[8], following=legacy[9],
                version=int(legacy[3]), ordering_version=text_value(legacy[4]),
                population=int(coverage.get("eligible_population", total_entries)),
                total_entries=total_entries, measured=float(coverage.get("measured", 0)),
                stale_count=int(legacy[11]), newest_input_at=legacy[12],
                entries=_daily_board_entries(rows, now, legacy=True),
                limit=limit, offset=offset,
            )
        total_entries = int(snapshot[7])
        if offset and offset >= total_entries:
            return None
        rows = connection.execute(
            """
            SELECT entry.position, player.normalized_tag,
                   COALESCE(by_id.name, by_obs.name),
                   entry.trophies, entry.profile_observed_at,
                   entry.profile_freshness, entry.profile_confidence,
                   entry.official_rank,
                   COALESCE(by_id.profile_json -> 'clan' ->> 'name', by_obs.clan),
                   -- Equal trophies sit next to each other on the board.
                   EXISTS (
                       SELECT FROM leaderboard_snapshot_entries AS other
                       WHERE other.snapshot_id = entry.snapshot_id
                         AND other.position IN (entry.position - 1,
                                                entry.position + 1)
                         AND other.trophies = entry.trophies
                   )
            FROM (
                SELECT snapshot_id, position, player_id, trophies,
                       profile_observed_at, profile_freshness,
                       profile_confidence, official_rank,
                       profile_version_id, profile_observation_id
                FROM leaderboard_snapshot_entries
                WHERE snapshot_id = %s
                ORDER BY position LIMIT %s OFFSET %s
            ) AS entry
            JOIN players AS player ON player.id = entry.player_id
            LEFT JOIN player_profile_versions AS by_id
              ON by_id.id = entry.profile_version_id
            LEFT JOIN LATERAL (
                SELECT version.name, version.profile_json -> 'clan' ->> 'name' AS clan
                FROM player_profile_versions AS version
                WHERE entry.profile_version_id IS NULL
                  AND version.observation_id = entry.profile_observation_id
                ORDER BY version.id DESC LIMIT 1
            ) AS by_obs ON true
            ORDER BY entry.position
            """,
            (snapshot[0], limit, offset),
        ).fetchall()
        return _daily_board_response(
            snapshot_id=str(snapshot[0]), boundary_at=snapshot[1],
            season_id=text_value(snapshot[14]), day_number=int(snapshot[15]),
            previous=snapshot[17], following=snapshot[18],
            version=int(snapshot[2]), ordering_version=text_value(snapshot[3]),
            population=int(snapshot[6]), total_entries=total_entries,
            measured=float(snapshot[5]), stale_count=int(snapshot[8]),
            newest_input_at=snapshot[16], entries=_daily_board_entries(rows, now),
            limit=limit, offset=offset,
        )


def _daily_board_entries(rows: list[Any], now: datetime, *, legacy: bool = False) -> list[dict[str, Any]]:
    entries = []
    for row in rows:
        # The retained older board table orders clan before trophies.
        position, tag, name, trophies, observed_at, freshness, confidence, official_rank, clan, tied = (
            (row[0], row[1], row[2], row[4], row[5], row[6], row[7], row[8], row[3], row[9])
            if legacy else row
        )
        clan = None if clan is None else text_value(clan)
        entries.append({
            "position": int(position),
            "tag": text_value(tag),
            "name": None if name is None else text_value(name),
            **({"clan": clan} if legacy else {}),
            "trophies": int(trophies),
            "observed_at": observed_at.astimezone(UTC).isoformat(),
            "age_seconds": max(0, int((now.astimezone(UTC) - observed_at.astimezone(UTC)).total_seconds())),
            "freshness": text_value(freshness),
            "confidence": text_value(confidence),
            "public_confidence": public_snapshot_confidence(text_value(confidence)),
            "official_rank": None if official_rank is None else int(official_rank),
            **({} if legacy else {"clan": clan}),
            "tied": bool(tied),
        })
    return entries


def _daily_board_response(
    *, snapshot_id: str, boundary_at: datetime, season_id: str,
    day_number: int, previous: Any, following: Any, version: int,
    ordering_version: str, population: int, total_entries: int, measured: float,
    stale_count: int, newest_input_at: datetime | None, entries: list[dict[str, Any]],
    limit: int, offset: int,
) -> dict[str, Any]:
    boundary_at = boundary_at.astimezone(UTC)
    newest_input_at = (newest_input_at or boundary_at).astimezone(UTC)
    season_start = boundary_at - timedelta(days=day_number)
    season_end = season_start + timedelta(days=28)
    page_count = (total_entries + limit - 1) // limit
    page = offset // limit + 1
    return {
        "kind": "frozen",
        "snapshot_id": snapshot_id,
        "boundary_at": boundary_at.isoformat(),
        "reset_at": boundary_at.isoformat(),
        "official_season_id": season_id,
        "season_day_number": day_number,
        "season_start_at": season_start.isoformat(),
        "season_end_at": season_end.isoformat(),
        "previous_snapshot": previous,
        "next_snapshot": following,
        "generated_at": boundary_at.isoformat(),
        "version": version,
        "ordering_rule_version": ordering_version,
        "tracked_population": population,
        "total_entries": total_entries,
        "page": page,
        "page_size": limit,
        "page_count": page_count,
        "has_previous": page > 1,
        "has_next": page < page_count,
        "coverage": {
            "state": "partial",
            "tracked_players": population,
            "measured_percent": measured * 100 if measured <= 1 else measured,
            "note": "Published frozen snapshot coverage is measured from its accepted population.",
        },
        "provenance": {
            "source": "published frozen leaderboard snapshot",
            "observed_at": newest_input_at.isoformat(),
            "freshness": "stale" if stale_count else "fresh",
            "confidence": "partial",
            "coverage": "partial",
            "version": ordering_version,
        },
        "quality_states": ["partial"] + (["stale"] if stale_count else []),
        "entries": entries,
    }
