"""End-to-end: a Reset reading the game takes back does not start the next day.

During the Legend day ending 24 December 2026 the game left a defense out of
some players' totals and took it off minutes after the Reset. 49 next days
started 13 to 120 trophies too high, from a Reset reading taken before that.
TAKEN_BACK is one: #2VCUVLP8Q's saved battles and readings, 78 days earlier.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from domain_test_support import domain_database
from reset_scenarios_postgres_support import (
    SEASON,
    Battle,
    _ranked,
    _saturday,
    _story,
    attacks,
    day,
    defenses,
)

TAKEN_BACK = "#2VCUVLP8Q"
DEFENSES = {"06 05:14:06": 28, "06 05:16:48": 27, "06 05:39:28": 40, "06 06:36:44": 40,
            "06 17:43:43": 40, "07 01:32:55": 40, "07 02:53:49": 32, "07 03:09:20": 40,
            "07 07:22:10": 40, "07 07:53:35": 29, "07 07:57:38": 23, "07 10:43:11": 24,
            "07 13:46:27": 30}
ATTACKS = {"06 06:27:53": 28, "06 06:30:49": 26, "06 06:33:32": 14, "06 06:35:44": 27,
           "06 06:38:16": 30, "06 06:41:37": 25, "06 06:44:22": 26, "06 06:47:07": 40,
           "07 09:27:58": 40, "07 13:59:33": 14, "07 14:05:50": 28, "07 14:08:55": 40,
           "07 14:12:03": 40, "07 14:15:24": 15, "07 14:18:38": 40, "07 14:21:01": 30}
BEFORE_RESET = {"06 05:23:34": 5140, "06 05:46:43": 5100, "06 06:50:17": 5276,
                "07 01:37:38": 5236, "07 02:59:25": 5204, "07 03:13:10": 5164}
NEW_DAY = {"07 07:58:30": 5055, "07 08:06:09": 5032, "07 09:37:51": 5072, "07 10:47:28": 5048,
           "07 13:52:13": 5018, "07 14:04:20": 5032, "07 14:22:21": 5225}
LATE_CREDIT, IN_FLIGHT, LATE_THREE, IN_ORDER = "#2QQ", "#8QQ", "#9QQ", "#PQQ"
QUIET_LOW, QUIET_HIGH = "#2QQ", "#8QQ"
LATER_MISFIT, NEVER, LOSS_TAKEN, LOSS_DUE = "#2QQ", "#8QQ", "#9QQ", "#PQQ"


def _at(text: str) -> datetime:
    return datetime.strptime(f"2026-10-{text}", "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)


def test_the_next_day_starts_from_the_total_the_game_corrected_to(
    database_url: str, archive_server, monkeypatch, fixed_clock
) -> None:
    """Every Reset reading, at 05:04, is 40 above the day's battles.

    - TAKEN_BACK reads 5,164, then 5,124 at 05:22:00 with no battle between.
    - The others start at 5,000 and gain 80. LATER_MISFIT and NEVER lose 80
      over 8 defenses: 5,000. LOSS_TAKEN and LOSS_DUE lose 60 over 6, 5,020,
      and the game's automatic loss for the 2 unused slots is 20: 5,000 too.
      At 10:00 each reads 5,030, right after 5 of those defenses.
    - LATER_MISFIT attacks for 30 at 05:08, so its next day is saved from
      5,040 before its 05:22 reading of 5,030 corrects it. At 09:33 it reads
      5,053, 23 too high: a mismatch of the new day.
    - NEVER still reads 5,040 at 05:22: the game takes nothing back, so
      nothing says the reading was wrong.
    - LOSS_TAKEN reads 5,000 at 05:22, its loss landed. LOSS_DUE reads 5,020
      at 05:06, before it does. These three attack for 30 at 06:30.

    The finished days stay Inconsistent, and the board shows what their
    battles say before the automatic loss, uncertain, throughout.
    TAKEN_BACK's next day, given three more defenses of 40, then ends at the
    5,105 its battles say."""
    before, start, end = day(1), day(2), day(3)
    simple = (LATER_MISFIT, NEVER, LOSS_TAKEN, LOSS_DUE)
    with domain_database(database_url, clock=fixed_clock) as connection_info:
        story = _story(connection_info, archive_server, monkeypatch, TAKEN_BACK, *simple,
                       wall_clock=fixed_clock)
        story.players[TAKEN_BACK].battles = [
            *(Battle(_at(at), -lost, False) for at, lost in DEFENSES.items()),
            *(Battle(_at(at), won, True) for at, won in ATTACKS.items()),
            *(Battle(_at(f"07 {hour}:00:00"), -40, False) for hour in (18, 19, 20))]
        for tag, used in ((LATER_MISFIT, 8), (NEVER, 8), (LOSS_TAKEN, 6), (LOSS_DUE, 6)):
            story.players[tag].battles = [
                *attacks(before, 40, 40), *defenses(before, *[10] * 8),
                *attacks(start, 40, 40), *defenses(start, *[10] * used),
                Battle(_at("07 05:08:00" if tag == LATER_MISFIT else "07 06:30:00"), 30, True)]
        story.reset(before, dict.fromkeys(simple, (5000, SEASON)))
        story.reset(start, {TAKEN_BACK: (5195, SEASON), **dict.fromkeys(simple, (5000, SEASON))})
        for at, trophies in BEFORE_RESET.items():
            story.reads(_at(at), {TAKEN_BACK: trophies})
            if at == "06 06:50:17":
                story.reads(_at("06 10:00:00"), dict.fromkeys(simple, 5030))
        story.reset(end, {TAKEN_BACK: (5164, SEASON), LATER_MISFIT: (5040, SEASON),
                          NEVER: (5040, SEASON), LOSS_TAKEN: (5060, SEASON),
                          LOSS_DUE: (5060, SEASON)})
        finished = {tag: story.saved_day(tag, start) for tag in story.players}

        story.reads(_at("07 05:06:00"), {LOSS_DUE: 5020})
        story.read(LATER_MISFIT, _at("07 05:12:00"))
        story.run_worker()
        uncorrected = story.saved_day(LATER_MISFIT, end)["start"]
        story.reads(_at("07 05:22:00"), {
            TAKEN_BACK: 5124, LATER_MISFIT: 5030, NEVER: 5040, LOSS_TAKEN: 5000})
        for tag in (NEVER, LOSS_TAKEN, LOSS_DUE):
            story.read(tag, _at("07 06:50:00"))
        new_day = [(_at(at), {TAKEN_BACK: trophies}) for at, trophies in NEW_DAY.items()]
        story.reads(*new_day[0])
        story.run_worker()
        starts = {tag: story.saved_day(tag, end)["start"] for tag in story.players}
        board = _entries(story.served_board(end))
        for at, totals in new_day[1:]:
            story.reads(at, totals)
        story.reads(_at("07 09:33:00"), {LATER_MISFIT: 5053})
        story.wait(timedelta(hours=1))
        later_starts = {tag: story.saved_day(tag, end)["start"] for tag in story.players}
        later_finished = {tag: story.saved_day(tag, start) for tag in story.players}
        later_board = _entries(story.served_board(end))

        story.reset(day(4), {TAKEN_BACK: (5105, SEASON)})
        next_day = story.saved_day(TAKEN_BACK, end)
        story.wait(timedelta(hours=1))
        unfinished = story.unfinished_jobs()

    assert unfinished == []
    ends = {TAKEN_BACK: 5124, **dict.fromkeys(simple, 5000)}
    for saved in (finished, later_finished):
        assert {tag: (result["state"], result["end"]) for tag, result in saved.items()} == {
            tag: ("Inconsistent", total) for tag, total in ends.items()}
    assert uncorrected == 5040
    assert starts == later_starts == {**ends, NEVER: 5040}
    assert board == later_board == {
        TAKEN_BACK: (5124, "uncertain"), LATER_MISFIT: (5000, "uncertain"),
        NEVER: (5000, "uncertain"), LOSS_TAKEN: (5020, "uncertain"),
        LOSS_DUE: (5020, "uncertain")}
    assert (next_day["state"], next_day["start"], next_day["end"]) == ("Complete", 5124, 5105)


def test_a_total_that_battles_can_explain_corrects_nothing(
    database_url: str, archive_server, monkeypatch, fixed_clock
) -> None:
    """Every player's battles end the day at 5,000 and each reads 5,040.

    - LATE_CREDIT really has 5,040. It attacks for 40 at 05:08 and loses 20
      at 05:10. At 05:30 its profile lacks the attack: 5,020, which 5,000
      plus both battles is too. At 05:50 it has it: 5,060.
    - IN_FLIGHT really has 5,000, as #202GJ8UCY's real readings show. It
      loses 28 at 05:18, and at 05:20 reads 5,000, which 5,028 less those 28
      is too. It loses 30 at 05:33, and at 05:35 reads 4,972: 5,000 less the
      28, which nothing else fits, though each reading has a battle in flight.
    - LATE_THREE really has 5,040 and gains 40 at 05:02, 30 at 05:10 and 40
      at 05:27, each shown only once the next is in: 5,080 at 05:25, 5,110 at
      05:42 and 5,150 at 06:00. Its 5,040 also fits 5,000 plus the first
      gain, and its 5,110 fits 5,000 plus all three.
    - IN_ORDER really has 5,000 and loses 10 at 05:16 and 20 at 05:21. At
      05:19 it reads 5,000, or 5,010 less the 10; at 05:24 it reads 4,990,
      or 5,010 less the 20 but not the 10 it had shown."""
    before, start, end = day(1), day(2), day(3)
    with domain_database(database_url, clock=fixed_clock) as connection_info:
        story = _story(connection_info, archive_server, monkeypatch, LATE_CREDIT, IN_FLIGHT,
                       LATE_THREE, IN_ORDER, wall_clock=fixed_clock)
        for tag, new_day in (
            (LATE_CREDIT, [Battle(_at("07 05:08:00"), 40, True), Battle(_at("07 05:10:00"), -20, False)]),
            (IN_FLIGHT, [Battle(_at("07 05:18:00"), -28, False), Battle(_at("07 05:33:00"), -30, False)]),
            (LATE_THREE, [Battle(_at("07 05:02:00"), 40, True), Battle(_at("07 05:10:00"), 30, True),
                          Battle(_at("07 05:27:00"), 40, True)]),
            (IN_ORDER, [Battle(_at("07 05:16:00"), -10, False), Battle(_at("07 05:21:00"), -20, False)]),
        ):
            story.players[tag].battles = [
                *attacks(before, 40, 40), *defenses(before, *[10] * 8),
                *attacks(start, 40, 40), *defenses(start, *[10] * 8), *new_day]
        for boundary, trophies in ((before, 5000), (start, 5000), (end, 5040)):
            story.reset(boundary, dict.fromkeys(story.players, (trophies, SEASON)))
        starts = []
        for at, tag, trophies in (
            ("07 05:19:00", IN_ORDER, 5000), ("07 05:20:00", IN_FLIGHT, 5000),
            ("07 05:24:00", IN_ORDER, 4990), ("07 05:25:00", LATE_THREE, 5080),
            ("07 05:30:00", LATE_CREDIT, 5020), ("07 05:35:00", IN_FLIGHT, 4972),
            ("07 05:42:00", LATE_THREE, 5110), ("07 05:50:00", LATE_CREDIT, 5060),
            ("07 06:00:00", LATE_THREE, 5150)):
            story.reads(_at(at), {tag: trophies})
            story.run_worker()
            starts.append((tag, story.saved_day(tag, end)["start"]))
        story.wait(timedelta(hours=1))
        unfinished = story.unfinished_jobs()

    assert unfinished == []
    assert starts == [
        (IN_ORDER, 5040), (IN_FLIGHT, 5040), (IN_ORDER, 5000), (LATE_THREE, 5040), (LATE_CREDIT, 5040),
        (IN_FLIGHT, 5000), (LATE_THREE, 5040), (LATE_CREDIT, 5040), (LATE_THREE, 5040)]


def test_a_correction_keeps_the_loss_and_the_monday_raise_its_readings_show(
    database_url: str, archive_server, monkeypatch, fixed_clock
) -> None:
    """Sunday has no battle, so the game may take 8 defenses at Saturday's
    average of 30, 240, which only a reading shows. Both players read 40 too
    high at Monday's Reset.

    - QUIET_LOW ends Sunday at 5,200. It reads 4,960, the 240 taken, then
      5,000: the game raises everyone below 5,000 on a Monday.
    - QUIET_HIGH ends Sunday at 5,440 and reads that at 05:12. It attacks for
      30 at 05:20 and reads 5,200 at 05:25: the 240 taken, the 30 not yet
      shown."""
    saturday, sunday, monday = day(6), day(7), day(8)
    with domain_database(database_url, clock=fixed_clock) as connection_info:
        story = _story(connection_info, archive_server, monkeypatch, QUIET_LOW, QUIET_HIGH,
                       wall_clock=fixed_clock)
        for tag, at in ((QUIET_LOW, "12 06:30:00"), (QUIET_HIGH, "12 05:20:00")):
            story.players[tag].battles = [*_saturday(saturday), Battle(_at(at), 30, True)]
        story.reset(saturday, {QUIET_LOW: (5360, SEASON), QUIET_HIGH: (5600, SEASON)})
        story.reset(sunday, {QUIET_LOW: (5200, SEASON), QUIET_HIGH: (5440, SEASON)})
        story.reset(monday, {QUIET_LOW: (5240, SEASON), QUIET_HIGH: (5480, SEASON)})
        story.reads(_at("12 05:12:00"), {QUIET_HIGH: 5440})
        story.reads(_at("12 05:25:00"), {QUIET_LOW: 4960, QUIET_HIGH: 5200})
        story.reads(_at("12 05:40:00"), {QUIET_LOW: 5000})
        for tag in story.players:
            story.read(tag, _at("12 06:50:00"))
        story.wait(timedelta(hours=1))
        ended = {tag: story.saved_day(tag, sunday) for tag in story.players}
        starts = {tag: story.saved_day(tag, monday)["start"] for tag in story.players}
        unfinished = story.unfinished_jobs()

    assert unfinished == []
    assert {tag: (saved["end"], saved["automatic_loss"]) for tag, saved in ended.items()} == {
        QUIET_LOW: (4960, 240), QUIET_HIGH: (5200, 240)}
    assert starts == {QUIET_LOW: 5000, QUIET_HIGH: 5200}


def _entries(board: dict[str, object] | None) -> dict[str, tuple[int, str]]:
    _ranked(board)
    return {entry["tag"]: (entry["trophies"], entry["confidence"]) for entry in board["entries"]}
