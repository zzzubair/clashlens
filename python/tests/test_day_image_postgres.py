"""The Legend day card as an image a Clasher can copy and paste anywhere
(issue #742): saved game data through the real worker to the picture the
private API answers with, and how few pictures it draws at once, as one costs
far more than a page read."""

from __future__ import annotations

import threading
from datetime import timedelta
from types import SimpleNamespace

import pytest
from api_security_support import KEY, FakeDatabase, _signed_headers
from api_security_support import NOW as SIGNED_AT
from discord_alerts_support import DARK, LIGHT, a_day, theme
from discord_bot_support import NOW, page
from domain_test_support import as_api_role, domain_database
from fastapi.testclient import TestClient
from reset_scenarios_postgres_support import (
    RESULTS,
    SEASON,
    Player,
    Story,
    attacks,
    day,
    defenses,
)

from bot import picture
from clashlens import api_day_image, api_leaderboard, api_players
from clashlens.api import create_app
from clashlens.api_db import ApiDatabase

PLAYER, LEADER, IDLE = "#2PP", "#8PP", "#9PP"
NAME = "Synthetic Clasher"


def image(client: TestClient, tag: str = PLAYER, theme: str = "light"):
    target = f"/v1/players/%23{tag[1:]}/day-image?theme={theme}"
    return client.get(target, headers=_signed_headers(target))


def test_the_image_is_the_players_legend_day_now(
    database_url: str, archive_server, monkeypatch, fixed_clock
) -> None:
    """Day 2 ends with LEADER 1st on 5,160 and PLAYER 2nd on 4,960. On Day 3
    PLAYER attacks for 40 and loses 20: the image shows 4,980, up 20, both
    battles and 2nd now as at the Reset, light or dark as asked. IDLE, last
    read on Day 2, has no Day 3 to show, and an unknown player none at all;
    neither is drawn. The worker and the database share the story's clock, as
    a day under way is saved only while it lasts."""
    day_2, day_3 = day(2), day(3)
    now = day_3 + timedelta(hours=3)
    with domain_database(database_url, clock=fixed_clock) as connection_info:
        story = Story(connection_info, archive_server, monkeypatch,
                      {tag: Player(tag) for tag in (PLAYER, LEADER, IDLE)},
                      wall_clock=fixed_clock)
        ends = {PLAYER: 4960, LEADER: 5160}
        for tag in ends:
            story.players[tag].battles = attacks(day_2, 40) + defenses(day_2, *[10] * 8)
        starts = {tag: end + 40 for tag, end in ends.items()} | {IDLE: 4900}
        story.reset(day_2, {tag: (start, SEASON) for tag, start in starts.items()})
        story.reads(day_2 + timedelta(minutes=20), starts)
        story.run_worker()
        story.reads(day_3 - timedelta(minutes=10), ends)
        story.reset(day_3, {tag: (end, SEASON) for tag, end in ends.items()})
        story.reads(day_3 + timedelta(minutes=20), ends)
        story.run_worker()
        story.wait(timedelta(hours=1))
        story.players[PLAYER].battles += attacks(day_3, 40) + defenses(day_3, 20)
        story.read(PLAYER, day_3 + timedelta(hours=2))
        story.run_worker()

        drawn: list[tuple[dict, bool]] = []
        draw = picture.draw
        monkeypatch.setattr(
            picture, "draw", lambda day, dark: drawn.append((day, dark)) or draw(day, dark)
        )
        database = ApiDatabase(as_api_role(connection_info))
        app = create_app(database, keys={("typescript-website", "current"): KEY},
                         clock=lambda: SIGNED_AT, now=lambda: now, dashboard_enabled=True)
        with TestClient(app) as client:
            light, dark = image(client), image(client, theme=DARK)
            missing = [image(client, tag) for tag in (IDLE, "#QQQ")]

    battles = {
        trophies: {"name": "Opponent", "stars": RESULTS[abs(trophies)][0],
                   "destruction": RESULTS[abs(trophies)][1], "trophies": trophies, "new": False}
        for trophies in (40, -20)
    }
    shown = {
        "name": NAME, "day_number": 3, "date": day_3, "complete": True,
        "start_trophies": 4960, "trophies": 4980, "start_rank": 2, "rank": 2,
        "attacks": [battles[40]], "defenses": [battles[-20]],
    }
    assert [(answer.status_code, answer.headers["content-type"]) for answer in (light, dark)] == [
        (200, "image/png")
    ] * 2, light.text[:200]
    assert drawn == [(shown, False), (shown, True)]
    assert [theme(light.content), theme(dark.content)] == [LIGHT, DARK]
    assert [(answer.status_code, answer.json()["error"]) for answer in missing] == [
        (404, "day_not_found"), (404, "player_not_found"),
    ]


@pytest.fixture
def client(monkeypatch, request):
    """The private API, its dashboard on unless a test says False, reading
    one saved player page."""
    monkeypatch.setattr(api_players, "read_player_page",
                        lambda _connection, tag, **_: page(tag, "Drift", []))
    monkeypatch.setattr(api_leaderboard.LiveBoardCache, "current",
                        lambda *_: SimpleNamespace(positions=lambda _tags: {}))
    app = create_app(FakeDatabase(), keys={("typescript-website", "current"): KEY},
                     clock=lambda: SIGNED_AT, now=lambda: NOW,
                     dashboard_enabled=getattr(request, "param", True))
    with TestClient(app) as opened:
        yield opened


def test_a_full_drawing_line_refuses_at_once_and_never_draws_a_late_picture(
    client, monkeypatch
) -> None:
    """With 4 pictures drawn or waiting, a request is told the API is busy
    without waiting its turn. One whose turn does not come in time is told
    the same, and its picture is not drawn afterwards."""
    drawn, go = [], threading.Event()
    picture._DRAWER.submit(lambda: None).result(5)

    def draw(day: dict, _dark: bool) -> bytes:
        go.wait(10)
        drawn.append(day["name"])
        return b"png"

    monkeypatch.setattr(picture, "draw", draw)
    held = [picture.drawing(a_day(), False) for _ in range(4)]
    refused = image(client)
    assert not any(future.done() for future in held)
    assert (refused.status_code, refused.json()) == (503, {"error": "busy"})

    held.pop().cancel()
    monkeypatch.setattr(api_day_image, "DAY_IMAGE_SECONDS", 0.2)
    late = image(client)
    assert (late.status_code, late.json()) == (503, {"error": "busy"})
    go.set()
    assert [future.result(5) for future in held] == [b"png"] * 3
    picture._DRAWER.submit(lambda: None).result(5)
    assert drawn == ["Wanderer"] * 3


@pytest.mark.parametrize("client", [False], indirect=True)
def test_the_image_is_off_with_the_dashboard(client) -> None:
    refused = image(client)
    assert (refused.status_code, refused.json()) == (404, {"error": "dashboard_disabled"})
