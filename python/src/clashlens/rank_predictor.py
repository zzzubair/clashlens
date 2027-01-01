"""The projected place, Likely range and finish odds at the next Reset, from
everything Clash Lens knows about each player.

After each read of the dashboard's shared board, ``predict_board`` scores
every player once, in the dashboard's separate process. A small neural
network (``models/rank_predictor_v1.npz``, run with NumPy alone) reads 71
numbers per player: their trophies and place now, today's attacks and
defenses, their own history (rank_history.py), the hour and day of the
Season, and how players in the same situation finished the last 7 days
(projected_place.read_examples). It answers with the chance that their
trophies do not change again today and, if they do, the chance of each
4-trophy step between losing every open defense and winning every open
attack.

The rest of the day is then imagined 200 times. In each, every player draws
their change from their own answer, and shared shifts move the whole board
together, as busy and quiet nights do. Equal trophies are ordered as the
Daily board orders them (analytics.latest_change_order_key), and someone who
still moves ranks above those who are done. The projected place is the middle
of a player's 200 places, the Likely range spans the middle 8 of 10 real
finishes, and each finish odd is the share of the 200 days that reach it.

``rescore`` answers again for one player whose battle came in after the last
board pass, with the same network, history, shifts and rivals.

The network was trained on Legend days from 14 October to 22 December 2026,
through this module's own ``features``, and the round of training kept is the
one that did best on 23 to 28 December. Players on equal trophies share one
place in those numbers: ordering them would hand training the final order of
a board everyone starts on 5,000. models/rank_predictor_v1.json holds how the
same training, stopped at 22 November, did on 29 days it had not seen.
"""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import cache
from pathlib import Path
from time import monotonic
from typing import Any, NamedTuple

import numpy as np

from . import projected_place, rank_history
from .analytics import latest_change_order_key
from .domain import MAX_BATTLE_TROPHIES, SEASON_DAY_COUNT, ranked_day_for
from .past_reset_pacing import PAST_RESET_QUIET_END, PAST_RESET_QUIET_START
from .reconciliation import MAX_DAILY_ATTACKS, MAX_DAILY_DEFENSES

MODEL_VERSION = "rank-predictor-v1"
MODEL_PATH = Path(__file__).resolve().parent / "models" / "rank_predictor_v1.npz"
DRAWS = projected_place.DRAWS
BIN_STEP = 4.0
BINS = np.arange(-320.0, 321.0, BIN_STEP, dtype=np.float32)
MILESTONES = (10, 50, 100, 200, 500, 1000, 2500, 5000)
SHOWN_MILESTONES = 2
LEAST_PERCENT, MOST_PERCENT = 5, 95
LATE_SLOT = 76
SMALLEST_GROUP = 12
MOST_SHIFT = 10.0
DAY_SHIFT = 5.0
NIGHT_SHIFT = 0.8
LIKELY_TAIL = DRAWS // 10
STILL, MOVED_LOW, MOVED_HIGH = 0.45, 0.50, 0.95

NO_ATTACK_MINUTES = 1440
RECENT = timedelta(hours=2)

CHECKPOINT_SLOTS = frozenset((16, 32, 48, 64, 80, 88))
CHECKPOINT_DAYS = 2
ACCURACY_DAYS = 90
ACCURACY_SECONDS = 3600
_next_accuracy_at = float("-inf")


class LivePlayer(NamedTuple):
    """One player's Legend day so far, or, as columns, every player's."""

    start: Any
    trophies: Any
    attacks: Any
    defenses: Any
    gain: Any
    loss: Any
    triples: Any
    lost_triples: Any
    open_attacks: Any
    open_defenses: Any
    minutes_since_attack: Any = NO_ATTACK_MINUTES
    attacks_2h: Any = 0

    @classmethod
    def untouched(cls, trophies: int) -> LivePlayer:
        """A player without a battle today."""
        return cls(trophies, trophies, 0, 0, 0, 0, 0, 0,
                   MAX_DAILY_ATTACKS, MAX_DAILY_DEFENSES)


class Placed(NamedTuple):
    place: int
    likely: tuple[int, int]
    odds: tuple[dict[str, Any], ...]


class _Pools(NamedTuple):
    """How each situation's players finished: ``ids`` is sorted, a level's
    situations after those of the level before it."""

    ids: np.ndarray
    counts: np.ndarray
    means: np.ndarray
    still: np.ndarray
    spreads: np.ndarray


class _Field(NamedTuple):
    """The whole board now, which one player's numbers are compared with."""

    trophies: np.ndarray
    starts: np.ndarray
    gain_avg: float
    loss_avg: float
    attacks_each: float


class _Answer(NamedTuple):
    still: np.ndarray
    steps: np.ndarray
    pool: np.ndarray


class _Correction(NamedTuple):
    """How far each situation's players are moved toward the last 7 days."""

    pools: np.ndarray
    still: np.ndarray
    trophies: np.ndarray


@dataclass(frozen=True, slots=True)
class BoardPrediction:
    """``scores`` is every player's final trophies on each imagined day, in
    ``columns`` order, with the tie order as the fraction, and ``tie_order``
    everyone's analytics.latest_change_order_key, sorted."""

    computed_at: datetime
    places: dict[str, int]
    likely: dict[str, tuple[int, int]]
    odds: dict[str, tuple[dict[str, Any], ...]]
    columns: dict[str, int]
    scores: np.ndarray
    pools: _Pools
    field: _Field
    correction: _Correction
    tie_order: list[tuple[Any, ...]]
    seed: int


@cache
def load_weights(path: Path = MODEL_PATH) -> dict[str, np.ndarray]:
    with np.load(path) as saved:
        return {name: saved[name].astype(np.float32) for name in saved.files}


def _slot(now: datetime) -> int:
    into_day = now - ranked_day_for(now).start
    return min(projected_place.SLOTS - 1, int(into_day / projected_place.SLOT))


def _pool_ids(situations: Sequence[int] | np.ndarray) -> np.ndarray:
    """Each situation's pool at each level, from the exact situation to only
    its open attacks and defenses (projected_place.situations)."""
    keys = np.asarray(situations, dtype=np.int64)
    steps = (1, projected_place.LEVELS, projected_place.LEVELS * projected_place.ACTIVITIES)
    return np.stack([10_000_000 * level + keys // step for level, step in enumerate(steps)])


def _pools(examples: Sequence[tuple[Sequence[int], Sequence[int], Sequence[bool]]]) -> _Pools:
    keys, changes, moved = (np.concatenate([np.asarray(day[i]) for day in examples])
                            for i in range(3))
    change = np.where(moved, changes, 0).astype(np.float64)
    ids, seat = np.unique(_pool_ids(keys).ravel(), return_inverse=True)
    counts = np.bincount(seat)

    def average(values: np.ndarray) -> np.ndarray:
        return np.bincount(seat, np.tile(values, 3)) / counts

    means = average(change)
    spreads = np.sqrt(np.maximum(1, average(change * change) - means * means))
    return _Pools(ids, counts, means, average(change == 0), spreads)


def _in_pools(pools: _Pools, situations: Sequence[int]) -> tuple[np.ndarray, np.ndarray]:
    """Each player's most exact pool with enough examples as (seat, id), its
    id -1 without any example of their open attacks and defenses."""
    wanted = _pool_ids(situations)
    seats = np.minimum(np.searchsorted(pools.ids, wanted), len(pools.ids) - 1)
    counts = np.where(pools.ids[seats] == wanted, pools.counts[seats], 0)
    enough = counts >= projected_place.MIN_POOL
    enough[-1] = counts[-1] > 0
    level = np.argmax(enough, axis=0)
    players = np.arange(wanted.shape[1])
    found = enough.any(axis=0)
    return seats[level, players], np.where(found, wanted[level, players], -1)


def field(live: LivePlayer) -> _Field:
    attacks, defenses = live.attacks.sum(), live.defenses.sum()
    return _Field(
        np.sort(live.trophies), np.sort(live.start),
        live.gain.sum() / max(1, attacks), live.loss.sum() / max(1, defenses),
        attacks / len(live.trophies),
    )


def features(
    now: datetime, live: LivePlayer, history: rank_history.History,
    ids: Sequence[int | None], board: _Field, situation: tuple[np.ndarray, ...],
) -> np.ndarray:
    """The 71 numbers per player the network was trained on, in its order.
    ``situation`` is the average change, share unmoved and spread of the
    players who were in the same one in the last 7 days."""
    day = ranked_day_for(now)
    slot = _slot(now)
    form, exp_left, share_left = rank_history.form_of(history, ids, live.start)
    at = int(np.argmin(np.abs(np.array(rank_history.REF_SLOTS) - slot)))
    usual_gain, usual_loss, usual_attacks = history.pace[at]
    size = len(board.trophies)

    def place(ordered: np.ndarray, values: np.ndarray) -> np.ndarray:
        """1 plus everyone above, with equal trophies sharing the middle."""
        below = np.searchsorted(ordered, values, side="left")
        up_to = np.searchsorted(ordered, values, side="right")
        return size + 0.5 - (below + up_to) / 2

    def near(values: np.ndarray, reach: int) -> np.ndarray:
        return np.searchsorted(board.trophies, values + reach, side="right") - (
            np.searchsorted(board.trophies, values - reach, side="left")
        )

    middle, top_10, top_1 = (board.trophies[int(share * size)] for share in (0.5, 0.9, 0.99))
    now_place = place(board.trophies, live.trophies)
    today_gain = np.where(live.attacks > 0, live.gain / np.maximum(1, live.attacks),
                          form.attack_avg)
    today_loss = np.where(live.defenses > 0, live.loss / np.maximum(1, live.defenses),
                          form.defense_avg)
    weekend = day.start.weekday() >= 5
    whole = np.ones(len(live.trophies))
    return np.column_stack([
        live.trophies - middle, live.trophies - top_10, live.trophies - top_1,
        live.trophies - live.start,
        np.log1p(now_place), np.log1p(place(board.starts, live.start)), now_place / size,
        near(live.trophies, 20) / size,
        live.attacks, live.defenses, live.open_attacks, live.open_defenses,
        live.gain, live.loss,
        today_gain, today_loss, today_gain - form.attack_avg, today_loss - form.defense_avg,
        live.triples, live.lost_triples, live.minutes_since_attack, live.attacks_2h,
        form.attack_avg, form.attack_spread, form.triple_rate, form.low_rate,
        form.attack_avg_month, form.attack_avg_3,
        form.defense_avg, form.defense_spread, form.lost_triple_rate,
        form.defense_avg_month, form.defense_avg_3,
        form.attacks_a_day, form.attacks_a_day_month, form.full_day_rate, form.idle_day_rate,
        form.attacks_yesterday, form.attacks_2_days_before, form.defenses_yesterday,
        exp_left[:, at], share_left[:, at],
        live.attacks - np.maximum(0, form.attacks_a_day - exp_left[:, at]),
        form.last_place, form.season_end_place, form.usual_place,
        form.net_a_day, form.net_a_day_month,
        form.weekend_attacks if weekend else form.weekday_attacks,
        form.finish_hour - slot / 4, form.full_run, form.idle_run,
        live.open_attacks * form.attack_avg, live.open_defenses * form.defense_avg,
        np.minimum(live.open_attacks, np.maximum(0, form.attacks_a_day - live.attacks))
        * form.attack_avg - live.open_defenses * form.defense_avg,
        whole * slot / projected_place.SLOTS,
        whole * day.day_number / SEASON_DAY_COUNT,
        whole * (day.day_number == 1), whole * (day.day_number <= 7),
        whole * (day.day_number >= 26), whole * (day.start.weekday() == 0), whole * weekend,
        whole * (board.gain_avg - usual_gain), whole * (board.loss_avg - usual_loss),
        whole * (board.attacks_each - usual_attacks),
        *situation,
        form.army_switched, form.army_known, form.army_kinds,
    ]).astype(np.float32)


def _sigmoid(x: np.ndarray) -> np.ndarray:
    return 1 / (1 + np.exp(-np.clip(x, -20, 20)))


def _odds_log(share: np.ndarray) -> np.ndarray:
    share = np.clip(share, 1e-5, 1 - 1e-5)
    return np.log(share / (1 - share))


def network(
    weights: dict[str, np.ndarray], x: np.ndarray, open_attacks: np.ndarray,
    open_defenses: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """The chance each player's trophies stay as they are, and of each of
    ``BINS`` if they change, none beyond their open attacks and defenses."""

    def layer(name: str, h: np.ndarray) -> np.ndarray:
        return h @ weights[f"{name}.weight"].T + weights[f"{name}.bias"]

    def norm(name: str, h: np.ndarray) -> np.ndarray:
        centered = h - h.mean(axis=1, keepdims=True)
        spread = np.sqrt((centered**2).mean(axis=1, keepdims=True) + 1e-5)
        return centered / spread * weights[f"{name}.weight"] + weights[f"{name}.bias"]

    def silu(h: np.ndarray) -> np.ndarray:
        return h * _sigmoid(h)

    h = silu(norm("inp.1", layer("inp.0", (x - weights["__mean__"]) / weights["__std__"])))
    for block in ("b1", "b2", "b3"):
        inner = silu(norm(f"{block}.1", layer(f"{block}.0", h)))
        h = silu(h + norm(f"{block}.5", layer(f"{block}.4", inner)))
    legal = (BINS >= -MAX_BATTLE_TROPHIES * open_defenses[:, None]) & (
        BINS <= MAX_BATTLE_TROPHIES * open_attacks[:, None]
    )
    logits = np.where(legal, layer("head_b", h), -1e9)
    steps = np.exp(logits - logits.max(axis=1, keepdims=True))
    done = open_attacks + open_defenses == 0
    still = np.where(done, 1.0, _sigmoid(layer("head_z", h)[:, 0]))
    return still, steps / steps.sum(axis=1, keepdims=True)


def _answer(
    now: datetime, live: LivePlayer, history: rank_history.History,
    ids: Sequence[int | None], board: _Field, pools: _Pools, situations: Sequence[int],
) -> _Answer:
    seat, pool = _in_pools(pools, situations)
    found = pool >= 0
    situation = (
        np.where(found, pools.means[seat], 0), np.where(found, pools.still[seat], 0),
        np.where(found, pools.spreads[seat], 20),
    )
    x = features(now, live, history, ids, board, situation)
    return _Answer(*network(load_weights(), x, live.open_attacks, live.open_defenses), pool)


def _correction(now: datetime, answer: _Answer, live: LivePlayer, pools: _Pools) -> _Correction:
    """The network's answer for each large enough situation is moved toward
    how that situation really finished in the last 7 days, most of the way
    late at night. Season Day 1 has no week like it to move toward."""
    counted = (answer.pool >= 0) & (live.open_attacks + live.open_defenses > 0)
    ids, seat, size = np.unique(
        answer.pool[counted], return_inverse=True, return_counts=True
    )
    if ranked_day_for(now).day_number == 1 or not len(ids):
        return _Correction(np.array([-2]), np.zeros(1), np.zeros(1))
    weight = 0.35 if _slot(now) < LATE_SLOT else 0.90
    real = np.searchsorted(pools.ids, ids)

    def average(values: np.ndarray) -> np.ndarray:
        return np.bincount(seat, values) / size

    chance = answer.still[counted]
    said = average(chance)
    usable = (size >= SMALLEST_GROUP) & (0.01 < said) & (said < 0.99) & (
        0.01 < pools.still[real]) & (pools.still[real] < 0.99)
    still = np.where(usable, weight * (_odds_log(pools.still[real]) - _odds_log(said)), 0)
    moving = 1 - np.where(still[seat] == 0, chance, _sigmoid(_odds_log(chance) + still[seat]))
    expected = average(moving * (answer.steps[counted] @ BINS))
    trophies = np.clip(
        weight * (pools.means[real] - expected) / np.maximum(0.15, average(moving)),
        -MOST_SHIFT, MOST_SHIFT,
    )
    return _Correction(ids, still, np.where(size >= SMALLEST_GROUP, trophies, 0))


def _finishes(
    seed: int, first: int, live: LivePlayer, answer: _Answer, correction: _Correction,
    still_tie: np.ndarray,
) -> np.ndarray:
    """Every player's final trophies on each imagined day, with the order of
    equal trophies as the fraction. ``first`` is the board column of the first
    player: each column has its own stretch of ``seed``'s random numbers, so
    one player alone meets the same luck as with the whole board."""
    size = len(live.trophies)
    trophy_shift, still_shift = np.random.default_rng([seed, 1]).normal(0, 1, (2, DRAWS)) * [
        [DAY_SHIFT], [NIGHT_SHIFT]
    ]
    pick, jitter, chance, tie = np.moveaxis(
        np.random.Generator(np.random.PCG64(seed).advance(first * 4 * DRAWS)).random(
            (size, 4, DRAWS)
        ), 0, -1,
    )
    seat = np.minimum(np.searchsorted(correction.pools, answer.pool), len(correction.pools) - 1)
    known = correction.pools[seat] == answer.pool
    usual = _odds_log(answer.still) + np.where(known, correction.still[seat], 0)
    open_slots = live.open_attacks + live.open_defenses
    lowest = -MAX_BATTLE_TROPHIES * live.open_defenses
    highest = MAX_BATTLE_TROPHIES * live.open_attacks
    row = np.arange(size)
    steps = np.cumsum(answer.steps, axis=1, dtype=np.float64)
    steps[:, -1] = 1
    drawn = np.searchsorted(
        (steps + row[:, None]).ravel(), (pick + row).T.ravel()
    ).reshape(size, DRAWS).T - row * len(BINS)
    change = BINS[np.minimum(drawn, len(BINS) - 1)].astype(np.float64)
    inside = (change > lowest) & (change < highest)
    change += inside * BIN_STEP * (jitter - 0.5)
    change += np.where(known, correction.trophies[seat], 0)
    change += trophy_shift[:, None] * open_slots / MAX_DAILY_DEFENSES
    change = np.clip(np.round(change), lowest, highest)
    moves = (chance >= _sigmoid(usual + still_shift[:, None])) & (
        open_slots > 0
    )
    moved_tie = MOVED_LOW + (MOVED_HIGH - MOVED_LOW) * tie
    return live.trophies + np.where(moves, change + moved_tie, still_tie)


def _placed(places: np.ndarray, size: int) -> list[Placed]:
    """Each column's middle place, Likely range and finish odds."""
    ordered = np.sort(places, axis=0)
    middle = (ordered[DRAWS // 2 - 1] + ordered[DRAWS // 2] + 1) // 2
    best, worst = ordered[LIKELY_TAIL], ordered[-1 - LIKELY_TAIL]
    cutoffs = [cutoff for cutoff in MILESTONES if cutoff < size]
    percents = np.array([
        np.round(100 * (places <= cutoff).mean(axis=0)) for cutoff in cutoffs
    ]).reshape(len(cutoffs), places.shape[1]).T.astype(int).tolist()
    out = []
    for mid, low, high, percent in zip(
        middle.tolist(), best.tolist(), worst.tolist(), percents, strict=True
    ):
        open_odds = [
            (cutoff, share) for cutoff, share in zip(cutoffs, percent, strict=True)
            if LEAST_PERCENT <= share <= MOST_PERCENT
        ]
        nearest = sorted(open_odds, key=lambda odd: abs(odd[1] - 50))[:SHOWN_MILESTONES]
        out.append(Placed(mid, (low, high), tuple(
            {"label": f"Top {cutoff:,}", "rank": cutoff, "percent": share}
            for cutoff, share in sorted(nearest)
        )))
    return out


def predict_board(
    now: datetime,
    tags: Sequence[str],
    players: Sequence[LivePlayer],
    activities: Sequence[int],
    latest_changes: Sequence[datetime | None],
    ids: Sequence[int | None],
    examples: Sequence[tuple[Sequence[int], Sequence[int], Sequence[bool]]],
    history: rank_history.History,
    *,
    seed: int,
) -> BoardPrediction:
    live = LivePlayer(*np.array(players, dtype=np.float64).T)
    size = len(tags)
    pools, board = _pools(examples), field(live)
    answer = _answer(now, live, history, ids, board, pools, projected_place.situations(
        [player.trophies for player in players], [player.open_attacks for player in players],
        [player.open_defenses for player in players], activities,
    ))
    correction = _correction(now, answer, live, pools)
    keys = [
        latest_change_order_key(change, tag)
        for change, tag in zip(latest_changes, tags, strict=True)
    ]
    order = sorted(range(size), key=keys.__getitem__)
    still_tie = np.empty(size)
    still_tie[order] = STILL * np.arange(size, 0, -1) / (size + 1)
    scores = _finishes(seed, 0, live, answer, correction, still_tie)
    places = np.empty((DRAWS, size), dtype=np.int32)
    for day, ranked in enumerate(np.argsort(-scores, axis=1)):
        places[day, ranked] = np.arange(1, size + 1)
    placed = dict(zip(tags, _placed(places, size), strict=True))
    return BoardPrediction(
        computed_at=now,
        places={tag: found.place for tag, found in placed.items()},
        likely={tag: found.likely for tag, found in placed.items()},
        odds={tag: found.odds for tag, found in placed.items()},
        columns={tag: column for column, tag in enumerate(tags)},
        scores=scores,
        pools=pools,
        field=board,
        correction=correction,
        tie_order=[keys[column] for column in order],
        seed=seed,
    )


def rescore(
    board: BoardPrediction, history: rank_history.History, tag: str, player: LivePlayer,
    activity: int, player_id: int | None, latest_change: datetime | None,
) -> Placed:
    """One player of ``board`` whose battle came in after it was scored,
    against everyone else's saved finishes, in the board's order for equal
    trophies: ``latest_change`` is when their trophies last changed."""
    column = board.columns[tag]
    live = LivePlayer(*np.array([player], dtype=np.float64).T)
    answer = _answer(
        board.computed_at, live, history, [player_id], board.field, board.pools,
        projected_place.situations(
            [player.trophies], [player.open_attacks], [player.open_defenses], [activity],
            board.field.trophies.tolist(),
        ),
    )
    size = len(board.columns)
    ahead = bisect_left(board.tie_order, latest_change_order_key(latest_change, tag))
    finish = _finishes(
        board.seed, column, live, answer, board.correction,
        np.array([STILL * (size - ahead + 0.5) / (size + 1)]),
    )
    above = board.scores > finish
    above[:, column] = False
    return _placed(1 + above.sum(axis=1, keepdims=True), size)[0]


def checkpoint_slot(now: datetime) -> int | None:
    """The day's 15-minute step if its predictions are kept for grading."""
    slot = _slot(now)
    return slot if slot in CHECKPOINT_SLOTS else None


def save_checkpoint(
    connection: Any, day_start: datetime, slot: int, board: BoardPrediction,
    ids: Sequence[int | None],
) -> None:
    """Keep the board's places and ranges for ``grade_checkpoints``, unless
    this step's are already kept."""
    rows = [
        (player, board.places[tag], *board.likely[tag])
        for tag, player in zip(board.columns, ids, strict=True) if player is not None
    ]
    if rows:
        connection.execute(
            """
            INSERT INTO rank_predictor_checkpoints (
                ranked_day_start, slot, model_version, player_ids, places, best, worst
            ) VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (ranked_day_start, slot, model_version) DO NOTHING
            """,
            (day_start, slot, MODEL_VERSION, *(list(column) for column in zip(*rows, strict=True))),
        )


def _now() -> datetime:
    return datetime.now(UTC)


def refresh_accuracy(database: Any) -> None:
    """Once an hour outside the Reset's quiet window, on the worker's
    maintenance timer: compare finished days' checkpoints with their newest
    Daily board, keep how far off they were, and delete old ones."""
    global _next_accuracy_at
    now = _now()
    if monotonic() < _next_accuracy_at or (
        PAST_RESET_QUIET_START <= now.time() < PAST_RESET_QUIET_END
    ):
        return
    _next_accuracy_at = monotonic() + ACCURACY_SECONDS
    with database.pool.connection() as connection, connection.transaction():
        _grade_checkpoints(connection, ranked_day_for(now).start)


def _grade_checkpoints(connection: Any, today: datetime) -> None:
    waiting = connection.execute(
        """
        SELECT kept.ranked_day_start, kept.slot, kept.model_version,
               kept.player_ids, kept.places, kept.best, kept.worst, board.id
        FROM rank_predictor_checkpoints AS kept
        CROSS JOIN LATERAL (
            SELECT id FROM leaderboard_snapshots
            WHERE snapshot_kind = 'frozen' AND state = 'published'
              AND boundary_at = kept.ranked_day_start + interval '1 day'
            ORDER BY version DESC LIMIT 1
        ) AS board
        WHERE kept.ranked_day_start < %s AND NOT EXISTS (
            SELECT 1 FROM rank_predictor_accuracy AS graded
            WHERE (graded.ranked_day_start, graded.slot, graded.model_version,
                   graded.snapshot_id)
                = (kept.ranked_day_start, kept.slot, kept.model_version, board.id)
        )
        """,
        (today,),
    ).fetchall()
    for day_start, slot, version, ids, *said, snapshot_id in waiting:
        finished = dict(connection.execute(
            "SELECT player_id, position FROM leaderboard_snapshot_entries"
            " WHERE snapshot_id = %s", (snapshot_id,),
        ).fetchall())
        rows = np.array([
            (finished[player], *guess)
            for player, *guess in zip(ids, *said, strict=True) if player in finished
        ])
        if not len(rows):
            continue
        place, guess, best, worst = rows.T
        missed = np.abs(guess - place)
        connection.execute(
            "DELETE FROM rank_predictor_accuracy"
            " WHERE (ranked_day_start, slot, model_version) = (%s, %s, %s)",
            (day_start, slot, version),
        )
        connection.execute(
            """
            INSERT INTO rank_predictor_accuracy (
                ranked_day_start, slot, model_version, snapshot_id, players,
                median_miss, median_miss_top_200, median_miss_top_1000, in_likely_range
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                day_start, slot, version, snapshot_id, len(rows),
                *(float(np.median(missed[place <= top])) if (place <= top).any() else None
                  for top in (len(finished), 200, 1000)),
                float(np.mean((best <= place) & (place <= worst))),
            ),
        )
    connection.execute(
        "DELETE FROM rank_predictor_checkpoints WHERE ranked_day_start < %s",
        (today - timedelta(days=CHECKPOINT_DAYS),),
    )
    connection.execute(
        "DELETE FROM rank_predictor_accuracy WHERE ranked_day_start < %s",
        (today - timedelta(days=ACCURACY_DAYS),),
    )
