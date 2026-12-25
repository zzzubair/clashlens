"""Dashboard numbers across all of Legend I, the same for every visitor.

The Legends-wide average day is what a finished Legend day came to this
Season for an average player, counted as a player's own Season averages are
(api_dashboard_facts.rival_season): attack trophies over days with an
attack, defense trophies over days with a defense, net over days with
either. A shielded day, worth 0, is in none of them. Unlike a player's own,
which also counts a Partial day's known trophies, it counts Complete days
only, so battles missing from other players' days cannot lower it.

Field meta movers sets the army types and home troops the Top 10,000
attacked with over the last 3 or 7 finished Legend days beside the same
number of days before, inside one Season. The Top 10,000 are each day's own,
from its Daily board as the worker counted it, so players come and go
between the two windows; the answer says so. Types and troops count the same
attacks: a day counts only once both are saved from its current results. The
worker counts no army types from 04:30 to 07:00 UTC, so the windows end at
the newest counted day, not always yesterday. Without a full earlier window
and every day of both counted, the answer is one window with no change. Types
and troops also show no change when either window has none of theirs to
compare: no army given a type, or no army read. An army with a unit this
code does not know has troops but no type.

On 23 December 2026 one finished day took up to 4.3 seconds to read for the
average, 2 seconds for army types and 0.05 for troops. So each day is read
by itself in the background and kept, and no request waits for one.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime, timedelta
from threading import Lock
from typing import Any, NamedTuple, Protocol

from . import army_rank_bands, army_types
from .api_db import ApiDatabase
from .api_player_presentation import calendar_payload
from .army_analytics import row_label
from .db_rows import text_value
from .domain import RANKED_DAY_DURATION, RankedDay, ranked_day_for
from .shared_copy import CopyBusy, SharedCopy

REFRESH_SECONDS = 600
MOVER_DAYS = (3, 7)
FIELD = "top-10000"
_FIELD_PLACES = (1, 10_000)
_DAY_SAVED = timedelta(hours=1)
_REREAD_NEWEST_DAY = timedelta(hours=1)
_REREAD_DAY = timedelta(days=1)

_DAY_SUMS_SQL = """
SELECT count(attack_gain) FILTER (WHERE attack_count > 0),
       COALESCE(sum(attack_gain) FILTER (WHERE attack_count > 0), 0),
       count(defense_loss) FILTER (WHERE defense_count > 0),
       COALESCE(sum(defense_loss) FILTER (WHERE defense_count > 0), 0),
       count(net_trophy_change) FILTER (WHERE attack_count > 0 OR defense_count > 0),
       COALESCE(sum(net_trophy_change)
                FILTER (WHERE attack_count > 0 OR defense_count > 0), 0)
FROM (
    SELECT DISTINCT ON (player_id) player_id, ranked_day_start, version,
           attack_count, attack_gain, defense_count, defense_loss, net_trophy_change
    FROM api_player_daily_logs
    WHERE official_season_id = %s AND season_day_number = %s
      AND ranked_day_start = %s AND state = 'Complete' AND coverage = 'complete'
    ORDER BY player_id, version DESC
) AS day
WHERE NOT EXISTS (
    SELECT FROM api_player_daily_logs AS newer
    WHERE newer.player_id = day.player_id
      AND newer.ranked_day_start = day.ranked_day_start
      AND newer.version > day.version
)
"""

_COUNTED_DAYS_SQL = """
SELECT day.season_day_number, day.ranked_day_start, day.fact_input_hash
FROM army_analytics_completed_days AS day
JOIN army_type_counted_days AS counted
  ON counted.ranked_day_start = day.ranked_day_start
 AND counted.fact_input_hash = day.fact_input_hash
WHERE day.official_season_id = %s
"""


_ONE_READ = Lock()


class SharedRead(SharedCopy[dict[str, Any] | None]):
    """One answer for every visitor this Season: read again in the background
    once REFRESH_SECONDS old, and still served for a day while those reads
    fail or run late. No request waits: one with no answer to serve starts the
    read and is told there is none yet. One read runs at a time, whichever it
    is, so they hold one database connection between them."""

    def __init__(
        self,
        name: str,
        read: Callable[[ApiDatabase, datetime], dict[str, Any] | None],
        *,
        clock: Callable[[], float] = time.monotonic,
        start: Callable[[Callable[[], None]], None] | None = None,
    ) -> None:
        def in_turn(database: ApiDatabase, now: datetime) -> dict[str, Any] | None:
            with _ONE_READ:
                return read(database, now)

        super().__init__(
            in_turn,
            key=lambda now: ranked_day_for(now).season_start,
            seconds=REFRESH_SECONDS,
            longest=RANKED_DAY_DURATION.total_seconds(),
            name=name,
            clock=clock,
            start=start,
            first_wait=0,
        )

    def ready(self, database: ApiDatabase, now: datetime) -> dict[str, Any] | None:
        try:
            return self.current(database, now)
        except CopyBusy:
            return None


class AverageDays:
    """This Season's finished days, each kept as its sums. By an hour after a
    Reset nearly every player's day has a result, so a day joins then; the
    rest, and corrections, come mostly within the next hours, so the newest
    day is read again every hour and the others every day.

    A day sums the players whose newest result is Complete: a day saved as
    Partial after it was Complete is out until it is Complete again."""

    def __init__(self) -> None:
        self._days: dict[int, tuple[datetime, tuple[int, ...]]] = {}
        self._season: str | None = None

    def read(self, database: ApiDatabase, now: datetime) -> dict[str, Any]:
        today = ranked_day_for(now)
        if self._season != today.official_season_id:
            self._season, self._days = today.official_season_id, {}
        for number in range(1, today.day_number):
            start = _day_start(today, number)
            age = now - start - RANKED_DAY_DURATION
            if age < _DAY_SAVED:
                continue
            kept = self._days.get(number)
            again = _REREAD_NEWEST_DAY if age < RANKED_DAY_DURATION else _REREAD_DAY
            if kept is not None and now - kept[0] < again:
                continue
            with database.pool.connection() as connection:
                sums = connection.execute(
                    _DAY_SUMS_SQL, (self._season, number, start)
                ).fetchone()
            self._days[number] = (now, tuple(int(value) for value in sums))
        played = {
            number: sums for number, (_read_at, sums) in sorted(self._days.items())
            if any(sums)
        }
        if not played:
            return {"average_day": None}
        attacked, gained, defended, lost, both, net = map(
            sum, zip(*played.values(), strict=True)
        )
        return {
            "average_day": {
                "days": list(played),
                "player_days": both,
                "offense": gained / attacked if attacked else None,
                "defense": -lost / defended if defended else None,
                "net": net / both if both else None,
            }
        }


class _Counts(NamedTuple):
    attacks: int
    three_stars: int


class _FieldDay(NamedTuple):
    """One day's attacks by its own Top 10,000. ``readable`` leaves out the
    attacks whose army could not be read, as troop shares do."""

    attacks: int
    readable: int
    armies: dict[str, _Counts]
    troops: dict[str, _Counts]


class CountedDays[Day]:
    """This Season's newest counted days, each kept as ``read_day`` read it
    from the day's own board until the worker counts that day again. A day it
    reads as None is left out and read again next time."""

    def __init__(
        self, read_day: Callable[[Any, RankedDay, int, int], Day | None]
    ) -> None:
        self._read_day = read_day
        self._days: dict[tuple[str, int], tuple[tuple[int, str], Day]] = {}

    def newest(self, connection: Any, today: RankedDay, count: int) -> dict[int, Day]:
        """The counted ones of the ``count`` days ending with the newest
        counted day, by day number."""
        season = today.official_season_id
        boards = army_rank_bands.counted_boards(connection, season)
        counted = {
            int(number): (boards[int(number)][0], text_value(marker))
            for number, _start, marker in connection.execute(
                _COUNTED_DAYS_SQL, (season,)
            ).fetchall()
            if boards.get(int(number), (None, None, None))[2] == text_value(marker)
        }
        newest = max(counted, default=0)
        kept = {}
        for number in range(max(1, newest - count + 1), newest + 1):
            if number not in counted:
                continue
            source = counted[number]
            day = self._days.get((season, number))
            if day is None or day[0] != source:
                read = self._read_day(connection, today, number, source[0])
                if read is None:
                    continue
                day = (source, read)
            kept[(season, number)] = day
            self._days[(season, number)] = day
        self._days = kept
        return {number: day for (_season, number), (_source, day) in kept.items()}


class FieldDays:
    """The Top 10,000's attacks on each counted day the windows need. One read
    sees one moment of the database, so a day corrected meanwhile keeps the
    troops and army types of the same attacks."""

    def __init__(self) -> None:
        self._days = CountedDays(_field_day)

    def read(self, database: ApiDatabase, now: datetime) -> dict[str, Any] | None:
        with database.pool.connection() as connection, connection.transaction():
            connection.execute(
                "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
            )
            if not army_types.rules_ready(connection):
                return None
            days = self._days.newest(
                connection, ranked_day_for(now), 2 * max(MOVER_DAYS)
            )
        return {str(size): _movers(days, size) for size in MOVER_DAYS}


def _day_start(today: RankedDay, number: int) -> datetime:
    return today.season_start + (number - 1) * RANKED_DAY_DURATION


def _field_day(
    connection: Any, today: RankedDay, number: int, snapshot_id: int
) -> _FieldDay | None:
    """None for a day whose troops were saved in the older format, which the
    worker counts again."""
    start = _day_start(today, number)
    saved = army_rank_bands.read_rank_band_totals(
        connection, {number: snapshot_id},
        lens="offense", category="troops", population=FIELD,
    )
    if saved is None:
        return None
    armies: dict[str, _Counts] = {}
    for type_id, _variant, attacks, _one, _two, three_stars, *_rest in (
        army_types.read_type_rows(
            connection, season_id=today.official_season_id, days={number: start},
            member_ids=None, trophy_range=None,
            boards=({start: snapshot_id}, *_FIELD_PLACES),
        )
    ):
        key = f"army-type:{type_id}"
        seen = armies.get(key, _Counts(0, 0))
        armies[key] = _Counts(seen.attacks + attacks, seen.three_stars + three_stars)
    totals = saved[0]
    return _FieldDay(
        attacks=totals["facts"],
        readable=totals["usable"],
        armies=armies,
        troops={
            key: _Counts(uses, three_stars)
            for key, (uses, _none, _one, _two, three_stars, *_rest)
            in totals["rows"].items()
        },
    )


class ReadableDay(Protocol):
    @property
    def readable(self) -> int: ...


def windows[Day: ReadableDay](
    days: dict[int, Day], size: int
) -> tuple[dict[int, Day], dict[int, Day] | None]:
    """The newest ``size`` of ``days`` and the ``size`` before them; None for
    those before unless every day of both is there and both have a readable
    army."""
    last = max(days)
    first = max(1, last - size + 1)
    now = {number: days[number] for number in range(first, last + 1) if number in days}
    earlier = range(first - size, first)
    before = {number: days[number] for number in earlier if number in days}
    comparable = (
        earlier.start >= 1
        and len(now) == len(before) == size
        and all(any(day.readable for day in side.values()) for side in (now, before))
    )
    return now, before if comparable else None


def _movers(days: dict[int, _FieldDay], size: int) -> dict[str, Any] | None:
    """The newest ``size`` counted days beside the ``size`` before them. A
    side with no readable army leaves them alone, and a side with no type but
    Unreadable leaves the army rows without a change, or every one would show
    as gained or lost. Rows come largest change first, or most used first
    without a change."""
    if not days:
        return None
    now, before = windows(days, size)
    unreadable = f"army-type:{army_types.UNREADABLE}"
    typed = before is not None and all(
        any(day.armies.keys() - {unreadable} for day in window.values())
        for window in (now, before)
    )
    armies = _rows(now, before if typed else None, "armies", "attacks")
    unnamed = {f"army-type:{army_types.OTHER}": "other", unreadable: "unreadable"}
    return {
        "now": _window(now),
        "before": None if before is None else _window(before),
        "armies": [row for row in armies if row["key"] not in unnamed],
        **dict.fromkeys(unnamed.values()),
        **{unnamed[row["key"]]: row for row in armies if row["key"] in unnamed},
        "troops": _rows(now, before, "troops", "readable"),
    }


def _window(days: dict[int, _FieldDay]) -> dict[str, Any]:
    return {
        "days": list(days),
        "attacks": sum(day.attacks for day in days.values()),
        "readable_attacks": sum(day.readable for day in days.values()),
    }


def _rows(
    now: dict[int, _FieldDay],
    before: dict[int, _FieldDay] | None,
    units: str,
    denominator: str,
) -> list[dict[str, Any]]:
    """Each unit's attacks, three-star attacks and share of the window's
    ``denominator``, as the Armies page shares them: army types of every
    attack, troops of the readable ones."""

    def added(days: dict[int, _FieldDay]) -> dict[str, dict[str, Any]]:
        total = sum(getattr(day, denominator) for day in days.values())
        counts: dict[str, _Counts] = {}
        for day in days.values():
            for key, count in getattr(day, units).items():
                seen = counts.get(key, _Counts(0, 0))
                counts[key] = _Counts(
                    seen.attacks + count.attacks, seen.three_stars + count.three_stars
                )
        return {
            key: {**count._asdict(), "share": count.attacks / total}
            for key, count in counts.items()
        }

    unused = {**_Counts(0, 0)._asdict(), "share": 0.0}
    used = added(now)
    earlier = None if before is None else added(before)
    rows = []
    for key in used.keys() | (earlier or {}).keys():
        count = used.get(key, unused)
        then = None if earlier is None else earlier.get(key, unused)
        rows.append({
            "key": key,
            "name": _name(key),
            **count,
            "before": then,
            "change": None if then is None else count["share"] - then["share"],
        })
    rows.sort(key=lambda row: (-abs(row["change"] or 0), -row["attacks"], row["key"]))
    return rows


def _name(key: str) -> str:
    kind, _, number = key.partition(":")
    if kind == "army-type":
        return army_types.TYPE_NAMES.get(int(number), f"Type {number}")
    return row_label(key)


def average_day_payload(
    shared: SharedRead, database: ApiDatabase, now: datetime
) -> dict[str, Any]:
    """``ready`` is false until this Season's first read has finished;
    ``average_day`` is None before the Season has a finished day."""
    result = shared.ready(database, now)
    return {
        "calendar": calendar_payload(now),
        "ready": result is not None,
        **(result or {"average_day": None}),
    }


def field_movers_payload(
    shared: SharedRead, database: ApiDatabase, days: int, now: datetime
) -> dict[str, Any]:
    """``ready`` as in ``average_day_payload``; ``movers`` is None before the
    Season has a counted day. ``membership`` says each day has its own Top
    10,000, so its players change from day to day."""
    result = shared.ready(database, now)
    return {
        "calendar": calendar_payload(now),
        "ready": result is not None,
        "days": days,
        "population": FIELD,
        "membership": "each-day",
        "movers": None if result is None else result[str(days)],
    }
