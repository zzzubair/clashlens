"""Season Wrapped's league figures: how long they are kept and what they claim."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from clashlens.api_wrapped import CACHED_SEASONS, LeagueFigures

SEASON_END = datetime(2026, 11, 30, 5, tzinfo=UTC)


class _Summaries:
    """Answers the league query with one row per final total, counting reads."""

    def __init__(self, finals: list[int]) -> None:
        self.finals = finals
        self.reads = 0

    def execute(self, _query, _params):
        self.reads += 1
        rows = [(final, None, 0, 0, 2, 6, 4, 2, 1, 1, 160, 8) for final in self.finals]
        return type("Rows", (), {"fetchall": lambda _self: rows})()


def test_a_season_in_its_correction_week_is_read_again_after_ten_minutes() -> None:
    clock = [0.0]
    figures = LeagueFigures(clock=lambda: clock[0])
    summaries = _Summaries([5100, 5200, 5300])
    now = SEASON_END + timedelta(days=1)
    first = figures.read(summaries, "s", SEASON_END, now)
    clock[0] = 599
    assert figures.read(summaries, "s", SEASON_END, now) is first
    summaries.finals.append(5400)
    clock[0] = 601
    assert figures.read(summaries, "s", SEASON_END, now)["final_trophies"].payload(5250)[
        "players"
    ] == 4
    assert summaries.reads == 2


def test_a_settled_season_is_kept_six_hours_and_only_four_seasons_are_kept() -> None:
    clock = [0.0]
    figures = LeagueFigures(clock=lambda: clock[0])
    summaries = _Summaries([5100])
    later = SEASON_END + timedelta(days=30)
    figures.read(summaries, "s", SEASON_END, later)
    clock[0] = 6 * 3600 - 1
    figures.read(summaries, "s", SEASON_END, later)
    assert summaries.reads == 1
    for season in range(CACHED_SEASONS):
        figures.read(summaries, str(season), SEASON_END, later)
    # "s" was the oldest of five, so it was let go.
    figures.read(summaries, "s", SEASON_END, later)
    assert summaries.reads == 1 + CACHED_SEASONS + 1


def test_percentiles_never_claim_more_than_they_are() -> None:
    figures = LeagueFigures().read(_Summaries([5000, 5100, 5200]), "s", SEASON_END, SEASON_END)
    finals = figures["final_trophies"]
    # Higher than 1 of 3 is 33%, not 34%; a tie is not beaten.
    assert finals.payload(5100)["beats_percent"] == 33
    assert finals.payload(5000)["beats_percent"] == 0
    # Fewer trophies lost a defense than everyone at 20 (160 over 8).
    assert figures["defense"].payload(10.0, lower_is_better=True)["beats_percent"] == 100
    assert figures["defense"].payload(20.0, lower_is_better=True)["beats_percent"] == 0
