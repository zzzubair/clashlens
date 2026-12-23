"""End-to-end: the Training review queue's data, from saved battle logs,
through the real worker and the published Daily boards, to the private API.

Intent (the parked Dashboard cards, idea F16 of the October 2026 research): a
player asks which finished attacks to look at again, and gets them by plain
filters. Today's attacks stay out, a day with something missing says so, and
a corrected day shows its corrected attacks.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import psycopg
from api_security_support import KEY, _signed_headers
from api_security_support import NOW as SIGNED_AT
from domain_test_support import as_api_role, domain_database
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb
from reset_scenarios_postgres_support import (
    SEASON,
    THROWER,
    Battle,
    _ranked,
    _story,
    attacks,
    day,
    defenses,
)

from clashlens.api import create_app
from clashlens.api_db import ApiDatabase

ME, NEW, UNREAD = "#2PP", "#8PP", "#9QQ"
HYDRA = "u8x8-6x65"
FIREBALL_THROWER = THROWER + "h2e22"
THROWER_TYPE, HYDRA_TYPE = 3, 4


def _picked(answer: dict) -> dict[str, list[tuple[int, int]] | None]:
    """Each list's attacks as (Legend day, trophies), in its order."""
    known = {
        attack["battle_id"]: (attack["day"], attack["trophy_change"])
        for attack in answer["attacks"]
    }
    return {
        name: None if battle_ids is None else [known[each] for each in battle_ids]
        for name, battle_ids in answer["lists"].items()
    }


def _days(answer: dict) -> list[tuple[int, str, int]]:
    return [(each["day"], each["state"], each["attacks"]) for each in answer["days"]]


def _armies(answer: dict) -> list[tuple[str, int, int]]:
    return [(row["name"], row["attacks"], row["misses"]) for row in answer["armies"]]


def _rename_battle(info: str, start: datetime, trophies: int, battle_id: str) -> None:
    """Give one of ME's saved attacks a text id, as the player page accepts."""
    with psycopg.connect(info) as connection:
        log_id, battles = connection.execute(
            "SELECT daily.id, daily.battles FROM api_player_daily_logs AS daily"
            " JOIN players AS player ON player.id = daily.player_id"
            " WHERE player.normalized_tag = %s AND daily.ranked_day_start = %s"
            " ORDER BY daily.version DESC LIMIT 1", (ME, start),
        ).fetchone()
        next(
            battle for battle in battles
            if (battle["lens"], battle["trophy_change"]) == ("offense", trophies)
        )["battle_id"] = battle_id
        connection.execute(
            "UPDATE api_player_daily_logs SET battles = %s WHERE id = %s",
            (Jsonb(battles), log_id),
        )


def test_review_queue_from_saved_battles_to_the_api(
    database_url: str, archive_server, monkeypatch
) -> None:
    """ME attacks 8 times on Day 1 with three armies, 7 times on Day 2, not at
    all on Day 3 under a shield, and wins 8 triples on Day 4. A 0-star attack
    on Day 5 is today's. ME's eighth attack of Day 2, a 2-star with 98%, is in
    no log until Day 5; a multiplayer battle holds its row, so every battle
    after it keeps its opponent. NEW is first read at Day 4's Reset, and that
    battle log is shorter than 50 rows, the whole log, which proves NEW's Days
    2 and 3 had no battle. UNREAD is known but was never read."""
    with domain_database(database_url) as info:
        story = _story(info, archive_server, monkeypatch, ME, NEW)
        unseen = Battle(day(2) + timedelta(hours=20), 0, True, legend=False)
        story.players[ME].battles = [
            *attacks(day(1), 40, 40, 32, 31, army=THROWER),
            *attacks(day(1) + timedelta(hours=4), 11, 30, 4),
            *attacks(day(1) + timedelta(hours=7), 29, army=HYDRA),
            *defenses(day(1), *[20] * 8),
            *attacks(day(2), *[40] * 5, army=HYDRA),
            *attacks(day(2) + timedelta(hours=5), 31, 15, army=FIREBALL_THROWER),
            *defenses(day(2), *[20] * 8),
            unseen,
            *attacks(day(4), *[40] * 8, army=THROWER),
            *defenses(day(4), *[20] * 8),
        ]
        story.players[NEW].battles = attacks(day(4), 5) + defenses(day(4), *[20] * 8)
        for number, trophies in ((1, 5000), (2, 5057), (3, 5143)):
            story.reset(day(number), {ME: (trophies, SEASON)})
        story.reset(day(4), {ME: (5143, SEASON), NEW: (5000, SEASON)})
        story.reset(day(5), {ME: (5303, SEASON), NEW: (4845, SEASON)})
        story.wait(timedelta(hours=1))
        story.players[ME].battles.append(Battle(day(5) + timedelta(hours=1), 0, True))
        story.read(ME, day(5) + timedelta(hours=2))
        story.run_worker()
        assert _ranked(story.served_board(day(5)))[ME] == 5303

        api = ApiDatabase(as_api_role(info))
        clients = {
            enabled: TestClient(create_app(
                api, keys={("typescript-website", "current"): KEY},
                clock=lambda: SIGNED_AT, now=lambda: day(5) + timedelta(hours=7),
                dashboard_enabled=enabled,
            ))
            for enabled in (True, False)
        }

        def served(query: str, tag: str = ME, *, enabled: bool = True) -> tuple[int, dict]:
            target = f"/v1/players/{tag.replace('#', '%23')}/attacks/review?{query}"
            response = clients[enabled].get(target, headers=_signed_headers(target))
            return response.status_code, response.json()

        try:
            _status, week = served(f"days=7&army={THROWER_TYPE}")
            assert _days(week) == [
                (1, "complete", 8), (2, "complete", 7),
                (3, "complete", 0), (4, "complete", 8),
            ]
            assert _picked(week) == {
                "close": [(1, 32), (2, 31), (1, 31)],
                "low": [(1, 4), (1, 11), (2, 15)],
                "army": [(2, 15), (2, 31), (1, 31), (1, 32)],
            }
            listed = [(each["day"], each["trophy_change"]) for each in week["attacks"]]
            assert listed == [(2, 15), (2, 31), (1, 4), (1, 11), (1, 31), (1, 32)]
            assert week["army"] == {"type_id": THROWER_TYPE, "name": "Thrower"}
            newest = week["attacks"][0]
            assert (newest["stars"], newest["destruction_percentage"]) == (1, 91)
            assert newest["army_share_code"] == FIREBALL_THROWER
            assert newest["army"] == {
                "type_id": THROWER_TYPE, "name": "Thrower", "variant": "Fireball Thrower",
            }
            assert _armies(week) == [("Thrower", 14, 4), ("Hydra", 6, 1), ("Other", 3, 3)]
            assert week["attacks_without_army"] == 0

            _status, hydra = served(f"days=7&army={HYDRA_TYPE}")
            assert _picked(hydra) == {
                "close": [(1, 32), (2, 31), (1, 31)],
                "low": [(1, 4), (1, 11), (2, 15)],
                "army": [(1, 29)],
            }

            _status, three_days = served("days=3")
            assert [each["day"] for each in three_days["days"]] == [2, 3, 4]
            assert _picked(three_days) == {
                "close": [(2, 31)], "low": [(2, 15)], "army": None,
            }

            _status, new = served("days=3", NEW)
            assert _days(new) == [(2, "complete", 0), (3, "complete", 0), (4, "complete", 1)]
            assert _picked(new)["low"] == [(4, 5)]

            with psycopg.connect(info) as connection:
                connection.execute(
                    "INSERT INTO players (normalized_tag) VALUES (%s)", (UNREAD,)
                )
            _status, unread = served("days=3", UNREAD)
            assert _days(unread) == [(2, "missing", 0), (3, "missing", 0), (4, "missing", 0)]
            assert (unread["attacks"], unread["armies"]) == ([], [])

            battles = story.players[ME].battles
            battles[battles.index(unseen)] = Battle(unseen.at, 32, True, army=HYDRA)
            story.read(ME, day(5) + timedelta(hours=3))
            story.run_worker()
            _status, corrected = served(f"days=7&army={THROWER_TYPE}")
            assert _days(corrected) == [
                (1, "complete", 8), (2, "partial", 8),
                (3, "complete", 0), (4, "complete", 8),
            ]
            assert _picked(corrected) == {
                "close": [(2, 32), (1, 32), (2, 31), (1, 31)],
                "low": [(1, 4), (1, 11), (2, 15)],
                "army": [(2, 15), (2, 31), (1, 31), (1, 32)],
            }
            assert _armies(corrected) == [
                ("Thrower", 14, 4), ("Hydra", 7, 2), ("Other", 3, 3),
            ]

            with psycopg.connect(info) as connection:
                connection.execute(
                    "UPDATE army_package_types SET rules_version = 'older'"
                    " WHERE type_id = %s", (HYDRA_TYPE,),
                )
            _status, unlabelled = served(f"days=7&army={HYDRA_TYPE}")
            assert _picked(unlabelled) == {**_picked(corrected), "army": []}
            assert _armies(unlabelled) == [("Thrower", 14, 4), ("Other", 3, 3)]
            assert unlabelled["attacks_without_army"] == 7
            late = next(each for each in unlabelled["attacks"] if each["trophy_change"] == 32
                        and each["day"] == 2)
            assert (late["army"], late["army_share_code"]) == (None, HYDRA)

            _rename_battle(info, day(2), 15, "a2")
            _rename_battle(info, day(4), 40, "b4")
            _status, renamed = served(f"days=7&army={THROWER_TYPE}")
            assert _picked(renamed) == {
                **_picked(corrected), "army": [(2, 31), (1, 31), (1, 32)],
            }
            assert _armies(renamed) == [("Thrower", 12, 3), ("Other", 3, 3)]
            assert renamed["attacks_without_army"] == 9
            text_id = next(each for each in renamed["attacks"] if each["battle_id"] == "a2")
            assert (text_id["army"], text_id["army_share_code"]) == (None, FIREBALL_THROWER)

            assert served("days=7", enabled=False) == (404, {"error": "dashboard_disabled"})
            assert served("days=7", "#9PP") == (404, {"error": "player_not_found"})
            for refused in ("days=5", "days=7&army=1", "days=7&army=2", "days=7&army=999"):
                assert served(refused) == (422, {"error": "invalid_request"})
        finally:
            api.close()


def test_review_queue_is_empty_on_a_seasons_first_day(
    database_url: str, archive_server, monkeypatch
) -> None:
    """Day 1 has no finished day of its Season to look back on, though ME's
    attacks of the day before, the last Season's, are saved."""
    with domain_database(database_url) as info:
        story = _story(info, archive_server, monkeypatch, ME)
        last_day = SEASON - timedelta(days=1)
        story.players[ME].battles = attacks(last_day, 11) + defenses(last_day, *[20] * 8)
        story.reset(last_day, {ME: (5400, SEASON - timedelta(days=28))})
        story.reset(SEASON, {ME: (5251, SEASON - timedelta(days=28))})
        api = ApiDatabase(as_api_role(info))
        now: datetime = SEASON + timedelta(hours=7)
        target = "/v1/players/%232PP/attacks/review?days=3"
        try:
            with TestClient(create_app(
                api, keys={("typescript-website", "current"): KEY},
                clock=lambda: SIGNED_AT, now=lambda: now, dashboard_enabled=True,
            )) as client:
                answer = client.get(target, headers=_signed_headers(target)).json()
        finally:
            api.close()
    assert (answer["days"], answer["attacks"], answer["armies"]) == ([], [], [])
