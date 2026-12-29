"""The rank predictor (rank_predictor.py, rank_history.py) on a made-up board
big enough to have rivals: a Likely range that narrows as the day's battles
happen, and one visitor worked out again alone as the whole board would be.
"""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from clashlens import projected_place, rank_history, rank_predictor
from clashlens.rank_predictor import LivePlayer

START = datetime(2026, 12, 16, 5, tzinfo=UTC)
TAG = "0289PYLQGRJCUV"
SIZE = 400


def _tag(index: int) -> str:
    return "#PP" + TAG[index // 196] + TAG[index // 14 % 14] + TAG[index % 14]


def _history() -> rank_history.History:
    """Three earlier days of ``SIZE`` players, 5 trophies apart, each with 8
    attacks and 8 defenses against the players around them, an attack every
    2 hours, worth more the higher the attacker."""
    days = []
    for back in (3, 2, 1):
        board = [(player, 5000 + 5 * (SIZE - player)) for player in range(SIZE)]
        battles = [
            (attacker, (attacker + turn + 1) % SIZE, 7200 * (turn + 1),
             40 - 24 * attacker // SIZE, 40 - 24 * attacker // SIZE)
            for attacker in range(SIZE) for turn in range(8)
        ]
        days.append(rank_history.count_day(START - timedelta(days=back), board, battles))
    return rank_history.history(days, [])


@pytest.fixture(scope="module")
def known() -> rank_history.History:
    return _history()


def _day(played: int) -> list[LivePlayer]:
    """Everyone ``played`` battles of each kind in, winning what they lose."""
    return [
        LivePlayer(
            start=5000 + 5 * (SIZE - player), trophies=5000 + 5 * (SIZE - player),
            attacks=played, defenses=played, gain=30 * played, loss=30 * played,
            triples=0, lost_triples=0, open_attacks=8 - played, open_defenses=8 - played,
            minutes_since_attack=60.0 if played else 1440.0, attacks_2h=min(1, played),
        )
        for player in range(SIZE)
    ]


def _predict(
    known: rank_history.History, players: list[LivePlayer], hours: float,
    changed: dict[int, int] | None = None,
) -> rank_predictor.BoardPrediction:
    """``changed`` is the minute some players' trophies last changed, else
    their own number."""
    ids = list(range(len(players)))
    minutes = dict(zip(ids, ids, strict=True)) | (changed or {})
    keys = projected_place.situations(
        [player.trophies for player in players], [player.open_attacks for player in players],
        [player.open_defenses for player in players], [3] * len(players),
    )
    changes = [
        10 * (index % 5 - 2) if player.open_attacks else 0
        for index, player in enumerate(players)
    ]
    return rank_predictor.predict_board(
        START + timedelta(hours=hours), [_tag(index) for index in ids], players,
        [3] * len(players), [START + timedelta(minutes=minutes[index]) for index in ids], ids,
        [(keys, changes, [change != 0 for change in changes])], known, seed=7,
    )


def test_the_likely_range_narrows_through_the_day_to_the_place_itself(known) -> None:
    """Once everyone is done it is the board as it stands."""
    widths = {}
    for hours, played in ((1, 0), (9, 4), (13, 6), (17, 8)):
        board = _predict(known, _day(played), hours)
        widths[played] = np.array([worst - best for best, worst in board.likely.values()])
        assert all(
            best <= board.places[tag] <= worst for tag, (best, worst) in board.likely.items()
        )
    middles = [np.median(widths[played]) for played in (0, 4, 6)]
    assert middles[0] > middles[1] > middles[2] > 0
    assert not widths[8].any()
    assert [board.places[_tag(player)] for player in range(SIZE)] == list(range(1, SIZE + 1))


def test_equal_trophies_do_not_give_away_who_will_finish_higher(known) -> None:
    """Training listed tied players in the order they later finished, so on
    a Season's Day 1, when everyone starts on 5,000, the network read the
    answer from the list. A player's numbers may not depend on it."""
    level = [player._replace(start=5000, trophies=5000) for player in _day(0)]
    order = [int(index) for index in np.random.default_rng(3).permutation(SIZE)]
    columns = [
        rank_predictor.features(
            START + timedelta(hours=1),
            live := LivePlayer(*np.array([level[index] for index in listed], float).T),
            known, listed, rank_predictor.field(live), (np.zeros(SIZE),) * 3,
        )
        for listed in (list(range(SIZE)), order)
    ]
    assert np.array_equal(columns[0][order], columns[1])


def test_a_visit_with_nothing_new_shows_what_the_board_shows(known) -> None:
    """Working one player out again drew other random days than the board
    had, which moved a place by a median 342 although nothing had happened."""
    players = _day(4)
    board = _predict(known, players, 9)
    for player in range(0, SIZE, 40):
        again = rank_predictor.rescore(
            board, known, _tag(player), players[player], 3, player,
            START + timedelta(minutes=player),
        )
        tag = _tag(player)
        assert again == (board.places[tag], board.likely[tag], board.odds[tag])


def test_a_visit_after_a_triple_moves_up_and_after_a_loss_moves_down(known) -> None:
    """The player usually wins about 18 trophies an attack."""
    players = _day(4)
    board = _predict(known, players, 9)
    player = 360
    before = players[player]
    won = before._replace(
        trophies=before.trophies + 40, gain=before.gain + 40, attacks=5, triples=1,
        open_attacks=3, minutes_since_attack=0.0,
    )
    lost = before._replace(
        trophies=before.trophies - 40, loss=before.loss + 40, defenses=5,
        lost_triples=1, open_defenses=3,
    )
    up, down = (
        rank_predictor.rescore(
            board, known, _tag(player), live, 3, player, START + timedelta(hours=9)
        )
        for live in (won, lost)
    )
    assert up.place < board.places[_tag(player)] < down.place


@pytest.mark.parametrize(("last_battle", "place"), [(605, 11), (601.5, 12), (30, 13)])
def test_a_visitor_done_level_with_rivals_is_placed_by_when_they_last_changed(
    known, last_battle: float, place: int
) -> None:
    """Players 10, 11 and 12 finish on the same trophies: 11 and 12's last
    change was 601 and 602 minutes in. A +40 and a -40 finish the visitor,
    player 10, and arrive after the board was read, in time or late. The
    Daily board puts the latest change first (analytics.latest_change_order_key)."""
    players = _day(8)
    for player in (11, 12):
        players[player] = players[player]._replace(trophies=players[10].trophies)
    done = players[10]
    players[10] = done._replace(attacks=7, defenses=7, open_attacks=1, open_defenses=1)
    board = _predict(known, players, 11, {11: 601, 12: 602})
    again = rank_predictor.rescore(
        board, known, _tag(10), done, 3, 10, START + timedelta(minutes=last_battle)
    )
    assert again == (place, (place, place), ())


def test_history_adds_up_battles_and_assumes_the_usual_of_a_new_player(known) -> None:
    """On each of the 3 days the top player wins 40 an attack and the bottom
    one 17, and both play all 8, the last 16 hours in; 12 hours in (the 48th
    step) 2 are left. A new player is assumed to leave half of the usual
    6.5 attacks then."""
    form, left, _ = rank_history.form_of(known, [0, SIZE - 1, None], np.array([5000] * 3))
    assert form.attack_avg[0] > 38
    assert form.attack_avg[1] < 20
    assert form.full_run[:2].tolist() == [3, 3] and form.attacks_yesterday[:2].tolist() == [8, 8]
    assert form.last_place[:2].tolist() == pytest.approx([1 / SIZE, 1])
    at = rank_history.REF_SLOTS.index(48)
    assert 2 <= left[0, at] < 2.6
    assert left[2, at] == pytest.approx(3.25)
    assert form.full_run[2] == 0


@pytest.mark.skipif(not os.path.isdir("/proc/self/task"), reason="needs Linux's /proc")
@pytest.mark.skipif((os.cpu_count() or 1) < 2, reason="one core starts one thread anyway")
def test_numpy_starts_no_thread_per_core() -> None:
    """The worker, API and collector share 8 cores; NumPy otherwise starts a
    thread for each core in every one of their processes."""
    threads = subprocess.run(
        [sys.executable, "-c",
         "import os, clashlens.rank_predictor; print(len(os.listdir('/proc/self/task')))"],
        capture_output=True, text=True, check=True,
        env={key: value for key, value in os.environ.items() if key != "OPENBLAS_NUM_THREADS"}
        | {"PYTHONPATH": os.pathsep.join(sys.path)},
    ).stdout
    assert int(threads) == 1
