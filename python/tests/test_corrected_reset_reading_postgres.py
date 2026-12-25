"""End-to-end: a Reset reading the game takes back does not start the next day.

During the Legend day ending 24 December 2026 the game left a defense out of
some players' totals and took it off minutes after the Reset. 49 next days
started 13 to 120 trophies too high, from a Reset reading taken before that.
TAKEN_BACK is one: #2VCUVLP8Q's saved battles and readings, 78 days earlier.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
import reset_scenarios_postgres_support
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
LATE_CREDIT, IN_FLIGHT, LATE_THREE, IN_ORDER, LATE_TWO = "#2QQ", "#8QQ", "#9QQ", "#PQQ", "#2QQ"
QUIET_LOW, QUIET_HIGH = "#2QQ", "#8QQ"
AGREED, ONCE, UNCREDITED, LOSS_TAKEN_LATE, LATE_DEFENSE = "#2QQ", "#8QQ", "#9QQ", "#PQQ", "#YQQ"
TWICE, APART, BLURRED = "#2QQ", "#8QQ", "#9QQ"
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
    battles say before the automatic loss, uncertain, throughout. Only
    TAKEN_BACK, 40 above its battles since 01:37:38, keeps the 5,164 it had
    at the Reset, as the game's country list of 24 December 2026 showed.
    Its readings before the Reset are each saved before the next is taken,
    as the worker skips one a newer reading of the day overtook.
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
            story.run_worker()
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
        TAKEN_BACK: (5164, "confirmed"), LATER_MISFIT: (5000, "uncertain"),
        NEVER: (5000, "uncertain"), LOSS_TAKEN: (5020, "uncertain"),
        LOSS_DUE: (5020, "uncertain")}
    assert (next_day["state"], next_day["start"], next_day["end"]) == ("Complete", 5124, 5105)


@pytest.mark.parametrize("read_after, lost, players", [
    pytest.param(7, defenses(day(2), *[10] * 8), {
        LATE_CREDIT: ({"05:08": 40, "05:10": -20}, [("05:30", 5020, 5040), ("05:50", 5060, 5040)]),
        LATE_THREE: ({"05:06": 40, "05:10": 30, "05:27": 40},
                     [("05:25", 5080, 5040), ("05:42", 5110, 5040), ("06:00", 5150, 5040)]),
        IN_FLIGHT: ({"05:18": -28, "05:33": -30}, [("05:20", 5000, 5040), ("05:35", 4972, 5000)]),
        IN_ORDER: ({"05:16": -10, "05:21": -20}, [("05:19", 5000, 5040), ("05:24", 4990, 5000)]),
    }, id="read at 05:07"),
    pytest.param(17, defenses(day(2), *[10] * 8), {
        LATE_TWO: ({"05:06": 30, "05:20": 40}, [("05:35", 5070, 5040), ("05:50", 5110, 5040)]),
    }, id="read at 05:17"),
    pytest.param(4, [*defenses(day(2), 10, 5, 5, 5, 5, 5, 5), Battle(day(3) - timedelta(minutes=30), -40, False)], {
        LATE_TWO: ({"05:06": 30, "05:20": 40},
                   [("05:17", 5040, 5040), ("05:35", 5070, 5040), ("05:50", 5110, 5040)]),
    }, id="read at 05:04 after a late defense"),
])
def test_a_total_that_battles_can_explain_corrects_nothing(
    database_url: str, archive_server, monkeypatch, fixed_clock, read_after, lost, players
) -> None:
    """Every player's battles end the day at 5,000 and each reads 5,040 at the
    Reset. Each has its new day's battles, then its readings: when, what it
    shows, and the start saved after it.

    - LATE_CREDIT, LATE_THREE and LATE_TWO really have 5,040. Their profiles
      show attacks late: LATE_CREDIT's 40 only by 05:50, the others' each only
      once the next is in. 5,000 plus every battle so far fits LATE_CREDIT's
      5,020, LATE_THREE's 5,040 and 5,110 and LATE_TWO's 5,070 too.
      In the 05:07 and 05:17 cases the Reset battle log, served from the
      cache, does not list the 05:06 attack yet, and LATE_TWO's 05:17 reading
      lacks it 11 minutes on. In the 05:04 case the Reset reading comes before
      that attack: after a 04:30 defense of 40, its 5,040 also looks like the
      total before that defense, but stays a possible start.
    - IN_FLIGHT really has 5,000. It is made from #202GJ8UCY's readings, whose
      real start was 5,153, with simpler totals and the same two losses. Its
      5,000 is 5,028 less the 28 too, and its 4,972 is 5,000 less the 28,
      which nothing else fits, though each reading has a battle in flight.
    - IN_ORDER really has 5,000. It reads 5,000, or 5,010 less the 10; then
      4,990, or 5,010 less the 20 but not the 10 it had shown."""
    before, start, end = day(1), day(2), day(3)
    monkeypatch.setattr(reset_scenarios_postgres_support, "READ_AFTER", timedelta(minutes=read_after))
    with domain_database(database_url, clock=fixed_clock) as connection_info:
        story = _story(connection_info, archive_server, monkeypatch, *players, wall_clock=fixed_clock)
        for tag in players:
            story.players[tag].battles = [
                *attacks(before, 40, 40), *defenses(before, *[10] * 8),
                *attacks(start, 40, 40), *lost]
        for boundary, trophies in ((before, 5000), (start, 5000), (end, 5040)):
            story.reset(boundary, dict.fromkeys(players, (trophies, SEASON)))
        for tag, (new_day, _) in players.items():
            story.players[tag].battles += [
                Battle(_at(f"07 {at}:00"), change, change > 0) for at, change in new_day.items()]
        starts: dict[str, list[int]] = {tag: [] for tag in players}
        for at, tag, trophies in sorted(
                (at, tag, trophies) for tag, (_, reads) in players.items() for at, trophies, _ in reads):
            story.reads(_at(f"07 {at}:00"), {tag: trophies})
            story.run_worker()
            starts[tag].append(story.saved_day(tag, end)["start"])
        story.wait(timedelta(hours=1))
        ends = {tag: story.saved_day(tag, start)["end"] for tag in players}
        unfinished = story.unfinished_jobs()

    assert unfinished == []
    assert ends == dict.fromkeys(players, 5000)
    assert starts == {tag: [saved for _, _, saved in reads] for tag, (_, reads) in players.items()}


@pytest.mark.parametrize("number, higher, agreed", [
    pytest.param(3, 0, 4981, id="Wednesday"),
    pytest.param(8, 200, 5181, id="Monday above 5,000"),
    pytest.param(8, 0, 5021, id="Monday raise possible"),
])
def test_readings_that_agree_set_a_start_the_day_cannot_explain(
    database_url: str, archive_server, monkeypatch, fixed_clock, number, higher, agreed
) -> None:
    """Two readings can establish the next start without changing the finished
    day. Every player's battles say 5,015, the 05:04 Reset reading 5,021, and
    the 05:20 reading, with no battle since, 4,981; ``higher`` is added to all.

    - AGREED attacks for 30 at 06:30 and reads 5,011 at 06:55: 4,981 again.
    - LATE_DEFENSE does too, but its last defense, of 6, came at 04:30, so its
      Reset reading looks like the total before that defense.
    - ONCE reads 4,990 at 06:55 with no battle: nothing agrees with 4,981. It
      made no attack the day before, so no late credit could explain 4,981.
    - UNCREDITED reads 4,981 again with no battle since: both its attacks of
      40 the day before could still be uncredited, on a start of 5,061, as no
      reading during that day came after them.
    - LOSS_TAKEN_LATE reads as AGREED does, but one unused defense slot makes
      an automatic loss of 10 due, which could explain a drop.

    On a Monday the game raises totals below 5,000, which could explain a
    change too, so 4,981 starts nothing there. The board keeps what the
    battles say before the automatic loss."""
    before, start, end = day(number - 2), day(number - 1), day(number)
    attack = Battle(end + timedelta(minutes=90), 30, True)
    with domain_database(database_url, clock=fixed_clock) as connection_info:
        story = _story(connection_info, archive_server, monkeypatch,
                       AGREED, ONCE, UNCREDITED, LOSS_TAKEN_LATE, LATE_DEFENSE, wall_clock=fixed_clock)
        begins = {**dict.fromkeys(story.players, 5015 + higher), ONCE: 5095 + higher, LATE_DEFENSE: 5011 + higher}
        for tag, player in story.players.items():
            gains = [] if tag == ONCE else [40, 40]
            player.battles = [
                *attacks(before, *gains), *defenses(before, *[10] * 8),
                *attacks(start, *gains), *defenses(start, *[10] * (7 if tag in (LOSS_TAKEN_LATE, LATE_DEFENSE) else 8)),
                *([Battle(end - timedelta(minutes=30), -6, False)] if tag == LATE_DEFENSE else []),
                *([] if tag in (ONCE, UNCREDITED) else [attack])]
        for boundary in (before, start):
            story.reset(boundary, {tag: (total, SEASON) for tag, total in begins.items()})
        story.reads(start + timedelta(minutes=20), begins)
        story.reset(end, dict.fromkeys(story.players, (5021 + higher, SEASON)))
        starts = []
        for minutes, totals in ((20, dict.fromkeys(story.players, 4981)),
                                (115, {**dict.fromkeys(story.players, 5011), ONCE: 4990, UNCREDITED: 4981})):
            story.reads(end + timedelta(minutes=minutes), {tag: total + higher for tag, total in totals.items()})
            story.run_worker()
            starts.append({tag: story.saved_day(tag, end)["start"] for tag in story.players})
        story.wait(timedelta(hours=1))
        finished = {tag: story.saved_day(tag, start) for tag in story.players}
        board = _entries(story.served_board(end))
        unfinished = story.unfinished_jobs()

    assert unfinished == []
    kept = dict.fromkeys(story.players, 5021 + higher)
    assert starts == [kept, {**kept, AGREED: agreed, LATE_DEFENSE: agreed}]
    assert {tag: (saved["state"], saved["end"]) for tag, saved in finished.items()} == dict.fromkeys(
        story.players, ("Inconsistent", 5015 + higher))
    assert board == {**dict.fromkeys(story.players, (5015 + higher, "uncertain")),
                     LOSS_TAKEN_LATE: (5025 + higher, "uncertain")}


def test_a_confirmed_start_moves_only_after_two_quiet_matches_in_a_row(
    database_url: str, archive_server, monkeypatch, fixed_clock
) -> None:
    """A start that two readings confirmed moves to what
    the battles say only once two later readings in a row match them, neither
    with a battle close enough to blur it. Every player's battles say 5,015
    and the Reset reading 5,021. All read 4,981 at 05:20, attack for 30 at
    06:30 and read 5,011 at 06:55, which confirms 4,981. On a start of 5,015
    that attack makes 5,045.

    - TWICE reads 5,045 at 08:00 and 08:40. Its 5,011 at 09:20 comes too late.
    - APART reads 5,045 at 08:00 and 09:20, but 5,011 between them, as
      #PGVJ0CVGQ's readings went back after one match on 15 October 2026.
    - BLURRED reads 5,045 at 08:00. It loses 10 at 08:35, so its 5,035 at
      08:40 has a battle in flight; the same total at 09:20 has none."""
    before, start, end = day(1), day(2), day(3)
    reads = [
        ("06:55", dict.fromkeys((TWICE, APART, BLURRED), 5011), {}),
        ("08:00", dict.fromkeys((TWICE, APART, BLURRED), 5045), {}),
        ("08:40", {TWICE: 5045, APART: 5011, BLURRED: 5035}, {TWICE: 5015}),
        ("09:20", {TWICE: 5011, APART: 5045, BLURRED: 5035}, {TWICE: 5015, BLURRED: 5015}),
    ]
    with domain_database(database_url, clock=fixed_clock) as connection_info:
        story = _story(connection_info, archive_server, monkeypatch, TWICE, APART, BLURRED,
                       wall_clock=fixed_clock)
        for tag, player in story.players.items():
            player.battles = [
                *(battle for ended in (before, start)
                  for battle in (*attacks(ended, 40, 40), *defenses(ended, *[10] * 8))),
                Battle(_at("07 06:30:00"), 30, True),
                *([Battle(_at("07 08:35:00"), -10, False)] if tag == BLURRED else [])]
        for boundary, trophies in ((before, 5015), (start, 5015), (end, 5021)):
            if boundary == end:
                story.reads(start + timedelta(minutes=20), dict.fromkeys(story.players, 5015))
            story.reset(boundary, dict.fromkeys(story.players, (trophies, SEASON)))
        story.reads(_at("07 05:20:00"), dict.fromkeys(story.players, 4981))
        starts = []
        for at, totals, _ in reads:
            story.reads(_at(f"07 {at}:00"), totals)
            story.run_worker()
            starts.append({tag: story.saved_day(tag, end)["start"] for tag in story.players})
        story.wait(timedelta(hours=1))
        finished = {tag: story.saved_day(tag, start) for tag in story.players}
        board = _entries(story.served_board(end))
        unfinished = story.unfinished_jobs()

    assert unfinished == []
    assert starts == [{**dict.fromkeys(story.players, 4981), **moved} for _, _, moved in reads]
    assert {tag: (saved["state"], saved["end"]) for tag, saved in finished.items()} == dict.fromkeys(
        story.players, ("Inconsistent", 5015))
    assert board == dict.fromkeys(story.players, (5015, "uncertain"))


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
