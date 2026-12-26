"""End-to-end Reset stories: saved game data in, a published Daily board out.

Each test is one Reset as production lives it. It saves the profile
readings and battle logs the collector would have saved, runs the real
worker over them against PostgreSQL, publishes the Reset's Daily board and
reads it back through the API. It then checks each player's saved day, the
board and what the API serves.

On 12 October 2026 two players' Sunday days broke a database check, every
try failed, and the Monday board waited 7 hours for them; these stories are
built so a calculation that cannot be saved fails here first.
"""

from __future__ import annotations

import json
import time
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from domain_test_support import (
    as_api_role,
    close_kept_databases,
    domain_database,
    store_observation,
)
from fastapi.testclient import TestClient
from private_api_support import NOW_SECONDS, TS_CURRENT, signed_headers
from reset_scenarios_postgres_support import (
    PREVIOUS_SEASON,
    SEASON,
    THROWER,
    Battle,
    Story,
    _even,
    _ranked,
    _saturday,
    _story,
    _tag,
    attacks,
    board_transcript,
    day,
    defenses,
    multiplayer,
)

from clashlens import (
    api_analytics,
    api_leaderboard,
    boundary,
    ranked_day_inputs,
    reconcile_pass,
)
from clashlens.api import create_app
from clashlens.api_db import ApiDatabase
from clashlens.api_players import (
    NEWEST_PROFILE_JOIN,
    PLAYER_ROW_COLUMNS,
    read_player_page,
)
from clashlens.army_analytics import ArmyAnalyticsSelection
from clashlens.collector_db import CollectorDatabase
from clashlens.db import Database
from clashlens.domain import ranked_day_for
from clashlens.reading_rule import MAX_AMBIGUOUS_BATTLES

# Players 41426 and 39803153 of 12 October 2026, by their real battles.
P41426, P39803153, STEADY = "#2PP", "#8PP", "#9PP"


def test_monday_reset_of_12_october_2026(
    database_url: str, archive_server, monkeypatch
) -> None:
    """Both players had not played this Season and sat at 5,000, so the
    Season rule started their Sunday (Day 7), their first Legend day. Its
    Reset reading came before the automatic defense loss. The game charges a
    first Legend day for (attacks - defenses) missing defenses: P39803153's
    05:15 reading shows 1 x 20 taken, so its day is Complete. P41426's 6
    attacks and 6 defenses owe nothing, yet its 05:15 reading shows 30 taken
    and fits nothing (3 of 1,250 such days from 6 to 13 October 2026 lost
    something), so its day is Inconsistent. Charged for (8 - defenses), as
    until 14 October 2026, each ended below 5,000 and the Monday raise took
    it back, which the next story keeps. Each must still save, and the
    Monday board must publish with both of them on it. A steady player shares the board, and
    their Armies on defense card compares their Sunday with every tracked
    player's. The Armies view shows each army's average trophies an attack
    for the board's players."""
    sunday, monday = day(7), day(8)
    with domain_database(database_url) as connection_info:
        story = _story(connection_info, archive_server, monkeypatch,
                       P41426, P39803153, STEADY)
        # 6 attacks and 6 defenses: the day owes nothing and ends at 5,001.
        story.players[P41426].battles = (
            attacks(sunday, 31, 40, 2, 31, 40, 40)
            + defenses(sunday, 40, 40, 40, 40, 0, 23, army=THROWER)
        )
        # 4 attacks and 3 defenses losing 61: 1 missing at 20, so 5,074
        # then 5,054.
        # Its first two attacks were by Thrower.
        story.players[P39803153].battles = (
            attacks(sunday, 26, 40, army=THROWER)
            + attacks(sunday + timedelta(hours=2), 29, 40)
            + defenses(sunday, 30, 31, 0)
        )
        # 8 attacks of 40 and 8 defenses of 30: no automatic loss.
        story.players[STEADY].battles = (
            attacks(sunday + timedelta(hours=8), *[40] * 8)
            + defenses(sunday, *[30] * 8, army=THROWER)
        )
        before = {P41426: (5000, None), P39803153: (5000, None),
                  STEADY: (5300, SEASON)}
        story.reset(day(6), before)
        story.reset(sunday, before)
        # The collector reads active players during the day: after their
        # first battle their profiles name the Season.
        for tag, trophies in ((P41426, 5000 + 31 - 40), (P39803153, 5000 + 26 - 30)):
            story.read(tag, sunday + timedelta(hours=1, minutes=20), trophies)
        story.run_worker()
        # The worker was 88,000 jobs behind after this Reset, so it reached
        # these days after the 05:15 readings and the logs covering them.
        story.reset(monday, {
            P41426: (5001, SEASON), P39803153: (5074, SEASON), STEADY: (5380, SEASON),
        }, run=False)
        for tag, later in ((P41426, 4971), (P39803153, 5054)):
            story.read(tag, monday + timedelta(minutes=15), later)
            story.read(tag, monday + timedelta(minutes=20))
        story.run_worker()
        days = {tag: story.saved_day(tag, sunday) for tag in story.players}
        # A day saved after the board's first build joins it at the hourly
        # rebuild.
        story.wait(timedelta(hours=1))
        unfinished = story.unfinished_jobs()
        members = story.board_members(monday)
        board = story.served_board()
        noon = monday + timedelta(hours=7)
        story.count_armies(noon)
        armies = story.served_armies(STEADY, noon)
        others = story.served_armies(P39803153, noon)
        army_types_view = story.served_army_types(noon)

    assert unfinished == []
    assert days[P41426] == {
        "state": "Inconsistent", "start": 5000, "end": 5001, "next_start": 5001,
        "automatic_loss": 0, "raise": 0, "attacks": 6, "defenses": 6,
        "residual": 0,
    }
    assert days[P39803153] == {
        "state": "Complete", "start": 5000, "end": 5054, "next_start": 5054,
        "automatic_loss": 20, "raise": 0, "attacks": 4, "defenses": 3,
        "residual": 0,
    }
    assert days[STEADY] == {
        "state": "Complete", "start": 5300, "end": 5380, "next_start": 5380,
        "automatic_loss": None, "raise": 0, "attacks": 8, "defenses": 8,
        "residual": 0,
    }
    assert members == {P41426: "inconsistent", P39803153: "complete",
                       STEADY: "complete"}
    assert board is not None and board["boundary_at"] == monday.isoformat()
    assert [(entry["tag"], entry["trophies"]) for entry in board["entries"]] == [
        (STEADY, 5380), (P39803153, 5074), (P41426, 5001),
    ]
    # Thrower attacked STEADY 8 times for 30 each and P41426 6 times, 4 of
    # them triples, for 183. P39803153's 3 defenses, for 61, were by Other
    # armies, which count only in All defenses.
    assert armies is not None and armies["covered_days"] == [sunday.isoformat()]
    assert [
        (row["name"], row["battles"], row["three_stars"], row["trophies"], row["legends"])
        for row in armies["rows"]
    ] == [("Thrower", 8, 0, 240, {"battles": 14, "three_stars": 4, "trophies": 423})]
    assert armies["total"] == {"battles": 8, "three_stars": 0, "trophies": 240}
    assert armies["legends_total"] == {"battles": 17, "three_stars": 4, "trophies": 484}
    assert others is not None and others["rows"] == []
    assert others["total"] == {"battles": 3, "three_stars": 0, "trophies": 61}
    # Thrower's two attacks won 26 and 40. The other 16 attacks, by Other
    # armies, won 573: P41426's 184, P39803153's 69 and STEADY's 320.
    assert army_types_view is not None
    assert [
        (row["label"], row["usage_count"], row["average_trophies"])
        for row in army_types_view["rows"]
    ] == [("Other", 16, 573 / 16), ("Thrower", 2, 33.0)]


AFTER_LOSS = "#2PP"


def test_monday_reset_of_a_sunday_below_5000_only_after_its_loss(
    database_url: str, archive_server, monkeypatch
) -> None:
    """The 12 October 2026 case on an ordinary Sunday: the day ends at 5,010
    before its automatic loss and 4,836 after it, and the Monday raise
    takes it to 5,000. The Reset reading, taken before the loss, fits; a
    05:15 reading fits nothing, so the day is Inconsistent. It must still
    save, its next start 5,000, and the Monday board must publish with it."""
    saturday, sunday, monday = day(6), day(7), day(8)
    with domain_database(database_url) as connection_info:
        story = _story(connection_info, archive_server, monkeypatch, AFTER_LOSS)
        # From 5,100 Saturday ends at 4,940. Sunday's 2 defenses lose 50, so
        # its 6 missing cost floor(290 / 10) = 29 each.
        story.players[AFTER_LOSS].battles = (
            _saturday(saturday) + attacks(sunday, 40, 40, 40) + defenses(sunday, 30, 20))
        story.reset(saturday, {AFTER_LOSS: (5100, SEASON)})
        story.reset(sunday, {AFTER_LOSS: (4940, SEASON)})
        # The collector reads active players during the day; the board adds
        # the battles after this reading to it.
        story.read(AFTER_LOSS, sunday + timedelta(hours=1, minutes=20), 4940 - 30 + 40)
        story.run_worker()
        story.reset(monday, {AFTER_LOSS: (5010, SEASON)}, run=False)
        story.read(AFTER_LOSS, monday + timedelta(minutes=15), 4980)
        story.read(AFTER_LOSS, monday + timedelta(minutes=20))
        story.run_worker()
        saved = story.saved_day(AFTER_LOSS, sunday)
        story.wait(timedelta(hours=1))
        unfinished = story.unfinished_jobs()
        members = story.board_members(monday)
        board = story.served_board()
        _assert_served_calendars(story, AFTER_LOSS, (4, 5))

    assert unfinished == []
    assert saved == {
        "state": "Inconsistent", "start": 4940, "end": 4836, "next_start": 5000,
        "automatic_loss": 174, "raise": 164, "attacks": 3, "defenses": 2, "residual": 0,
    }
    assert members == {AFTER_LOSS: "inconsistent"}
    assert board is not None
    assert [(entry["tag"], entry["trophies"]) for entry in board["entries"]] == [
        (AFTER_LOSS, 5010)]


RAISED, EXACT, UNRAISED, UNSETTLED, IN_FLIGHT, ZERO, DROPPED_WEEKLY = (
    "#2PP", "#8PP", "#9PP", "#PPP", "#YPP", "#LPP", "#QPP")


def test_monday_reset_with_sundays_ending_around_5000(
    database_url: str, archive_server, monkeypatch
) -> None:
    """Each player's Sunday ends near 5,000 a different way, and every one
    must save and rank on the Monday board. The days must have ended by the
    real clock, so this is the previous Season's Monday, 28 September 2026."""
    season = PREVIOUS_SEASON
    saturday, sunday, monday = day(20, season), day(21, season), day(22, season)
    with domain_database(database_url) as connection_info:
        story = _story(connection_info, archive_server, monkeypatch,
                       RAISED, EXACT, UNRAISED, UNSETTLED, IN_FLIGHT, ZERO, DROPPED_WEEKLY)
        # From 5,300 each Saturday ends at 5,140; EXACT's at 5,160.
        for player in story.players.values():
            player.battles = _saturday(saturday)
        story.players[EXACT].battles += attacks(saturday + timedelta(hours=13), 20)
        sunday_battles = {
            # 1 attack and 8 defenses: ends at 4,940, raised by 60.
            RAISED: attacks(sunday, 40) + defenses(sunday, *[30] * 8),
            # 8 defenses of 20: ends at exactly 5,000, so no raise.
            EXACT: defenses(sunday, *[20] * 8),
            # As RAISED, but the Reset reading comes before the raise.
            UNRAISED: attacks(sunday, 40) + defenses(sunday, *[30] * 8),
            # 1 attack and 2 defenses: 5,120 before its loss of 6 * 30,
            # then 4,940, raised by 60; the Reset reading comes before both.
            UNSETTLED: attacks(sunday, 40) + defenses(sunday, *[30] * 2),
            # 8 defenses, then an attack ending at 05:04:30, after the Reset
            # reading: it still belongs to Sunday, which ends at 4,940.
            IN_FLIGHT: defenses(sunday, *[30] * 8)
            + [Battle(monday + timedelta(minutes=4, seconds=30), 40, True)],
            # 1 attack, no defense: charged for all 8 (240), ending at
            # 4,940, which the raise hides.
            ZERO: attacks(sunday, 40),
            # As RAISED, but ranked too low to stay in Legend I: no raise.
            DROPPED_WEEKLY: attacks(sunday, 40) + defenses(sunday, *[30] * 8),
        }
        for tag, battles in sunday_battles.items():
            story.players[tag].battles += battles
        story.reset(saturday, {tag: (5300, season) for tag in story.players})
        story.reset(sunday, {tag: (5160 if tag == EXACT else 5140, season)
                             for tag in story.players})
        # The last regular checks, before the in-flight attack and the loss.
        story.reads(monday - timedelta(minutes=10), {
            RAISED: 4940, EXACT: 5000, UNRAISED: 4940, UNSETTLED: 5120,
            IN_FLIGHT: 4900, ZERO: 5180, DROPPED_WEEKLY: 4940,
        }, season)
        story.reset(monday, {
            RAISED: (5000, season), EXACT: (5000, season), UNRAISED: (4940, season),
            UNSETTLED: (5120, season), IN_FLIGHT: (5000, season), ZERO: (5000, season),
            DROPPED_WEEKLY: (4940, season),
        })
        # The 05:20 settlement check: every loss and raise has landed.
        # DROPPED_WEEKLY's profile has shown Legend II since 05:13.
        story.players[DROPPED_WEEKLY].dropped = True
        for minutes in (13, 20):
            story.read(DROPPED_WEEKLY, monday + timedelta(minutes=minutes), 4940)
        story.reads(monday + timedelta(minutes=20), {
            tag: 5000 for tag in story.players if tag != DROPPED_WEEKLY}, season)
        story.run_worker()
        days = {tag: story.saved_day(tag, sunday) for tag in story.players}
        story.wait(timedelta(hours=1))
        unfinished = story.unfinished_jobs()
        members = story.board_members(monday)
        board = story.served_board()
        from player_facts_postgres_support import assert_weekly_facts

        assert_weekly_facts(story, sunday, monday, RAISED, DROPPED_WEEKLY, IN_FLIGHT)
    assert unfinished == []
    sunday_day = {
        "start": 5140, "end": 4940, "next_start": 5000, "automatic_loss": None,
        "raise": 60, "attacks": 1, "defenses": 8, "residual": 0,
    }
    assert days[RAISED] == {"state": "Complete", **sunday_day}
    assert days[EXACT] == {
        "state": "Complete", "start": 5160, "end": 5000, "next_start": 5000,
        "automatic_loss": None, "raise": 0, "attacks": 0, "defenses": 8, "residual": 0,
    }
    assert days[UNSETTLED] == {
        **sunday_day, "state": "Complete", "automatic_loss": 180, "defenses": 2,
    }
    assert days[IN_FLIGHT] == {"state": "Complete", **sunday_day}
    assert days[DROPPED_WEEKLY] == {
        "state": "Complete", **sunday_day, "next_start": 4940, "raise": 0}
    # The reading after the Reset cannot show how much the charge was, as the
    # raise hides it, so none is taken and the day's end is unproven.
    assert days[ZERO] == {
        "state": "Partial", "start": 5140, "end": 5180, "next_start": 5000,
        "automatic_loss": None, "raise": 0, "attacks": 1, "defenses": 0,
        "residual": None,
    }
    # The raise can land after the Reset reading (12 October 2026).
    assert days[UNRAISED] == {"state": "Complete", **sunday_day}
    assert members == {
        RAISED: "complete", EXACT: "complete", UNRAISED: "complete",
        UNSETTLED: "complete", IN_FLIGHT: "complete", ZERO: "partial",
        DROPPED_WEEKLY: "complete",
    }
    # Each ranks by their total at 05:00:00, before any automatic loss or
    # raise and without the attack that ended after it.
    assert _ranked(board) == {
        ZERO: 5180, UNSETTLED: 5120, EXACT: 5000, RAISED: 4940, UNRAISED: 4940,
        DROPPED_WEEKLY: 4940, IN_FLIGHT: 4900,
    }


DROPPED_SUNDAY, LAGGING = "#2PP", "#8PP"


def test_dropping_out_of_legend_i_keeps_sundays_confirmed_total(
    database_url: str, archive_server, monkeypatch
) -> None:
    """#2U8VQPQU9 of 23 November 2026, by its saved data: Sunday started at
    3,792 and two attacks of 12 at 01:40:56 and 01:41:45 ended it at 3,816,
    with no defense, so the game may charge it for all 8 missing defenses or
    nothing. A 02:00:27 reading and the 05:05:29 Reset reading showed 3,816,
    proving the Reset total, and the first board confirmed it. From 05:23
    its profile read Legend II, and once the new week was recorded below
    Legend I the day's automatic loss had no basis: the saved result lost
    its proof and the entry turned uncertain at the same 3,816, as 54 did by
    the next morning. The loss is still unknown, so the day stays Partial with no
    EOD and the Reset reading as its next start, but the total at 05:00 was
    proven before it, and stays so. LAGGING, last read at 01:20, has a Reset
    reading still lacking the credit of its last attack, which proves
    nothing, before the drop or after it."""
    saturday, sunday, monday = day(6), day(7), day(8)
    with domain_database(database_url) as connection_info:
        story = _story(connection_info, archive_server, monkeypatch, DROPPED_SUNDAY, LAGGING)
        # From 3,952 Saturday ends at 3,792, its 8 defenses averaging 30.
        for player in story.players.values():
            player.battles = _saturday(saturday) + [
                Battle(monday - timedelta(hours=3, minutes=19, seconds=4), 12, True),
                Battle(monday - timedelta(hours=3, minutes=18, seconds=15), 12, True)]
        story.reset(saturday, {tag: (3952, SEASON) for tag in story.players})
        story.reset(sunday, {tag: (3792, SEASON) for tag in story.players})
        story.read(DROPPED_SUNDAY, monday - timedelta(hours=2, minutes=59, seconds=33), 3816)
        story.read(LAGGING, monday - timedelta(hours=3, minutes=40), 3792)
        story.reset(monday, {DROPPED_SUNDAY: (3816, SEASON), LAGGING: (3804, SEASON)})
        first = _marks(story.served_board())
        # Both drop to Legend II, whose profiles name Season 0 and show no
        # Legend trophies: the worker records the week below Legend I.
        for tag, player in story.players.items():
            player.dropped = True
            for minutes in (24, 66):
                story.read(tag, monday + timedelta(minutes=minutes), 0)
        story.run_worker()
        story.wait(timedelta(hours=1))
        unfinished = story.unfinished_jobs()
        days = {tag: story.saved_day(tag, sunday) for tag in story.players}
        totals = {tag: _reset_total(connection_info, tag, sunday) for tag in story.players}
        newest = _marks(story.served_board())

    assert unfinished == []
    assert first == {DROPPED_SUNDAY: (3816, "confirmed"), LAGGING: (3816, "uncertain")}
    # The day's EOD and next start wait for the loss, as before.
    dropped_day = {
        "state": "Partial", "start": 3792, "end": None, "next_start": 3816,
        "automatic_loss": None, "raise": 0, "attacks": 2, "defenses": 0, "residual": None,
    }
    assert days == {DROPPED_SUNDAY: dropped_day, LAGGING: {**dropped_day, "next_start": 3804}}
    # The stored Reset total keeps its proof, so the board keeps its mark.
    assert newest == first
    assert {tag: (total["value"], total["proven"]) for tag, total in totals.items()} == {
        DROPPED_SUNDAY: (3816, True), LAGGING: (3816, False)}


def _marks(board: dict[str, object] | None) -> dict[str, tuple[int, str]]:
    """Each served board entry's trophies and mark."""
    _ranked(board)
    return {entry["tag"]: (entry["trophies"], entry["confidence"]) for entry in board["entries"]}


OFFICIAL, LATE_RESET, NO_DEFENSE, DAY_1_LOSS, SHIELDED, END_LOSS, DISAGREES, DROPPED = (
    "#2PP", "#8PP", "#9PP", "#PPP", "#YPP", "#LPP", "#QPP", "#GPP")


def test_season_end_reset_and_its_first_day(
    database_url: str, archive_server, monkeypatch
) -> None:
    """The Season ending at the 5 October 2026 Reset, then its next Season's
    Day 1. Day 28's end is hidden by the Season reset until the game's
    official final total arrives hours later; Day 1 starts every Legend I
    player at 5,000 and has its own automatic loss rules."""
    day_27, day_28 = day(27, PREVIOUS_SEASON), day(28, PREVIOUS_SEASON)
    day_1, day_2 = day(1), day(2)
    old, new = PREVIOUS_SEASON, SEASON
    with domain_database(database_url) as connection_info:
        story = _story(connection_info, archive_server, monkeypatch, OFFICIAL,
                       LATE_RESET, NO_DEFENSE, DAY_1_LOSS, SHIELDED, END_LOSS,
                       DISAGREES, DROPPED)
        # From 5,600 Day 27 ends at 5,440; SHIELDED sits at 5,400 for both
        # days. Day 28: 3 attacks of 40 and 8 defenses of 30 end at 5,320.
        last_day = attacks(day_28, 40, 40, 40) + defenses(day_28, *[30] * 8)
        for tag, player in story.players.items():
            player.battles = [] if tag == SHIELDED else _saturday(day_27) + last_day
        # LATE_RESET ends at 5,400; END_LOSS at 5,420 before its loss of
        # 6 * 30 and 5,240 after it.
        story.players[LATE_RESET].battles = _saturday(day_27) + attacks(
            day_28, *[40] * 5) + defenses(day_28, *[30] * 8)
        story.players[END_LOSS].battles = _saturday(day_27) + attacks(
            day_28, 40) + defenses(day_28, 30, 30)
        # Day 1: an attack of 40 and 8 defenses of 20 end at 4,880, but for
        # LATE_RESET and DISAGREES, whose first battles wait for their late
        # Season resets (4,960 with defenses of 10), NO_DEFENSE (2 attacks,
        # 5,080) and DAY_1_LOSS (3 attacks and a defense of 30: 5,090 before
        # its Day 1 loss of 2 * 30, 5,030 after).
        for tag in (OFFICIAL, SHIELDED, END_LOSS):
            story.players[tag].battles += attacks(day_1, 40) + defenses(day_1, *[20] * 8)
        for tag in (LATE_RESET, DISAGREES):
            story.players[tag].battles += attacks(day_1 + timedelta(hours=2), 40) + defenses(
                day_1 + timedelta(hours=3), *[10] * 8)
        story.players[NO_DEFENSE].battles += attacks(day_1, 40, 40)
        story.players[DAY_1_LOSS].battles += attacks(day_1, 40, 40, 40) + defenses(day_1, 30)

        story.reset(day_27, {tag: (5400 if tag == SHIELDED else 5600, old)
                             for tag in story.players})
        story.reset(day_28, {tag: (5400 if tag == SHIELDED else 5440, old)
                             for tag in story.players})
        ends = {tag: 5320 for tag in story.players}
        ends.update({LATE_RESET: 5400, SHIELDED: 5400, END_LOSS: 5420})
        story.reads(day_1 - timedelta(minutes=10), ends, old)
        # At the Season's end DROPPED, ranked too low, drops to Legend II.
        # LATE_RESET's and DISAGREES's Season resets land after 05:20; until
        # then DISAGREES reads the game's total, 30 below the calculated end,
        # as 16 players did on 5 October 2026.
        story.players[DROPPED].dropped = True
        opening = {tag: (5000, new) for tag in story.players}
        opening.update({LATE_RESET: (5400, new), DISAGREES: (5290, new),
                        DROPPED: (5320, None)})
        _assert_served_calendars(story, LATE_RESET, (0, 1))
        story.reset(day_1, opening)
        story.reads(day_1 + timedelta(minutes=20), {
            tag: trophies for tag, (trophies, _) in opening.items()})
        for tag in (LATE_RESET, DISAGREES):
            story.read(tag, day_1 + timedelta(hours=1), 5000)
        story.run_worker()
        published_board = story.served_board(day_1)
        _assert_served_calendars(story, OFFICIAL, (2, 3))
        # The official final totals arrive at 11:00 and include each
        # automatic loss; DISAGREES's is 30 below the calculated end.
        finals = {**ends, END_LOSS: 5240, DISAGREES: 5290}
        story.history(day_1 + timedelta(hours=6), day_1, finals)
        story.run_worker()
        season_end = {tag: story.saved_day(tag, day_28) for tag in story.players}
        story.wait(timedelta(hours=1))
        season_end_members = story.board_members(day_1)
        season_end_board = story.served_board(day_1)
        from player_facts_postgres_support import assert_season_end_facts

        assert_season_end_facts(story, OFFICIAL, day_28, day_1)
        # The nightly re-check reads Day 28's rows against the same rule.
        with psycopg.connect(story.connection_info) as connection:
            players = [int(row[0]) for row in connection.execute("SELECT id FROM players")]
            board_checks = [finding for finding in reconcile_pass.judge(
                connection, day_28, players)[0] if finding.check == "board"]

        playing = [tag for tag in story.players if tag != DROPPED]
        day_1_ends = {tag: 4880 for tag in playing}
        day_1_ends.update({LATE_RESET: 4960, DISAGREES: 4960, NO_DEFENSE: 5080,
                           DAY_1_LOSS: 5090})
        story.reads(day_2 - timedelta(minutes=10), day_1_ends)
        story.reset(day_2, {tag: (trophies, new) for tag, trophies in day_1_ends.items()})
        story.reads(day_2 + timedelta(minutes=20), {**day_1_ends, DAY_1_LOSS: 5030})
        story.run_worker()
        first_day = {tag: story.saved_day(tag, day_1) for tag in playing}
        story.wait(timedelta(hours=1))
        unfinished = story.unfinished_jobs()
        first_day_members = story.board_members(day_2)
        first_day_board = story.served_board(day_2)
    assert unfinished == []
    # Once the official total arrives it is Day 28's end; how the Season
    # reset is then recorded is pinned by test_reset_settlement_state_postgres.
    ended = ("state", "start", "end", "automatic_loss", "attacks", "defenses")
    last_days = {tag: {key: saved[key] for key in ended} for tag, saved in season_end.items()}
    played = dict(zip(ended, ("Complete", 5440, 5320, None, 3, 8), strict=True))
    assert last_days == {
        OFFICIAL: played, NO_DEFENSE: played, DAY_1_LOSS: played, DROPPED: played,
        LATE_RESET: {**played, "end": 5400, "attacks": 5},
        SHIELDED: {**played, "start": 5400, "end": 5400, "attacks": 0, "defenses": 0},
        END_LOSS: {**played, "end": 5240, "automatic_loss": 180, "attacks": 1, "defenses": 2},
        # The official total is 30 below every battle and reading.
        DISAGREES: {**played, "state": "Inconsistent"},
    }
    assert season_end_members == {
        tag: "inconsistent" if tag == DISAGREES else "complete" for tag in story.players}
    # The Season's last board shows a Complete day's EOD, after its automatic
    # loss, as the official total does: END_LOSS at 5,240, not 5,420. On
    # 5 October 2026, 1,976 of 11,961 board values were higher by exactly
    # that loss. DISAGREES's day is not Complete, so its reading stays until
    # the official total arrives, which then shows instead.
    season_end_totals = {
        END_LOSS: 5240, LATE_RESET: 5400, SHIELDED: 5400, OFFICIAL: 5320,
        NO_DEFENSE: 5320, DAY_1_LOSS: 5320, DISAGREES: 5320, DROPPED: 5320,
    }
    assert _ranked(published_board) == season_end_totals
    assert _ranked(season_end_board) == {**season_end_totals, DISAGREES: 5290}
    # The official total proves it, and the re-check agrees.
    confidence = {entry["tag"]: entry["confidence"] for entry in season_end_board["entries"]}
    assert confidence[END_LOSS] == confidence[DISAGREES] == "confirmed"
    assert board_checks == []
    # Day 1 starts at 5,000 by the Season rule, whatever its Reset read.
    day_1_played = {
        "state": "Complete", "start": 5000, "end": 4880, "next_start": 4880,
        "automatic_loss": None, "raise": 0, "attacks": 1, "defenses": 8, "residual": 0,
    }
    late = {**day_1_played, "end": 4960, "next_start": 4960}
    assert first_day == {
        OFFICIAL: day_1_played, SHIELDED: day_1_played, END_LOSS: day_1_played,
        # A reading before the Season reset fits the official total.
        LATE_RESET: late, DISAGREES: late,
        # Day 1 never charges a day with no defense.
        NO_DEFENSE: {**day_1_played, "end": 5080, "next_start": 5080,
                     "attacks": 2, "defenses": 0},
        # Day 1 charges attacks less defenses missing defenses, by its own
        # average; the Reset reading came before it.
        DAY_1_LOSS: {**day_1_played, "end": 5030, "next_start": 5030,
                     "automatic_loss": 60, "attacks": 3, "defenses": 1},
    }
    assert first_day_members == {tag: "complete" for tag in playing}
    # Every other board keeps the total before the automatic loss: DAY_1_LOSS
    # at 5,090, not its EOD of 5,030.
    assert _ranked(first_day_board) == {
        DAY_1_LOSS: 5090, NO_DEFENSE: 5080, LATE_RESET: 4960, DISAGREES: 4960,
        OFFICIAL: 4880, SHIELDED: 4880, END_LOSS: 4880,
    }


(SHIELD_RUN, GAP_BEFORE, FULL_WITH_GAP, NO_START, NINTH, CHAIN_BROKEN,
 CONTRADICTED, LAGGED, CROWDED, UNSETTLED_LOSS, ZERO_CHARGED, NO_OPPONENT) = (
    "#2PP", "#8PP", "#9PP", "#PPP", "#YPP", "#LPP", "#QPP", "#CPP", "#GPP", "#RPP", "#JPP",
    "#UPP")


def test_wednesday_reset_with_days_that_once_could_not_save(
    database_url: str, archive_server, monkeypatch
) -> None:
    """The Reset of Wednesday 30 September 2026 ends Tuesday, Day 23. Each
    player's Tuesday is a case the reliability reports of 12 October 2026
    found could reject a day or leave it waiting: every one must save, and
    every player must rank on the Wednesday board."""
    season = PREVIOUS_SEASON
    day_20, day_21, day_22, tuesday, wednesday = (
        day(n, season) for n in (20, 21, 22, 23, 24))
    tracked = [SHIELD_RUN, GAP_BEFORE, FULL_WITH_GAP, NINTH, CHAIN_BROKEN, CONTRADICTED,
               LAGGED, CROWDED, UNSETTLED_LOSS, ZERO_CHARGED, NO_OPPONENT]
    with domain_database(database_url) as connection_info:
        story = _story(connection_info, archive_server, monkeypatch, *tracked, NO_START)
        # From 5,500 Day 20 ends at 5,340, and Days 21 and 22 end where they
        # began; SHIELD_RUN plays nothing after Day 20.
        for tag in tracked:
            story.players[tag].battles = _saturday(day_20) + (
                [] if tag == SHIELD_RUN else _even(day_21) + _even(day_22))
        # The collector missed these players' Day 22 afternoons, and their 42
        # multiplayer battles pushed the morning out of the 50-row log.
        for tag in (GAP_BEFORE, CHAIN_BROKEN):
            story.players[tag].battles += multiplayer(day_22 + timedelta(hours=9), 42)
        tuesday_battles = {
            # SHIELD_RUN plays nothing for 3 days: its third shielded day,
            # which the database refused until 9 October 2026.
            SHIELD_RUN: [],
            # 1 attack and 2 defenses, but the automatic loss needs Day 22's
            # defenses, which the gap hides: 5,320 before it.
            GAP_BEFORE: attacks(tuesday, 40) + defenses(tuesday, 30, 30),
            # 8 attacks and 8 defenses after 34 multiplayer battles: the log
            # does not reach the day's start, but holds all 16: 5,420.
            FULL_WITH_GAP: multiplayer(tuesday + timedelta(minutes=5), 34)
            + attacks(tuesday + timedelta(hours=2), *[40] * 8)
            + defenses(tuesday + timedelta(hours=2), *[30] * 8),
            # First tracked at Tuesday's Reset, whose profile never answered:
            # 16 battles and no start.
            NO_START: attacks(tuesday, *[40] * 8) + defenses(tuesday, *[30] * 8),
            # 9 attacks in the log, one more than the game allows: 5,460.
            NINTH: attacks(tuesday, *[40] * 9) + defenses(tuesday, *[30] * 8),
            # Day 22 has a gap and Tuesday's Reset read Season 0, so Tuesday
            # has no start: 2 attacks and 8 defenses, 160 down.
            CHAIN_BROKEN: attacks(tuesday, 40, 40) + defenses(tuesday, *[30] * 8),
            # The same battles, but a 17:00 reading is 10 below what they
            # add up to by then: 5,180.
            CONTRADICTED: attacks(tuesday, 40, 40) + defenses(tuesday, *[30] * 8),
            # The same battles, read 15 minutes after the second attack, past
            # its 10 minutes to land, still without its gain: the game
            # crediting the attacker late, not a contradiction.
            LAGGED: attacks(tuesday, 40, 40) + defenses(tuesday, *[30] * 8),
            # 4 attacks and 3 defenses, one more than MAX_AMBIGUOUS_BATTLES,
            # in the 10 minutes before a 23:00 reading of 5,265, which no mix
            # of these battles, each a multiple of 10, adds up to: 5,260.
            CROWDED: defenses(tuesday, *[30] * 5) + [
                Battle(tuesday + timedelta(hours=17, minutes=51 + n), 30, False) if n % 2
                else Battle(tuesday + timedelta(hours=17, minutes=51 + n), 40, True)
                for n in range(MAX_AMBIGUOUS_BATTLES + 1)],
            # 1 attack and 2 defenses: 5,320 before a loss of 6 * 30.
            UNSETTLED_LOSS: attacks(tuesday, 40) + defenses(tuesday, 30, 30),
            # 2 attacks and no defense: 5,420 before a charge of 8 * 30.
            ZERO_CHARGED: attacks(tuesday, 40, 40),
            # 1 attack, 6 defenses and a "no opponent, no battle" defense
            # row: 7 used slots, so 1 missing, at floor(420 / 15) = 28 with
            # Day 22's 8. 5,200 before it.
            NO_OPPONENT: attacks(tuesday, 40) + defenses(tuesday, *[30] * 6)
            + [Battle(tuesday + timedelta(hours=10), 0, False, opponent=False)],
        }
        for tag, battles in tuesday_battles.items():
            story.players[tag].battles += battles
        story.reset(day_20, {tag: (5500, season) for tag in tracked})
        story.reset(day_21, {tag: (5340, season) for tag in tracked})
        story.reset(day_22, {tag: (5340, season) for tag in tracked})
        story.reset(tuesday, {
            **{tag: (5340, season) for tag in tracked},
            CHAIN_BROKEN: (5340, None), NO_START: (None, season),
        })
        story.read(CONTRADICTED, tuesday + timedelta(hours=12), 5170, season)
        story.read(CONTRADICTED, tuesday + timedelta(hours=12, minutes=1))
        story.read(LAGGED, tuesday + timedelta(hours=2, minutes=15), 5320, season)
        story.read(LAGGED, tuesday + timedelta(hours=2, minutes=16))
        story.read(CROWDED, tuesday + timedelta(hours=18), 5265, season)
        story.read(CROWDED, tuesday + timedelta(hours=18, minutes=1))
        ends = {
            SHIELD_RUN: 5340, GAP_BEFORE: 5320, FULL_WITH_GAP: 5420, NO_START: 5420,
            NINTH: 5460, CHAIN_BROKEN: 5180, CONTRADICTED: 5180, LAGGED: 5180, CROWDED: 5260,
            UNSETTLED_LOSS: 5320, ZERO_CHARGED: 5420, NO_OPPONENT: 5200,
        }
        story.reads(wednesday - timedelta(minutes=10), ends, season)
        # The Reset reads come before the automatic losses; the 05:20
        # settlement check after them.
        story.reset(wednesday, {tag: (trophies, season) for tag, trophies in ends.items()})
        story.reads(wednesday + timedelta(minutes=20), {
            **ends, GAP_BEFORE: 5140, UNSETTLED_LOSS: 5140, ZERO_CHARGED: 5180,
            NO_OPPONENT: 5172}, season)
        story.run_worker()
        days = {tag: story.saved_day(tag, tuesday) for tag in story.players}
        with psycopg.connect(connection_info) as connection:
            shielded = connection.execute(
                "SELECT shield_duration_days FROM ranked_day_versions AS day"
                " JOIN players AS player ON player.id = day.player_id"
                " WHERE player.normalized_tag = %s AND day.ranked_day_start = %s"
                " ORDER BY day.version DESC LIMIT 1", (SHIELD_RUN, tuesday),
            ).fetchone()
        story.wait(timedelta(hours=1))
        unfinished = story.unfinished_jobs()
        members = story.board_members(wednesday)
        board = story.served_board(wednesday)
        from player_facts_postgres_support import assert_wednesday_facts

        assert_wednesday_facts(story, tuesday, wednesday,
                               (NO_START, FULL_WITH_GAP, NINTH, GAP_BEFORE, SHIELD_RUN))
    assert unfinished == []
    played = {"state": "Complete", "start": 5340, "automatic_loss": None, "raise": 0,
              "residual": 0}
    assert days[SHIELD_RUN] == {**played, "end": 5340, "next_start": 5340,
                                "attacks": 0, "defenses": 0}
    assert shielded == (3,)
    # Without Day 22's defenses the loss cannot be worked out, so the day's
    # end is unknown and Wednesday starts from the Reset reading.
    assert days[GAP_BEFORE] == {
        **played, "state": "Partial", "end": None, "next_start": 5320, "attacks": 1,
        "defenses": 2, "residual": None,
    }
    assert days[FULL_WITH_GAP] == {**played, "end": 5420, "next_start": 5420,
                                   "attacks": 8, "defenses": 8}
    unproven = {**played, "state": "Partial", "start": None, "end": None,
                "residual": None}
    assert days[NO_START] == {**unproven, "next_start": 5420, "attacks": 8, "defenses": 8}
    assert days[CHAIN_BROKEN] == {**unproven, "next_start": 5180, "attacks": 2,
                                  "defenses": 8}
    # The ninth attack is kept, and marks the day Partial.
    assert days[NINTH] == {**played, "state": "Partial", "end": 5460,
                           "next_start": 5460, "attacks": 9, "defenses": 8}
    assert days[CONTRADICTED] == {**played, "state": "Inconsistent", "end": 5180,
                                  "next_start": 5180, "attacks": 2, "defenses": 8}
    assert days[LAGGED] == {**played, "end": 5180, "next_start": 5180, "attacks": 2,
                            "defenses": 8}
    # A reading with more than MAX_AMBIGUOUS_BATTLES battles possibly in
    # flight is not judged, so a value no combination explains does not
    # contradict the day.
    assert days[CROWDED] == {**played, "end": 5260, "next_start": 5260, "attacks": 4,
                             "defenses": 8}
    assert days[UNSETTLED_LOSS] == {**played, "end": 5140, "next_start": 5140,
                                    "automatic_loss": 180, "attacks": 1, "defenses": 2}
    assert days[NO_OPPONENT] == {**played, "end": 5172, "next_start": 5172,
                                 "automatic_loss": 28, "attacks": 1, "defenses": 6}
    assert days[ZERO_CHARGED] == {**played, "end": 5180, "next_start": 5180,
                                  "automatic_loss": 240, "attacks": 2, "defenses": 0}
    assert members == {
        SHIELD_RUN: "complete", GAP_BEFORE: "partial", FULL_WITH_GAP: "complete",
        NO_START: "partial", NINTH: "partial", CHAIN_BROKEN: "partial",
        CONTRADICTED: "inconsistent", LAGGED: "complete", CROWDED: "complete",
        UNSETTLED_LOSS: "complete",
        ZERO_CHARGED: "complete", NO_OPPONENT: "complete",
    }
    # Each ranks by their total at 05:00:00, before any automatic loss.
    assert _ranked(board) == {
        NINTH: 5460, FULL_WITH_GAP: 5420, NO_START: 5420, ZERO_CHARGED: 5420,
        SHIELD_RUN: 5340, GAP_BEFORE: 5320, UNSETTLED_LOSS: 5320, CROWDED: 5260,
        NO_OPPONENT: 5200,
        CHAIN_BROKEN: 5180, CONTRADICTED: 5180, LAGGED: 5180,
    }


# The 12 October 2026 Reset swept 13,391 players among 1.2 million saved
# battles. A story's worker takes about 0.2 s a player a Reset, so here the
# other players and their battles are saved directly, and SWEPT players go
# through the worker.
POPULATION, BATTLES_A_DAY, SWEPT = 10_000, 20_000, 200


def _seed_population(connection_info: str) -> None:
    """POPULATION other players, and BATTLES_A_DAY battles among them on each
    of the Season's first 7 days, each with its attacker's report and army,
    as production saves them; then fresh table statistics, as production
    keeps. Battles without armies made the database read the whole battles
    table once for each battle of the board's army build."""
    with psycopg.connect(connection_info, autocommit=True) as connection:
        connection.execute("SET session_replication_role = replica")
        connection.execute(
            "INSERT INTO players (id, normalized_tag) OVERRIDING SYSTEM VALUE"
            " SELECT 1000000 + i, '#OTHER' || i FROM generate_series(1, %s) AS i",
            (POPULATION,),
        )
        connection.execute(
            """
            WITH battle AS (
                INSERT INTO legend_battles
                    (ranked_day_start, attacker_player_id, defender_player_id)
                SELECT %(season)s + day * interval '24 hours',
                       1000001 + i %% %(players)s,
                       1000001 + (i %% %(players)s + 1 + i / %(players)s * 37 + day)
                           %% %(players)s
                FROM generate_series(0, 6) AS day,
                     generate_series(0, %(battles)s - 1) AS i
                RETURNING id, ranked_day_start, attacker_player_id
            ), evidence AS (
                INSERT INTO battle_evidence (
                    battle_id, source_row_id, observation_id, reporting_player_id,
                    perspective, battle_timestamp, stars, destruction_percentage,
                    army_share_code, attacker_gain, defender_loss,
                    trophy_rule_version, source_observed_at, parser_version)
                SELECT id, -id, -id, attacker_player_id, 'attacker',
                       ranked_day_start + interval '1 hour', 3, 100, 'u1x0-2x1', 40, 40,
                       'test', ranked_day_start + interval '1 hour', 'test'
                FROM battle
                RETURNING id, battle_id, source_observed_at
            )
            INSERT INTO battle_perspectives
                (battle_id, perspective, evidence_id, source_observed_at)
            SELECT battle_id, 'attacker', id, source_observed_at FROM evidence
            """,
            {"season": SEASON, "players": POPULATION, "battles": BATTLES_A_DAY},
        )
        connection.execute("ANALYZE")


def _battle_reads(connection_info: str) -> tuple[int, int]:
    """Rows of the battles table read by full scans so far, and its size,
    once every connection is closed and has reported its reads."""
    close_kept_databases(connection_info)
    counts = None
    for _ in range(50):
        with psycopg.connect(connection_info) as connection:
            latest = connection.execute(
                "SELECT seq_tup_read, n_live_tup FROM pg_stat_user_tables"
                " WHERE relname = 'legend_battles'"
            ).fetchone()
        if latest == counts:
            return latest
        counts = latest
        time.sleep(0.2)
    return counts


def test_reset_at_full_size(database_url: str, archive_server, monkeypatch) -> None:
    """The 12 October 2026 Reset among a Season's saved battles. Its
    never-played check read every saved battle once a call, 500 ms each, and
    Legend day results fell 88,000 jobs behind. A Reset's work for each
    player must not grow with the battles saved: no query may read the whole
    battles table for a player, and each player's work keeps to a time
    bound. Half the players never played and sit at 5,000."""
    sunday, monday = day(7), day(8)
    with domain_database(database_url) as connection_info:
        _seed_population(connection_info)
        # Tags apart from the battle logs' opponents.
        tags = [f"#P{_tag(n)[1:]}" for n in range(1, SWEPT + 1)]
        played, unplayed = tags[: SWEPT // 2], tags[SWEPT // 2:]
        story = _story(connection_info, archive_server, monkeypatch, *tags)
        for tag in played:
            story.players[tag].battles = _even(sunday) + attacks(
                sunday + timedelta(hours=6), 40, 40)
        story.reset(sunday, {**{tag: (5300, SEASON) for tag in played},
                             **{tag: (5000, None) for tag in unplayed}})
        story.reset(monday, {**{tag: (5380, SEASON) for tag in played},
                             **{tag: (5000, None) for tag in unplayed}}, run=False)
        # The Sunday Reset's rows are new since the last statistics.
        with psycopg.connect(connection_info, autocommit=True) as connection:
            connection.execute("ANALYZE")
        read_before, _ = _battle_reads(connection_info)
        started = time.monotonic()
        story.run_worker()
        seconds = time.monotonic() - started
        read_after, battles = _battle_reads(connection_info)
        unfinished = story.unfinished_jobs()
        members = story.board_members(monday)
        board = story.served_board()
        second_page = story.served_board(offset=100)
        transcript = board_transcript(connection_info, monday)
    assert unfinished == []
    frozen = transcript.pop("frozen")
    assert transcript == {
        "versions": [
            (1, 'published', 'published', 'finalized', [], None, 'snapshot@1:m1', 'army@1:m2', 1, 1),
        ],
        "members": [
            (1, 'terminal', 'complete', 'complete', 100),
            (1, 'terminal', 'missing', 'unavailable', 100),
        ],
        "rebuilds": [],
        "identities": [('analytics', 1, 'snapshot@1:m1'), ('army', 1, 'army@1:m2')],
        "events": [(1, None)],
        "jobs": [
            ('build_snapshot:boundary:2026-10-12T05:00:00Z:gen:1:manifest:m1', 'complete'),
            ('build_analytics:snapshot:#:v1:input:h1', 'complete'),
            ('build_army_analytics:boundary:2026-10-12T05:00:00Z:gen:1:manifest:m2', 'complete'),
        ],
    }
    # Each member once in each frozen list; the never-played ones have no
    # day, so no armies.
    assert sorted(Counter((row[0], row[3]) for row in frozen).items()) == [
        (("army@1:m2", "Complete"), 100), (("army@1:m2", "Unavailable"), 100),
        (("snapshot@1:m1", "Complete"), 200)]
    assert battles >= 7 * BATTLES_A_DAY
    # A board build may read the whole table once or twice; the
    # never-played check of PR 451 read it at least once a player.
    full_reads = (read_after - read_before) / battles
    assert full_reads < SWEPT / 10, full_reads
    # About 0.25 s a player on the owner's server; 1 s allows a slower one.
    assert seconds < SWEPT * 1.0, seconds
    assert sorted(members) == sorted(tags)
    assert {members[tag] for tag in played} == {"complete"}
    assert board is not None and board["total_entries"] == SWEPT
    assert _ranked(board) == {tag: 5380 for tag in played}
    # The never-played players rank at 5,000, after every played one.
    assert second_page is not None
    assert {entry["tag"]: entry["trophies"] for entry in second_page["entries"]} == {
        tag: 5000 for tag in unplayed}


def _assert_served_calendars(story: Story, tag: str, indexes: tuple[int, ...]) -> None:
    cases = json.loads((Path(__file__).parents[2] / "testdata/w6-domain-contract.json").read_text())["calendars"]
    now = datetime.fromisoformat(cases[indexes[0]]["as_of"])
    api = ApiDatabase(as_api_role(story.connection_info))
    try:
        app = create_app(api, keys={("typescript-website", "current"): TS_CURRENT},
                         clock=lambda: NOW_SECONDS, now=lambda: now, dashboard_enabled=True)
        with TestClient(app) as client:
            for index in indexes:
                expected = cases[index]
                now = datetime.fromisoformat(expected["as_of"])
                for suffix in ("", "?battles=false", "/today"):
                    target = f"/v1/players/%23{tag[1:]}{suffix}"
                    response = client.get(target, headers=signed_headers(target))
                    assert response.status_code == 200, response.text
                    payload = response.json()
                    screen = payload if suffix == "/today" else payload["screen_ready"]
                    assert screen["calendar"] == expected
                    if suffix != "/today" and screen["season"] is not None:
                        assert screen["season"]["day_count"] == 28
                        assert screen["season"]["initial_trophies"] == 5000
                    if suffix == "?battles=false":
                        assert screen["army_units"] == {}
                        assert not {"battle_statistics", "dashboard_season", "dashboard_windows", "dashboard_goal"}.intersection(screen)
                        assert all("presentation" not in saved and not saved["offense_events"]
                                   and not saved["defense_events"] for saved in screen["days"])
                target = "/v1/analytics/armies?season=current"
                response = client.get(target, headers=signed_headers(target))
                assert response.status_code in (200, 404), response.text
                payload = response.json()
                if response.status_code == 200 or payload["error"] == "no_completed_legend_days":
                    assert payload["calendar"] == expected
    finally:
        api.close()


def test_calendar_does_not_claim_an_unknown_player_season(
    database_url: str, archive_server, monkeypatch
) -> None:
    with domain_database(database_url) as info:
        story = _story(info, archive_server, monkeypatch, STEADY, "#8PY")
        story.reset(day(1), {STEADY: (5000, SEASON)})
        story.reset(day(2), {STEADY: (5000, SEASON)})
        # Read only at Monday's Reset, STEADY's week is Legend I only from
        # this Reset's reading, after the first board: STEADY joins at its
        # hourly rebuild.
        story.wait(timedelta(hours=1))
        assert _ranked(story.served_board(day(2))) == {STEADY: 5000}
        payload = json.loads(story.players["#8PY"].profile(4800, SEASON))
        payload["leagueTier"] = {"id": 105000035, "name": "Legend II"}
        store_observation(info, archive_server, occurrence_key="unknown-calendar-profile",
                          endpoint="profile", body=json.dumps(payload).encode(),
                          observed_at=day(2), normalized_tag="#8PY")
        story.run_worker()
        api = ApiDatabase(as_api_role(info))
        try:
            with api.pool.connection() as connection:
                response = read_player_page(connection, "#8PY", now=day(2), freshness_seconds=900)
            assert response["screen_ready"]["season"] is None
            assert response["screen_ready"]["calendar"]["day_number"] == 2
            assert response["screen_ready"]["calendar"]["season_id"] == "1791176400"
        finally:
            api.close()


def test_collection_cutoff_keeps_both_origins_and_next_reset_board(
    database_url: str, archive_server, monkeypatch
) -> None:
    with domain_database(database_url) as info:
        sunday, monday, tuesday = day(7), day(8), day(9)
        story = _story(info, archive_server, monkeypatch, STEADY)
        story.players[STEADY].battles = attacks(sunday, *[40] * 8) + defenses(sunday, *[40] * 8)
        story.reset(sunday, {STEADY: (5100, SEASON)})
        story.reset(monday, {STEADY: (5100, SEASON)}, run=False)
        with psycopg.connect(info) as connection:
            reset_work = connection.execute(
                "SELECT id FROM collector_work WHERE kind = 'reset_baseline' AND sweep_id = "
                "(SELECT id FROM collector_reset_sweeps WHERE boundary_at = %s)", (monday,)
            ).fetchone()[0]
            connection.execute("UPDATE collector_work SET status = 'pending', completed_at = NULL, "
                               "created_at = %s WHERE id = %s", (monday + timedelta(hours=2), reset_work))
            regular = connection.execute(
                "SELECT work_id FROM clashlens_enqueue_interactive('live_refresh', '#2PP', 0)"
            ).fetchone()[0]
            created = monday + timedelta(hours=2)
            connection.execute("UPDATE collector_work SET created_at = %s WHERE id = %s", (created, regular))
            # Freeze only the collector connection's SQL clock; the worker uses its real clock.
            connection.execute("CREATE FUNCTION clock_timestamp() RETURNS timestamptz "
                               "LANGUAGE sql AS $$ SELECT current_setting('clashlens.test_now')::timestamptz $$")
        collector = CollectorDatabase(info)
        now = monday

        @contextmanager
        def frozen_connection():
            with psycopg.connect(info) as connection:
                schema = connection.execute("SELECT current_schema()").fetchone()[0]
                connection.execute("SELECT set_config('search_path', %s, false)", (f'"{schema}",pg_catalog',))
                connection.execute("SELECT set_config('clashlens.test_now', %s, false)", (now.isoformat(),))
                yield connection

        monkeypatch.setattr(collector, "connection", frozen_connection)
        for work, origin in ((reset_work, monday), (regular, created)):
            cutoff = origin + timedelta(hours=23, minutes=55)
            now = cutoff - timedelta(microseconds=1)
            assert collector.fail_intent(work, category="network_failure", retryable=True) == "waiting_retry"
            with psycopg.connect(info) as connection:
                due = connection.execute("SELECT due_at FROM collector_work WHERE id = %s", (work,)).fetchone()[0]
                assert due == now + timedelta(seconds=5)
            now = cutoff
            assert collector.fail_intent(work, category="network_failure", retryable=True) == "failed"
        story.run_worker()
        assert _ranked(story.served_board(monday)) == {STEADY: 5100}
        story.reset(tuesday, {STEADY: (5100, SEASON)})
        assert _ranked(story.served_board(tuesday)) == {STEADY: 5100}


def test_readings_after_the_game_renamed_the_legend_tiers(
    database_url: str, archive_server, monkeypatch
) -> None:
    """Between 12:21 and 12:31 UTC on Monday 16 November 2026 the game
    renamed Legend I "Legend League I", keeping its ID. Every profile read
    under the new name was kept uncertain, so the Live board stopped at the
    last one read before it, and the 18 November Daily board first published
    3,804 players, all uncertain. A reading under the new name must count as
    one under the old: the Live board moves on, each day saves and the
    board ranks the player."""
    season = SEASON + timedelta(days=28)
    sunday, monday, tuesday, wednesday = (day(n, season) for n in (14, 15, 16, 17))
    renamed_at = monday + timedelta(hours=8)
    with domain_database(database_url) as info:
        story = _story(info, archive_server, monkeypatch, STEADY)
        player = story.players[STEADY]
        player.battles = _even(sunday) + _even(monday) + _even(tuesday)
        story.reset(sunday, {STEADY: (5100, season)})
        story.reset(monday, {STEADY: (5100, season)})
        player.renamed = True
        story.read(STEADY, renamed_at, 5100, season)
        story.run_worker()
        api = ApiDatabase(as_api_role(info))
        try:
            live = api_leaderboard.get_live_leaderboard(
                api, limit=1, now=renamed_at + timedelta(minutes=5))
        finally:
            api.close()
        story.reset(tuesday, {STEADY: (5100, season)})
        story.reset(wednesday, {STEADY: (5100, season)})
        story.wait(timedelta(hours=1))
        unfinished = story.unfinished_jobs()
        days = [story.saved_day(STEADY, start)["state"] for start in (monday, tuesday)]
        members = story.board_members(wednesday)
        board = story.served_board()
        with psycopg.connect(info) as connection:
            newest = connection.execute(
                f"SELECT {PLAYER_ROW_COLUMNS} FROM players AS player {NEWEST_PROFILE_JOIN}"
                " WHERE player.normalized_tag = %s", (STEADY,)).fetchone()

    assert [(entry["tag"], entry["observed_at"]) for entry in live["entries"]] == [
        (STEADY, renamed_at.isoformat())]
    assert unfinished == []
    assert days == ["Complete", "Complete"]
    assert members == {STEADY: "complete"}
    assert _ranked(board) == {STEADY: 5100}
    # The website shows a Legend I player as Legend I whatever the game calls it.
    assert newest[-1] == "Legend I"


# Attacks saved on 16 November 2026, the day Squads came out: 4 Dragon
# Squads, a Baby Dragon and 2 Archers; and 3 Miner Squads, a Hog Rider
# Squad, a Healer Squad, 4 Rocket Balloons, a Super Wall Breaker and a
# Balloon, with 12 Hog Riders in the Clan Castle.
DRAGON_SQUADS = ("h1p9e48_17-2m1p16e4_34-6p17e49_43-7p4e52_60i1x8-1x76d2x70"
                 "u4x205-1x188-1x23-2x1s3x120-1x2-3x5-1x9-1x98")
MINER_SQUADS = ("h0p4e14_32-1p11e16_48-2p8e4_5-4p10e40_50i1x75-12x11d1x53-1x70"
                "u1x5-1x203-3x202-1x201-1x28-4x57s2x9-3x35-1x2-1x1-2x5")
PEKKA_TITAN_SQUADS = ("h0p8e63_32-1p9e48_39-2p7e19_4-7p4e59_60i1x12-2x109d1x2-1x70"
                      "u1x200-1x75-2x28-1x58-4x204-1x203-1x97s2x109-3x98-1x5-2x120")
HOG_SQUADS = ("h1p9e17_48-2p7e4_34-4p10e40_50-7p4e53_59i1x135-1x6-2x123-1x56d1x1-1x9-1x5"
              "u2x195-6x201-1x97-2x82-2x1s3x10-3x120-3x5-1x70")
BARCH_SQUADS = ("h0p8e14_8-1p9e48_17-2p7e5_19-7p11e57_53i1x135-2x80d1x10-1x120-1x70"
                "u23x195-3x4-1x1s1x10-5x35-1x2-1x9-2x5")


@pytest.mark.parametrize(
    ("code", "army_type", "units", "shown", "member"),
    [
        # Hydra by the Squads' 8 Dragons and 8 Dragon Riders.
        (DRAGON_SQUADS, "Hydra",
         {"Dragon Squad": 4, "Baby Dragon": 4, "Archer": 4},
         {"troop:205": "Dragon Squad"}, "troop:65"),
        # Hybrid by the Squads' 30 Miners and 12 Hog Riders.
        (MINER_SQUADS, "Hybrid",
         {"Miner Squad": 4, "Hog Rider Squad": 4, "Healer Squad": 4,
          "Rocket Balloon": 4, "Super Wall Breaker": 4, "Balloon": 4},
         {"troop:202": "Miner Squad", "troop:201": "Hog Rider Squad"}, "troop:24"),
        (PEKKA_TITAN_SQUADS, "P.E.K.K.A Titan",
         {"P.E.K.K.A Titan Squad": 4, "Healer Squad": 4, "Golem Witch Squad": 4,
          "Super Wall Breaker": 4, "Ice Golem": 4, "Apprentice Warden": 4},
         {"troop:204": "P.E.K.K.A Titan Squad"}, "troop:95"),
        (HOG_SQUADS, "Hog Rider",
         {"Hog Rider Squad": 4, "Barch Squad": 4, "Apprentice Warden": 4, "Headhunter": 4,
          "Archer": 4},
         {"troop:201": "Hog Rider Squad"}, "troop:11"),
        (BARCH_SQUADS, "Barch", {"Barch Squad": 4, "Wall Breaker": 4, "Archer": 4},
         {"troop:195": "Barch Squad"}, "troop:0"),
    ],
    ids=["dragon-squads", "miner-and-hog-rider-squads", "pekka-titan-squads",
         "hog-rider-squads", "barch-squads"],
)
def test_squad_attacks_are_typed_by_their_members_and_shown_as_squads(
    database_url: str, archive_server, monkeypatch, code, army_type, units, shown, member
) -> None:
    """Town Hall 19's update brought Squads: one army entry for a fixed set
    of troops, saved under its own id. A day of attacks with Squads goes
    through the worker to the Monday board. The Armies view types them by
    the Squads' members, while Unit usage and the player's battles show
    each Squad itself, never its members. The player's Armies on defense card
    names the same armies when they attack the player."""
    sunday, monday = day(7), day(8)
    with domain_database(database_url) as info:
        story = _story(info, archive_server, monkeypatch, STEADY)
        # 4 attacks with Squads (40, 40, 32, 40), 4 with Throwers (40
        # each) and 8 defenses of 30: 5300 + 312 - 240 = 5372.
        story.players[STEADY].battles = (
            attacks(sunday + timedelta(hours=8), 40, 40, 32, 40, army=code)
            + attacks(sunday + timedelta(hours=12), *[40] * 4, army=THROWER)
            + defenses(sunday, *[30] * 8, army=code)
        )
        story.reset(sunday, {STEADY: (5300, SEASON)})
        story.reset(monday, {STEADY: (5372, SEASON)})
        saved = story.saved_day(STEADY, sunday)
        board = story.served_board(monday)
        noon = monday + timedelta(hours=7)
        story.count_armies(noon)
        army_types_view = story.served_army_types(noon)
        defended = story.served_armies(STEADY, noon)
        api = ApiDatabase(as_api_role(info))
        try:
            unit_usage = api_analytics.get_army_analytics(
                api_analytics.ArmyAnalyticsReader(api.pool), ArmyAnalyticsSelection.parse(
                    lens="offense", season="current", start_day=1, end_day=28,
                    population="top-10", category="troops", sort="usage-rate",
                ), now=noon)
            with api.pool.connection() as connection:
                page = read_player_page(connection, STEADY, now=noon, freshness_seconds=900)
        finally:
            api.close()
        unfinished = story.unfinished_jobs()

    assert unfinished == []
    assert (saved["state"], saved["end"], saved["attacks"]) == ("Complete", 5372, 8)
    assert _ranked(board) == {STEADY: 5372}
    assert army_types_view is not None
    assert [
        (row["label"], row["usage_count"], row["average_trophies"])
        for row in army_types_view["rows"]
    ] == [("Thrower", 4, 40.0), (army_type, 4, 38.0)]
    assert defended is not None and defended["total"]["battles"] == 8
    assert [(row["name"], row["battles"]) for row in defended["rows"]] == [(army_type, 8)]
    assert unit_usage is not None
    assert {row["label"]: row["usage_count"] for row in unit_usage["rows"]} == {
        **units, "Thrower": 4, "Healer": 4,
    }
    named = page["screen_ready"]["army_units"]
    assert {unit: named[unit]["name"] for unit in shown} == shown
    assert member not in named


FOUND_LATE, UNPROVEN_LATE, CONFLICTED_LATE = "#2PP", "#8PP", "#PPP"


def _reset_total(connection_info: str, tag: str, start: datetime) -> dict[str, object] | None:
    """The Reset total stored with the player's newest result for the day."""
    with psycopg.connect(connection_info) as connection:
        row = connection.execute(
            """
            SELECT day.formula_components -> 'reset_total' FROM ranked_day_versions AS day
            JOIN players AS player ON player.id = day.player_id
            WHERE player.normalized_tag = %s AND day.ranked_day_start = %s
            ORDER BY day.version DESC LIMIT 1
            """,
            (tag, start),
        ).fetchone()
    return None if row is None else row[0]


def test_a_player_found_after_the_sweep_ranks_by_a_proven_reset_total(
    database_url: str, archive_server, monkeypatch
) -> None:
    """On 24 November 2026 #9YR8RG2C9 was found by a country list at 05:03,
    after the sweep: its first profile read 5,026 in Legend I, its 04:07
    attack of 26 was saved later and a 05:19 reading of 4,986 left its day
    Inconsistent, but that first reading proved its Reset total of 5,026.
    All seven boards left it off, as a player first read after the Reset
    ranked only by a Complete day. FOUND_LATE lives that Monday and joins
    the Tuesday board at its next rebuild at 5,026, confirmed.
    UNPROVEN_LATE, the same without the 05:03 reading, proves no Reset
    total, and CONFLICTED_LATE, the same as FOUND_LATE but with a league
    history row putting its week in Legend II, has no Legend I week: both
    stay off."""
    monday, tuesday = day(8), day(9)
    with domain_database(database_url) as info:
        story = _story(info, archive_server, monkeypatch,
                       STEADY, FOUND_LATE, UNPROVEN_LATE, CONFLICTED_LATE)
        story.players[STEADY].battles = _even(day(7)) + _even(monday)
        for tag in (FOUND_LATE, UNPROVEN_LATE, CONFLICTED_LATE):
            story.players[tag].battles = [Battle(tuesday - timedelta(minutes=53), 26, True)]
        story.reset(day(7), {STEADY: (5200, SEASON)})
        story.reset(monday, {STEADY: (5200, SEASON)})
        story.reset(tuesday, {STEADY: (5200, SEASON)})
        before = _ranked(story.served_board(tuesday))
        for tag in (FOUND_LATE, UNPROVEN_LATE, CONFLICTED_LATE):
            if tag != UNPROVEN_LATE:
                story.read(tag, tuesday + timedelta(minutes=3), 5026)
            story.read(tag, tuesday + timedelta(minutes=19), 4986)
            story.read(tag, tuesday + timedelta(minutes=20))
        story.history(tuesday + timedelta(minutes=21), monday, {CONFLICTED_LATE: 4900},
                      tier_id=105000035)
        story.run_worker()
        story.wait(timedelta(hours=1))
        found = story.saved_day(FOUND_LATE, monday)
        totals = {tag: _reset_total(info, tag, monday) for tag in (FOUND_LATE, UNPROVEN_LATE)}
        members = story.board_members(tuesday)
        board = story.served_board(tuesday)
        with psycopg.connect(info) as connection:
            weeks = dict(connection.execute(
                """
                SELECT player.normalized_tag, week.league || ':' || coalesce(week.unknown_reason, '')
                FROM player_league_weeks AS week
                JOIN players AS player ON player.id = week.player_id
                WHERE week.week_start = %s AND player.normalized_tag = ANY(%s)
                """,
                (monday, [FOUND_LATE, CONFLICTED_LATE]),
            ).fetchall())
        unfinished = story.unfinished_jobs()

    assert unfinished == []
    assert before == {STEADY: 5200}
    assert found is not None and found["state"] == "Inconsistent"
    assert (found["start"], found["end"]) == (5000, 5026)
    assert (totals[FOUND_LATE]["value"], totals[FOUND_LATE]["proven"]) == (5026, True)
    assert totals[UNPROVEN_LATE]["proven"] is False
    assert weeks == {FOUND_LATE: "legend_i:", CONFLICTED_LATE: "unknown:conflicting_evidence"}
    assert set(members) == {STEADY, FOUND_LATE}
    assert _ranked(board) == {STEADY: 5200, FOUND_LATE: 5026}
    entries = {entry["tag"]: entry["confidence"] for entry in board["entries"]}
    assert entries[FOUND_LATE] == "confirmed"


LATE_CREDIT = "#2PP"


def _proofs(connection_info: str) -> list[int]:
    """The IDs of the recalculations queued to prove a Reset total."""
    with psycopg.connect(connection_info) as connection:
        return [row[0] for row in connection.execute(
            "SELECT id FROM python_processing_jobs"
            " WHERE input_json ->> 'trigger' = 'reset_proof' ORDER BY id").fetchall()]


def test_readings_after_the_reset_share_one_proof_of_its_total(
    database_url: str, archive_server, monkeypatch
) -> None:
    """The speed scope for the Reset board plan (December 2026): on
    4 December 2026 189 recalculations queued to prove Reset totals, for 87
    players, waited out the board's freeze 428 times. LATE_CREDIT's last
    attack of Tuesday, 12 at 02:00, is missing from its Wednesday Reset
    reading, which proves nothing. Four readings after the Reset, each of
    which can prove the total, share one recalculation, which waits out the
    freeze once; a reading while it waits joins it, and one while it runs
    queues one more. With the first given back to wait and that one
    running, a reading joins the first. That one, started while another
    recalculation of the day holds it but after the first saved the total
    proven, is done at once, and the board shows the day confirmed."""
    tuesday, wednesday = day(9), day(10)
    with domain_database(database_url) as info:
        story = _story(info, archive_server, monkeypatch, STEADY, LATE_CREDIT)
        story.players[STEADY].battles = _even(day(8)) + _even(tuesday)
        story.players[LATE_CREDIT].battles = _even(day(8)) + _even(tuesday) + [
            Battle(wednesday - timedelta(hours=3), 12, True)]
        story.reset(day(8), {tag: (5200, SEASON) for tag in story.players})
        story.reset(tuesday, {tag: (5200, SEASON) for tag in story.players})
        story.reset(wednesday, {tag: (5200, SEASON) for tag in story.players})
        first = _marks(story.served_board(wednesday))
        readings = []
        for minutes in (10, 15):
            readings.append(story.read(LATE_CREDIT, wednesday + timedelta(minutes=minutes), 5212))
            readings.append(story.read(LATE_CREDIT, wednesday + timedelta(minutes=minutes + 1)))
        story.run_jobs(*readings)
        shared = _proofs(info)
        with psycopg.connect(info) as freeze, freeze.transaction():
            boundary.lock_boundary_publication(freeze, wednesday)
            frozen = story.run_jobs(*shared)
            story.run_jobs(story.read(LATE_CREDIT, wednesday + timedelta(minutes=20), 5212))
            joined = _proofs(info)
        with psycopg.connect(info) as connection:
            connection.execute("UPDATE python_processing_jobs SET due_at = now()"
                               " WHERE status = 'waiting_dependency'")
            player_id = connection.execute(
                "SELECT id FROM players WHERE normalized_tag = %s", (LATE_CREDIT,)).fetchone()[0]
        database = Database(info)
        try:
            running = database.claim_job(owner="running", job_id=shared[0])
            story.run_jobs(story.read(LATE_CREDIT, wednesday + timedelta(minutes=25), 5212))
            queued = _proofs(info)
            database.release_claims([running])
            running = database.claim_job(
                owner="running", job_id=next(job for job in queued if job not in shared))
            story.run_jobs(story.read(LATE_CREDIT, wednesday + timedelta(minutes=27), 5212))
            rejoined = _proofs(info)
            database.release_claims([running])
        finally:
            database.close()
        story.run_jobs(shared[0])
        with psycopg.connect(info) as other, other.transaction():
            ranked_day_inputs.lock_ranked_day(other, player_id, ranked_day_for(tuesday))
            follow_up = story.run_jobs(*(job for job in queued if job not in shared))
        story.wait(timedelta(hours=1))
        unfinished = story.unfinished_jobs()
        total = _reset_total(info, LATE_CREDIT, tuesday)
        newest = _marks(story.served_board(wednesday))

    assert unfinished == []
    assert first == {STEADY: (5200, "confirmed"), LATE_CREDIT: (5212, "uncertain")}
    assert frozen == [("retrying", "database_lock_busy")]
    assert joined == shared
    assert len(queued) == 2
    assert rejoined == queued
    assert follow_up == [("processed", None)]
    assert (total["value"], total["proven"]) == (5212, True)
    assert newest == {STEADY: (5200, "confirmed"), LATE_CREDIT: (5212, "confirmed")}


def test_a_defense_before_the_reading_that_proved_a_settled_day_recalculates_it(
    database_url: str, archive_server, monkeypatch
) -> None:
    """The speed scope for the Reset board plan (December 2026) leaves a
    settled day alone for a battle first reported an hour or more into the
    next day, but not for one before the reading that proved the day's Reset
    total. LATE_CREDIT's Wednesday Reset reading lacks its 02:00 attack of
    12. Its 06:25 reading shows it, and the 06:26 log covering that reading
    does not yet show a 06:20 defense of 30: the total is proven, the day
    settled and confirmed on the board. The 06:40 log first shows that
    defense, which the 06:25 reading may lag, so the day is calculated
    again: its total is unproven, and the board marks it uncertain."""
    tuesday, wednesday = day(9), day(10)
    with domain_database(database_url) as info:
        story = _story(info, archive_server, monkeypatch, STEADY, LATE_CREDIT)
        story.players[STEADY].battles = _even(day(8)) + _even(tuesday)
        story.players[LATE_CREDIT].battles = _even(day(8)) + _even(tuesday) + [
            Battle(wednesday - timedelta(hours=3), 12, True)]
        story.reset(day(8), {tag: (5200, SEASON) for tag in story.players})
        story.reset(tuesday, {tag: (5200, SEASON) for tag in story.players})
        story.reset(wednesday, {tag: (5200, SEASON) for tag in story.players})
        story.read(LATE_CREDIT, wednesday + timedelta(minutes=85), 5212)
        story.read(LATE_CREDIT, wednesday + timedelta(minutes=86))
        story.wait(timedelta(hours=1))
        proven = (_reset_total(info, LATE_CREDIT, tuesday),
                  _marks(story.served_board(wednesday)))
        story.players[LATE_CREDIT].battles.append(
            Battle(wednesday + timedelta(minutes=80), -30, False))
        story.read(LATE_CREDIT, wednesday + timedelta(minutes=100))
        story.wait(timedelta(hours=1))
        unfinished = story.unfinished_jobs()
        total = _reset_total(info, LATE_CREDIT, tuesday)
        newest = _marks(story.served_board(wednesday))

    assert unfinished == []
    assert (proven[0]["value"], proven[0]["proven"]) == (5212, True)
    assert proven[1] == {STEADY: (5200, "confirmed"), LATE_CREDIT: (5212, "confirmed")}
    assert (total["value"], total["proven"]) == (5212, False)
    assert newest == {STEADY: (5200, "confirmed"), LATE_CREDIT: (5212, "uncertain")}


DELAYED = "#8PP"


@pytest.mark.parametrize("late_reset", [True, False])
def test_a_defense_before_a_reading_of_the_loss_recalculates_the_settled_day(
    database_url: str, archive_server, monkeypatch, late_reset: bool
) -> None:
    """The speed scope for the Reset board plan (December 2026) leaves a
    settled day alone for a battle first reported an hour or more into the
    next day, but not for one before any reading its result rests on.
    DELAYED's Tuesday leaves one defense slot unused, an automatic loss of
    30, and its total of 5,230 at the Reset is proven. A 06:25 reading of
    5,200, taken before a log shows a 06:20 defense of 30, confirms the
    loss: the Wednesday Reset reading itself, taken late, or a reading
    after a 05:04 Reset reading of 5,230 that lacks a 06:15 attack of 12,
    the attacker's profile lag, while the result names the 05:04 one. The
    06:40 log first shows that defense, which the 06:25 reading may show
    instead of the loss, so the day is calculated again, and its loss is no
    longer confirmed."""
    tuesday, wednesday = day(9), day(10)
    with domain_database(database_url) as info:
        story = _story(info, archive_server, monkeypatch, DELAYED)
        story.players[DELAYED].battles = _even(day(8)) + attacks(tuesday, *[40] * 6) + defenses(
            tuesday, *[30] * 7)
        story.reset(day(8), {DELAYED: (5200, SEASON)})
        story.reset(tuesday, {DELAYED: (5200, SEASON)})
        if late_reset:
            story.reads(wednesday - timedelta(minutes=10), {DELAYED: 5230})
            monkeypatch.setattr("reset_scenarios_postgres_support.READ_AFTER",
                                timedelta(minutes=85))
            story.reset(wednesday, {DELAYED: (5200, SEASON)})
        else:
            story.reset(wednesday, {DELAYED: (5230, SEASON)})
            story.players[DELAYED].battles.append(
                Battle(wednesday + timedelta(minutes=75), 12, True))
            story.reads(wednesday + timedelta(minutes=85), {DELAYED: 5200})
        story.wait(timedelta(hours=1))
        settled = (_reset_total(info, DELAYED, tuesday), story.saved_day(DELAYED, tuesday),
                   _loss_state(info, DELAYED, tuesday))
        story.players[DELAYED].battles.append(
            Battle(wednesday + timedelta(minutes=80), -30, False))
        story.read(DELAYED, wednesday + timedelta(minutes=100))
        story.wait(timedelta(hours=1))
        unfinished = story.unfinished_jobs()
        after = _loss_state(info, DELAYED, tuesday)

    assert unfinished == []
    assert (settled[0]["value"], settled[0]["proven"], settled[2]) == (5230, True, "confirmed")
    assert (settled[1]["state"], settled[1]["automatic_loss"]) == ("Complete", 30)
    assert after == "calculated"


def _loss_state(connection_info: str, tag: str, start: datetime) -> str:
    """How the player's newest result for the day knows its automatic loss."""
    with psycopg.connect(connection_info) as connection:
        return connection.execute(
            """
            SELECT day.automatic_defense_evidence_state FROM ranked_day_versions AS day
            JOIN players AS player ON player.id = day.player_id
            WHERE player.normalized_tag = %s AND day.ranked_day_start = %s
            ORDER BY day.version DESC LIMIT 1
            """,
            (tag, start),
        ).fetchone()[0]
