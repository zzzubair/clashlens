"""End-to-end: the Legends-wide average day and Field meta movers, from saved
profiles and battle logs, through the real worker, to the private API.

Intent (issue #737): the Shield card sets a player's own Season averages and
a shielded day worth 0 beside what an average player's day comes to, and
Field meta movers shows which armies gained or lost use between two equal
runs of finished days, as one dated window when there is no earlier one. No
page may wait for either, and neither shows before the dashboard is on.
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
    _story,
    attacks,
    day,
    defenses,
)

from clashlens import api_dashboard_legends as legends
from clashlens.api import create_app
from clashlens.api_db import ApiDatabase

HYDRA = "u8x8-6x65"
# Moves from Thrower to Hydra after Day 3; stays on Thrower and takes a
# shield on Day 6; attacks with an army no rule names.
SWITCHER, SHIELDED, UNNAMED = "#2PP", "#8PP", "#9PP"


def _share(row: dict) -> tuple:
    before = row["before"]
    return (
        row["name"], row["attacks"], row["three_stars"], pytest.approx(row["share"]),
        None if before is None
        else (before["attacks"], before["three_stars"], pytest.approx(before["share"])),
        None if row["change"] is None else pytest.approx(row["change"]),
    )


def test_average_day_and_field_movers_from_saved_battles_to_the_api(
    database_url: str, archive_server, monkeypatch, capsys
) -> None:
    with domain_database(database_url) as info:
        story = _story(info, archive_server, monkeypatch, SWITCHER, SHIELDED, UNNAMED)
        for number in range(1, 7):
            start = day(number)
            later = start + timedelta(hours=8)
            # +320 and -240 a day.
            story.players[SWITCHER].battles += (
                attacks(later, *[40] * 8, army=THROWER if number < 4 else HYDRA)
                + defenses(start, *[30] * 8)
            )
            if number < 6:
                # 6 three-star and 2 two-star attacks: +292 and -240 a day.
                story.players[SHIELDED].battles += (
                    attacks(later, *[40] * 6, 26, 26, army=THROWER)
                    + defenses(start, *[30] * 8)
                )
                # +200 and -160 a day.
                story.players[UNNAMED].battles += (
                    attacks(later, *[40] * 5) + defenses(start, *[20] * 8)
                )
        # Day 6: +320 and -140, and the empty defense slot loses 20 more at
        # the Reset, after its reading there.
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
        story.wait(timedelta(hours=1))
        story.count_armies(day(6) + timedelta(hours=7))
        story.reset(day(7), {
            SWITCHER: (5480, SEASON), SHIELDED: (5260, SEASON), UNNAMED: (5380, SEASON),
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
            "average", legends.AverageDays().read, run=held.append, clock=lambda: ticks[0]
        )
        field = legends.SharedRead(
            "field", legends.FieldDays().read, run=held.append, clock=lambda: ticks[0]
        )

        def average_day(now: datetime, database: ApiDatabase = api) -> tuple:
            answer = legends.average_day_payload(average, database, now)
            return answer["ready"], answer["average_day"]

        def movers(days: int, now: datetime) -> tuple:
            answer = legends.field_movers_payload(field, api, days, now)
            return answer["ready"], answer["movers"]

        try:
            # Half an hour after the Reset. The first requests answer at once
            # and start one read of each kind between them.
            early = day(7) + timedelta(minutes=30)
            for _request in range(2):
                assert average_day(early) == (False, None)
                assert movers(3, early) == movers(7, early) == (False, None)
            assert len(held) == 2
            while held:
                held.pop()()
            # Day 6 ended under an hour ago and its armies are not counted yet.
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
            # The last numbers stay up while the next read runs.
            assert average_day(noon) == (True, five_days)
            assert movers(3, noon) == (True, up_to_day_5)
            while held:
                held.pop()()
            # The shielded Day 6 is no one's average; the empty slot's 20 is
            # in net only.
            _ready, six_days = average_day(noon)
            assert six_days == {
                "days": [1, 2, 3, 4, 5, 6], "player_days": 17,
                "offense": pytest.approx((1920 + 1460 + 1320) / 17),
                "defense": pytest.approx(-(1440 + 1200 + 940) / 17),
                "net": pytest.approx((480 + 260 + 360) / 17),
            }

            _ready, three = movers(3, noon)
            assert three["now"] == {
                "days": [4, 5, 6], "attacks": 58, "readable_attacks": 58
            }
            assert three["before"] == {
                "days": [1, 2, 3], "attacks": 63, "readable_attacks": 63
            }
            thrower = (16, 12, 16 / 58, (48, 42, 48 / 63), 16 / 58 - 48 / 63)
            hydra = (24, 24, 24 / 58, (0, 0, 0), 24 / 58)
            other = (18, 18, 18 / 58, (15, 15, 15 / 63), 18 / 58 - 15 / 63)
            assert [_share(row) for row in three["armies"]] == [
                ("Thrower", *thrower), ("Hydra", *hydra),
            ]
            assert _share(three["other"]) == ("Other", *other)
            assert three["unreadable"] is None
            assert [_share(row) for row in three["troops"]] == [
                ("Thrower", *thrower), ("Healer", *thrower),
                ("Dragon Rider", *hydra), ("Dragon", *hydra),
                ("Barbarian", *other), ("Archer", *other),
            ]

            # Six finished days are no full 7, and the Season before never
            # fills in: one window, most used first.
            _ready, seven = movers(7, noon)
            assert seven["now"] == {
                "days": [1, 2, 3, 4, 5, 6], "attacks": 121, "readable_attacks": 121
            }
            assert seven["before"] is None
            assert [_share(row) for row in seven["armies"]] == [
                ("Thrower", 64, 54, 64 / 121, None, None),
                ("Hydra", 24, 24, 24 / 121, None, None),
            ]

            # A read the database refuses keeps the last numbers.
            closed = ApiDatabase(as_api_role(info))
            closed.close()
            ticks[0] += legends.REFRESH_SECONDS
            assert average_day(noon + timedelta(hours=2), closed) == (True, six_days)
            held.pop()()
            assert '"status": "failed"' in capsys.readouterr().out
            assert average_day(noon + timedelta(hours=2)) == (True, six_days)
            assert held == []

            # A new Season starts with neither.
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
                if thread.name == "dashboard-legends":
                    thread.join(30)
            answers = [served(on, target)[1] for target in targets]
            assert [answer["ready"] for answer in answers] == [True, True]
            assert answers[0]["average_day"] == six_days
            assert answers[1]["movers"] == three
            assert (answers[1]["population"], answers[1]["membership"]) == (
                "top-10000", "each-day"
            )
            assert served(on, "/v1/dashboard/field-movers?days=5")[0] == 422
        finally:
            api.close()
