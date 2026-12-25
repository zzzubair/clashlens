"""End-to-end: Equipment-pair watch and the Castle-and-siege toolbox, from
saved profiles and battle logs, through the real worker and its Daily board,
to the private API.

Intent (the parked cards of issue #737): how much evidence there is for each
hero's two pieces of equipment and whether its use moved, and which castle
troops and siege machine attacks really carried together, for the Top 10,000
and for one player. What an army code does not say is counted apart, small
groups get no averages, and nothing shows before the dashboard is on.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta

import psycopg
import pytest
from api_security_support import KEY, _signed_headers
from api_security_support import NOW as SIGNED_AT
from domain_test_support import as_api_role, domain_database
from fastapi.testclient import TestClient
from reset_scenarios_postgres_support import (
    PREVIOUS_SEASON,
    SEASON,
    Battle,
    _ranked,
    _story,
    attacks,
    day,
    defenses,
)

from clashlens import api_dashboard_setups as setups
from clashlens import shared_copy
from clashlens.api import create_app
from clashlens.api_db import ApiDatabase

MOVER, STEADY, MIXED = "#2PP", "#8PP", "#9PP"
TROOPS, CASTLE = "u9x132-4x7", "i3x58-1x63"
BOOTS, VIAL, WARDEN = "h0e8_10", "h0e1_8", "-2e4_19"
BOTH_BOOTS = f"{BOOTS}{WARDEN}{TROOPS}-1x188{CASTLE}"
BOTH_VIAL = f"{VIAL}{WARDEN}{TROOPS}{CASTLE}-1x188"
NO_CASTLE = f"{BOOTS}{TROOPS}-1x188"
ONE_ITEM = f"h0e8{TROOPS}-1x51i1x9999"
NO_SIEGE = f"{BOOTS}{TROOPS}{CASTLE}"
BOTH_WRECKER = f"{BOOTS}{WARDEN}{TROOPS}-1x51{CASTLE}"

GOLEMS = (("Ice Golem", 3), ("Inferno Dragon", 1))
UNKNOWN = (("Unknown troop or siege #9999", 1),)
WAGON, WRECKER = ("Sky Wagon",), ("Wall Wrecker",)
KING_BOOTS = ("Barbarian King", "Giant Gauntlet", "Earthquake Boots")
KING_VIAL = ("Barbarian King", "Rage Vial", "Earthquake Boots")
TOMES = ("Grand Warden", "Heroic Torch", "Eternal Tome")


def _averages(row: dict) -> tuple | None:
    if row["average_stars"] is None:
        assert row["average_destruction"] is None
        return None
    return pytest.approx(row["average_stars"]), pytest.approx(row["average_destruction"])


def _pairs(watch: dict) -> dict[tuple, tuple]:
    return {
        (row["hero"]["name"], *(item["name"] for item in row["equipment"])): (
            row["players"], row["star_counts"], _averages(row),
        )
        for row in watch["rows"]
    }


def _use(watch: dict) -> dict[tuple, tuple]:
    def shares(row: dict) -> tuple:
        return row["attacks"], pytest.approx(row["share"]), pytest.approx(row["hero_share"])

    return {
        (row["hero"]["name"], *(item["name"] for item in row["equipment"])): (
            shares(row), row["before"] and shares(row["before"]),
            row["change"], row["hero_change"],
        )
        for row in watch["rows"]
    }


def _groups(listed: dict) -> list[tuple]:
    assert listed["left_out"] == {"groups": 0, "attacks": 0}
    return [
        (
            *([tuple((unit["name"], unit["quantity"]) for unit in row["castle"])]
              if "castle" in row else []),
            *([tuple(unit["name"] for unit in row["siege"])] if "siege" in row else []),
            row["attacks"], _averages(row),
        )
        for row in listed["rows"]
    ]


def _counts(toolbox: dict) -> tuple:
    return tuple(toolbox[name] for name in (
        "attacks", "readable_attacks", "castle_not_listed", "siege_not_listed"))


def _own(answer: dict) -> tuple:
    toolbox = answer["setups"]
    return (
        [datetime.fromisoformat(start) for start in answer["covered_days"]],
        toolbox and (_counts(toolbox), _groups(toolbox["setups"])),
    )


def _client(api: ApiDatabase, now: list[datetime], enabled: bool = True) -> TestClient:
    """The private API at the last time in ``now``."""
    return TestClient(create_app(
        api, keys={("typescript-website", "current"): KEY},
        clock=lambda: SIGNED_AT, now=lambda: now[-1], dashboard_enabled=enabled,
    ))


def _served(client: TestClient, target: str) -> tuple:
    response = client.get(target, headers=_signed_headers(target))
    return response.status_code, response.json()


def _armies(client: TestClient, tag: str, read: str) -> dict:
    status, answer = _served(client, f"/v1/players/{tag.replace('#', '%23')}/armies/{read}")
    assert status == 200, answer
    return answer


def _save_as_older_partial_armies(connection_info: str, tag: str, start: datetime) -> int:
    """Rewrite the player's armies of the day as an early build saved those
    whose Earthquake Boots it could not name: kept apart, with no distinct army.
    The other side reported the first of the attacks differently."""
    with psycopg.connect(connection_info) as connection:
        connection.execute(
            """
            CREATE TEMP TABLE older AS
            SELECT id, decode_id FROM army_analytics_battle_facts
            WHERE is_current AND lens = 'offense' AND ranked_day_start = %s
              AND population_player_id = (
                  SELECT id FROM players WHERE normalized_tag = %s)
            """,
            (start, tag),
        )
        connection.execute(
            """
            UPDATE battle_army_decodes
            SET status = 'partial', exact_army_id = NULL, identity_hash = NULL,
                heroes = jsonb_set(heroes, '{0,equipment}', '["equipment:10"]'),
                unresolved_components = '[{"numeric_id": 8, "quantity": 1,
                    "section": "h", "origin": "hero:0:equipment"}]'
            WHERE id IN (SELECT decode_id FROM older)
              AND heroes -> 0 ->> 'hero' = 'hero:0'
            """
        )
        return connection.execute(
            """
            UPDATE army_analytics_battle_facts
            SET army_state = 'partial',
                perspective_disagreement = id = (SELECT min(id) FROM older)
            WHERE id IN (SELECT id FROM older)
            """
        ).rowcount


def test_pairs_and_setups_from_saved_battles_to_the_api(
    database_url: str, archive_server, monkeypatch
) -> None:
    """Days 1 to 6 of a Season. MOVER attacks 8 times a day, 7 on Day 6, one
    of them a two-star of 80%, and swaps the Barbarian King's Giant Gauntlet
    for a Rage Vial after Day 3; its siege machine then comes in the castle,
    which is the same setup. STEADY attacks 6 times a day, makes the same swap
    on Day 5 and sits Day 6 out.
    MIXED attacks 5 times a day: without castle troops, on Day 5 with one
    piece of equipment and a castle troop this code does not know, on Day 6
    without a siege machine and once without an army code.

    MOVER's last attack of Day 6 ends 30 seconds after the Reset reads its
    battle log and shows at 05:21, so Day 6 is saved and counted again. The
    Day 1 board gains the players at its hourly rebuild.

    The field is read two players at a time, so its totals span two reads.
    STEADY's six armies of Day 4 are as an older build saved them, and must
    count like the rest: they are its only Giant Gauntlets of Days 4 to 6.
    The first read is on Day 6: Days 3 to 5 then have only Days 1 and 2 before
    them, too few to compare with."""
    held = []
    monkeypatch.setattr(shared_copy, "_start_thread", held.append)
    monkeypatch.setattr(setups, "_PLAYERS_READ_AT_ONCE", 2)
    with domain_database(database_url) as info:
        story = _story(info, archive_server, monkeypatch, MOVER, STEADY, MIXED)
        for number in range(1, 7):
            start = day(number)
            later = start + timedelta(hours=8)
            story.players[MOVER].battles += (
                attacks(later, *[40] * (7 if number < 6 else 6), 26,
                        army=BOTH_BOOTS if number < 4 else BOTH_VIAL)
                + defenses(start, *[30] * 8)
            )
            if number < 6:
                story.players[STEADY].battles += (
                    attacks(later, *[40] * 6, army=BOTH_BOOTS if number < 5 else BOTH_VIAL)
                    + defenses(start, *[30] * 8)
                )
            story.players[MIXED].battles += defenses(start, *[20] * 8) + (
                attacks(later, *[40] * 4, army=NO_SIEGE)
                + attacks(later + timedelta(hours=5), 40, army="")
                if number == 6 else
                attacks(later, *[40] * 5, army=ONE_ITEM if number == 5 else NO_CASTLE)
            )
        story.players[MOVER].battles.append(
            Battle(day(7) + timedelta(minutes=4, seconds=30), 40, True, army=BOTH_VIAL)
        )
        now = [day(6) + timedelta(hours=7)]
        api = ApiDatabase(as_api_role(info))
        field = setups.SetupDays()
        on, off = _client(api, now), _client(api, now, enabled=False)

        def own(tag: str, days: int | str = 3) -> dict:
            return _armies(on, tag, f"setups?days={days}")

        try:
            for number in range(1, 8):
                story.reset(day(number), {
                    MOVER: (5000 + 66 * (number - 1) if number < 7 else 5356, SEASON),
                    STEADY: (5000, SEASON),
                    MIXED: (5000 + 40 * (number - 1), SEASON),
                })
                if number == 6:
                    assert _save_as_older_partial_armies(info, STEADY, day(4)) == 6
                    assert field.read(api, now[-1]) == {
                        size: {"pairs": None, "setups": None} for size in ("3", "7")
                    }
                    story.count_armies(now[-1])
                    too_early = field.read(api, now[-1])["3"]["pairs"]
                if number in (2, 7):
                    story.wait(timedelta(hours=1))
            now.append(day(7) + timedelta(hours=7))
            story.count_armies(now[-1])
            first = field.read(api, now[-1])
            own_first = {tag: own(tag) for tag in story.players}
            own_season = own(MOVER, "season")

            story.reads(day(7) + timedelta(minutes=20), {MOVER: 5396})
            story.wait(timedelta(hours=6))
            story.count_armies(now[-1])
            board = _ranked(story.served_board(day(7)))
            unfinished = story.unfinished_jobs()
            corrected = field.read(api, now[-1])
            own_corrected = own(MOVER)

            targets = [f"/v1/dashboard/armies/{part}?days=3" for part in ("pairs", "setups")]
            for target in (*targets, "/v1/players/%232PP/armies/setups?days=3"):
                assert _served(off, target) == (404, {"error": "dashboard_disabled"})
            assert [_served(on, target)[1]["ready"] for target in targets] == [False, False]
            [read] = held
            read()
            answers = [_served(on, target)[1] for target in targets]
            refused = [_served(on, target)[0] for target in (
                "/v1/dashboard/armies/pairs?days=5", "/v1/players/%232PP/armies/setups?days=5",
                "/v1/players/%23QQQ/armies/setups?days=3",
            )]
            monkeypatch.setattr(setups, "LONGEST_LIST", 1)
            shortened = own(MIXED)["setups"]["castles"]
            now.append(SEASON + timedelta(days=28, hours=1))
            next_season = own(MOVER, "season")
            next_field = field.read(api, now[-1])
        finally:
            api.close()

    assert unfinished == []
    assert board == {MOVER: 5356, MIXED: 5240, STEADY: 5000}

    assert (too_early["now"]["days"], too_early["before"]) == ([3, 4, 5], None)
    assert {(row["before"], row["change"], row["hero_change"])
            for row in too_early["rows"]} == {(None, None, None)}

    watch = first["3"]["pairs"]
    assert watch["now"] == {
        "days": [4, 5, 6], "attacks": 50, "readable_attacks": 49, "disagreements": 1}
    assert watch["before"] == {
        "days": [1, 2, 3], "attacks": 57, "readable_attacks": 57, "disagreements": 0}
    assert _use(watch) == {
        TOMES: ((35, 35 / 49, 1.0), (42, 42 / 57, 1.0),
                pytest.approx(35 / 49 - 42 / 57), 0.0),
        KING_VIAL: ((29, 29 / 49, 29 / 49), (0, 0.0, 0.0),
                    pytest.approx(29 / 49), pytest.approx(29 / 49)),
        KING_BOOTS: ((15, 15 / 49, 15 / 49), (57, 1.0, 1.0),
                     pytest.approx(15 / 49 - 1), pytest.approx(15 / 49 - 1)),
    }
    assert list(_pairs(watch)) == [TOMES, KING_VIAL, KING_BOOTS]
    assert _pairs(watch) == {
        TOMES: (2, [0, 0, 3, 32], (102 / 35, 3440 / 35)),
        KING_VIAL: (2, [0, 0, 3, 26], None),
        KING_BOOTS: (2, [0, 0, 0, 15], None),
    }
    assert [(hero["name"], hero["attacks"], hero["without_pair"])
            for hero in watch["heroes"]] == [("Barbarian King", 49, 5), ("Grand Warden", 35, 0)]

    longest = first["7"]["pairs"]
    assert longest["now"] == {"days": [1, 2, 3, 4, 5, 6], "attacks": 107,
                              "readable_attacks": 106, "disagreements": 1}
    assert longest["before"] is None
    assert [(row["attacks"], row["players"], row["before"], row["change"], row["hero_change"])
            for row in longest["rows"]] == [
        (77, 2, None, None, None), (72, 3, None, None, None), (29, 2, None, None, None)]

    carried = first["3"]["setups"]
    assert (carried["days"], _counts(carried)) == ([4, 5, 6], (50, 49, 5, 4))
    assert carried["disagreements"] == 1
    assert {tag: answer["setups"]["disagreements"] for tag, answer in own_first.items()} == {
        MOVER: 0, STEADY: 1, MIXED: 0}
    assert _groups(carried["setups"]) == [
        (GOLEMS, WAGON, 35, (102 / 35, 3440 / 35)), (UNKNOWN, WRECKER, 5, None)]
    assert _groups(carried["castles"]) == [
        (GOLEMS, 39, (114 / 39, 3840 / 39)), (UNKNOWN, 5, None)]
    assert _groups(carried["sieges"]) == [
        (WAGON, 40, (117 / 40, 3940 / 40)), (WRECKER, 5, None)]
    assert _counts(first["7"]["setups"]) == (107, 106, 20, 4)

    late_days = [day(4), day(5), day(6)]
    assert {tag: _own(answer) for tag, answer in own_first.items()} == {
        MOVER: (late_days, ((23, 23, 0, 0), [(GOLEMS, WAGON, 23, None)])),
        STEADY: (late_days, ((12, 12, 0, 0), [(GOLEMS, WAGON, 12, None)])),
        MIXED: (late_days, ((15, 14, 5, 4), [(UNKNOWN, WRECKER, 5, None)])),
    }
    assert _own(own_season) == (
        [day(number) for number in range(1, 7)],
        ((47, 47, 0, 0), [(GOLEMS, WAGON, 47, (135 / 47, 4580 / 47))]),
    )
    assert _own(own_corrected) == (
        late_days, ((24, 24, 0, 0), [(GOLEMS, WAGON, 24, None)]))
    assert _own(next_season) == ([], None)
    assert next_field["3"] == {"pairs": None, "setups": None}

    assert _pairs(corrected["3"]["pairs"])[KING_VIAL] == (
        2, [0, 0, 3, 27], (87 / 30, 2940 / 30))
    assert _groups(corrected["3"]["setups"]["setups"])[0] == (
        GOLEMS, WAGON, 36, (105 / 36, 3540 / 36))
    assert [answer["ready"] for answer in answers] == [True, True]
    assert answers[0]["pairs"] == corrected["3"]["pairs"]
    assert answers[1]["setups"] == corrected["3"]["setups"]
    assert (answers[0]["population"], answers[0]["membership"]) == ("top-10000", "each-day")
    assert refused == [422, 422, 404]
    assert [row["castle"][0]["name"] for row in shortened["rows"]] == [UNKNOWN[0][0]]
    assert shortened["left_out"] == {"groups": 1, "attacks": 4}


def test_own_setups_stay_in_the_season_and_wait_for_a_changed_army(
    database_url: str, archive_server, monkeypatch
) -> None:
    """Agreed for the dashboard: a 7-day window stays inside the Season
    (issue #736), and a corrected day waits until its army records are
    rebuilt. All three players attack twice on Day 27 of last Season, so the
    first Day 1 board already knows their league. MOVER and MIXED attack 6
    times on Day 1. STEADY only defends then, as the Reset reads it: a covered
    day of no attacks is zeros, never a missing answer.

    On Day 2 MOVER's log is read again unchanged, which changes nothing. Then
    three corrections of Day 1 come before its hourly rebuild: another siege
    machine in one of MOVER's attacks, one of MIXED's reported without its
    army code, both with the same result, and STEADY's only attack, which
    ended 30 seconds after the Reset read its log. Each player's day waits in
    both reads that promise it, this one and the comparison with last Season,
    and returns with the new army, one unreadable army or the late attack."""
    day_27, day_28 = (day(number, PREVIOUS_SEASON) for number in (27, 28))
    with domain_database(database_url) as info:
        story = _story(info, archive_server, monkeypatch, MOVER, MIXED, STEADY)
        first_day = attacks(day(1), *[40] * 6, army=BOTH_BOOTS)
        others = [*attacks(day_27, 40, 40, army=BOTH_BOOTS), *defenses(day_27, *[30] * 8),
                  *defenses(day(1), *[30] * 8)]
        story.players[MOVER].battles = [*others, *first_day]
        story.players[MIXED].battles = [*others, *first_day]
        story.players[STEADY].battles = [
            *others,
            Battle(day(2) + timedelta(minutes=4, seconds=30), 40, True, army=BOTH_BOOTS),
        ]
        story.reset(day_27, dict.fromkeys(story.players, (5400, PREVIOUS_SEASON)))
        story.reset(day_28, dict.fromkeys(story.players, (5240, PREVIOUS_SEASON)))
        now = [day_28 + timedelta(hours=7)]
        api = ApiDatabase(as_api_role(info))
        client = _client(api, now)

        def both(tag: str) -> tuple:
            answer = _armies(client, tag, "setups?days=7")
            seasons = _armies(client, tag, "seasons")["this_season"]
            return answer["days"], _own(answer), seasons["covered_days"]

        try:
            story.count_armies(now[-1])
            last_season = {tag: both(tag) for tag in story.players}
            for number, defended_to in ((1, 5000), (2, 4760)):
                story.reset(day(number), {
                    MOVER: (5000, SEASON), MIXED: (5000, SEASON),
                    STEADY: (defended_to, SEASON),
                })
            now.append(day(2) + timedelta(hours=7))
            day_2 = {tag: both(tag) for tag in story.players}
            only_defended = _armies(client, STEADY, "setups?days=7")["setups"]
            story.reads(day(2) + timedelta(minutes=10), {MOVER: 5000})
            story.run_worker()
            repeated = both(MOVER)
            story.players[MOVER].battles = [
                *others, replace(first_day[0], army=BOTH_WRECKER), *first_day[1:]]
            story.players[MIXED].battles[-1] = replace(first_day[-1], army="")
            story.reads(day(2) + timedelta(minutes=20), {MOVER: 5000, MIXED: 5000, STEADY: 4800})
            story.run_worker()
            waiting = {tag: both(tag) for tag in story.players}
            story.wait(timedelta(hours=6))
            rebuilt = {tag: both(tag) for tag in story.players}
            unfinished = story.unfinished_jobs()
        finally:
            api.close()

    assert unfinished == []
    assert last_season == dict.fromkeys((MOVER, MIXED, STEADY), (
        7, ([day_27], ((2, 2, 0, 0), [(GOLEMS, WAGON, 2, None)])), [day_27.isoformat()]))

    def covered(counts: tuple, *rows: tuple) -> tuple:
        return 1, ([day(1)], (counts, list(rows))), [day(1).isoformat()]

    six = covered((6, 6, 0, 0), (GOLEMS, WAGON, 6, None))
    assert day_2 == {MOVER: six, MIXED: six, STEADY: covered((0, 0, 0, 0))}
    nothing = {"rows": [], "left_out": {"groups": 0, "attacks": 0}}
    assert only_defended == {
        "attacks": 0, "readable_attacks": 0, "disagreements": 0,
        "castle_not_listed": 0, "siege_not_listed": 0,
        "setups": nothing, "castles": nothing, "sieges": nothing,
    }
    assert repeated == six
    assert waiting == dict.fromkeys((MOVER, MIXED, STEADY), (1, ([], None), []))
    assert rebuilt == {
        MOVER: covered((6, 6, 0, 0), (GOLEMS, WAGON, 5, None), (GOLEMS, WRECKER, 1, None)),
        MIXED: covered((6, 5, 0, 0), (GOLEMS, WAGON, 5, None)),
        STEADY: covered((1, 1, 0, 0), (GOLEMS, WAGON, 1, None)),
    }
