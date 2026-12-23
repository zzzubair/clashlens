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

import threading
from datetime import datetime, timedelta

import pytest
from api_security_support import KEY, _signed_headers
from api_security_support import NOW as SIGNED_AT
from domain_test_support import as_api_role, domain_database
from fastapi.testclient import TestClient
from reset_scenarios_postgres_support import (
    SEASON,
    Battle,
    _ranked,
    _story,
    attacks,
    day,
    defenses,
)

from clashlens import api_dashboard_setups as setups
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


def test_pairs_and_setups_from_saved_battles_to_the_api(
    database_url: str, archive_server, monkeypatch
) -> None:
    """Days 1 to 6 of a Season. MOVER attacks 8 times a day, 7 on Day 6, one
    of them a two-star of 80%, and swaps the Barbarian King's Giant Gauntlet
    for a Rage Vial after Day 3; its siege machine then comes in the castle,
    which is the same setup. STEADY attacks 6 times a day and sits Day 6 out.
    MIXED attacks 5 times a day: without castle troops, on Day 5 with one
    piece of equipment and a castle troop this code does not know, on Day 6
    without a siege machine and once without an army code.

    MOVER's last attack of Day 6 ends 30 seconds after the Reset reads its
    battle log and shows at 05:21, so Day 6 is saved again: its own setups
    leave the day out until its army records hold the attack, up to 6 hours
    later. The Day 1 board gains the players at its hourly rebuild.

    The field is read two players at a time, so its totals span two reads."""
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
                    attacks(later, *[40] * 6, army=BOTH_BOOTS)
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
        for number in range(1, 8):
            story.reset(day(number), {
                MOVER: (5000 + 66 * (number - 1) if number < 7 else 5356, SEASON),
                STEADY: (5000, SEASON),
                MIXED: (5000 + 40 * (number - 1), SEASON),
            })
            if number in (2, 7):
                story.wait(timedelta(hours=1))
        now = [day(7) + timedelta(hours=7)]
        api = ApiDatabase(as_api_role(info))
        field = setups.SetupDays()
        on, off = (
            TestClient(create_app(
                api, keys={("typescript-website", "current"): KEY},
                clock=lambda: SIGNED_AT, now=lambda: now[-1], dashboard_enabled=enabled,
            ))
            for enabled in (True, False)
        )

        def served(client: TestClient, target: str) -> tuple:
            response = client.get(target, headers=_signed_headers(target))
            return response.status_code, response.json()

        def own(tag: str, days: int | str = 3) -> dict:
            status, answer = served(on, f"/v1/players/{tag.replace('#', '%23')}/armies"
                                        f"/setups?days={days}")
            assert status == 200, answer
            return answer

        try:
            assert field.read(api, now[-1]) == {
                size: {"pairs": None, "setups": None} for size in ("3", "7")
            }
            story.count_armies(now[-1])
            first = field.read(api, now[-1])
            own_first = {tag: own(tag) for tag in story.players}
            own_season = own(MOVER, "season")

            story.reads(day(7) + timedelta(minutes=20), {MOVER: 5396})
            story.run_worker()
            own_waiting = own(MOVER)
            story.wait(timedelta(hours=6))
            story.count_armies(now[-1])
            board = _ranked(story.served_board(day(7)))
            unfinished = story.unfinished_jobs()
            corrected = field.read(api, now[-1])
            own_corrected = own(MOVER)

            targets = [f"/v1/dashboard/armies/{part}?days=3" for part in ("pairs", "setups")]
            for target in (*targets, "/v1/players/%232PP/armies/setups?days=3"):
                assert served(off, target) == (404, {"error": "dashboard_disabled"})
            assert [served(on, target)[1]["ready"] for target in targets] == [False, False]
            for thread in threading.enumerate():
                if thread.name == "clashlens-shared-copy":
                    thread.join(30)
            answers = [served(on, target)[1] for target in targets]
            refused = [served(on, target)[0] for target in (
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

    watch = first["3"]["pairs"]
    assert watch["now"] == {"days": [4, 5, 6], "readable_attacks": 49}
    assert watch["before"] == {"days": [1, 2, 3], "readable_attacks": 57}
    assert _use(watch) == {
        TOMES: ((35, 35 / 49, 1.0), (42, 42 / 57, 1.0),
                pytest.approx(35 / 49 - 42 / 57), 0.0),
        KING_VIAL: ((23, 23 / 49, 23 / 49), (0, 0.0, 0.0),
                    pytest.approx(23 / 49), pytest.approx(23 / 49)),
        KING_BOOTS: ((21, 21 / 49, 21 / 49), (57, 1.0, 1.0),
                     pytest.approx(21 / 49 - 1), pytest.approx(21 / 49 - 1)),
    }
    assert list(_pairs(watch)) == [TOMES, KING_VIAL, KING_BOOTS]
    assert _pairs(watch) == {
        TOMES: (2, [0, 0, 3, 32], (102 / 35, 3440 / 35)),
        KING_VIAL: (1, [0, 0, 3, 20], None),
        KING_BOOTS: (2, [0, 0, 0, 21], None),
    }
    assert [(hero["name"], hero["attacks"], hero["without_pair"])
            for hero in watch["heroes"]] == [("Barbarian King", 49, 5), ("Grand Warden", 35, 0)]

    longest = first["7"]["pairs"]
    assert longest["now"] == {"days": [1, 2, 3, 4, 5, 6], "readable_attacks": 106}
    assert longest["before"] is None
    assert [(row["attacks"], row["players"], row["before"], row["change"], row["hero_change"])
            for row in longest["rows"]] == [
        (78, 3, None, None, None), (77, 2, None, None, None), (23, 1, None, None, None)]

    carried = first["3"]["setups"]
    assert (carried["days"], _counts(carried)) == ([4, 5, 6], (50, 49, 5, 4))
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
    assert _own(own_waiting) == (
        late_days[:2], ((16, 16, 0, 0), [(GOLEMS, WAGON, 16, None)]))
    assert _own(own_corrected) == (
        late_days, ((24, 24, 0, 0), [(GOLEMS, WAGON, 24, None)]))
    assert _own(next_season) == ([], None)
    assert next_field["3"] == {"pairs": None, "setups": None}

    assert _pairs(corrected["3"]["pairs"])[KING_VIAL] == (1, [0, 0, 3, 21], None)
    assert _groups(corrected["3"]["setups"]["setups"])[0] == (
        GOLEMS, WAGON, 36, (105 / 36, 3540 / 36))
    assert [answer["ready"] for answer in answers] == [True, True]
    assert answers[0]["pairs"] == corrected["3"]["pairs"]
    assert answers[1]["setups"] == corrected["3"]["setups"]
    assert (answers[0]["population"], answers[0]["membership"]) == ("top-10000", "each-day")
    assert refused == [422, 422, 404]
    assert [row["castle"][0]["name"] for row in shortened["rows"]] == [UNKNOWN[0][0]]
    assert shortened["left_out"] == {"groups": 1, "attacks": 4}
