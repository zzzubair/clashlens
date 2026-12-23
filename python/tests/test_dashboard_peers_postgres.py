"""End-to-end: a player beside their rank band, from saved profiles and
battle logs, through the real worker and the published Daily boards, to the
private API.

Intent (the parked Dashboard cards, idea F12 of the October 2026 research):
"is this result good for players at roughly my level?", asked of a group and
never of one named player. Both sides count the same finished Legend days,
only while their results are proven, and a group too small to stand for
anyone is not shown.
"""

from __future__ import annotations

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
    _tag,
    attacks,
    day,
    defenses,
)

from clashlens import api_dashboard_peers as peers
from clashlens.api import create_app
from clashlens.api_db import ApiDatabase

ME, UNSEEN = "#2PP", "#8PP"
TAGS = [f"#P{_tag(number)[1:]}" for number in range(1, 104)]
STRONG, MIDDLE, LAST = TAGS[:60], TAGS[60:99], TAGS[99:]
LATE = MIDDLE[-1]


def _side(
    battle_days: int, net: int, attacked: int, gained: int, triples: int,
    defended: int, lost: int, tripled_on: int,
) -> dict:
    return {
        "net": pytest.approx(net / battle_days),
        "per_attack": pytest.approx(gained / attacked),
        "tripled": pytest.approx(triples / attacked),
        "per_defense": pytest.approx(-lost / defended),
        "held": pytest.approx((defended - tripled_on) / defended),
        "battle_days": battle_days, "attacks": attacked, "defenses": defended,
    }


def _band(
    players: int, player_days: int, complete_days: int, side: dict, uncertain: int = 0
) -> dict:
    return {
        "first_place": 1, "last_place": 100, "players": players,
        "uncertain_places": uncertain, "player_days": player_days,
        "complete_days": complete_days, **side,
    }


def test_peers_from_saved_battles_to_the_api(
    database_url: str, archive_server, monkeypatch
) -> None:
    """104 players over Days 1 and 2 of a Season. Each day the 60 in STRONG
    gain 320 and lose 160, one defense a triple; the 39 in MIDDLE gain 240 and
    lose 200; the 4 in LAST gain 160 and lose 200, for places 101 to 104. ME
    gains 320 and loses 200 on Day 1, for place 61, then sits Day 2 out under a
    shield. LATE, of MIDDLE, has 7 attacks on Day 2 until the eighth shows up
    on Day 3 and contradicts the readings, so that day is Complete no more and
    the republished board marks LATE's place uncertain."""
    with domain_database(database_url) as info:
        story = _story(info, archive_server, monkeypatch, ME, UNSEEN, *TAGS)
        story.players[ME].battles = attacks(day(1), *[40] * 8) + defenses(day(1), *[25] * 8)
        for number in (1, 2):
            for tag in TAGS:
                gains = [40] * 8 if tag in STRONG else [30] * 8 if tag in MIDDLE else [20] * 8
                if tag == LATE and number == 2:
                    gains.pop()
                losses = [40, *[20] * 6, 0] if tag in STRONG else [25] * 8
                story.players[tag].battles += (
                    attacks(day(number), *gains) + defenses(day(number), *losses)
                )
        story.reset(day(1), dict.fromkeys((ME, *TAGS), (5000, SEASON)))
        for number in (2, 3):
            past = number - 1
            totals = {
                **dict.fromkeys(STRONG, 5000 + 160 * past),
                **dict.fromkeys(MIDDLE, 5000 + 40 * past),
                **dict.fromkeys(LAST, 5000 - 40 * past),
                ME: 5120,
            }
            if number == 3:
                totals[LATE] = 5050
            story.reset(day(number), {tag: (total, SEASON) for tag, total in totals.items()})
            story.wait(timedelta(hours=1))
        story.players[ME].battles += attacks(day(3), 11)
        story.read(ME, day(3) + timedelta(hours=2))
        story.read(UNSEEN, day(3) + timedelta(hours=2), 5000)
        story.run_worker()
        board = _ranked(story.served_board(day(3)))
        assert len(board) == 100
        assert (list(board).index(ME) + 1, board[LATE]) == (61, 5050)

        api = ApiDatabase(as_api_role(info))
        held, ticks = [], [0.0]
        shared = peers.PeerBands(start=held.append, clock=lambda: ticks[0])
        noon = day(3) + timedelta(hours=7)

        def read(tag: str, now: datetime = noon, days: int = 3) -> dict:
            answer = peers.peers_payload(shared, api, tag, days=days, now=now)
            assert answer is not None
            return {key: value for key, value in answer.items() if key not in ("tag", "calendar")}

        mine = _side(1, 120, 8, 320, 8, 8, 200, 0)
        try:
            early = day(3) + timedelta(minutes=30)
            for _request in range(2):
                assert read(ME, early) == {
                    "ready": False, "days": [1], "counted_days": [1], "place": None,
                    "place_confidence": None, "board_day": None, "you": mine, "peers": None,
                }
            assert len(held) == 1
            held.pop()()
            assert (read(LATE, early)["days"], read(LATE, early)["board_day"]) == ([1], 1)

            ticks[0] += peers.REFRESH_SECONDS
            read(ME)
            held.pop()()
            first_day = _side(100, 11280, 800, 28880, 488, 800, 17600, 60)
            assert read(ME) == {
                "ready": True, "days": [1, 2], "counted_days": [1], "place": 61,
                "place_confidence": "confirmed", "board_day": 2, "you": mine, "peers": _band(100, 100, 100, first_day),
            }
            both_days = _side(199, 22410, 1591, 57410, 968, 1592, 35000, 120)
            late = read(LATE, days=7)
            assert (late["counted_days"], late["place"]) == ([1, 2], 100)
            assert late["you"] == _side(2, 50, 15, 450, 0, 16, 400, 0)
            assert late["peers"] == _band(100, 200, 200, both_days)

            last = read(LAST[0])
            assert last["place"] > 100
            assert last["you"] == _side(2, -80, 16, 320, 0, 16, 400, 0)
            assert last["peers"] is None
            unseen = read(UNSEEN)
            assert (unseen["place"], unseen["you"], unseen["peers"]) == (None, None, None)
            assert peers.peers_payload(shared, api, "#9PP", days=3, now=noon) is None

            story.players[LATE].battles.append(
                Battle(day(2) + timedelta(hours=20), 30, True)
            )
            story.read(LATE, noon + timedelta(minutes=10))
            story.wait(timedelta(hours=1))
            republished = story.served_board(day(3))
            assert republished is not None
            assert [
                entry["tag"] for entry in republished["entries"]
                if entry["confidence"] == "uncertain"
            ] == [LATE]
            assert story.saved_day(LATE, day(2))["state"] != "Complete"
            assert read(LATE)["counted_days"] == [1]
            ticks[0] += peers.REFRESH_SECONDS
            assert read(MIDDLE[0])["peers"] == _band(100, 200, 200, both_days)
            held.pop()()
            corrected = _band(
                100, 200, 199, _side(198, 22400, 1584, 57200, 968, 1584, 34800, 120),
                uncertain=1,
            )
            assert read(MIDDLE[0])["peers"] == corrected

            next_season = SEASON + timedelta(days=28, hours=7)
            assert read(ME, next_season)["ready"] is False
            held.pop()()
            first = read(ME, next_season)
            assert (first["ready"], first["days"], first["peers"]) == (True, [], None)
            second = read(ME, next_season + timedelta(days=1))
            assert (second["ready"], second["days"], second["board_day"]) == (True, [1], None)

            first_reads = peers.PeerBands(start=held.append)
            monkeypatch.setattr(peers, "PeerBands", lambda: first_reads)
            with TestClient(create_app(
                api, keys={("typescript-website", "current"): KEY},
                clock=lambda: SIGNED_AT, now=lambda: noon, dashboard_enabled=True,
            )) as client:
                def served(query: str) -> tuple[int, dict]:
                    target = f"/v1/players/{MIDDLE[0].replace('#', '%23')}/peers?{query}"
                    response = client.get(target, headers=_signed_headers(target))
                    return response.status_code, response.json()

                assert served("days=3")[1]["ready"] is False
                held.pop()()
                assert held == []
                status, answer = served("days=3")
                assert (status, answer["peers"]) == (200, corrected)
                assert served("days=5") == (422, {"error": "invalid_request"})
        finally:
            api.close()


def test_a_band_stands_on_the_players_who_fought(
    database_url: str, archive_server, monkeypatch
) -> None:
    """60 players all fight on Day 1. On Day 2 50 fight, 9 sit the day out
    under a shield, and UNPROVEN attacks once at 04:55, with a last reading
    from 04:50 and a Reset profile that never answers, so the board marks
    UNPROVEN's place uncertain. On Day 3 only 49 fight, though 50 or more
    have a Complete day, so that day stands for nobody."""
    fighters, sitter = TAGS[:49], TAGS[49]
    shielded, unproven = TAGS[50:59], TAGS[59]
    everyone = TAGS[:60]
    with domain_database(database_url) as info:
        story = _story(info, archive_server, monkeypatch, *everyone)
        for number, tags in ((1, everyone), (2, [*fighters, sitter]), (3, fighters)):
            for tag in tags:
                story.players[tag].battles += (
                    attacks(day(number), *[40] * 8) + defenses(day(number), *[25] * 8)
                )
        story.players[unproven].battles.append(
            Battle(day(3) - timedelta(minutes=5), 30, True)
        )
        story.reset(day(1), dict.fromkeys(everyone, (5000, SEASON)))
        story.reset(day(2), dict.fromkeys(everyone, (5120, SEASON)))
        story.reads(day(3) - timedelta(minutes=10), {unproven: 5120})
        story.reset(day(3), {
            **dict.fromkeys([*fighters, sitter], (5240, SEASON)),
            **dict.fromkeys(shielded, (5120, SEASON)), unproven: (None, SEASON),
        })
        story.wait(timedelta(hours=1))
        api = ApiDatabase(as_api_role(info))
        held, ticks = [], [0.0]
        shared = peers.PeerBands(start=held.append, clock=lambda: ticks[0])

        def read(tag: str, now: datetime) -> dict:
            answer = peers.peers_payload(shared, api, tag, days=3, now=now)
            assert answer is not None
            return answer

        try:
            noon = day(3) + timedelta(hours=7)
            read(sitter, noon)
            held.pop()()
            fought = read(sitter, noon)
            assert (fought["counted_days"], fought["place_confidence"]) == ([1, 2], "confirmed")
            both_days = _side(110, 13200, 880, 35200, 880, 880, 22000, 0)
            assert fought["peers"] == _band(60, 120, 119, both_days, uncertain=1)
            assert read(unproven, noon)["place_confidence"] == "uncertain"

            story.reset(day(4), {
                **dict.fromkeys(fighters, (5360, SEASON)), sitter: (5240, SEASON),
                **dict.fromkeys(shielded, (5120, SEASON)), unproven: (5150, SEASON),
            })
            story.wait(timedelta(hours=1))
            ticks[0] += peers.REFRESH_SECONDS
            noon = day(4) + timedelta(hours=7)
            read(sitter, noon)
            held.pop()()
            fighter = read(fighters[0], noon)
            assert fighter["counted_days"] == [1, 2, 3]
            assert fighter["you"] == _side(3, 360, 24, 960, 24, 24, 600, 0)
            assert (fighter["board_day"], fighter["place"] is None) == (3, False)
            assert fighter["peers"] is None
        finally:
            api.close()
