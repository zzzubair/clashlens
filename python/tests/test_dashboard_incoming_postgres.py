"""End-to-end: Tomorrow's incoming armies, from saved profiles and battle logs
through the real worker, the published Daily board and its army counts, to the
private API.

Intent (pull request 886): help a Clasher pick tomorrow's base by showing the
armies that hit players near the place they are heading for, beside every
Legend I player's.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from api_security_support import KEY, _signed_headers
from api_security_support import NOW as SIGNED_AT
from domain_test_support import as_api_role, domain_database
from fastapi.testclient import TestClient
from reset_scenarios_postgres_support import (
    PREVIOUS_SEASON,
    SEASON,
    THROWER,
    Battle,
    _ranked,
    _story,
    attacks,
    day,
    defenses,
)

from clashlens import api_dashboard, api_dashboard_incoming, army_types, projected_place
from clashlens.api import create_app
from clashlens.api_db import ApiDatabase
from clashlens.api_leaderboard import LiveBoardCache
from clashlens.db import Database

HYDRA = "u8x8-6x65"
FIRST, SECOND, THIRD, FOURTH, FIFTH, LAST = PLAYERS = (
    "#2PP", "#8PP", "#9PP", "#QPP", "#CPP", "#UPP")
OFF_BOARD = "#PPP"
GAINS = dict(zip(PLAYERS, (40, 30, 29, 26, 20, 11), strict=True))
TEN_HOURS = timedelta(hours=10)


@pytest.fixture
def narrow_bands(monkeypatch) -> None:
    """Six players fill a board: the Top 3 compare 1 place either way, the
    rest 2."""
    monkeypatch.setattr(api_dashboard_incoming, "TOP_WINDOW_CUTOFF", 3)
    monkeypatch.setattr(api_dashboard_incoming, "TOP_HALF_WINDOW", 1)
    monkeypatch.setattr(api_dashboard_incoming, "MAIN_HALF_WINDOW", 2)


def _at_once(read) -> None:
    read()


def _refused(_read) -> None:
    raise RuntimeError("no read may start")


def _card(api: ApiDatabase, tag: str, now: datetime, *, boards: bool = True) -> dict:
    """The card read at ``now`` with nothing cached; without ``boards``,
    today's shared boards cannot be read."""
    live = LiveBoardCache(start=_at_once if boards else _refused)
    answer = api_dashboard_incoming.incoming_payload(
        api_dashboard_incoming.IncomingArmies(start=_at_once),
        api_dashboard.DashboardBoard(
            live, run=_at_once if boards else lambda _read: None,
            compute=lambda work, *inputs, **options: work(*inputs, **options),
        ),
        live, api, tag, now=now,
    )
    assert answer is not None
    return answer


def _shown(card: dict) -> tuple:
    """The counted day, the place, the places around it and the armies, most
    likely first: (name, share there, share of every player, defenses there)."""
    window = card["window"]
    return (
        card["day_number"], card["rank_source"], card["target_rank"],
        window and (window["min"], window["max"]),
        [(row["name"], row["share_percent"], row["league_percent"], row["defenses"])
         for row in card["rows"]],
    )


@pytest.mark.parametrize(("place", "first", "last"), [
    (1, 1, 101), (200, 100, 300), (201, 1, 401), (9_900, 9_700, 10_000),
])
def test_band_reaches_100_places_in_the_top_200_and_200_below(
    place: int, first: int, last: int
) -> None:
    """The sizes the card's own explanation gives, on a board of 10,000."""
    assert api_dashboard_incoming._window(place, 10_000) == {"min": first, "max": last}


def test_the_armies_that_hit_players_near_the_place_a_player_heads_for(
    database_url: str, archive_server, monkeypatch, narrow_bands
) -> None:
    """On Day 1 Throwers hit the first three players 8 times each and Hydras
    the last three. By Day 2 at 15:00 everyone has fought all 16 battles, and
    LAST has climbed from sixth to first. LAST's band is then places 1 and 2:
    16 Throwers and no Hydra, and 40 defenses of the even league mix with
    them make 36 of 56 and 20 of 56."""
    today = day(2)
    now = today + TEN_HOURS
    with domain_database(database_url) as info:
        story = _story(info, archive_server, monkeypatch, *PLAYERS, OFF_BOARD)
        for tag in PLAYERS:
            army = THROWER if tag in (FIRST, SECOND, THIRD) else HYDRA
            climb = tag == LAST
            story.players[tag].battles = [
                *attacks(day(1), *[GAINS[tag]] * 8),
                *defenses(day(1), *[20] * 8, army=army),
                *attacks(today, *[40 if climb else 11] * 8),
                *defenses(today, *[0 if climb else 20] * 8, army=HYDRA),
            ]
        story.reset(day(1), dict.fromkeys(PLAYERS, (5000, SEASON)))
        ends = {tag: 5000 + 8 * gain - 160 for tag, gain in GAINS.items()}
        story.reads(today - timedelta(minutes=15), ends)
        story.reset(today, {tag: (end, SEASON) for tag, end in ends.items()})
        story.wait(timedelta(hours=1))
        story.count_armies(now)
        story.reads(now - timedelta(minutes=30), {
            tag: end + (320 if tag == LAST else 88 - 160) for tag, end in ends.items()
        })
        story.read(OFF_BOARD, now - timedelta(minutes=30), 4000)
        story.run_worker()
        board = _ranked(story.served_board(today))

        api = ApiDatabase(as_api_role(info))
        worker = Database(info)
        try:
            live = {tag: _shown(_card(api, tag, now)) for tag in (LAST, FIRST, FIFTH)}
            only_reset = _shown(_card(api, LAST, now, boards=False))
            nowhere = _shown(_card(api, OFF_BOARD, now, boards=False))

            monkeypatch.setattr(projected_place, "_now", lambda: now)
            monkeypatch.setattr(projected_place, "_next_refresh_at", float("-inf"))
            projected_place.refresh_remaining_changes(worker)
            projected = _shown(_card(api, LAST, now))

            monkeypatch.setattr(army_types, "RULES_VERSION", "army-types-next")
            relabelling = _shown(_card(api, LAST, now))
        finally:
            worker.close()
            api.close()

    assert list(board) == list(PLAYERS)
    leaders = [("Thrower", 64, 50, 16), ("Hydra", 36, 50, 0)]
    trailing = [("Hydra", 69, 50, 24), ("Thrower", 31, 50, 0)]
    assert live == {
        LAST: (1, "live", 1, (1, 2), leaders),
        FIRST: (1, "live", 2, (1, 3), [("Thrower", 69, 50, 24), ("Hydra", 31, 50, 0)]),
        FIFTH: (1, "live", 6, (4, 6), trailing),
    }
    assert only_reset == (1, "reset", 6, (4, 6), trailing)
    assert projected == (1, "projected", 1, (1, 2), leaders)
    nothing = (None, None, None, None, [])
    assert (nowhere, relabelling) == (nothing, nothing)


def test_every_place_counts_on_a_seasons_last_day(
    database_url: str, archive_server, monkeypatch, narrow_bands
) -> None:
    """Everyone starts the next Season's Day 1 on 5,000, so on Day 28 a band
    around today's place says nothing about who attacks there: on production's
    last two Season starts it foretold Day 1's armies worse than the
    league-wide mix did. Each day Throwers hit the first two players 8 times
    each and Hydras the other four. SECOND's last attack of Day 27 is reported
    30 seconds after the Reset read SECOND's battle log. Once Day 27's army
    records hold it, that day's saved counts are out of date, so Day 26 is the
    newest counted day until the worker counts Day 27 again."""
    old = PREVIOUS_SEASON
    day_26, day_27, day_28 = (day(number, old) for number in (26, 27, 28))
    noon = day_28 + timedelta(hours=7)
    with domain_database(database_url) as info:
        story = _story(info, archive_server, monkeypatch, *PLAYERS)
        for tag in PLAYERS:
            army = THROWER if tag in (FIRST, SECOND) else HYDRA
            for start in (day_26, day_27):
                late = (tag, start) == (SECOND, day_27)
                story.players[tag].battles += [
                    *attacks(start, *[GAINS[tag]] * (7 if late else 8)),
                    *defenses(start, *[20] * 8, army=army),
                ]
        story.players[SECOND].battles.append(
            Battle(day_28 + timedelta(minutes=4, seconds=30), 30, True))
        ends = dict.fromkeys(PLAYERS, 5600)
        story.reset(day_26, {tag: (end, old) for tag, end in ends.items()})
        for start in (day_27, day_28):
            for tag in PLAYERS:
                late = (tag, start) == (SECOND, day_28)
                ends[tag] += (7 if late else 8) * GAINS[tag] - 160
            story.reads(start - timedelta(minutes=15), ends, old)
            story.reset(start, {tag: (end, old) for tag, end in ends.items()})
            story.wait(timedelta(hours=1))
        story.count_armies(noon)

        api = ApiDatabase(as_api_role(info))
        try:
            day_before = _shown(_card(api, FIRST, noon - timedelta(days=1), boards=False))
            last_day = {tag: _shown(_card(api, tag, noon)) for tag in (FIRST, LAST)}

            story.reads(day_28 + timedelta(minutes=20), {SECOND: ends[SECOND] + 30}, old)
            story.wait(timedelta(hours=6))
            out_of_date = _shown(_card(api, FIRST, noon))
            story.count_armies(noon)
            counted_again = _shown(_card(api, FIRST, noon))

            monkeypatch.setattr(
                api_dashboard_incoming, "IncomingArmies",
                lambda ready=api_dashboard_incoming.IncomingArmies: ready(start=_refused),
            )
            with TestClient(create_app(
                api, keys={("typescript-website", "current"): KEY},
                clock=lambda: SIGNED_AT, now=lambda: noon, dashboard_enabled=True,
            )) as client:
                def status(tag: str) -> tuple[int, dict]:
                    target = f"/v1/players/{tag.replace('#', '%23')}/incoming-armies"
                    response = client.get(target, headers=_signed_headers(target))
                    return response.status_code, response.json()

                unread, unknown = status(FIRST), status("#2PY")
        finally:
            api.close()

    assert day_before == (
        26, "reset", 1, (1, 2), [("Thrower", 52, 33, 16), ("Hydra", 48, 67, 0)])
    everyone = (None, None, (1, 6), [("Hydra", 67, 67, 32), ("Thrower", 33, 33, 16)])
    assert last_day == {FIRST: (27, *everyone), LAST: (27, *everyone)}
    assert (out_of_date, counted_again) == ((26, *everyone), (27, *everyone))
    assert unread == (503, {"error": "busy"})
    assert unknown == (404, {"error": "player_not_found"})
