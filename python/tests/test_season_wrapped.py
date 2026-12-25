"""Season Wrapped's league figures: how long they are kept and what they claim."""

from __future__ import annotations

import threading
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from time import monotonic

import pytest

from clashlens.api_wrapped import LeagueBusy, LeagueFigures, _days, _persona, _rhythm

SEASON_END = datetime(2026, 11, 30, 5, tzinfo=UTC)
SETTLED = SEASON_END + timedelta(days=30)


class _Summaries:
    """A database answering the league query with one row per final total,
    counting reads and the connections taken for them."""

    def __init__(self, finals: list[int]) -> None:
        self.finals = finals
        self.reads = 0
        self.taken = 0
        self.pool = self

    def connection(self):
        self.taken += 1
        return nullcontext(self)

    def execute(self, _query, _params):
        self.reads += 1
        rows = [(final, None, 0, 0, 2, 6, 4, 2, 1, 1, 160, 8, []) for final in self.finals]
        return type("Rows", (), {"fetchall": lambda _self: rows})()


def _players(figures: LeagueFigures, summaries: _Summaries, season: str, now: datetime) -> int:
    return figures.read(summaries, season, SEASON_END, now)["final_trophies"].payload(None)["players"]


def test_a_season_in_its_correction_week_is_read_again_after_ten_minutes() -> None:
    clock = [0.0]
    figures = LeagueFigures(clock=lambda: clock[0])
    summaries = _Summaries([5100, 5200, 5300])
    now = SEASON_END + timedelta(days=1)
    assert _players(figures, summaries, "s", now) == 3
    summaries.finals.append(5400)
    clock[0] = 599
    assert _players(figures, summaries, "s", now) == 3
    clock[0] = 601
    assert _players(figures, summaries, "s", now) == 4


def test_a_settled_season_is_read_again_after_six_hours() -> None:
    clock = [0.0]
    figures = LeagueFigures(clock=lambda: clock[0])
    summaries = _Summaries([5100])
    assert _players(figures, summaries, "s", SETTLED) == 1
    summaries.finals.append(5200)
    clock[0] = 21_599
    assert _players(figures, summaries, "s", SETTLED) == 1
    clock[0] = 21_601
    assert _players(figures, summaries, "s", SETTLED) == 2


@pytest.mark.parametrize(("others", "players"), [("bcd", 1), ("bcde", 2)])
def test_four_seasons_are_kept_and_a_fifth_drops_the_oldest(others: str, players: int) -> None:
    figures = LeagueFigures(clock=lambda: 0.0)
    summaries = _Summaries([5100])
    for season in "a" + others:
        assert _players(figures, summaries, season, SETTLED) == 1
    summaries.finals.append(5200)
    assert _players(figures, summaries, "a", SETTLED) == players


def test_waiting_for_a_comparison_takes_no_connection_and_ready_seasons_pass() -> None:
    """Many pages opened during one long read
    must not hold every database connection, nor wait without end."""
    started, finish = threading.Event(), threading.Event()
    summaries = _Summaries([5100])

    class Slow(_Summaries):
        def execute(self, query, params):
            started.set()
            assert finish.wait(10)
            return super().execute(query, params)

    figures = LeagueFigures(wait_seconds=1)
    assert _players(figures, summaries, "ready", SETTLED) == 1
    slow = Slow([5100, 5200])
    answers: list[int] = []
    reader = threading.Thread(target=lambda: answers.append(_players(figures, slow, "new", SETTLED)))
    reader.start()
    try:
        assert started.wait(10)
        with pytest.raises(LeagueBusy):
            figures.read(slow, "new", SEASON_END, SETTLED)
        assert slow.taken == 1
        asked = monotonic()
        assert _players(figures, summaries, "ready", SETTLED) == 1
        assert monotonic() - asked < 0.5
    finally:
        finish.set()
        reader.join()
    assert answers == [2]
    assert _players(figures, slow, "new", SETTLED) == 2
    assert slow.taken == 1


def _saved(number: int, attacks: int | None, defenses: int | None, net: int | None, **facts):
    return {"season_day_number": number, "attack_count": attacks, "defense_count": defenses,
            "net_change": net, "end_trophies": None if net is None else 5000 + net,
            "attack_gain": 0, "defense_loss": 0, **facts}


def test_only_days_with_evidence_count_and_only_supported_ones_earn_highlights() -> None:
    entries = [
        _saved(1, 8, 8, 100), _saved(2, 8, 8, 300, attack_gain=320),
        _saved(3, None, None, None), _saved(4, 8, 8, None, attack_gain=320),
        _saved(5, 0, 0, 0), _saved(6, 0, 0, None), _saved(8, 8, 8, 50, defense_loss=90),
    ]
    kinds = ["legend", "outside", *["legend"] * 26]
    days = _days({"season_shape": {"kinds": kinds}, "daily_entries": entries})
    assert [day["state"] for day in days[:8]] == [
        "played", "outside", "missing", "played", "unplayed", "missing", "missing", "played",
    ]
    assert days[1]["net_change"] is None and days[1]["eod"] is None
    rhythm = _rhythm(days)
    assert rhythm["best_day"] == {"day": 1, "net_change": 100}
    assert rhythm["perfect_days"] == []
    assert rhythm["longest_positive_streak"] == 1
    assert (rhythm["played_days"], rhythm["full_attack_days"]) == (3, 2)
    assert rhythm["best_defense_day"] == {"day": 1, "defenses": 8, "trophies_lost": 0}


def _season(stars: tuple[int, int]) -> dict:
    below, three = stars
    return {
        "rhythm": {"full_attack_days": 0, "played_days": 28, "partial": False}, "days": [], "start_trophies": None,
        "totals": {"attack_count": 224, "defense_count": 224},
        "attack_stars": {"0": 0, "1": 0, "2": below, "3": three},
    }


def test_a_season_with_battles_missing_calls_its_figures_recorded() -> None:
    """VISION.md: a missing battle stays missing. A day outside Legend I is no
    gap; a day without a saved result, or whose trophies its battles do not
    add up to, is one."""
    whole = [_saved(number, 8, 8, 10) for number in range(1, 29)]
    without_two = [day for day in whole if day["season_day_number"] != 2]
    league = {"defense": {"yours": 16.25, "beats_percent": 90}}
    wall = "You lost 16.3 trophies a defense, fewer than 90% of players."
    recorded_wall = "You lost 16.3 trophies a recorded defense, fewer than 90% of players."
    for entries, day_two, full_days, defended in (
        (whole, "legend", "All 8 attacks on 28 of 28 Legend days.", wall),
        (without_two, "outside", "All 8 attacks on 27 of 28 Legend days.", wall),
        (without_two, "legend", "All 8 attacks on 27 recorded Legend days.", recorded_wall),
        ([*whole[:27], _saved(28, 8, 8, None)], "legend",
         "All 8 attacks on 27 recorded Legend days.", recorded_wall),
        (whole[:5], "legend", "Played 5 recorded Legend days this Season.", recorded_wall),
    ):
        kinds = ["legend", day_two, *["legend"] * 26]
        days = _days({"season_shape": {"kinds": kinds}, "daily_entries": entries})
        season = {**_season((100, 100)), "days": days, "rhythm": _rhythm(days)}
        assert _persona(season, {}, None, None)["reason"] == full_days
        assert _persona(season, league, None, None)["reason"] == defended


def test_a_personas_percent_is_rounded_down_and_names_its_known_sample() -> None:
    armies = {"offense": [{"name": "Thrower", "share": 199 / 200}], "offense_attacks": 200}
    assert _persona(_season((100, 100)), {}, None, armies)["reason"] == (
        "99% of your 200 attacks with a known army used Thrower."
    )
    league = {"offense": {"yours": 199 / 200, "beats_percent": 97}}
    assert _persona(_season((1, 199)), league, None, None)["reason"] == (
        "You tripled 99% of 200 attacks with known stars, more than 97% of players."
    )
    detail = {"attack_count": 200, "late_attacks": 111}
    assert _persona(_season((100, 100)), {}, detail, None)["reason"] == (
        "55% of your 200 attacks with a saved time came in the last 3 hours before Reset."
    )


def test_a_personas_defense_loss_rounds_a_tie_up_as_the_slides_and_poster_do() -> None:
    """910 trophies over 56 defenses is 16.25, which the website shows as 16.3."""
    for lost, shown in ((910, "16.3"), (907, "16.2")):
        league = {"defense": {"yours": lost / 56, "beats_percent": 90}}
        assert _persona(_season((100, 100)), league, None, None)["reason"] == (
            f"You lost {shown} trophies a defense, fewer than 90% of players."
        )


def test_percentiles_never_claim_more_than_they_are() -> None:
    figures = LeagueFigures().read(_Summaries([5000, 5100, 5200]), "s", SEASON_END, SEASON_END)
    finals = figures["final_trophies"]
    assert finals.payload(5100)["beats_percent"] == 33
    assert finals.payload(5000)["beats_percent"] == 0
    assert figures["defense"].payload(10.0, lower_is_better=True)["beats_percent"] == 100
    assert figures["defense"].payload(20.0, lower_is_better=True)["beats_percent"] == 0
