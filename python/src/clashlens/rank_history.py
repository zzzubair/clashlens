"""What the rank predictor (rank_predictor.py) knows about each player before
the day starts, kept up to date on the worker's maintenance timer.

``rank_predictor_days`` keeps one row for each of the last 30 finished Legend
days: every Daily board player's battles that day as a few counts.
``rank_predictor_history`` turns those days into one row of numbers per
player: how much their attacks win and their defenses lose lately, how many
attacks they use and by when, their places on earlier boards and whether they
changed army.

Reading a day's battles took 33 to 119 s on production in December 2026, and
the same timer publishes the Reset's boards. So each turn reads at most one
day, turns are 5 minutes apart, and none runs from 04:30 to 07:00 UTC. A first
run therefore needs about 3 hours for its 30 days, and until then the
dashboard keeps its 7-day projected places. A day is read again once a
corrected board replaced the one it was read from over 6 hours ago.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from time import monotonic
from types import SimpleNamespace
from typing import Any

import numpy as np

from . import projected_place
from .domain import MAX_BATTLE_TROPHIES, SEASON_DAY_COUNT, ranked_day_for
from .past_reset_pacing import PAST_RESET_QUIET_END, PAST_RESET_QUIET_START
from .reconciliation import MAX_DAILY_ATTACKS

DAYS = 30
MAX_AGE = timedelta(days=2)
RECOUNT_AFTER = timedelta(hours=6)
REFRESH_SECONDS = 300
_next_refresh_at = float("-inf")

REF_SLOTS = (4, 16, 32, 48, 64, 72, 76, 80, 84, 88, 92)
WEEK_DECAY = 0.85
MONTH_DECAY = 0.94
LOW_GAIN = 16
USUAL_ATTACKS = 6.5
USUAL_TROPHIES = 30.0
USUAL_SPREAD = 8.5
USUAL_TRIPLES = 0.40
USUAL_LOWS = 0.08
LEVEL_TROPHIES = 100
LEVELS = 100
LEVEL_BATTLES = 20.0
LONGEST_RUN = 14

_COUNTS = (
    "attacks", "gain", "gain_squares", "triples", "lows",
    "defenses", "loss", "loss_squares", "lost_triples", "last_attack_minute",
)
_WIDTH = len(_COUNTS) + len(REF_SLOTS)
_DAY_SUMS = (
    *_COUNTS, "days", "full_days", "idle_days", "finish_hours", "finish_days",
    "place", "weekend_days", "weekend_attacks",
)
FORM = (
    "attack_avg", "attack_spread", "triple_rate", "low_rate", "attack_avg_month",
    "attack_avg_3", "defense_avg", "defense_spread", "lost_triple_rate",
    "defense_avg_month", "defense_avg_3", "attacks_a_day", "attacks_a_day_month",
    "full_day_rate", "idle_day_rate", "attacks_yesterday", "attacks_2_days_before",
    "defenses_yesterday", "last_place", "season_end_place", "usual_place",
    "net_a_day", "net_a_day_month", "weekday_attacks", "weekend_attacks",
    "finish_hour", "full_run", "idle_run", "army_switched", "army_known", "army_kinds",
)
FORM_WIDTH = len(FORM) + 2 * len(REF_SLOTS)


@dataclass(frozen=True, slots=True)
class Day:
    """One finished Legend day, its players in Daily board order."""

    start: datetime
    players: np.ndarray
    trophies: np.ndarray
    counts: np.ndarray
    pace: np.ndarray


@dataclass(frozen=True, slots=True)
class History:
    """``form`` holds one row per player of ``players``, which is sorted: the
    ``FORM`` numbers, then the attacks usually left after each of
    ``REF_SLOTS``, then the share of the day's attacks that is. ``pace`` is
    the whole board's average attack gain, defense loss and attacks used by
    each of those times, and ``levels`` the average attack gain and defense
    loss at each 100 trophies."""

    as_of_day: datetime
    players: np.ndarray
    form: np.ndarray
    pace: np.ndarray
    levels: np.ndarray


def count_day(
    start: datetime, board: Sequence[tuple[int, int]], battles: Iterable[tuple[Any, ...]]
) -> Day:
    """``board`` is (player, trophies) by place, ``battles`` is (attacker,
    defender, seconds into the day, attacker's gain, defender's loss)."""
    players = np.array([row[0] for row in board], dtype=np.int64)
    trophies = np.array([row[1] for row in board], dtype=np.int32)
    size = len(players)
    attackers, defenders, seconds, gains, losses = (
        np.array(list(battles), dtype=np.int64).reshape(-1, 5).T
    )
    by_id = np.argsort(players)
    counts = np.zeros((size, _WIDTH), dtype=np.int64)
    pace = np.zeros((len(REF_SLOTS), 3), dtype=np.float32)

    def seated(ids: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        spot = np.minimum(np.searchsorted(players, ids, sorter=by_id), size - 1)
        known = players[by_id[spot]] == ids
        return known, by_id[spot[known]]

    cutoffs = np.array(REF_SLOTS) * int(projected_place.SLOT.total_seconds())
    for first, ids, trophy in ((0, attackers, gains), (5, defenders, losses)):
        known, seat = seated(ids)
        amount, second = trophy[known], seconds[known]
        columns = [np.ones_like(amount), amount, amount * amount, amount == MAX_BATTLE_TROPHIES]
        if first == 0:
            columns.append(amount <= LOW_GAIN)
            np.maximum.at(counts[:, 9], seat, 1 + np.clip(second // 60, 0, 1439))
            for index, cutoff in enumerate(cutoffs):
                np.add.at(counts[:, len(_COUNTS) + index], seat, second > cutoff)
        for offset, column in enumerate(columns):
            np.add.at(counts[:, first + offset], seat, column)
        for index, cutoff in enumerate(cutoffs):
            done = second <= cutoff
            pace[index, 0 if first == 0 else 1] = amount[done].sum() / max(1, done.sum())
            if first == 0:
                pace[index, 2] = done.sum() / max(1, size)
    return Day(start, players, trophies, np.minimum(counts, 32767).astype(np.int16), pace)


def history(days: Sequence[Day], armies: Iterable[tuple[Any, ...]]) -> History:
    """What ``days``, oldest first, say about each player on their boards.
    ``armies`` is (player, army type, attacks with it in the last 3 days, in
    the 14 before those, in the last 7 and in the last 28)."""
    players = np.unique(np.concatenate([day.players for day in days]))
    size = len(players)
    week = np.zeros((size, len(_DAY_SUMS)))
    month = np.zeros_like(week)
    left = np.zeros((size, len(REF_SLOTS)))
    level_sums = np.zeros((LEVELS, 4))
    full_run, idle_run = np.zeros(size), np.zeros(size)
    season_end = np.full(size, np.nan)
    trophies = np.full(size, 5000)
    for day in days:
        seat = np.searchsorted(players, day.players)
        count = SimpleNamespace(**dict(zip(_COUNTS, day.counts.T.astype(np.float64), strict=False)))
        full, idle = count.attacks >= MAX_DAILY_ATTACKS, count.attacks == 0
        weekend = np.full(len(seat), day.start.weekday() >= 5, dtype=np.float64)
        place = np.arange(1, len(seat) + 1) / len(seat)
        row = np.column_stack([
            day.counts[:, : len(_COUNTS)], np.ones(len(seat)), full, idle,
            count.last_attack_minute / 60.0, count.last_attack_minute > 0,
            place, weekend, weekend * count.attacks,
        ])
        for sums, decay in ((week, WEEK_DECAY), (month, MONTH_DECAY)):
            sums *= decay
            sums[seat] += row
        left *= WEEK_DECAY
        left[seat] += day.counts[:, len(_COUNTS) :]
        level_sums *= WEEK_DECAY
        np.add.at(
            level_sums, level(day.trophies),
            np.column_stack([count.gain, count.attacks, count.loss, count.defenses]),
        )
        full_run[seat] = np.where(full, np.minimum(LONGEST_RUN, full_run[seat] + 1), 0)
        idle_run[seat] = np.where(idle, np.minimum(LONGEST_RUN, idle_run[seat] + 1), 0)
        if ranked_day_for(day.start).day_number == SEASON_DAY_COUNT:
            season_end[seat] = place
        trophies[seat] = day.trophies

    recent = np.zeros((3, size, 4))
    for back, day in enumerate(reversed(days[-3:])):
        seat = np.searchsorted(players, day.players)
        recent[back, seat] = day.counts[:, [_COUNTS.index(name) for name in (
            "attacks", "gain", "defenses", "loss"
        )]]
    last = np.full(size, np.nan)
    newest = days[-1].players
    last[np.searchsorted(players, newest)] = np.arange(1, len(newest) + 1) / len(newest)

    levels = _level_averages(level_sums)
    usual_gain, usual_loss = levels[level(trophies)].T
    w = SimpleNamespace(**dict(zip(_DAY_SUMS, week.T, strict=True)))
    m = SimpleNamespace(**dict(zip(_DAY_SUMS, month.T, strict=True)))
    attack_avg = (w.gain + 12 * usual_gain) / (w.attacks + 12)
    defense_avg = (w.loss + 14 * usual_loss) / (w.defenses + 14)
    attacks_a_day = (w.attacks + USUAL_ATTACKS) / (w.days + 1)
    usual_place = (m.place + 0.25) / (m.days + 0.5)
    last_3 = recent.sum(axis=0)
    form = np.column_stack([
        attack_avg,
        _spread(w.attacks, w.gain, w.gain_squares),
        (w.triples + 4 * USUAL_TRIPLES) / (w.attacks + 4),
        (w.lows + 4 * USUAL_LOWS) / (w.attacks + 4),
        (m.gain + 16 * usual_gain) / (m.attacks + 16),
        (last_3[:, 1] + 6 * attack_avg) / (last_3[:, 0] + 6),
        defense_avg,
        _spread(w.defenses, w.loss, w.loss_squares),
        (w.lost_triples + 4 * USUAL_TRIPLES) / (w.defenses + 4),
        (m.loss + 18 * usual_loss) / (m.defenses + 18),
        (last_3[:, 3] + 6 * defense_avg) / (last_3[:, 2] + 6),
        attacks_a_day,
        (m.attacks + 1.5 * USUAL_ATTACKS) / (m.days + 1.5),
        (w.full_days + 0.5) / (w.days + 1),
        (w.idle_days + 0.1) / (w.days + 1),
        recent[0, :, 0],
        recent[1, :, 0] + recent[2, :, 0],
        recent[0, :, 2],
        np.where(np.isnan(last), usual_place, last),
        np.where(np.isnan(season_end), usual_place, season_end),
        usual_place,
        (w.gain - w.loss) / (w.days + 1),
        (m.gain - m.loss) / (m.days + 1.5),
        (m.attacks - m.weekend_attacks + 1.5 * attacks_a_day)
        / (m.days - m.weekend_days + 1.5),
        (m.weekend_attacks + 1.5 * attacks_a_day) / (m.weekend_days + 1.5),
        (w.finish_hours + 18) / (w.finish_days + 1),
        full_run,
        idle_run,
        *_army_form(players, armies),
        (left + attacks_a_day[:, None] * DAY_LEFT) / (w.days[:, None] + 1),
        (left + 2 * DAY_LEFT) / (w.attacks[:, None] + 2),
    ]).astype(np.float32)
    pace = np.mean([day.pace for day in days[-7:]], axis=0, dtype=np.float32)
    return History(days[-1].start, players, form, pace, levels.astype(np.float32))


DAY_LEFT = 1 - np.array(REF_SLOTS) / projected_place.SLOTS


def level(trophies: np.ndarray) -> np.ndarray:
    return np.clip(np.asarray(trophies, dtype=np.int64) // LEVEL_TROPHIES, 0, LEVELS - 1)


def _level_averages(sums: np.ndarray) -> np.ndarray:
    """Average attack gain and defense loss at each level, the whole board's
    where a level has too few battles."""
    out = np.empty((LEVELS, 2))
    for side in (0, 1):
        total, battles = sums[:, 2 * side], sums[:, 2 * side + 1]
        everyone = total.sum() / battles.sum() if battles.sum() else USUAL_TROPHIES
        out[:, side] = np.where(
            battles > LEVEL_BATTLES, total / np.maximum(battles, 1), everyone
        )
    return out


def _spread(battles: np.ndarray, total: np.ndarray, squares: np.ndarray) -> np.ndarray:
    count = np.maximum(battles, 1e-9)
    own = np.where(
        battles > 1.5, np.maximum(4, squares / count - (total / count) ** 2), USUAL_SPREAD**2
    )
    return np.sqrt((battles * own + 10 * USUAL_SPREAD**2) / (battles + 10))


def _army_form(
    players: np.ndarray, armies: Iterable[tuple[Any, ...]]
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """The share of the last 3 days' attacks not made with the army each
    player used most in the 14 days before, how often they used their newest
    main army in 28 days (log), and how many army types they used in 7."""
    size = len(players)
    rows = np.array(list(armies), dtype=np.int64).reshape(-1, 6)
    seat = np.minimum(np.searchsorted(players, rows[:, 0]), size - 1)
    known = players[seat] == rows[:, 0]
    rows, seat = rows[known], seat[known]
    _, army, last_3, before, last_7, last_28 = rows.T

    def most_used(attacks: np.ndarray) -> np.ndarray:
        """Each player's row with the most attacks, the lowest army type
        between equals, or -1 without an attack."""
        used = np.flatnonzero(attacks)
        order = used[np.lexsort((-army[used], attacks[used], seat[used]))]
        ends = np.flatnonzero(np.diff(seat[order], append=-1))
        chosen = np.full(size, -1)
        chosen[seat[order[ends]]] = order[ends]
        return chosen

    attacks_3 = np.bincount(seat, last_3, minlength=size)
    main, usual = most_used(last_3), most_used(before)
    last_3, last_28 = np.append(last_3, 0), np.append(last_28, 0)
    active = attacks_3 > 0
    return (
        np.where(
            active & (usual >= 0), 1 - last_3[usual] / np.maximum(attacks_3, 1), 0.0
        ),
        np.where(active, np.log1p(last_28[main]), 3.0),
        np.where(active, np.minimum(6, np.bincount(seat, last_7 > 0, minlength=size)), 1.0),
    )


def form_of(
    known: History, ids: Sequence[int | None], starts: np.ndarray
) -> tuple[SimpleNamespace, np.ndarray, np.ndarray]:
    """The ``FORM`` numbers of ``ids``, by name, then the attacks usually
    left and their share at each of ``REF_SLOTS``. A player without a history
    gets the usual numbers of the trophies they started the day on."""
    wanted = np.array([-1 if player is None else player for player in ids], dtype=np.int64)
    seat = np.minimum(np.searchsorted(known.players, wanted), len(known.players) - 1)
    form = known.form[seat].copy()
    new = known.players[seat] != wanted
    if new.any():
        usual = dict.fromkeys(FORM, 0.0) | {
            "attack_spread": USUAL_SPREAD, "defense_spread": USUAL_SPREAD,
            "triple_rate": USUAL_TRIPLES, "lost_triple_rate": USUAL_TRIPLES,
            "low_rate": USUAL_LOWS, "attacks_a_day": USUAL_ATTACKS,
            "attacks_a_day_month": USUAL_ATTACKS, "weekday_attacks": USUAL_ATTACKS,
            "weekend_attacks": USUAL_ATTACKS, "full_day_rate": 0.5, "idle_day_rate": 0.1,
            "last_place": 0.5, "season_end_place": 0.5, "usual_place": 0.5,
            "finish_hour": 18.0, "army_known": 3.0, "army_kinds": 1.0,
        }
        form[new] = [*usual.values(), *(USUAL_ATTACKS * DAY_LEFT), *DAY_LEFT]
        gain, loss = known.levels[level(starts[new])].T
        for name, average in (("attack", gain), ("defense", loss)):
            for window in ("avg", "avg_month", "avg_3"):
                form[new, FORM.index(f"{name}_{window}")] = average
    names = SimpleNamespace(**dict(zip(FORM, form.T, strict=False)))
    left = form[:, len(FORM) :]
    return names, left[:, : len(REF_SLOTS)], left[:, len(REF_SLOTS) :]


def _now() -> datetime:
    return datetime.now(UTC)


def refresh(database: Any) -> None:
    """Read one finished day that is due, or else renew the history when a
    day or its armies came in since, on the worker's maintenance timer, which
    reports a failure; the next turn tries again."""
    global _next_refresh_at
    now = _now()
    if monotonic() < _next_refresh_at or (
        PAST_RESET_QUIET_START <= now.time() < PAST_RESET_QUIET_END
    ):
        return
    _next_refresh_at = monotonic() + REFRESH_SECONDS
    started = monotonic()
    done = _refresh(database, now)
    if done is not None:
        print(
            json.dumps({
                "event": "rank_predictor_history", "status": "complete", **done,
                "seconds": round(monotonic() - started, 1),
            }),
            flush=True,
        )


def _refresh(database: Any, now: datetime) -> dict[str, Any] | None:
    today = ranked_day_for(now).start
    with database.pool.connection() as connection, connection.transaction():
        if not connection.execute(
            "SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 0))",
            ("rank-predictor-history",),
        ).fetchone()[0]:
            return None
        connection.execute(
            "DELETE FROM rank_predictor_days WHERE ranked_day_start < %s",
            (today - timedelta(days=DAYS),),
        )
        due = connection.execute(
            """
            SELECT day.start, board.id
            FROM generate_series(%(first)s::timestamptz, %(last)s::timestamptz,
                                 interval '1 day') AS day (start)
            CROSS JOIN LATERAL (
                SELECT id FROM leaderboard_snapshots
                WHERE snapshot_kind = 'frozen' AND state = 'published'
                  AND boundary_at = day.start + interval '1 day'
                ORDER BY version DESC LIMIT 1
            ) AS board
            LEFT JOIN rank_predictor_days AS saved ON saved.ranked_day_start = day.start
            WHERE (saved.snapshot_id IS NULL
                   OR (saved.snapshot_id <> board.id AND saved.built_at < %(recount)s))
              AND EXISTS (SELECT 1 FROM leaderboard_snapshot_entries AS entry
                          WHERE entry.snapshot_id = board.id)
            ORDER BY day.start DESC
            LIMIT 1
            """,
            {
                "first": today - timedelta(days=DAYS),
                "last": today - timedelta(days=1),
                "recount": now - RECOUNT_AFTER,
            },
        ).fetchone()
        if due is not None:
            return _save_day(connection, due[0], int(due[1]))
        return _save_history(connection, today)


def _save_day(connection: Any, start: datetime, snapshot_id: int) -> dict[str, Any]:
    board = connection.execute(
        "SELECT player_id, trophies FROM leaderboard_snapshot_entries"
        " WHERE snapshot_id = %s ORDER BY position",
        (snapshot_id,),
    ).fetchall()
    day = count_day(start, board, (
        (attacker, defender,
         (saved_at + projected_place.GUARD - start).total_seconds(), gain, loss)
        for attacker, defender, saved_at, gain, loss
        in projected_place.read_battles(connection, start)
    ))
    connection.execute(
        """
        INSERT INTO rank_predictor_days (
            ranked_day_start, snapshot_id, player_ids, trophies, counts, pace
        ) VALUES (%s, %s, %s, %s, %s, %s)
        ON CONFLICT (ranked_day_start) DO UPDATE SET
            snapshot_id = EXCLUDED.snapshot_id, player_ids = EXCLUDED.player_ids,
            trophies = EXCLUDED.trophies, counts = EXCLUDED.counts,
            pace = EXCLUDED.pace, built_at = clock_timestamp()
        """,
        (
            start, snapshot_id, day.players.tolist(), day.trophies.tolist(),
            day.counts.astype("<i2").tobytes(), day.pace.astype("<f4").tobytes(),
        ),
    )
    return {
        "ranked_day_start": start.astimezone(UTC).isoformat(),
        "snapshot_id": snapshot_id,
        "players": len(board),
    }


def _save_history(connection: Any, today: datetime) -> dict[str, Any] | None:
    due = connection.execute(
        """
        SELECT newest.built_at > COALESCE(saved.built_at, '-infinity')
               OR armies.day IS DISTINCT FROM saved.armies_day,
               armies.day
        FROM (SELECT max(built_at) AS built_at FROM rank_predictor_days) AS newest
        CROSS JOIN (
            SELECT max(ranked_day_start) AS day FROM army_package_day_counts
            WHERE ranked_day_start < %s
        ) AS armies
        LEFT JOIN rank_predictor_history AS saved ON true
        """,
        (today,),
    ).fetchone()
    if not due[0]:
        return None
    days = [
        Day(
            start,
            np.array(players, dtype=np.int64),
            np.array(trophies, dtype=np.int32),
            np.frombuffer(counts, dtype="<i2").reshape(-1, _WIDTH),
            np.frombuffer(pace, dtype="<f4").reshape(-1, 3),
        )
        for start, players, trophies, counts, pace in connection.execute(
            "SELECT ranked_day_start, player_ids, trophies, counts, pace"
            " FROM rank_predictor_days ORDER BY ranked_day_start"
        )
    ]
    newest = days[-1].start
    armies = connection.execute(
        """
        SELECT counted.population_player_id, army.type_id,
               COALESCE(sum(counted.attacks) FILTER (
                   WHERE counted.ranked_day_start > %(newest)s - interval '3 days'), 0),
               COALESCE(sum(counted.attacks) FILTER (
                   WHERE counted.ranked_day_start <= %(newest)s - interval '3 days'
                     AND counted.ranked_day_start > %(newest)s - interval '17 days'), 0),
               COALESCE(sum(counted.attacks) FILTER (
                   WHERE counted.ranked_day_start > %(newest)s - interval '7 days'), 0),
               sum(counted.attacks)
        FROM army_package_day_counts AS counted
        JOIN army_package_types AS army ON army.exact_army_id = counted.exact_army_id
        WHERE counted.ranked_day_start > %(newest)s - interval '28 days'
          AND counted.ranked_day_start <= %(newest)s
        GROUP BY 1, 2
        """,
        {"newest": newest},
    )
    built = history(days, armies)
    connection.execute("DELETE FROM rank_predictor_history")
    connection.execute(
        """
        INSERT INTO rank_predictor_history (
            as_of_day, armies_day, player_ids, form, pace, levels
        ) VALUES (%s, %s, %s, %s, %s, %s)
        """,
        (
            newest, due[1], built.players.tolist(),
            *(numbers.astype("<f4").tobytes()
              for numbers in (built.form, built.pace, built.levels)),
        ),
    )
    return {
        "as_of_day": newest.astimezone(UTC).isoformat(),
        "days": len(days),
        "players": len(built.players),
    }


def read_history(connection: Any, now: datetime) -> History | None:
    """The saved history, or None without one or once it misses more than
    the newest finished day."""
    row = connection.execute(
        "SELECT as_of_day, player_ids, form, pace, levels FROM rank_predictor_history"
        " WHERE as_of_day >= %s",
        (ranked_day_for(now).start - MAX_AGE,),
    ).fetchone()
    if row is None:
        return None
    return History(
        row[0],
        np.array(row[1], dtype=np.int64),
        np.frombuffer(row[2], dtype="<f4").reshape(-1, FORM_WIDTH),
        np.frombuffer(row[3], dtype="<f4").reshape(-1, 3),
        np.frombuffer(row[4], dtype="<f4").reshape(-1, 2),
    )
