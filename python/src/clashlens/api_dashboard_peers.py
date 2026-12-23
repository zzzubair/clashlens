"""Peer comparison: a player's finished days beside their rank band's.

A rank band is a group of players by place on one Daily board, the one that
ended the window's last Legend day. The same players count on every day of the
window. Places are among the players Clash Lens tracks, not the game's own
ranking. No answer names another player.

Both sides use the same days and the same rule: the days the player finished
with a battle, and on them each player's newest result, only when it is
Complete with complete coverage. A shielded day has no battle, so it counts
in neither side's averages. The band includes the player, at most 1 in
FEWEST_PLAYERS of it.

The band's numbers are the same for all of its players, so all bands are
counted together in the background, at most once an hour, and no request waits.
On 23 December 2026 the 7 days of the 14,275 players on production's newest
board took 5.6 seconds to count.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Any, NamedTuple

from .api_db import ApiDatabase
from .api_leaderboard import _frozen_publications
from .api_player_presentation import calendar_payload
from .domain import RANKED_DAY_DURATION, RankedDay, ranked_day_for
from .shared_copy import CopyBusy, SharedCopy

PEER_DAYS = (3, 7)
BAND_FIRSTS = (1, 101, 201, 501, 1001, 2001, 5001, 10001)
FEWEST_PLAYERS = 50
REFRESH_SECONDS = 3600
_DAY_SAVED = timedelta(hours=1)
_STATEMENT_TIMEOUT = "30s"

_SUMS = (
    "battle_days", "net", "attacks", "gained", "triples", "defenses", "lost", "tripled_on",
)
_BATTLE_DAY = "attack_count > 0 OR defense_count > 0"
_SUMS_SQL = f"""
       count(*) FILTER (WHERE {_BATTLE_DAY}),
       COALESCE(sum(net_trophy_change) FILTER (WHERE {_BATTLE_DAY}), 0),
       COALESCE(sum(attack_count), 0), COALESCE(sum(attack_gain), 0),
       COALESCE(sum(attack_three_star_count), 0),
       COALESCE(sum(defense_count), 0), COALESCE(sum(defense_loss), 0),
       COALESCE(sum(defense_three_star_count), 0)
"""

_BOARD_SQL = f"""
SELECT publication.id, publication.season_day_number
FROM ({_frozen_publications()}) AS publication
WHERE publication.source = 'v2' AND publication.official_season_id = %s
  AND publication.boundary_at = ANY(%s::timestamptz[])
ORDER BY publication.boundary_at DESC, publication.version DESC,
         publication.generation DESC, publication.id DESC
LIMIT 1
"""

_BAND_DAY_SQL = f"""
SELECT width_bucket(member.position::integer, %s::integer[]),
       count(*), count(day.player_id), {_SUMS_SQL}
FROM leaderboard_snapshot_entries AS member
LEFT JOIN LATERAL (
    SELECT newest.* FROM (
        SELECT * FROM api_player_daily_logs AS daily
        WHERE daily.player_id = member.player_id AND daily.ranked_day_start = %s
        ORDER BY daily.version DESC
        LIMIT 1
    ) AS newest
    WHERE newest.state = 'Complete' AND newest.coverage = 'complete'
) AS day ON true
WHERE member.snapshot_id = %s
GROUP BY 1
"""

_OWN_DAYS_SQL = f"""
SELECT ranked_day_start, {_SUMS_SQL}
FROM (
    SELECT DISTINCT ON (ranked_day_start) *
    FROM api_player_daily_logs
    WHERE player_id = %s AND ranked_day_start = ANY(%s::timestamptz[])
    ORDER BY ranked_day_start, version DESC
) AS day
WHERE state = 'Complete' AND coverage = 'complete' AND ({_BATTLE_DAY})
GROUP BY 1
"""


class _BandDay(NamedTuple):
    """``complete`` counts the band's players whose day is Complete."""

    complete: int
    sums: Counter[str]


class _Bands(NamedTuple):
    """Every band over the finished days up to ``last_day``, whose Daily
    board, ``snapshot_id``, decides who is in each. Bands are numbered from 1
    in the order of BAND_FIRSTS."""

    snapshot_id: int
    last_day: int
    players: dict[int, int]
    days: dict[int, dict[int, _BandDay]]


class PeerBands(SharedCopy[_Bands | None]):
    """This Season's bands, shared by every request and still served for a day
    while the counts that would replace them fail or run late. None before
    the Season has a finished day with a board."""

    def __init__(self, **options: Any) -> None:
        super().__init__(
            _read_bands,
            key=lambda now: ranked_day_for(now).season_start,
            seconds=REFRESH_SECONDS,
            longest=RANKED_DAY_DURATION.total_seconds(),
            name="dashboard_peer_bands",
            first_wait=0,
            **options,
        )


def _day_start(today: RankedDay, number: int) -> datetime:
    return today.season_start + (number - 1) * RANKED_DAY_DURATION


def _read_bands(database: ApiDatabase, now: datetime) -> _Bands | None:
    """By an hour after a Reset nearly every player's day has a result, so a
    day joins then. Its board can be late, so the day before may still be the
    last."""
    today = ranked_day_for(now)
    finished = today.day_number - 1 - (now - today.start < _DAY_SAVED)
    if finished < 1:
        return None
    with database.pool.connection() as connection, connection.transaction():
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        connection.execute(
            "SELECT set_config('statement_timeout', %s, true)", (_STATEMENT_TIMEOUT,)
        )
        board = connection.execute(
            _BOARD_SQL,
            (
                today.official_season_id,
                [_day_start(today, number + 1)
                 for number in range(max(1, finished - 1), finished + 1)],
            ),
        ).fetchone()
        if board is None:
            return None
        snapshot_id, last = int(board[0]), int(board[1])
        players: dict[int, int] = {}
        days: dict[int, dict[int, _BandDay]] = {}
        for number in range(max(1, last - max(PEER_DAYS) + 1), last + 1):
            days[number] = {}
            for band, members, complete, *sums in connection.execute(
                _BAND_DAY_SQL,
                (list(BAND_FIRSTS), _day_start(today, number), snapshot_id),
            ).fetchall():
                players[band] = members
                days[number][band] = _BandDay(complete, _sums(sums))
    return _Bands(snapshot_id, last, players, days)


def _sums(values: Iterable[Any]) -> Counter[str]:
    return Counter(dict(zip(_SUMS, map(int, values), strict=True)))


def _rates(sums: Counter[str]) -> dict[str, float | None]:
    """The averages the Recent form card shows, under its names and signs."""

    def each(total: int, count: str) -> float | None:
        return total / sums[count] if sums[count] else None

    return {
        "net": each(sums["net"], "battle_days"),
        "per_attack": each(sums["gained"], "attacks"),
        "tripled": each(sums["triples"], "attacks"),
        "per_defense": each(-sums["lost"], "defenses"),
        "held": each(sums["defenses"] - sums["tripled_on"], "defenses"),
    }


def _sample(sums: Counter[str]) -> dict[str, Any]:
    return {
        **_rates(sums),
        "battle_days": sums["battle_days"],
        "attacks": sums["attacks"],
        "defenses": sums["defenses"],
    }


def _total(days: Iterable[Counter[str]]) -> Counter[str]:
    total: Counter[str] = Counter()
    for sums in days:
        total.update(sums)
    return total


def peers_payload(
    shared: PeerBands, database: ApiDatabase, tag: str, *, days: int, now: datetime
) -> dict[str, Any] | None:
    """A player beside their rank band over the last ``days`` counted days,
    None for an unknown tag.

    ``ready`` is false until this Season's first count has finished. ``days``
    are the window's days and ``counted_days`` the ones both sides use; any
    other was shielded, without a battle, or is not Complete for this player.
    ``you`` is None without a counted day. ``peers`` is None for a player off
    the board, or when any counted day has fewer than FEWEST_PLAYERS Complete
    results in the band. ``player_days`` is how many days the band's players
    could have, and ``complete_days`` how many of them were Complete.
    """
    try:
        bands, ready = shared.current(database, now), True
    except CopyBusy:
        bands, ready = None, False
    window = [] if bands is None else [
        number for number in bands.days if number > bands.last_day - days
    ]
    today = ranked_day_for(now)
    with database.pool.connection() as connection:
        player = connection.execute(
            """
            SELECT player.id, (
                SELECT position FROM leaderboard_snapshot_entries
                WHERE snapshot_id = %s AND player_id = player.id
            )
            FROM players AS player WHERE player.normalized_tag = %s
            """,
            (None if bands is None else bands.snapshot_id, tag),
        ).fetchone()
        if player is None:
            return None
        own = {
            (start - today.season_start) // RANKED_DAY_DURATION + 1: _sums(sums)
            for start, *sums in connection.execute(
                _OWN_DAYS_SQL,
                (player[0], [_day_start(today, number) for number in window]),
            ).fetchall()
        }
    place = None if player[1] is None else int(player[1])
    counted = sorted(own)
    return {
        "tag": tag,
        "calendar": calendar_payload(now),
        "ready": ready,
        "days": window,
        "counted_days": counted,
        "place": place,
        "board_day": None if bands is None else bands.last_day,
        "you": _sample(_total(own.values())) if own else None,
        "peers": None if bands is None or place is None else _peers(
            bands, place, counted
        ),
    }


def _peers(bands: _Bands, place: int, counted: list[int]) -> dict[str, Any] | None:
    band = sum(first <= place for first in BAND_FIRSTS)
    days = [bands.days[number].get(band) for number in counted]
    if not days or any(
        day is None or day.complete < FEWEST_PLAYERS for day in days
    ):
        return None
    return {
        "first_place": BAND_FIRSTS[band - 1],
        "last_place": BAND_FIRSTS[band] - 1 if band < len(BAND_FIRSTS) else None,
        "players": bands.players[band],
        "player_days": bands.players[band] * len(days),
        "complete_days": sum(day.complete for day in days),
        **_sample(_total(day.sums for day in days)),
    }
