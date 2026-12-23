"""End-to-end: the Legends-wide average day and Field meta movers, from saved
profiles and battle logs, through the real worker, to the private API.

Intent (issue #737): the Shield card sets a player's own Season averages and
a shielded day worth 0 beside what an average player's day comes to, and
Field meta movers shows which armies gained or lost use between two equal
runs of finished days, without a change when either run has nothing to
compare. Both count only what the worker's newest results still say. No page
may wait for either, and neither shows before the dashboard is on.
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
    THROWER,
    Battle,
    _story,
    attacks,
    day,
    defenses,
)

from clashlens import api_dashboard_legends as legends
from clashlens import army_types
from clashlens.api import create_app
from clashlens.api_db import ApiDatabase

HYDRA = "u8x8-6x65"
NEW_UNIT = THROWER + "-1x9999"
SWITCHER, SHIELDED, UNNAMED = "#2PP", "#8PP", "#9PP"


def _share(row: dict) -> tuple:
    before = row["before"]
    return (
        row["name"], row["attacks"], row["three_stars"], pytest.approx(row["share"]),
        None if before is None
        else (before["attacks"], before["three_stars"], pytest.approx(before["share"])),
        None if row["change"] is None else pytest.approx(row["change"]),
    )


def _names(rows: list[dict]) -> list[tuple]:
    return [(row["name"], row["attacks"], row["change"]) for row in rows]


def test_average_day_and_field_movers_from_saved_battles_to_the_api(
    database_url: str, archive_server, monkeypatch
) -> None:
    """Days 1 to 6 of a Season. SWITCHER gains 320 and loses 240 each day and
    moves from Thrower to Hydra after Day 3; the logs read by Day 6's Reset
    miss its last Hydra attack, so that day shows 280. SHIELDED gains 292 with
    Thrower and loses 240, then sits Day 6 out under a shield. UNNAMED, whose
    army no rule names, gains 200 and loses 160; on Day 6 it gains 320 and
    loses 140, and its empty defense slot loses 20 more at the Reset, after
    its reading there: that 20 is in net only. The Day 1 board is first built
    before the league record decides the players' week Legend I, so they join
    at its hourly rebuild.

    The clock goes to half an hour after Day 6 ended, when its results are
    under an hour old and its armies uncounted, then to that noon, with both
    in. SWITCHER's missing attack is saved and counted while that noon's
    movers are read. It contradicts the readings, so the day is Complete no
    more: the average drops it, once a read the database refuses is tried
    again. Last comes the next Season."""
    with domain_database(database_url) as info:
        story = _story(info, archive_server, monkeypatch, SWITCHER, SHIELDED, UNNAMED)
        for number in range(1, 7):
            start = day(number)
            later = start + timedelta(hours=8)
            story.players[SWITCHER].battles += (
                attacks(later, *[40] * (8 if number < 6 else 7),
                        army=THROWER if number < 4 else HYDRA)
                + defenses(start, *[30] * 8)
            )
            if number < 6:
                story.players[SHIELDED].battles += (
                    attacks(later, *[40] * 6, 26, 26, army=THROWER)
                    + defenses(start, *[30] * 8)
                )
                story.players[UNNAMED].battles += (
                    attacks(later, *[40] * 5) + defenses(start, *[20] * 8)
                )
        story.players[UNNAMED].battles += (
            attacks(day(6) + timedelta(hours=8), *[40] * 8)
            + defenses(day(6), *[20] * 7)
        )
        for number in range(1, 7):
            story.reset(day(number), {
                SWITCHER: (5000 + 80 * (number - 1), SEASON),
                SHIELDED: (5000 + 52 * (number - 1), SEASON),
                UNNAMED: (5000 + 40 * (number - 1), SEASON),
            })
            if number == 2:
                story.wait(timedelta(hours=1))
        story.wait(timedelta(hours=1))
        story.count_armies(day(6) + timedelta(hours=7))
        story.reset(day(7), {
            SWITCHER: (5440, SEASON), SHIELDED: (5260, SEASON), UNNAMED: (5380, SEASON),
        })
        story.read(UNNAMED, day(7) + timedelta(minutes=15), 5360)
        story.read(UNNAMED, day(7) + timedelta(minutes=20))
        story.wait(timedelta(hours=1))
        assert {
            tag: story.saved_day(tag, day(6))["state"] for tag in story.players
        } == dict.fromkeys(story.players, "Complete")

        api = ApiDatabase(as_api_role(info))
        held, ticks = [], [0.0]
        average = legends.SharedRead(
            "average", legends.AverageDays().read, start=held.append, clock=lambda: ticks[0]
        )
        field = legends.SharedRead(
            "field", legends.FieldDays().read, start=held.append, clock=lambda: ticks[0]
        )

        def average_day(now: datetime, database: ApiDatabase = api) -> tuple:
            answer = legends.average_day_payload(average, database, now)
            return answer["ready"], answer["average_day"]

        def movers(days: int, now: datetime) -> tuple:
            answer = legends.field_movers_payload(field, api, days, now)
            return answer["ready"], answer["movers"]

        try:
            early = day(7) + timedelta(minutes=30)
            for _request in range(2):
                assert average_day(early) == (False, None)
                assert movers(3, early) == movers(7, early) == (False, None)
            assert len(held) == 2
            while held:
                held.pop()()
            ready, five_days = average_day(early)
            assert ready
            assert five_days == {
                "days": [1, 2, 3, 4, 5], "player_days": 15,
                "offense": pytest.approx((1600 + 1460 + 1000) / 15),
                "defense": pytest.approx(-(1200 + 1200 + 800) / 15),
                "net": pytest.approx((400 + 260 + 200) / 15),
            }
            ready, up_to_day_5 = movers(3, early)
            assert ready
            assert up_to_day_5["now"]["days"] == [3, 4, 5]
            assert up_to_day_5["before"] is None

            noon = day(7) + timedelta(hours=7)
            story.count_armies(noon)
            ticks[0] += legends.REFRESH_SECONDS
            assert average_day(noon) == (True, five_days)
            held.pop()()
            _ready, six_days = average_day(noon)
            assert six_days == {
                "days": [1, 2, 3, 4, 5, 6], "player_days": 17,
                "offense": pytest.approx((1880 + 1460 + 1320) / 17),
                "defense": pytest.approx(-(1440 + 1200 + 940) / 17),
                "net": pytest.approx((440 + 260 + 360) / 17),
            }

            read_type_rows = army_types.read_type_rows

            def corrected_meanwhile(connection, **query):
                monkeypatch.setattr(army_types, "read_type_rows", read_type_rows)
                story.players[SWITCHER].battles.append(
                    Battle(day(6) + timedelta(hours=20), 40, True, army=HYDRA)
                )
                story.read(SWITCHER, noon + timedelta(minutes=10))
                story.wait(timedelta(hours=1))
                story.count_armies(noon)
                return read_type_rows(connection, **query)

            monkeypatch.setattr(army_types, "read_type_rows", corrected_meanwhile)
            assert movers(3, noon) == (True, up_to_day_5)
            held.pop()()
            assert army_types.read_type_rows is read_type_rows
            assert story.saved_day(SWITCHER, day(6))["state"] != "Complete"

            def expected(hydras: int) -> dict[str, list]:
                """Days 4 to 6 beside Days 1 to 3, with this many Hydras."""
                now = 16 + hydras + 18
                thrower = (16, 12, 16 / now, (48, 42, 48 / 63), 16 / now - 48 / 63)
                hydra = (hydras, hydras, hydras / now, (0, 0, 0), hydras / now)
                other = (18, 18, 18 / now, (15, 15, 15 / 63), 18 / now - 15 / 63)
                return {
                    "armies": [("Thrower", *thrower), ("Hydra", *hydra)],
                    "other": [("Other", *other)],
                    "troops": [
                        ("Thrower", *thrower), ("Healer", *thrower),
                        ("Dragon Rider", *hydra), ("Dragon", *hydra),
                        ("Barbarian", *other), ("Archer", *other),
                    ],
                }

            def shares(answer: dict) -> dict[str, list]:
                return {
                    "armies": [_share(row) for row in answer["armies"]],
                    "other": [_share(answer["other"])],
                    "troops": [_share(row) for row in answer["troops"]],
                }

            _ready, three = movers(3, noon)
            assert three["now"] == {
                "days": [4, 5, 6], "attacks": 57, "readable_attacks": 57
            }
            assert three["before"] == {
                "days": [1, 2, 3], "attacks": 63, "readable_attacks": 63
            }
            assert three["unreadable"] is None
            assert shares(three) == expected(hydras=23)

            _ready, seven = movers(7, noon)
            assert seven["now"] == {
                "days": [1, 2, 3, 4, 5, 6], "attacks": 120, "readable_attacks": 120
            }
            assert seven["before"] is None
            assert _names(seven["armies"]) == [("Thrower", 64, None), ("Hydra", 23, None)]

            closed = ApiDatabase(as_api_role(info))
            closed.close()
            ticks[0] += legends.REFRESH_SECONDS
            later = noon + timedelta(hours=2)
            assert average_day(later, closed) == (True, six_days)
            held.pop()()
            assert average_day(later) == (True, six_days)
            assert held == []
            ticks[0] += legends.REFRESH_SECONDS
            assert average_day(later) == (True, six_days)
            assert movers(3, later) == (True, three)
            while held:
                held.pop()()
            _ready, corrected = average_day(later)
            assert corrected == {
                "days": [1, 2, 3, 4, 5, 6], "player_days": 16,
                "offense": pytest.approx((1600 + 1460 + 1320) / 16),
                "defense": pytest.approx(-(1200 + 1200 + 940) / 16),
                "net": pytest.approx((400 + 260 + 360) / 16),
            }
            _ready, recounted = movers(3, later)
            assert recounted["now"]["attacks"] == 58
            assert shares(recounted) == expected(hydras=24)

            next_season = SEASON + timedelta(days=28, hours=1)
            assert average_day(next_season) == (False, None)
            held.pop()()
            assert average_day(next_season) == (True, None)

            on, off = (
                TestClient(create_app(
                    api, keys={("typescript-website", "current"): KEY},
                    clock=lambda: SIGNED_AT, now=lambda: noon, dashboard_enabled=enabled,
                ))
                for enabled in (True, False)
            )

            def served(client: TestClient, target: str) -> tuple:
                response = client.get(target, headers=_signed_headers(target))
                return response.status_code, response.json()

            targets = ("/v1/dashboard/average-day", "/v1/dashboard/field-movers?days=3")
            for target in targets:
                assert served(on, target)[0] == 200
                assert served(off, target) == (404, {"error": "dashboard_disabled"})
            for thread in threading.enumerate():
                if thread.name == "clashlens-shared-copy":
                    thread.join(30)
            answers = [served(on, target)[1] for target in targets]
            assert [answer["ready"] for answer in answers] == [True, True]
            assert answers[0]["average_day"] == corrected
            assert answers[1]["movers"] == recounted
            assert (answers[1]["population"], answers[1]["membership"]) == (
                "top-10000", "each-day"
            )
            assert served(on, "/v1/dashboard/field-movers?days=5")[0] == 422
        finally:
            api.close()


def test_field_movers_show_no_change_beside_days_without_armies_to_compare(
    database_url: str, archive_server, monkeypatch
) -> None:
    """One player's Days 1 to 15, 8 defenses of 20 each, in runs of 3: 5
    attacks a day whose reports show no army, 8 a day with Thrower, 8 with a
    unit this code does not know added to it, 8 with Thrower again, then none.
    An unknown unit leaves an army without a type but keeps its troops, so
    beside that run Thrower the type would seem to come from nothing or to be
    gone, while the troops still compare. Beside a run with no army to read,
    nothing does, though all its days are counted: Day 1 at its board's hourly
    rebuild, once the league record has decided the player's week."""
    with domain_database(database_url) as info:
        story = _story(info, archive_server, monkeypatch, SWITCHER)
        api = ApiDatabase(as_api_role(info))
        field, trophies, answers = legends.FieldDays(), 5000, {}
        runs = [(5, ""), (8, THROWER), (8, NEW_UNIT), (8, THROWER), (0, None)]
        try:
            for number in range(1, 17):
                story.reset(day(number), {SWITCHER: (trophies, SEASON)})
                if number in (2, 7, 10, 13, 16):
                    story.wait(timedelta(hours=1))
                if number in (7, 10, 13, 16):
                    noon = day(number) + timedelta(hours=7)
                    story.count_armies(noon)
                    answers[number - 1] = field.read(api, noon)
                if number < 16:
                    count, army = runs[(number - 1) // 3]
                    story.players[SWITCHER].battles += (
                        attacks(day(number), *[40] * count, army=army)
                        + defenses(day(number), *[20] * 8)
                    )
                    trophies += 40 * count - 160
        finally:
            api.close()

    assert answers[6]["7"]["now"] == {
        "days": [1, 2, 3, 4, 5, 6], "attacks": 39, "readable_attacks": 24
    }
    answers = {last: answer["3"] for last, answer in answers.items()}

    def window(first: int, attacked: int) -> dict:
        return {"days": [first, first + 1, first + 2],
                "attacks": attacked, "readable_attacks": attacked}

    unknown = "Unknown troop or siege #9999"
    assert {last: (answer["now"], answer["before"]) for last, answer in answers.items()} == {
        6: (window(4, 24), None),
        9: (window(7, 24), window(4, 24)),
        12: (window(10, 24), window(7, 24)),
        15: (window(13, 0), None),
    }
    assert {last: _names(answer["armies"]) for last, answer in answers.items()} == {
        6: [("Thrower", 24, None)], 9: [], 12: [("Thrower", 24, None)], 15: [],
    }
    assert _names([answers[9]["unreadable"]]) == [("Unreadable", 24, None)]
    assert answers[12]["unreadable"] is None
    assert {last: _names(answer["troops"]) for last, answer in answers.items()} == {
        6: [("Thrower", 24, None), ("Healer", 24, None)],
        9: [(unknown, 24, 1.0), ("Thrower", 24, 0.0), ("Healer", 24, 0.0)],
        12: [(unknown, 0, -1.0), ("Thrower", 24, 0.0), ("Healer", 24, 0.0)],
        15: [],
    }
