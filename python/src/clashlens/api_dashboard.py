"""Dashboard reads for one player's Legend day.

The next Reset rank range compares every Live Leaderboard player's best and
worst possible end of day: each attack still open can win at most 40 trophies
and each defense still open can lose at most 40. A player surely finishes
above you when their worst end beats your best end, and may finish above you
when their best end reaches your worst end. The counts come from each
player's latest published log for today, and so do the trophies they start
from: that log's Reset trophies plus its battles, so a battle the profile
has not caught up with is never counted without its trophies. A player
without them starts from their profile trophies with every slot open. The
range is an estimate: a battle not yet read leaves a slot looking open.

The board for that comparison, and today's held share across it, are read
in the background at most once a minute and shared by every dashboard, so a
request waits for them only when it asks to: until the first read of a
Legend day finishes, and once the newest read is 10 minutes old, the range
and the comparisons are left out. The dashboard asks again a few times,
each waiting up to 4 seconds for today's read, so it fills them in when that
finishes. The board's players and trophies are the Live Leaderboard's shared
read, never one from before the Reset; each log's "no opponent, no battle"
slots sit in a large saved record, so each saved day's are read once, not
every minute.

The projected place inside the range, the Likely range and the finish odds
(rank_predictor.py) are worked out after each board read, from that read's
trophies and battles, each player's history over the last 30 days
(rank_history.py) and attacks on the three Legend days before today, when
their newest battle that moved their trophies ended by the Daily board's rule
(analytics.latest_trophy_changes, here from each player's newest published
log of today, each read once as published logs never change) and the saved
examples of the last 7 days. While no history is saved, the projected place
comes from those examples alone (projected_place.py), without a Likely range
or odds. It takes seconds of calculation, so it runs in
a separate Python process, one at a time, a board read meanwhile worked out
right after, and requests look it up: until the first one of a Legend day
finishes, and once the newest is 10 minutes old, it is left out. A player
whose log has a battle that board read missed is worked out again alone, in
the request. The
dashboard asks again while the player's place is still to be worked out,
not once today's projection found no day's examples saved, each follow-up
waiting within its 4 seconds while it is worked out.

Each base you attacked is compared with players at similar trophies: today's
held share and trophies lost on defense among players whose day started
within 20 trophies of the base's, widened evenly until it holds 200 defenses
but never past 300 either side, because held share falls and trophies lost
rise as trophies rise (last Season: about 65% held under 4,900, 30% at 5,400
and up; on 13 October 2026 about 31 lost a defense near 4,900 and 36 at
5,300 and up). Under 200 defenses within 300, it uses those if
there are at least 50. A base with fewer, or whose Reset trophies are
unknown, gets no comparison: it is never compared with every player.

The two army cards read finished Legend days whose army records are complete:
a player's attacks or defenses per army type. A defense's type is the
attacker's army, and a battle's trophies follow from its stars and
destruction by the game's rule. Both compare with every tracked player's
battles with each type, from the worker's saved counts for each day. The
Season comparison reads the same records of a player's own attacks, this
Season's beside last Season's.
"""

from __future__ import annotations

import json
import multiprocessing
import time
from bisect import bisect_left, bisect_right
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from threading import Condition, Lock, Thread
from typing import Any, Literal, NamedTuple

from . import army_types, projected_place, rank_history, rank_predictor
from .api_db import ApiDatabase
from .api_leaderboard import LiveBoardCache
from .api_player_presentation import (
    calendar_payload,
    screen_events,
    season_bounds_payload,
)
from .army_decoder import DECODER_VERSION
from .db_rows import text_value
from .domain import (
    CHAIN_BREAK_REASONS,
    MAX_BATTLE_TROPHIES,
    RANKED_DAY_DURATION,
    SEASON_DAY_COUNT,
    SEASON_DURATION,
    allocate_trophies,
    ranked_day_for,
)
from .rank_predictor import LivePlayer
from .reconciliation import MAX_DAILY_ATTACKS, MAX_DAILY_DEFENSES

BOARD_SECONDS = 60
# A board read this long ago is no longer shown: its refreshes are failing.
BOARD_MAX_AGE_SECONDS = 600
# A follow-up request waits this long for the board read under way, inside
# the website's 5 second limit.
BOARD_WAIT_SECONDS = 4
BOARD_STATEMENT_TIMEOUT = "30s"
# Bases you attacked: compare with players whose day started this near the
# base's Reset trophies, widened until the comparison holds enough defenses
# but never past the most; with fewer than the fewest there, no comparison.
SIMILAR_TROPHIES = 20
SIMILAR_MOST_TROPHIES = 300
SIMILAR_DEFENSES = 200
SIMILAR_FEWEST_DEFENSES = 50
# An earlier Legend day's comparison is read again once this old, so a
# repaired day shows through; at most a Season's days are kept.
PAST_DAY_SECONDS = 3600
# One earlier day's comparison is read at a time, as a first read reads
# every saved day (4.1 s on production on 14 October 2026); a request that
# waits longer than this for its turn is refused as busy, unless its day
# was read meanwhile.
PAST_DAY_WAIT_SECONDS = 8
# Armies on offense offers these windows; "season" covers its finished days.
OFFENSE_ARMY_DAYS = (3, army_types.OFFENSE_CARD_DAYS, "season")
_MAX_OPPONENTS = MAX_DAILY_ATTACKS

_BOARD_SQL = """
SELECT player.normalized_tag, ranked_day.start_trophies,
       day.attack_count, day.attack_gain, day.defense_count, day.defense_loss,
       day.defense_three_star_count, day.ranked_day_version_id,
       day.attack_three_star_count
FROM players AS player
JOIN LATERAL (
    SELECT attack_count, attack_gain, defense_count, defense_loss,
           defense_three_star_count, ranked_day_version_id,
           attack_three_star_count
    FROM api_player_daily_logs AS daily
    WHERE daily.player_id = player.id
      AND daily.ranked_day_start = %(day_start)s
    ORDER BY daily.version DESC
    LIMIT 1
) AS day ON true
LEFT JOIN ranked_day_versions AS ranked_day
    ON ranked_day.id = day.ranked_day_version_id
WHERE player.active
"""
_ZERO_SLOTS_SQL = """
SELECT id,
       COALESCE((input_evidence ->> 'zero_result_attack_slots')::int, 0),
       COALESCE((input_evidence ->> 'zero_result_defense_slots')::int, 0)
FROM ranked_day_versions
WHERE id = ANY(%s)
"""

_PROJECTION_PLAYERS_SQL = f"""
SELECT player.normalized_tag, player.id, recent.yesterday, recent.before
FROM players AS player
{projected_place.RECENT_ATTACKS_SQL}WHERE player.normalized_tag = ANY(%(tags)s)
"""

_NEWEST_LOGS_SQL = """
SELECT DISTINCT ON (daily.player_id) daily.player_id, daily.id
FROM api_player_daily_logs AS daily
WHERE daily.ranked_day_start = %(day_start)s
ORDER BY daily.player_id, daily.version DESC
"""
_LOG_REPORTS_SQL = """
SELECT daily.id, event ->> 'lens', event ->> 'battle_identity',
       (event ->> 'battle_timestamp')::timestamptz,
       event ->> 'trophy_change' <> '0'
FROM api_player_daily_logs AS daily
CROSS JOIN LATERAL jsonb_array_elements(CASE jsonb_typeof(daily.battles)
                                        WHEN 'array' THEN daily.battles
                                        ELSE '[]' END) AS event
WHERE daily.id = ANY(%s)
  AND event ->> 'battle_timestamp' ~ '^[0-9]{4}-[0-9][0-9]-[0-9][0-9]T'
  AND event ->> 'included' IS DISTINCT FROM 'false'
  AND event ->> 'valid' IS DISTINCT FROM 'false'
"""
_LOGS_A_READ = 2000
_DEFENSE_REPORT_TO_END = timedelta(seconds=155)

_PAST_DAY_SQL = """
SELECT ranked_day.start_trophies, day.defense_count,
       day.defense_count - COALESCE(day.defense_three_star_count, 0),
       day.defense_loss
FROM (
    SELECT DISTINCT ON (daily.player_id)
           daily.ranked_day_version_id, daily.defense_count,
           daily.defense_three_star_count, daily.defense_loss
    FROM api_player_daily_logs AS daily
    WHERE daily.ranked_day_start = %s
    ORDER BY daily.player_id, daily.version DESC
) AS day
JOIN ranked_day_versions AS ranked_day
    ON ranked_day.id = day.ranked_day_version_id
WHERE day.defense_count > 0 AND ranked_day.start_trophies IS NOT NULL
"""

_DAY_LOGS_SQL = """
SELECT DISTINCT ON (daily.player_id)
       player.normalized_tag, daily.attack_count, daily.defense_count,
       daily.defense_loss, daily.coverage, daily.battles, daily.published_at,
       ranked_day.start_trophies,
       COALESCE((ranked_day.input_evidence ->> 'zero_result_defense_slots')::int, 0),
       daily.state, daily.partial_reasons,
       daily.attack_gain,
       COALESCE((ranked_day.input_evidence ->> 'zero_result_attack_slots')::int, 0),
       daily.attack_three_star_count, daily.defense_three_star_count
FROM api_player_daily_logs AS daily
JOIN players AS player ON player.id = daily.player_id
LEFT JOIN ranked_day_versions AS ranked_day
    ON ranked_day.id = daily.ranked_day_version_id
WHERE player.normalized_tag = ANY(%(tags)s)
  AND daily.ranked_day_start = %(day_start)s
ORDER BY daily.player_id, daily.version DESC
"""


@dataclass(frozen=True)
class _Similar:
    """One Legend day's defenses by day start trophies, for comparing bases."""

    starts: list[int]
    defenses_below: list[int]
    held_below: list[int]
    lost_below: list[int]


def _similar(by_start: dict[int, _Defenses]) -> _Similar:
    """``by_start`` maps day start trophies to the day's defenses, held and lost."""
    starts = sorted(by_start)
    defenses_below, held_below, lost_below = [0], [0], [0]
    for value in starts:
        defenses = by_start[value]
        defenses_below.append(defenses_below[-1] + defenses.defenses)
        held_below.append(held_below[-1] + defenses.held)
        lost_below.append(lost_below[-1] + defenses.lost)
    return _Similar(starts, defenses_below, held_below, lost_below)


class _Defenses(NamedTuple):
    defenses: int
    held: int
    lost: int


class _Ends(NamedTuple):
    best: int
    worst: int


@dataclass(frozen=True)
class _Board:
    day_start: datetime
    computed_at: datetime
    ends: dict[str, _Ends]
    best_ends: list[int]
    worst_ends: list[int]
    similar: _Similar
    players: dict[str, LivePlayer]


class _Known(NamedTuple):
    """What a projection knew about one player: their day so far, what
    projected_place.activity calls them, and their id."""

    live: LivePlayer
    activity: int
    player_id: int | None


@dataclass(frozen=True)
class _Projection:
    """``scored`` is None while no history is saved."""

    day_start: datetime
    places: dict[str, int]
    scored: rank_predictor.BoardPrediction | None = None
    history: rank_history.History | None = None
    known: dict[str, _Known] | None = None
    attack_ends: dict[str, datetime] | None = None


class _ProjectionInputs(NamedTuple):
    tags: list[str]
    known: list[_Known]
    latest: list[datetime | None]
    examples: list[tuple[list[int], list[int], list[bool]]]
    history: rank_history.History | None
    attack_ends: dict[str, datetime]


def _open(used: Any, allowed: int) -> int:
    return max(0, allowed - (0 if used is None else int(used)))


def _live_player(
    start: Any, attacks: Any, gained: Any, defended: Any, lost: Any,
    triples: Any, lost_triples: Any, zero_attacks: int, zero_defenses: int,
) -> LivePlayer | None:
    """A published day so far, or None when it misses a count."""
    if None in (start, attacks, gained, defended, lost):
        return None
    return LivePlayer(
        start=int(start), trophies=int(start) + int(gained) - int(lost),
        attacks=int(attacks), defenses=int(defended), gain=int(gained), loss=int(lost),
        triples=int(triples or 0), lost_triples=int(lost_triples or 0),
        open_attacks=_open(int(attacks) + zero_attacks, MAX_DAILY_ATTACKS),
        open_defenses=_open(int(defended) + zero_defenses, MAX_DAILY_DEFENSES),
    )


def _attacked_at(player: LivePlayer, attacks: list[datetime], now: datetime) -> LivePlayer:
    """``player`` with when they last attacked and how often in 2 hours."""
    if not attacks:
        return player
    minutes = (now - max(attacks)).total_seconds() / 60
    return player._replace(
        minutes_since_attack=min(float(rank_predictor.NO_ATTACK_MINUTES), max(0.0, minutes)),
        attacks_2h=sum(at >= now - rank_predictor.RECENT for at in attacks),
    )


def _read_board(
    connection: Any,
    now: datetime,
    live: list[tuple[Any, ...]],
    slots: dict[int, tuple[int, int]],
) -> tuple[_Board, dict[int, tuple[int, int]]]:
    """The board for ``live``, the Live Leaderboard's rows, and the saved
    days' slots it used; ``slots`` holds those already read."""
    day_start = ranked_day_for(now).start
    days = {
        text_value(row[0]): row[1:]
        for row in connection.execute(_BOARD_SQL, {"day_start": day_start}).fetchall()
    }
    versions = {int(day[6]) for day in days.values() if day[6] is not None}
    unread = sorted(versions - slots.keys())
    if unread:
        slots = slots | {
            int(row[0]): (int(row[1]), int(row[2]))
            for row in connection.execute(_ZERO_SLOTS_SQL, (unread,)).fetchall()
        }
    slots = {version: slots[version] for version in versions if version in slots}
    ends: dict[str, _Ends] = {}
    players: dict[str, LivePlayer] = {}
    by_start: dict[int, _Defenses] = {}
    for row in live:
        tag, trophies = text_value(row[0]), row[2]
        start, attacks, gained, defended, lost, tripled, version, triples = days.get(
            tag, (None,) * 8
        )
        player = _live_player(
            start, attacks, gained, defended, lost, triples, tripled,
            *slots.get(-1 if version is None else int(version), (0, 0)),
        ) or LivePlayer.untouched(int(trophies))
        ends[tag] = _Ends(
            player.trophies + MAX_BATTLE_TROPHIES * player.open_attacks,
            player.trophies - MAX_BATTLE_TROPHIES * player.open_defenses,
        )
        players[tag] = player
        if defended and start is not None:
            started = int(start)
            seen = by_start.get(started, _Defenses(0, 0, 0))
            by_start[started] = _Defenses(
                seen.defenses + int(defended),
                seen.held + int(defended) - int(tripled or 0),
                seen.lost + int(lost),
            )
    return _Board(
        day_start=day_start,
        computed_at=now,
        ends=ends,
        best_ends=sorted(end.best for end in ends.values()),
        worst_ends=sorted(end.worst for end in ends.values()),
        similar=_similar(by_start),
        players=players,
    ), slots


def _in_background(read: Callable[[], None]) -> None:
    Thread(target=read, name="dashboard-board", daemon=True).start()


_Reports = tuple[tuple[bool, str, datetime, bool], ...]


def _latest_change(reports: _Reports, attack_ends: dict[str, datetime]) -> datetime | None:
    """When the newest of a player's ``reports`` that moved their trophies
    ended, by the Daily board's rule: at the attacker's report, from the
    attacker's own log whether or not they are on the board, else 155
    seconds after the defender's."""
    return max(
        (at if attack else attack_ends.get(battle, at + _DEFENSE_REPORT_TO_END)
         for attack, battle, at, moved in reports if moved),
        default=None,
    )


def _latest_changes(
    connection: Any, day_start: datetime, reports: dict[int, _Reports]
) -> tuple[
    dict[int, datetime | None], dict[int, list[datetime]], dict[str, datetime],
    dict[int, _Reports],
]:
    """Each player's ``_latest_change`` today, when each attacked and when
    each attack ended, by battle. ``reports`` holds the logs already read
    and comes back with only today's newest."""
    newest = dict(connection.execute(_NEWEST_LOGS_SQL, {"day_start": day_start}).fetchall())
    kept = {log: reports[log] for log in newest.values() if log in reports}
    unread = [log for log in newest.values() if log not in kept]
    read: dict[int, list[tuple[bool, str, datetime, bool]]] = {log: [] for log in unread}
    for first in range(0, len(unread), _LOGS_A_READ):
        for log, lens, battle, at, moved in connection.execute(
            _LOG_REPORTS_SQL, (unread[first : first + _LOGS_A_READ],)
        ):
            read[log].append((lens == "offense", text_value(battle), at, moved is True))
    kept |= {log: tuple(events) for log, events in read.items()}
    attack_ends = {
        battle: at
        for events in kept.values()
        for attack, battle, at, _ in events
        if attack
    }
    latest = {
        player: _latest_change(kept[log], attack_ends) for player, log in newest.items()
    }
    attacked = {
        player: [at for attack, _, at, _ in kept[log] if attack]
        for player, log in newest.items()
    }
    return latest, attacked, attack_ends, kept


def _projection_inputs(
    connection: Any, now: datetime, board: _Board, reports: dict[int, _Reports]
) -> tuple[_ProjectionInputs | None, dict[int, _Reports]]:
    """What ``board``'s projection is worked out from, or None before any
    day's examples are saved, and ``_latest_changes``'s logs read."""
    examples = projected_place.read_examples(connection, now)
    if examples is None or not board.players:
        return None, reports
    tags = list(board.players)
    players = {
        text_value(row[0]): row[1:]
        for row in connection.execute(
            _PROJECTION_PLAYERS_SQL, {"tags": tags, "day_start": board.day_start}
        ).fetchall()
    }
    latest, attacked, attack_ends, reports = _latest_changes(
        connection, board.day_start, reports
    )
    known = []
    for tag, live in board.players.items():
        player_id, yesterday, before = players.get(tag, (None, 0, 0))
        known.append(_Known(
            _attacked_at(live, attacked.get(player_id, []), now),
            projected_place.activity(int(yesterday), int(before)),
            None if player_id is None else int(player_id),
        ))
    return _ProjectionInputs(
        tags,
        known,
        [None if player.player_id is None else latest.get(player.player_id)
         for player in known],
        examples,
        rank_history.read_history(connection, now),
        attack_ends,
    ), reports


_child: ProcessPoolExecutor | None = None
_child_lock = Lock()


def _in_child_process(function: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """``function(*args, **kwargs)`` in a separate Python process, started
    once and kept, so its seconds of calculation never hold up this
    process's requests. One that died is started again next time."""
    global _child
    with _child_lock:
        if _child is None:
            _child = ProcessPoolExecutor(
                1, mp_context=multiprocessing.get_context("spawn")
            )
        child = _child
    try:
        return child.submit(function, *args, **kwargs).result()
    except BrokenProcessPool:
        with _child_lock:
            if _child is child:
                _child = None
        raise


class PastDayBusy(Exception):
    """Another earlier Legend day's comparison is being read."""


class DashboardBoard:
    """The board for rank ranges and held share, read in the background at
    most once every ``seconds``, one read at a time, so no request waits for
    it unless it asks to, and the projected places worked out after each
    read, one at a time. ``run`` starts a read; tests pass one that reads at
    once. ``compute`` runs the projection's calculation."""

    def __init__(
        self,
        live_board: LiveBoardCache | None = None,
        *,
        seconds: float = BOARD_SECONDS,
        run: Callable[[Callable[[], None]], None] = _in_background,
        clock: Callable[[], float] = time.monotonic,
        compute: Callable[..., Any] = _in_child_process,
    ) -> None:
        self._live_board = live_board or LiveBoardCache()
        self._seconds = seconds
        self._run = run
        self._clock = clock
        self._compute = compute
        self._lock = Lock()
        self._read_done = Condition(self._lock)
        self._board: _Board | None = None
        self._read_at = float("-inf")
        self._next_read = float("-inf")
        self._reading = False
        self._tried_day: datetime | None = None
        self._slots: dict[int, tuple[int, int]] = {}
        self._projection: _Projection | None = None
        self._projected_at = float("-inf")
        self._projecting = False
        self._reports: dict[int, _Reports] = {}
        self._checkpoint: tuple[datetime, int] | None = None
        self._past: dict[datetime, tuple[float, _Similar]] = {}
        self._past_read = Lock()

    def current(
        self, database: ApiDatabase, now: datetime, *, wait: float = 0
    ) -> _Board | None:
        """Today's newest board, or None while today's first read runs or
        once the newest is too old, after waiting up to ``wait`` seconds for
        today's read. A due read starts in the background."""
        day_start = ranked_day_for(now).start
        until = time.monotonic() + wait

        def shown() -> _Board | None:
            board = self._board
            if (
                board is None
                or board.day_start != day_start
                or self._clock() >= self._read_at + BOARD_MAX_AGE_SECONDS
            ):
                return None
            return board

        while True:
            with self._lock:
                start = not self._reading and (
                    self._clock() >= self._next_read or self._tried_day != day_start
                )
                if start:
                    self._reading, self._tried_day = True, day_start
            if start:
                self._run(lambda: self._read(database, now))
            with self._lock:
                self._read_done.wait_for(
                    lambda: shown() is not None or not self._reading,
                    max(0.0, until - time.monotonic()),
                )
                if (
                    shown() is not None
                    or self._tried_day == day_start
                    or time.monotonic() >= until
                ):
                    return shown()

    def _read(self, database: ApiDatabase, now: datetime) -> None:
        try:
            live = self._live_board.current(database, now, wait=None).rows
            with database.pool.connection() as connection:
                # Only until the block's commit: the pool's requests keep 10 s.
                connection.execute(
                    "SELECT set_config('statement_timeout', %s, true)",
                    (BOARD_STATEMENT_TIMEOUT,),
                )
                board, slots = _read_board(connection, now, live, self._slots)
        except Exception as error:  # noqa: BLE001 - read again at the next turn
            print(
                json.dumps(
                    {
                        "event": "dashboard_board",
                        "status": "failed",
                        "error": type(error).__name__,
                    }
                ),
                flush=True,
            )
            with self._lock:
                self._next_read = self._clock() + self._seconds
                self._reading = False
                self._read_done.notify_all()
            return
        with self._lock:
            self._board, self._slots = board, slots
            self._read_at = self._clock()
            self._next_read = self._read_at + self._seconds
            self._reading = False
            self._read_done.notify_all()
            project, self._projecting = not self._projecting, True
        while project:
            projection = self._project(database, board)
            with self._lock:
                if projection is not None:
                    self._projection = projection
                    self._projected_at = self._clock()
                newest = self._board or board
                project, board = newest is not board, newest
                self._projecting = project
                self._read_done.notify_all()

    def _project(self, database: ApiDatabase, board: _Board) -> _Projection | None:
        """``board``'s projected places, or None when they could not be
        worked out: the last ones are kept until they are too old."""
        try:
            with database.pool.connection() as connection:
                inputs, self._reports = _projection_inputs(
                    connection, board.computed_at, board, self._reports
                )
            if inputs is None:
                return _Projection(board.day_start, {})
            tags, known, latest, examples, history, attack_ends = inputs
            live = [player.live for player in known]
            activities = [player.activity for player in known]
            # Projections from the same minute imagine the same days.
            seed = int(board.computed_at.timestamp()) // 60
            if history is None:
                middles = self._compute(
                    projected_place.middle_places,
                    [player.trophies for player in live],
                    [player.open_attacks for player in live],
                    [player.open_defenses for player in live],
                    activities, latest, tags, examples, seed=seed,
                )
                return _Projection(board.day_start, dict(zip(tags, middles, strict=True)))
            ids = [player.player_id for player in known]
            scored = self._compute(
                rank_predictor.predict_board, board.computed_at, tags, live, activities,
                latest, ids, examples, history, seed=seed,
            )
            self._keep_checkpoint(database, board.day_start, scored, ids)
            return _Projection(
                board.day_start, scored.places, scored, history,
                dict(zip(tags, known, strict=True)), attack_ends,
            )
        except Exception as error:  # noqa: BLE001 - tried again after the next read
            print(
                json.dumps(
                    {
                        "event": "dashboard_projection",
                        "status": "failed",
                        "error": type(error).__name__,
                    }
                ),
                flush=True,
            )
            return None

    def _keep_checkpoint(
        self, database: ApiDatabase, day_start: datetime,
        scored: rank_predictor.BoardPrediction, ids: list[int | None],
    ) -> None:
        """Save the first projection of each checkpoint hour, so the worker
        can compare it with the finished day. The dashboard never needs it,
        so a failure is only reported."""
        slot = rank_predictor.checkpoint_slot(scored.computed_at)
        if slot is None or self._checkpoint == (day_start, slot):
            return
        try:
            with database.pool.connection() as connection:
                rank_predictor.save_checkpoint(connection, day_start, slot, scored, ids)
        except Exception as error:  # noqa: BLE001 - tried again with the next projection
            print(
                json.dumps({
                    "event": "rank_predictor_checkpoint", "status": "failed",
                    "error": type(error).__name__,
                }),
                flush=True,
            )
            return
        self._checkpoint = (day_start, slot)

    def past_day(self, database: ApiDatabase, day_start: datetime) -> _Similar:
        """An earlier Legend day's defenses for comparing bases, read once
        an hour at most: every player's with a saved day, as a finished day
        has no Live Leaderboard. One read runs at a time, whatever the day,
        so they hold one database connection between them; others wait
        without one, and PastDayBusy after PAST_DAY_WAIT_SECONDS unless
        their day was read meanwhile."""

        def kept() -> _Similar | None:
            with self._lock:
                read = self._past.get(day_start)
            if read is None or self._clock() >= read[0] + PAST_DAY_SECONDS:
                return None
            return read[1]

        similar = kept()
        if similar is not None:
            return similar
        if not self._past_read.acquire(timeout=PAST_DAY_WAIT_SECONDS):
            similar = kept()
            if similar is not None:
                return similar
            raise PastDayBusy
        try:
            similar = kept()
            if similar is not None:
                return similar
            by_start: dict[int, _Defenses] = {}
            with database.pool.connection() as connection:
                rows = connection.execute(_PAST_DAY_SQL, (day_start,)).fetchall()
            for start, defended, held, lost in rows:
                started = int(start)
                seen = by_start.get(started, _Defenses(0, 0, 0))
                by_start[started] = _Defenses(
                    seen.defenses + int(defended),
                    seen.held + int(held),
                    seen.lost + int(lost or 0),
                )
            similar = _similar(by_start)
            with self._lock:
                self._past[day_start] = (self._clock(), similar)
                for old in sorted(self._past)[:-(SEASON_DURATION // RANKED_DAY_DURATION)]:
                    del self._past[old]
            return similar
        finally:
            self._past_read.release()

    def projection(
        self, now: datetime, tag: str, *, wait: float = 0
    ) -> _Projection | None:
        """Today's newest projected places, or None before the first of the
        Legend day or once the newest is too old, after waiting up to
        ``wait`` seconds while ``tag``'s place is being worked out."""
        day_start = ranked_day_for(now).start

        def shown() -> _Projection | None:
            projection = self._projection
            if (
                projection is None
                or projection.day_start != day_start
                or self._clock() >= self._projected_at + BOARD_MAX_AGE_SECONDS
            ):
                return None
            return projection

        def placed() -> bool:
            projection = shown()
            return projection is not None and tag in projection.places

        with self._lock:
            self._read_done.wait_for(
                lambda: placed() or not self._projecting, max(0.0, wait)
            )
            return shown()


def rank_range(board: _Board, tag: str) -> dict[str, int] | None:
    """The best and worst rank ``tag`` can still finish today on, or None off the board."""
    ends = board.ends.get(tag)
    if ends is None:
        return None
    surely_above = len(board.worst_ends) - bisect_right(board.worst_ends, ends.best)
    maybe_above_or_self = len(board.best_ends) - bisect_left(board.best_ends, ends.worst)
    return {"best": surely_above + 1, "worst": maybe_above_or_self}


def projected_rank(
    board: _Board, projection: _Projection | None, tag: str
) -> int | None:
    """The place ``tag`` is projected to finish today on, inside its rank
    range; None off the board or without a projection for it."""
    outer = rank_range(board, tag)
    middle = None if projection is None else projection.places.get(tag)
    if outer is None or middle is None:
        return None
    return min(outer["worst"], max(outer["best"], middle))


def similar_held(board: _Similar, trophies: int | None) -> dict[str, int] | None:
    """The day's held and all defenses, and the trophies those defenses lost,
    of players whose day started within 20 trophies of ``trophies``, widened
    evenly until there are 200 defenses but never past 300. None under 50
    defenses there, or when ``trophies`` is unknown."""
    if trophies is None:
        return None

    def within(reach: int) -> tuple[int, int, int]:
        low = bisect_left(board.starts, trophies - reach)
        high = bisect_right(board.starts, trophies + reach)
        return (
            board.held_below[high] - board.held_below[low],
            board.defenses_below[high] - board.defenses_below[low],
            board.lost_below[high] - board.lost_below[low],
        )

    reach = SIMILAR_TROPHIES
    if within(reach)[1] < SIMILAR_DEFENSES:
        narrow, reach = reach, SIMILAR_MOST_TROPHIES
        while reach - narrow > 1:
            middle = (narrow + reach) // 2
            if within(middle)[1] < SIMILAR_DEFENSES:
                narrow = middle
            else:
                reach = middle
    held, defenses, lost = within(reach)
    return (
        {"held": held, "defenses": defenses, "lost": lost}
        if defenses >= SIMILAR_FEWEST_DEFENSES
        else None
    )


def _battles_known(day: tuple[Any, ...]) -> bool:
    """Whether a published day can average the automatic loss, by the
    worker's rule (ranked_day_inputs.load_previous_day): continuous logs, a
    saved Legend day and no 9th attack or defense."""
    reasons = day[10] if isinstance(day[10], list) else []
    return (
        day[4] == "complete"
        and day[9] in {"Complete", "Partial"}
        and not any(
            reason in CHAIN_BREAK_REASONS
            or str(reason).startswith("ranked_day_state:")
            for reason in reasons
        )
    )


def _automatic_defense(
    today: tuple[Any, ...] | None,
    previous: tuple[Any, ...] | None,
    *,
    season_first_day: bool,
) -> tuple[int | None, int | None]:
    """Open defense slots at Reset and the game's loss for each, as the worker
    charges it (loss_rule.automatic_defense_loss). The loss is None
    unless both days' battles are known."""
    if today is None:
        return None, None
    defenses = int(today[2] or 0) + int(today[8] or 0)
    open_slots = max(0, MAX_DAILY_DEFENSES - defenses)
    if not 1 <= defenses < MAX_DAILY_DEFENSES or today[4] != "complete":
        return open_slots, None
    loss = int(today[3] or 0)
    previous_defenses = previous_loss = 0
    if not season_first_day:
        if previous is None or not _battles_known(previous) or previous[2] is None:
            return open_slots, None
        previous_defenses = int(previous[2]) + int(previous[8] or 0)
        previous_loss = int(previous[3] or 0)
    return open_slots, (previous_loss + loss) // (previous_defenses + defenses)


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.astimezone(UTC).isoformat()


def _opponents(
    connection: Any,
    tag: str,
    own: tuple[Any, ...] | None,
    day_start: datetime,
    compare: Callable[[int | None], dict[str, int] | None],
) -> list[dict[str, Any]]:
    """The bases ``tag`` attacked in ``own``, its latest log of the Legend
    day ``day_start``, in the order they happened: each with its defenses
    that day and ``compare``'s comparison for its Reset trophies."""
    attacks, _ = screen_events(None if own is None else own[5])
    attacks = sorted(attacks[:_MAX_OPPONENTS], key=lambda event: event["battle_timestamp"])
    opponent_tags = sorted({event["opponent"]["tag"] for event in attacks})
    opponent_rows = {
        text_value(row[0]): row
        for row in connection.execute(
            _DAY_LOGS_SQL, {"tags": opponent_tags, "day_start": day_start}
        ).fetchall()
    } if opponent_tags else {}

    opponents = []
    for attack in attacks:
        opponent_tag = attack["opponent"]["tag"]
        row = opponent_rows.get(opponent_tag)
        _, defended = screen_events(None if row is None else row[5])
        defenses = [
            {
                "stars": event["stars"],
                "trophy_change": event["trophy_change"],
                "yours": event["opponent"]["tag"] == tag,
                "at": event["battle_timestamp"],
            }
            for event in defended
        ]
        if not any(defense["yours"] for defense in defenses):
            defenses.append({
                "stars": attack["stars"],
                "trophy_change": -attack["trophy_change"] if attack["stars"] else 0,
                "yours": True,
                "at": attack["battle_timestamp"],
            })
        defenses.sort(key=lambda defense: defense["at"])
        reset_trophies = None if row is None or row[7] is None else int(row[7])
        opponents.append(
            {
                "tag": opponent_tag,
                "name": attack["opponent"]["name"],
                "reset_trophies": reset_trophies,
                "hit": {
                    "stars": attack["stars"],
                    "destruction_percentage": attack["destruction_percentage"],
                    "trophy_change": attack["trophy_change"],
                    "battle_timestamp": attack["battle_timestamp"],
                },
                "defenses": [
                    {key: defense[key] for key in ("stars", "trophy_change", "yours")}
                    for defense in defenses
                ],
                "observed_at": None if row is None else _iso(row[6]),
                "legends_held": compare(reset_trophies),
            }
        )
    return opponents


def _known(database: ApiDatabase, tag: str) -> bool:
    """Whether Clash Lens has the player, asked before any shared board read."""
    with database.pool.connection() as connection:
        return connection.execute(
            "SELECT 1 FROM players WHERE normalized_tag = %s", (tag,)
        ).fetchone() is not None


def _shown_projection(
    board: _Board | None, projection: _Projection | None, tag: str,
    today: tuple[Any, ...] | None,
) -> dict[str, Any]:
    """``tag``'s projected place, Likely range and finish odds, inside their
    rank range, worked out again when ``today``, their newest log, has a
    battle the projection missed. A finish that range already makes certain
    or impossible has no odds."""
    outer = None if board is None else rank_range(board, tag)
    place = None if board is None else projected_rank(board, projection, tag)
    shown = {"rank_range": outer, "projected_rank": place, "likely_range": None,
             "milestone_odds": None}
    if outer is None or place is None or projection.scored is None:
        return shown
    scored = projection.scored
    live, activity, player_id = projection.known[tag]
    fresh = None if today is None else _live_player(
        today[7], today[1], today[11], today[2], today[3], today[13], today[14],
        int(today[12]), int(today[8]),
    )
    if fresh is not None and (fresh.trophies, fresh.open_attacks, fresh.open_defenses) != (
        live.trophies, live.open_attacks, live.open_defenses
    ):
        reports = tuple(
            (attack, event["battle_id"], datetime.fromisoformat(event["battle_timestamp"]),
             event["trophy_change"] != 0)
            for attack, events in zip((True, False), screen_events(today[5]), strict=True)
            for event in events
        )
        fresh = _attacked_at(
            fresh, [at for attack, _, at, _ in reports if attack], scored.computed_at
        )
        place, likely, odds = rank_predictor.rescore(
            scored, projection.history, tag, fresh, activity, player_id,
            _latest_change(reports, projection.attack_ends),
        )
    else:
        likely, odds = scored.likely[tag], scored.odds[tag]
    low, high = outer["best"], outer["worst"]
    place, best, worst = (min(high, max(low, value)) for value in (place, *likely))
    return shown | {
        "projected_rank": place,
        "likely_range": {"best": min(place, best), "worst": max(place, worst)},
        "milestone_odds": [odd for odd in odds if low <= odd["rank"] < high],
    }


def get_player_today(
    database: ApiDatabase,
    board_cache: DashboardBoard,
    tag: str,
    *,
    now: datetime,
    board_wait: float = 0,
) -> dict[str, Any] | None:
    """One player's dashboard numbers for today, or None for an unknown tag.
    ``opponents`` is None until the player's log for today is published; the
    range and comparisons are None while the shared board is unavailable,
    after waiting up to ``board_wait`` seconds for it, the projected place
    also while its projection is worked out, within the same wait, and
    ``board_computed_at`` says when the board was read.
    ``projected_rank_pending`` says the player's place is still to be worked
    out, so the dashboard asks again."""
    if not _known(database, tag):
        return None
    day = ranked_day_for(now)
    until = time.monotonic() + board_wait
    board = board_cache.current(database, now, wait=board_wait)
    projection = None
    pending = False
    if board is not None and tag in board.ends:
        projection = board_cache.projection(now, tag, wait=until - time.monotonic())
        pending = projection is None or (
            bool(projection.places) and tag not in projection.places
        )
    with database.pool.connection() as connection:
        own_rows = {
            text_value(row[0]): row
            for row in connection.execute(
                _DAY_LOGS_SQL, {"tags": [tag], "day_start": day.start}
            ).fetchall()
        }
        today = own_rows.get(tag)
        previous = None
        if day.day_number > 1:
            previous = next(
                iter(
                    connection.execute(
                        _DAY_LOGS_SQL,
                        {"tags": [tag], "day_start": day.start - timedelta(days=1)},
                    ).fetchall()
                ),
                None,
            )
        opponents = _opponents(
            connection,
            tag,
            today,
            day.start,
            lambda trophies: None
            if board is None
            else similar_held(board.similar, trophies),
        )

    open_defenses, auto_each = _automatic_defense(
        today, previous, season_first_day=day.day_number == 1
    )
    return {
        "tag": tag,
        "calendar": calendar_payload(now),
        "ranked_day_start": _iso(day.start),
        "season_day_number": day.day_number,
        "board_computed_at": None if board is None else _iso(board.computed_at),
        **_shown_projection(board, projection, tag, today),
        "projected_rank_pending": pending,
        "open_defenses": open_defenses,
        "automatic_defense_each": auto_each,
        "opponents": None if today is None else opponents,
    }


def get_player_bases(
    database: ApiDatabase,
    board_cache: DashboardBoard,
    tag: str,
    *,
    day_number: int,
    now: datetime,
) -> dict[str, Any] | None:
    """Bases you attacked on an earlier Legend day of this Season, Day
    ``day_number``, as today's read shows them for today, or None for an
    unknown tag. Each base is compared with every player's defenses that day
    at similar trophies. ``opponents`` is None when the player has no log
    that day. Raises ValueError for a day that is not an earlier one."""
    today = ranked_day_for(now)
    if not 1 <= day_number < today.day_number:
        raise ValueError("not an earlier Legend day of this Season")
    if not _known(database, tag):
        return None
    day_start = today.start - (today.day_number - day_number) * RANKED_DAY_DURATION
    similar = board_cache.past_day(database, day_start)
    with database.pool.connection() as connection:
        own = next(
            iter(
                connection.execute(
                    _DAY_LOGS_SQL, {"tags": [tag], "day_start": day_start}
                ).fetchall()
            ),
            None,
        )
        opponents = None
        if own is not None:
            opponents = _opponents(
                connection, tag, own, day_start,
                lambda trophies: similar_held(similar, trophies),
            )
    return {
        "tag": tag,
        "season_day_number": day_number,
        "ranked_day_start": _iso(day_start),
        "opponents": opponents,
    }


class _Counts(NamedTuple):
    battles: int
    three_stars: int
    trophies: int


_Totals = dict[int, _Counts]
_UNNAMED = frozenset({army_types.OTHER, army_types.UNREADABLE})


def _add_outcomes(totals: _Totals, rows: list[tuple[str, int, int, int, int]]) -> None:
    for lens, type_id, stars, destruction, battles in rows:
        allocation = allocate_trophies(stars, destruction)
        trophies = (
            allocation.attacker_gain if lens == "offense" else allocation.defender_loss
        )
        counted = totals.get(type_id, _Counts(0, 0, 0))
        totals[type_id] = _Counts(
            battles=counted.battles + battles,
            three_stars=counted.three_stars + (battles if stars == 3 else 0),
            trophies=counted.trophies + battles * trophies,
        )


def _outcome(counts: list[int] | _Counts) -> dict[str, int]:
    return dict(zip(("battles", "three_stars", "trophies"), counts, strict=True))


def _total(totals: _Totals) -> dict[str, int]:
    return _outcome(
        _Counts(
            sum(count.battles for count in totals.values()),
            sum(count.three_stars for count in totals.values()),
            sum(count.trophies for count in totals.values()),
        )
    )


class _ArmyDay(NamedTuple):
    start: datetime
    season_id: str
    day_number: int
    marker: str


def covered_army_days(
    connection: Any,
    player_id: int,
    window: list[datetime],
    *,
    counted: bool,
    matched: bool = False,
) -> list[_ArmyDay]:
    """The Legend days of ``window``, oldest first, whose army records are
    complete, with ``counted`` also counted by the worker, and whose newest
    saved daily log for this player is Complete with complete coverage, with
    ``matched`` also showing exactly the attacks in the army records, each
    with the army code its newest saved army has: a report repeated with the
    same code changes nothing, one with another code or none waits for the
    rebuild.
    None until every saved army has its type under the current rules."""
    if not army_types.rules_ready(connection):
        return []
    return [
        _ArmyDay(start, text_value(season_id), int(day_number), text_value(marker))
        for start, season_id, day_number, marker in connection.execute(
            """
            SELECT day.ranked_day_start, day.official_season_id,
                   day.season_day_number, day.fact_input_hash
            FROM army_analytics_completed_days AS day
            WHERE day.ranked_day_start = ANY(%s::timestamptz[])
              AND (NOT %s OR EXISTS (
                  SELECT 1 FROM army_type_counted_days AS counted
                  WHERE counted.ranked_day_start = day.ranked_day_start
                    AND counted.fact_input_hash = day.fact_input_hash
              ))
              AND (
                  SELECT daily.state = 'Complete'
                         AND daily.coverage = 'complete'
                         AND (NOT %s OR NOT EXISTS (
                             SELECT 1
                             FROM (
                                 SELECT * FROM jsonb_to_recordset(daily.battles) AS event(
                                     battle_id bigint, lens text, included boolean,
                                     stars integer, destruction_percentage integer
                                 )
                                 WHERE lens = 'offense' AND included IS NOT FALSE
                             ) AS logged
                             FULL JOIN (
                                 SELECT * FROM army_analytics_battle_facts AS fact
                                 WHERE fact.is_current AND fact.lens = 'offense'
                                   AND fact.official_season_id = day.official_season_id
                                   AND fact.season_day_number = day.season_day_number
                                   AND fact.population_player_id = daily.player_id
                             ) AS saved USING (battle_id, stars, destruction_percentage)
                             LEFT JOIN battle_army_decodes AS used
                               ON used.id = saved.decode_id
                             WHERE logged.battle_id IS NULL OR saved.battle_id IS NULL
                                OR EXISTS (
                                    SELECT 1
                                    FROM (
                                        SELECT raw_code FROM battle_army_decodes
                                        WHERE battle_id = saved.battle_id
                                          AND perspective = 'attacker'
                                          AND is_active AND decoder_version = %s
                                        ORDER BY id DESC LIMIT 1
                                    ) AS newest
                                    WHERE newest.raw_code IS DISTINCT FROM used.raw_code
                                )
                         ))
                  FROM api_player_daily_logs AS daily
                  WHERE daily.player_id = %s
                    AND daily.ranked_day_start = day.ranked_day_start
                  ORDER BY daily.version DESC
                  LIMIT 1
              )
            ORDER BY day.ranked_day_start
            """,
            (window, counted, matched, DECODER_VERSION, player_id),
        ).fetchall()
    ]


def _own_totals(
    connection: Any, player_id: int, covered: list[_ArmyDay], lens: str
) -> _Totals:
    seasons: dict[str, list[int]] = {}
    for day in covered:
        seasons.setdefault(day.season_id, []).append(day.day_number)
    totals: _Totals = {}
    for season_id, day_numbers in seasons.items():
        _add_outcomes(totals, army_types.read_type_outcomes(
            connection, season_id=season_id, day_numbers=day_numbers,
            lens=lens, player_id=player_id,
        ))
    return totals


class ArmyDays:
    """Each counted Legend day's attacks or defenses per army type across
    every tracked player, read from the worker's saved counts and kept until
    the day is counted again or the type rules change."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._days: dict[
            tuple[str, datetime], tuple[tuple[str, str], dict[int, list[int]]]
        ] = {}

    def totals(
        self, connection: Any, days: list[tuple[datetime, str]], lens: str = "offense"
    ) -> list[dict[int, list[int]]]:
        """Totals for each (day start, completed-day marker), reading only the
        days not kept yet, in the snapshot that found those markers."""
        with self._lock:
            missing = [
                start for start, marker in days
                if self._days.get((lens, start), (None,))[0]
                != (marker, army_types.RULES_VERSION)
            ]
            if missing:
                read = army_types.read_day_totals(connection, missing, lens)
                for start, marker in days:
                    if start in read:
                        self._days[(lens, start)] = (
                            (marker, army_types.RULES_VERSION), read[start]
                        )
                for key in sorted(self._days, key=lambda key: key[1])[
                    : -4 * SEASON_DAY_COUNT
                ]:
                    del self._days[key]
            return [self._days[(lens, start)][1] for start, _marker in days]


def get_player_armies(
    database: ApiDatabase,
    army_days: ArmyDays,
    tag: str,
    *,
    lens: str,
    days: int | Literal["season"],
    now: datetime,
) -> dict[str, Any] | None:
    """One player's attacks or defenses per army type over the last ``days``
    finished Legend days of this Season, or with "season" all of them, beside
    every tracked player's with each type; None for an unknown tag. A number
    of ``days`` comes back as asked, even when fewer have finished; "season"
    comes back as how many have.

    Only days whose army records are complete, for attacks also counted by
    the worker, and whose newest saved daily log for this player is Complete
    with complete coverage, count, and only once every saved army has its type
    under the current rules: ``covered_days`` names them. Known limit: a
    corrected day counts as soon as its newest log is published, so until that
    day's army records are rebuilt it shows the earlier build's battles.

    Every tracked player's defenses count only once the worker has counted
    every covered day for that day's build; until then ``legends_total`` and
    each defense row's ``legends`` are None.
    """
    ranked_day = ranked_day_for(now)
    today = ranked_day.start
    finished = ranked_day.day_number - 1
    span = finished if days == "season" else days
    window = [
        today - timedelta(days=offset) for offset in range(min(span, finished), 0, -1)
    ]
    with database.pool.connection() as connection, connection.transaction():
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        player = connection.execute(
            "SELECT id FROM players WHERE normalized_tag = %s", (tag,)
        ).fetchone()
        if player is None:
            return None
        player_id = int(player[0])
        covered = covered_army_days(
            connection, player_id, window, counted=lens == "offense"
        )
        mine = _own_totals(connection, player_id, covered, lens)
        markers = [(day.start, day.marker) for day in covered]
        legend_days = army_days.totals(connection, markers, lens) if (
            lens == "offense" or army_types.all_counted(connection, markers, lens)
        ) else []

    rows = [
        {
            "type_id": type_id,
            "name": army_types.TYPE_NAMES.get(type_id, f"Type {type_id}"),
            **_outcome(counts),
        }
        for type_id, counts in mine.items()
        if type_id not in _UNNAMED
    ]
    rows.sort(key=lambda row: (
        -row["trophies"] if lens == "defense" else 0, -row["battles"], row["type_id"]
    ))
    width = 2 if lens == "offense" else 3
    legends: dict[int, list[int]] = {}
    for day in legend_days:
        for type_id, counts in day.items():
            total = legends.setdefault(type_id, [0] * width)
            for index, value in enumerate(counts):
                total[index] += value
    for row in rows:
        counts = legends.get(row["type_id"], [0] * width)
        row["legends"] = (
            {"battles": counts[0], "three_stars": counts[1]} if lens == "offense"
            else _outcome(counts) if legend_days else None
        )
    result = {
        "tag": tag,
        "lens": lens,
        "calendar": calendar_payload(now),
        "days": span,
        **({"season": True} if days == "season" else {}),
        "covered_days": [_iso(day.start) for day in covered],
        "rows": rows,
        "total": _total(mine),
    }
    if lens == "defense":
        result["legends_total"] = _outcome(
            [sum(counts[index] for counts in legends.values()) for index in range(3)]
        ) if legend_days else None
    return result


def get_player_army_seasons(
    database: ApiDatabase, tag: str, *, now: datetime
) -> dict[str, Any] | None:
    """One player's own attacks per army type this Season beside last Season;
    None for an unknown tag.

    Each side counts its Season's finished Legend days under get_player_armies'
    rules, with two differences. A day need not be counted by the worker: those
    counts only feed the comparison with every tracked player, and a day
    rebuilt more than 7 days later, once a new Season has begun, is never
    counted again (8 of 28 days on 23 December 2026). And a corrected day waits
    until its army records are rebuilt: the attacks in them must be the ones in
    the player's newest saved daily log, with their newest saved armies.

    ``days`` is how many days have finished and ``covered_days`` names those
    that count. A side without one has None, never zeros, for its total and in
    every row; each total also counts the attacks whose army has no name.
    """
    ranked_day = ranked_day_for(now)
    finished = {
        "this_season": (ranked_day.season_start, ranked_day.day_number - 1),
        "last_season": (ranked_day.season_start - SEASON_DURATION, SEASON_DAY_COUNT),
    }
    covered: dict[str, list[_ArmyDay]] = {}
    totals: dict[str, _Totals] = {}
    with database.pool.connection() as connection, connection.transaction():
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        player = connection.execute(
            "SELECT id FROM players WHERE normalized_tag = %s", (tag,)
        ).fetchone()
        if player is None:
            return None
        for side, (start, days) in finished.items():
            covered[side] = covered_army_days(
                connection, int(player[0]),
                [start + offset * RANKED_DAY_DURATION for offset in range(days)],
                counted=False, matched=True,
            )
            totals[side] = _own_totals(
                connection, int(player[0]), covered[side], "offense"
            )
    types = {type_id for mine in totals.values() for type_id in mine} - _UNNAMED
    unused = _Counts(0, 0, 0)
    return {
        "tag": tag,
        "calendar": calendar_payload(now),
        **{
            side: {
                "season": season_bounds_payload(str(int(start.timestamp()))),
                "days": days,
                "covered_days": [_iso(day.start) for day in covered[side]],
                "total": _total(totals[side]) if covered[side] else None,
            }
            for side, (start, days) in finished.items()
        },
        "rows": [
            {
                "type_id": type_id,
                "name": army_types.TYPE_NAMES.get(type_id, f"Type {type_id}"),
                **{
                    side: _outcome(totals[side].get(type_id, unused))
                    if covered[side] else None
                    for side in finished
                },
            }
            for type_id in sorted(types, key=lambda type_id: (
                *(-totals[side].get(type_id, unused).battles for side in finished),
                type_id,
            ))
        ],
    }
