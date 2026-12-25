"""End-to-end: a Monday Reset reading taken before the weekly raise landed.

On 12 October 2026 the game raised Legend I totals below 5,000 to 5,000
from about 05:20, after every Reset reading had been taken by 05:13. 4,136
Sunday days whose battles added up to that unraised reading were saved
Inconsistent and shown uncertain on the Monday board, and their Mondays
started from the unraised reading instead of 5,000. A reading that shows the
raise still cannot be followed by an unraised one.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta

import psycopg
import reset_scenarios_postgres_support as scenarios
from domain_test_support import domain_database, text
from reset_scenarios_postgres_support import (
    PREVIOUS_SEASON,
    _ranked,
    _saturday,
    _story,
    attacks,
    day,
    defenses,
)
from weekly_raise_postgres_support import (
    DEFENDED,
    LATE_CREDIT,
    LATE_RAISE,
    LOSS_TOO,
    QUIET,
    RAISE_UNDONE,
    _instant_raise,
)

from clashlens import reading_rule, reconciliation
from clashlens.db import Database
from clashlens.domain_repair import season_repair


def _loss_states(connection_info: str, start) -> dict[str, str]:
    """Each player's newest saved automatic loss state for the day from ``start``."""
    with psycopg.connect(connection_info) as connection:
        return {
            text(tag): text(state)
            for tag, state in connection.execute(
                """
                SELECT DISTINCT ON (player.normalized_tag)
                       player.normalized_tag, day.automatic_defense_evidence_state
                FROM ranked_day_versions AS day
                JOIN players AS player ON player.id = day.player_id
                WHERE day.ranked_day_start = %s
                ORDER BY player.normalized_tag, day.version DESC
                """,
                (start,),
            ).fetchall()
        }


def test_a_reading_before_the_raise_does_not_hide_a_late_attack_credit(
    database_url: str, archive_server, monkeypatch
) -> None:
    """The Daily board shows the trophies at exactly 05:00:00 UTC (AGENTS.md,
    Reset total). Sunday ends at 4,960 and the 05:45 reading does not show
    Monday's raise to 5,000 yet, 40 below. From 5,000, 8 defenses and an
    attack for 40 at 04:00 end Monday at 4,960; its 04:05 and 05:04 readings
    lack that attack's credit, also 40 below, and the 05:20 one shows it.
    The raise explains the first difference, so it is no proof that the
    last is not the attack's."""
    season = PREVIOUS_SEASON
    sunday, monday, tuesday = (day(number, season) for number in (21, 22, 23))
    with domain_database(database_url) as connection_info:
        story = _story(connection_info, archive_server, monkeypatch, LATE_RAISE)
        story.players[LATE_RAISE].battles = [
            *attacks(sunday, 40), *defenses(sunday, *[10] * 8),
            *defenses(monday + timedelta(hours=1), *[10] * 8),
            *attacks(tuesday - timedelta(hours=2), 40)]

        def read(at: datetime, trophies: int) -> None:
            story.reads(at, {LATE_RAISE: trophies}, season)
            story.run_worker()

        story.reset(sunday, {LATE_RAISE: (5000, season)})
        read(monday - timedelta(minutes=10), 4960)
        story.reset(monday, {LATE_RAISE: (4960, season)})
        read(monday + timedelta(minutes=45), 4960)
        read(tuesday - timedelta(minutes=55), 4920)
        story.reset(tuesday, {LATE_RAISE: (4920, season)})
        read(tuesday + timedelta(minutes=20), 4960)
        story.wait(timedelta(hours=1))
        saved = story.saved_day(LATE_RAISE, monday)
        board = [(entry["trophies"], entry["confidence"])
                 for entry in story.served_board(tuesday)["entries"]]
        unfinished = story.unfinished_jobs()

    assert unfinished == []
    assert (saved["start"], saved["end"]) == (5000, 4960)
    assert board == [(4960, "confirmed")]


def test_monday_reset_reading_before_the_weekly_raise(
    database_url: str, archive_server, monkeypatch
) -> None:
    """Each Sunday ends below 5,000 and the Reset reading at 05:13, when
    the last ones were taken on 12 October 2026, shows it unraised; the
    05:20 check shows the raise. Sunday is Complete, on the
    Monday board as complete and proven, even when the last reading before
    the Reset still lacked a late attack's gain, and Monday starts at 5,000.
    A Sunday with no battle that the reading shows charged for its empty
    defense slots ends after the charge. A player read unraised again at
    05:40, after the raise showed, stays Inconsistent. A Sunday ending above
    5,000 whose Reset reading a Monday defense took below it ends where its
    battles do. The days must have ended by the real clock, so this is the previous
    Season's Monday, 28 September 2026."""
    season = PREVIOUS_SEASON
    saturday, sunday, monday, tuesday = (day(number, season) for number in (20, 21, 22, 23))
    with domain_database(database_url) as connection_info:
        story = _story(connection_info, archive_server, monkeypatch,
                       LATE_RAISE, LOSS_TOO, RAISE_UNDONE, LATE_CREDIT, QUIET, DEFENDED)
        monkeypatch.setattr(scenarios, "READ_AFTER", timedelta(minutes=13))
        # From 5,300 each Saturday ends at 5,140.
        for player in story.players.values():
            player.battles = _saturday(saturday)
        # 1 attack and 8 defenses: Sunday ends at 4,940, raised by 60.
        # Monday: 1 attack and 8 defenses from 5,000 end at 4,800.
        monday_battles = attacks(monday, 40) + defenses(monday, *[30] * 8)
        story.players[LATE_RAISE].battles += (
            attacks(sunday, 40) + defenses(sunday, *[30] * 8) + monday_battles)
        # 1 attack and 7 defenses: 4,970 before its loss of 30, then 4,940,
        # raised by 60. The Reset reading comes before both.
        story.players[LOSS_TOO].battles += (
            attacks(sunday, 40) + defenses(sunday, *[30] * 7) + monday_battles)
        story.players[RAISE_UNDONE].battles += attacks(sunday, 40) + defenses(sunday, *[30] * 8)
        # Its attack at 04:48 also ends Sunday at 4,940, but the 04:50
        # check does not show its gain yet: 4,900.
        story.players[LATE_CREDIT].battles += defenses(sunday, *[30] * 8) + attacks(
            monday - timedelta(hours=1, minutes=12), 40)
        # QUIET, from 5,060, ends Saturday at 4,900 and has no Sunday battle:
        # the 05:13 Reset reading shows the charge of 8 times 30 for its
        # empty defense slots, 4,660, before the raise.
        # 3 attacks and 8 defenses end DEFENDED's Sunday at 5,020, no raise.
        # A Monday defense for 40 at 05:06 takes its Reset reading to 4,980.
        story.players[DEFENDED].battles += (
            attacks(sunday, 40, 40, 40) + defenses(sunday, *[30] * 8)
            + defenses(monday - timedelta(minutes=24), 40))
        story.reset(saturday, {tag: (5060 if tag == QUIET else 5300, season)
                               for tag in story.players})
        story.reset(sunday, {tag: (4900 if tag == QUIET else 5140, season)
                             for tag in story.players})
        story.reads(monday - timedelta(minutes=10), {
            LATE_RAISE: 4940, LOSS_TOO: 4970, RAISE_UNDONE: 4940, LATE_CREDIT: 4900,
            QUIET: 4900, DEFENDED: 5020}, season)
        story.reset(monday, {LATE_RAISE: (4940, season), LOSS_TOO: (4970, season),
                             RAISE_UNDONE: (4940, season), LATE_CREDIT: (4940, season),
                             QUIET: (4660, season), DEFENDED: (4980, season)})
        # The 05:20 settlement check: the raise has landed. RAISE_UNDONE then
        # reads unraised again, which no way the game works can show.
        story.reads(monday + timedelta(minutes=20),
                    {**dict.fromkeys(story.players, 5000), DEFENDED: 4980}, season)
        story.reads(monday + timedelta(minutes=40), {RAISE_UNDONE: 4940}, season)
        # The board's first build came before these checks; the days they
        # change join it at the hourly rebuild.
        story.wait(timedelta(hours=1))
        sundays = {tag: story.saved_day(tag, sunday) for tag in story.players}
        loss_states = _loss_states(connection_info, sunday)
        monday_members = story.board_members(monday)
        monday_board = story.served_board(monday)
        story.reads(tuesday - timedelta(minutes=10), {LATE_RAISE: 4800, LOSS_TOO: 4800}, season)
        story.reset(tuesday, {LATE_RAISE: (4800, season), LOSS_TOO: (4800, season)})
        mondays = {tag: story.saved_day(tag, monday) for tag in (LATE_RAISE, LOSS_TOO)}
        unfinished = story.unfinished_jobs()
        tuesday_members = story.board_members(tuesday)
        tuesday_board = story.served_board(tuesday)

    assert unfinished == []
    sunday_day = {
        "state": "Complete", "start": 5140, "end": 4940, "next_start": 5000,
        "automatic_loss": None, "raise": 60, "attacks": 1, "defenses": 8, "residual": 0,
    }
    assert sundays[LATE_RAISE] == sundays[LATE_CREDIT] == sunday_day
    assert sundays[LOSS_TOO] == {**sunday_day, "automatic_loss": 30, "defenses": 7}
    assert sundays[QUIET] == {
        **sunday_day, "start": 4900, "end": 4660, "automatic_loss": 240, "raise": 340,
        "attacks": 0, "defenses": 0}
    assert sundays[DEFENDED] == {
        **sunday_day, "end": 5020, "next_start": 5020, "raise": 0, "attacks": 3}
    # The raise hides the end, so no 5,000 reading proves the loss.
    assert loss_states[LOSS_TOO] == loss_states[QUIET] == "calculated"
    assert sundays[RAISE_UNDONE]["state"] == "Inconsistent"
    monday_day = {
        "state": "Complete", "start": 5000, "end": 4800, "next_start": 4800,
        "automatic_loss": None, "raise": 0, "attacks": 1, "defenses": 8, "residual": 0,
    }
    assert mondays == {LATE_RAISE: monday_day, LOSS_TOO: monday_day}
    # RAISE_UNDONE's Inconsistent day shows the same on the board as its
    # Complete one, so the board keeps the result it pinned.
    assert monday_members == dict.fromkeys(story.players, "complete")
    # The rest stay Legend I by the record, so members too; with no Tuesday
    # Reset reading their Mondays are unfinished.
    assert tuesday_members == {
        LATE_RAISE: "complete", LOSS_TOO: "complete", RAISE_UNDONE: "partial",
        LATE_CREDIT: "partial", QUIET: "partial", DEFENDED: "partial"}
    # The Monday board ranks each total at 05:00:00, before the loss and raise.
    assert _ranked(monday_board) == {
        DEFENDED: 5020, LOSS_TOO: 4970, LATE_RAISE: 4940, RAISE_UNDONE: 4940,
        LATE_CREDIT: 4940, QUIET: 4900}
    # The Reset reading matched each total before the raise, so it proves it.
    # RAISE_UNDONE's unraised reading at 05:40 makes its day Inconsistent but
    # takes no proof away.
    labels = {entry["tag"]: entry["confidence"] for entry in monday_board["entries"]}
    assert labels == dict.fromkeys(story.players, "confirmed")
    # Unfinished, they rank at their last readings, uncertain.
    assert _ranked(tuesday_board) == {
        LATE_RAISE: 4800, LOSS_TOO: 4800, RAISE_UNDONE: 4940, LATE_CREDIT: 5000,
        QUIET: 5000, DEFENDED: 4980}
    assert {entry["tag"]: entry["confidence"] for entry in tuesday_board["entries"]} == {
        LATE_RAISE: "confirmed", LOSS_TOO: "confirmed", **dict.fromkeys(
            (RAISE_UNDONE, LATE_CREDIT, QUIET, DEFENDED), "uncertain")}


def test_a_monday_after_an_unfinished_sunday_starts_at_5000_when_tuesday_proves_it(
    database_url: str, archive_server, monkeypatch
) -> None:
    """On 10 November 2026, 27 Mondays started from a Reset reading taken
    before the weekly raise, because their Sundays were left Inconsistent
    and gave no next start to raise; each missed exactly the raise. Both
    players' Sundays, 8 defenses of 32 from 5,138, end at 4,882, but their
    Monday Reset readings, taken before the raise, show 4,884, as
    #PLL22J2U's did on 9 November 2026. On Monday, 8 attacks of 40 and 7
    defenses of 30 lose floor(466 / 15) = 31 for the missing defense at
    Tuesday's Reset.
    RAISED's Tuesday readings, 5,110 before that loss and 5,079 after, fit
    only a start of 5,000; AS_READ's, 4,994 and 4,963, fit 4,884, so it keeps
    that start. Before the fix RAISED's Monday was Inconsistent with a
    leftover of 116 and its Tuesday entry uncertain."""
    season = PREVIOUS_SEASON
    saturday, sunday, monday, tuesday = (day(number, season) for number in (20, 21, 22, 23))
    raised, as_read = LATE_RAISE, LOSS_TOO
    with domain_database(database_url) as connection_info:
        story = _story(connection_info, archive_server, monkeypatch, raised, as_read)
        for player in story.players.values():
            player.battles = (
                _saturday(saturday) + defenses(sunday, *[32] * 8)
                + attacks(monday, *[40] * 8) + defenses(monday, *[30] * 7))
        story.reset(saturday, dict.fromkeys(story.players, (5298, season)))
        story.reset(sunday, dict.fromkeys(story.players, (5138, season)))
        story.reset(monday, dict.fromkeys(story.players, (4884, season)))
        story.reads(monday + timedelta(minutes=20), {raised: 5000}, season)
        story.reset(tuesday, {raised: (5110, season), as_read: (4994, season)})
        story.reads(tuesday + timedelta(minutes=20), {raised: 5079, as_read: 4963}, season)
        story.wait(timedelta(hours=1))
        sundays = {tag: story.saved_day(tag, sunday)["state"] for tag in story.players}
        mondays = {tag: story.saved_day(tag, monday) for tag in story.players}
        unfinished = story.unfinished_jobs()
        board = story.served_board(tuesday)

    assert unfinished == []
    assert sundays == dict.fromkeys(story.players, "Inconsistent")
    monday_day = {
        "state": "Complete", "start": 5000, "end": 5079, "next_start": 5079,
        "automatic_loss": 31, "raise": 0, "attacks": 8, "defenses": 7, "residual": 0,
    }
    assert mondays == {raised: monday_day, as_read: {
        **monday_day, "start": 4884, "end": 4963, "next_start": 4963}}
    assert _ranked(board) == {raised: 5110, as_read: 4994}
    assert {entry["tag"]: entry["confidence"] for entry in board["entries"]} == {
        raised: "confirmed", as_read: "confirmed"}


def _saved_before_the_fix(connection_info: str, archive_server, monkeypatch):
    """LATE_RAISE's and LOSS_TOO's Saturday to Tuesday Resets, their Sunday
    and Monday saved as on 12 October 2026, before the fix: Sunday
    Inconsistent, Monday from the unraised Reset reading, and the Monday
    board uncertain. The Tuesday board is the newest. Call ``story.fixed()``
    to calculate by the fixed rules again."""
    season = PREVIOUS_SEASON
    saturday, sunday, monday, tuesday = (day(number, season) for number in (20, 21, 22, 23))
    players = (LATE_RAISE, LOSS_TOO)
    story = _story(connection_info, archive_server, monkeypatch, *players)
    monkeypatch.setattr(scenarios, "READ_AFTER", timedelta(minutes=13))
    # Before the fix the raise counted as landed at the Reset, and Monday
    # started from its Reset reading: the rule starting it at 5,000
    # leaves a Season's first day alone.
    # Nor did a day result store its Reset total (``reset_total``).
    judge, settled_start = reading_rule.judge, reconciliation._settled_start
    formula = reconciliation._formula_components
    monkeypatch.setattr(reading_rule, "judge", _instant_raise(judge))
    monkeypatch.setattr(reconciliation, "_settled_start",
                        lambda data: settled_start(replace(data, season_first_day=True)))
    monkeypatch.setattr(reconciliation, "_formula_components", lambda *args, **kwargs: formula(
        *args, **{**kwargs, "reset_total": None}))
    for tag, sunday_defenses in ((LATE_RAISE, 8), (LOSS_TOO, 7)):
        story.players[tag].battles = (
            _saturday(saturday) + attacks(sunday, 40) + defenses(sunday, *[30] * sunday_defenses)
            + attacks(monday, 40) + defenses(monday, *[30] * 8))
    story.reset(saturday, dict.fromkeys(players, (5300, season)))
    story.reset(sunday, dict.fromkeys(players, (5140, season)))
    story.reads(monday - timedelta(minutes=10), {LATE_RAISE: 4940, LOSS_TOO: 4970}, season)
    story.reset(monday, {LATE_RAISE: (4940, season), LOSS_TOO: (4970, season)})
    story.reads(monday + timedelta(minutes=20), dict.fromkeys(players, 5000), season)
    story.wait(timedelta(hours=1))
    story.reads(tuesday - timedelta(minutes=10), dict.fromkeys(players, 4800), season)
    story.reset(tuesday, dict.fromkeys(players, (4800, season)))

    def fixed() -> None:
        monkeypatch.setattr(reading_rule, "judge", judge)
        monkeypatch.setattr(reconciliation, "_settled_start", settled_start)
        monkeypatch.setattr(reconciliation, "_formula_components", formula)

    story.fixed = fixed
    return story


def test_season_repair_mends_a_sunday_and_monday_saved_before_the_fix(
    database_url: str, archive_server, monkeypatch
) -> None:
    """LATE_RAISE's and LOSS_TOO's Sunday and Monday as above, but saved as
    on 12 October 2026, before the fix: Sunday Inconsistent, Monday from the
    unraised Reset reading, and the Monday board uncertain. The full Season
    repair, run as an operator runs it (preview, queue until done, then
    receipt), saves Sunday Complete, Monday from 5,000 and the Monday
    board's totals at 05:00:00 confirmed. LOSS_TOO's automatic loss stays
    calculated: the 5,000 readings cannot confirm it."""
    season = PREVIOUS_SEASON
    sunday, monday = day(21, season), day(22, season)
    players = (LATE_RAISE, LOSS_TOO)
    with domain_database(database_url) as connection_info:
        story = _saved_before_the_fix(connection_info, archive_server, monkeypatch)
        before = {tag: (story.saved_day(tag, sunday)["state"], story.saved_day(tag, monday)["start"])
                  for tag in players}
        before_labels = {entry["tag"]: entry["confidence"]
                         for entry in story.served_board(monday)["entries"]}

        story.fixed()
        database = Database(connection_info)
        try:
            def repair(action: str) -> dict:
                return season_repair(database, str(int(season.timestamp())), action, max_jobs=100)

            preview, phases = repair("preview"), []
            for _ in range(10):
                phases.append(repair("queue")["phase"])
                if phases[-1] == "done":
                    break
                story.wait(timedelta(hours=1))
            receipt = repair("receipt")
        finally:
            database.close()
        sundays = {tag: story.saved_day(tag, sunday) for tag in players}
        mondays = {tag: story.saved_day(tag, monday) for tag in players}
        loss_states = _loss_states(connection_info, sunday)
        board = story.served_board(monday)
        unfinished = story.unfinished_jobs()

    assert before == {LATE_RAISE: ("Inconsistent", 4940), LOSS_TOO: ("Inconsistent", 4970)}
    assert before_labels == {LATE_RAISE: "uncertain", LOSS_TOO: "uncertain"}
    # The two and the 28 opponents of their Legend battles, Legend I by the
    # record, so tracked, with days of their own.
    assert (preview["players"], phases[-1]) == (30, "done")
    assert unfinished == []
    sunday_day = {
        "state": "Complete", "start": 5140, "end": 4940, "next_start": 5000,
        "automatic_loss": None, "raise": 60, "attacks": 1, "defenses": 8, "residual": 0,
    }
    assert sundays == {
        LATE_RAISE: sunday_day, LOSS_TOO: {**sunday_day, "automatic_loss": 30, "defenses": 7}}
    assert loss_states[LOSS_TOO] == "calculated"
    monday_day = {
        "state": "Complete", "start": 5000, "end": 4800, "next_start": 4800,
        "automatic_loss": None, "raise": 0, "attacks": 1, "defenses": 8, "residual": 0,
    }
    assert mondays == {LATE_RAISE: monday_day, LOSS_TOO: monday_day}
    assert _ranked(board) == {LATE_RAISE: 4940, LOSS_TOO: 4970}
    assert {entry["tag"]: entry["confidence"] for entry in board["entries"]} == {
        LATE_RAISE: "confirmed", LOSS_TOO: "confirmed"}
    assert receipt["boards_disagreeing"] == []


def _waiting_corrections(connection_info: str, boundary_at) -> list[tuple[str, bool]]:
    """Each correction of this Reset not yet started: its state, and whether
    the Season repair marked it."""
    with psycopg.connect(connection_info) as connection:
        return [
            (text(state), bool(marked)) for state, marked in connection.execute(
                """
                SELECT state, clashlens_correction_inputs(correction) @> '[{"kind": "repair"}]'
                FROM boundary_publication_corrections AS correction
                WHERE boundary_at = %s AND state IN ('queued', 'pending_inputs')
                ORDER BY id
                """,
                (boundary_at,),
            ).fetchall()
        ]


def test_season_repair_rebuilds_its_boards_within_minutes_and_no_other(
    database_url: str, archive_server, monkeypatch
) -> None:
    """The same two players. The Sunday board, now an older one, has an
    ordinary correction waiting since a reading at 05:14 that fits nothing,
    saved late, contradicted LATE_RAISE's Saturday; the Monday board was
    rebuilt minutes before the repair. Its
    steps run 10 minutes apart: the Monday board, which it corrects, is
    rebuilt with both players confirmed within the half hour, while the
    Sunday correction keeps its 6 hours and the repair waits for it. On 14
    October 2026 each board the repair corrected waited up to 6 hours after
    its last rebuild, the 6 October one from 07:38 to 13:04."""
    season = PREVIOUS_SEASON
    sunday, monday = day(21, season), day(22, season)
    with domain_database(database_url) as connection_info:
        story = _saved_before_the_fix(connection_info, archive_server, monkeypatch)
        # Before Sunday's own readings count, from 05:15.
        story.reads(sunday + timedelta(minutes=14), {LATE_RAISE: 5139}, season)
        story.run_worker()
        story.fixed()
        sunday_waiting = _waiting_corrections(connection_info, sunday)
        database = Database(connection_info)
        try:
            def repair() -> str:
                return season_repair(
                    database, str(int(season.timestamp())), "queue", max_jobs=100)["phase"]

            phases = [repair()]
            for _ in range(3):
                story.wait(timedelta(minutes=10))
                phases.append(repair())
            board = story.served_board(monday)
            monday_waiting = _waiting_corrections(connection_info, monday)
            sunday_still = _waiting_corrections(connection_info, sunday)
            story.wait(timedelta(hours=6))
            later = [repair()]
            while later[-1] != "done" and len(later) < 4:
                story.wait(timedelta(minutes=10))
                later.append(repair())
        finally:
            database.close()
        unfinished = story.unfinished_jobs()

    assert sunday_waiting == [("queued", False)]
    # Before the fix the Monday board was still uncertain, its correction
    # waiting: [("queued", False)].
    assert (phases[0], phases[-1]) == ("days", "boards")
    assert monday_waiting == []
    assert _ranked(board) == {LATE_RAISE: 4940, LOSS_TOO: 4970}
    assert {entry["tag"]: entry["confidence"] for entry in board["entries"]} == {
        LATE_RAISE: "confirmed", LOSS_TOO: "confirmed"}
    assert sunday_still == [("queued", False)]
    assert later[-1] == "done"
    assert unfinished == []
