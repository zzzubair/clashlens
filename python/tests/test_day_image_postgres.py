"""The Legend day card as an image a Clasher can copy and paste anywhere
(issue #742): saved game data through the real worker to the picture the
private API answers with, showing the card's own numbers, and how little one
request can cost, as a picture costs far more than a page read."""

from __future__ import annotations

import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor, wait
from contextlib import ExitStack
from datetime import timedelta
from types import SimpleNamespace

import psycopg
import pytest
from anyio.to_thread import current_default_thread_limiter
from api_security_support import KEY, FakeDatabase, _signed_headers
from api_security_support import NOW as SIGNED_AT
from discord_alerts_support import DARK, LIGHT, a_day, theme
from discord_bot_support import NOW, battle, page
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
NAME = "Synthetic Legend I"


def image(client: TestClient, tag: str = PLAYER, theme: str = "light"):
    target = f"/v1/players/%23{tag[1:]}/day-image?theme={theme}"
    return client.get(target, headers=_signed_headers(target))


def test_the_image_is_the_players_legend_day_now(
    database_url: str, archive_server, monkeypatch, fixed_clock
) -> None:
    """Day 2 ends with LEADER 1st on 5,160 and PLAYER 2nd on 4,960. On Day 3
    PLAYER attacks for 40 and loses 20, and the profile, last read before
    both, still says 4,960: like the card, the image shows those 4,960, up
    20, one battle a side with its total, and 2nd now as at the Reset, light
    or dark as asked, in the lake look until the switch that moves the
    website to Sundown is on, while Discord already has it (owner, 25
    December 2026). IDLE, last read on Day 2, has no Day 3 to show, and an
    unknown player none at all; neither is drawn. The worker and the database
    share the story's clock, as a day under way is saved only while it
    lasts."""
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

        drawn: list[tuple[dict, bool, str]] = []
        draw = picture.draw
        monkeypatch.setattr(picture, "draw",
                            lambda *asked: drawn.append(asked) or draw(*asked))
        database = ApiDatabase(as_api_role(connection_info))
        app = create_app(database, keys={("typescript-website", "current"): KEY},
                         clock=lambda: SIGNED_AT, now=lambda: now, dashboard_enabled=True)
        with TestClient(app) as client:
            light, dark = image(client), image(client, theme=DARK)
            missing = [image(client, tag) for tag in (IDLE, "#QQQ")]
            monkeypatch.setenv("CLASHLENS_NEW_LOOK", "true")
            moved = image(client, theme=DARK)

    battles = {
        trophies: {"name": "Opponent", "stars": RESULTS[abs(trophies)][0],
                   "destruction": RESULTS[abs(trophies)][1], "trophies": trophies, "new": False}
        for trophies in (40, -20)
    }
    shown = {
        "name": NAME, "day_number": 3, "date": day_3, "complete": True,
        "start_trophies": 4960, "trophies": 4960, "net": 20, "start_rank": 2, "rank": 2,
        "attacks": [battles[40]], "attack_head": (1, 40),
        "defenses": [battles[-20]], "defense_head": (1, -20),
    }
    assert [(answer.status_code, answer.headers["content-type"])
            for answer in (light, dark, moved)] == [(200, "image/png")] * 3, light.text[:200]
    assert drawn == [(shown, False, "lake"), (shown, True, "lake"), (shown, True, "sundown")]
    assert [theme(light.content), theme(dark.content)] == [LIGHT, DARK]
    assert [(answer.status_code, answer.json()["error"]) for answer in missing] == [
        (404, "day_not_found"), (404, "player_not_found"),
    ]


@pytest.mark.parametrize(("given", "shown"), [
    ({}, ["5,352", "+40", "2/8", "+80", "1/8", "−40"]),
    ({"trophies": 5842, "net": -25, "attack_head": (3, 80), "defense_head": (1, -39)},
     ["5,842", "−25", "3/8", "+80", "1/8", "−39"]),
    ({"trophies": None, "net": None, "attack_head": (2, None), "defense_head": (None, -40)},
     ["pending", "pending", "2/8", "", "–/8", "−40"]),
])
def test_the_picture_shows_each_number_it_is_given_in_its_place(
    monkeypatch, given, shown
) -> None:
    """A day that started on 5,312 with 2 attacks for +40 each and a new
    defense for -40 shows what those come to, unless it is given its own
    numbers: trophies left and net right in the sky, then each side's count
    and total along the top of its tray, attacks left and defences right. Of
    those not known, trophies and net read pending, a count is a dash and a
    total is left out; none reads 0."""
    written: list[tuple[float, float, str]] = []
    for owner, name in ((picture._Canvas, "centred"), (picture, "_score")):
        real = getattr(owner, name)
        monkeypatch.setattr(owner, name, lambda *a, real=real, **k: written.append(a[1:4]) or real(*a, **k))
    picture.draw({**a_day(), **given}, False)
    sky, trays = (250, 400), (850, 950)
    places = [(300, 600, *sky), (1000, 1300, *sky), (200, 400, *trays), (600, 800, *trays),
              (1000, 1200, *trays), (1400, 1600, *trays)]
    assert shown == [
        "".join(text for x, y, text in written if left < x < right and top < y < bottom)
        for left, right, top, bottom in places
    ]


@pytest.fixture
def client(monkeypatch, request):
    """The private API, its dashboard on unless a test says False, reading
    one saved player page."""
    monkeypatch.setattr(api_players, "read_player_page",
                        lambda _connection, tag, **_: page(tag, "Drift", []))
    monkeypatch.setattr(api_leaderboard.LiveBoardCache, "current",
                        lambda *_, **__: SimpleNamespace(positions=lambda _tags: {}))
    app = create_app(FakeDatabase(), keys={("typescript-website", "current"): KEY},
                     clock=lambda: SIGNED_AT, now=lambda: NOW,
                     dashboard_enabled=getattr(request, "param", True))
    with TestClient(app) as opened:
        yield opened


@pytest.fixture
def drawn(monkeypatch) -> list[dict]:
    """The days drawn, from an idle drawing thread on, each as an empty picture."""
    settle_drawings()
    days: list[dict] = []
    monkeypatch.setattr(picture, "draw", lambda day, _dark, _look: days.append(day) or b"")
    return days


def settle_drawings() -> None:
    """Wait for every picture sent to the drawing thread so far."""
    picture._DRAWER.submit(lambda: None).result(20)


def test_a_day_that_may_miss_battles_shows_the_cards_numbers(
    client, drawn, monkeypatch
) -> None:
    """The day has 3 attacks and 1 defense saved but lists 2 and 1: like the
    card, the image gives the profile's 5,842 trophies, those saved counts,
    and neither a net nor a side's total, as the third attack's is not known.
    Until the player's first battle of a new Season the profile still has the
    last one's trophies, so the image gives none."""
    battles = [battle("offense", 5, 3, 40, "Kestrel"), battle("offense", 9, 2, 20, "Wren"),
               battle("defense", 7, 3, -40, "Heron")]
    saved = page(PLAYER, "Drift", battles, ["battle_log_overlap_gap"])
    saved["screen_ready"]["days"][0]["attack_count"] = 3
    monkeypatch.setattr(api_players, "read_player_page", lambda *_, **__: saved)
    assert image(client).status_code == 200
    saved["season_reset_pending"] = True
    assert image(client).status_code == 200
    shown = [(day["trophies"], day["net"], day["attack_head"], day["defense_head"])
             for day in drawn]
    assert shown == [(5842, None, (3, None), (1, None)), (None, None, (3, None), (1, None))]


def test_a_full_drawing_line_refuses_before_it_reads_a_player(
    client, drawn, monkeypatch
) -> None:
    """With 4 pictures drawn or waiting, a request with 30 seconds left is
    told the API is busy and reads nothing. One that gets the last place but
    not its turn in time is told the same, while the others still wait, and
    gives its place back at once; neither it nor a picture whose time is up
    is ever drawn."""
    monkeypatch.setattr(api_day_image, "DAY_IMAGE_SECONDS", 30)
    read, reads = api_players.read_player_page, []
    monkeypatch.setattr(api_players, "read_player_page",
                        lambda *given, **more: reads.append(given[1]) or read(*given, **more))
    go = threading.Event()
    picture._DRAWER.submit(go.wait, 20)
    try:
        held = [picture.drawing(a_day(), False) for _ in range(4)]
        refused = image(client)
        assert (refused.status_code, refused.json(), reads) == (503, {"error": "busy"}, [])

        held.pop().cancel()
        monkeypatch.setattr(api_day_image, "DAY_IMAGE_SECONDS", 0.3)
        late = image(client)
        assert (late.status_code, late.json(), reads) == (503, {"error": "busy"}, [PLAYER])
        assert not any(future.done() for future in held)
        expired = picture.drawing(a_day(), False, until=time.monotonic())
    finally:
        go.set()
    settle_drawings()
    assert [day["name"] for day in drawn] == ["Wanderer"] * 3
    assert isinstance(expired.exception(5), picture.Busy)


def test_a_request_out_of_time_or_with_nothing_to_draw_leaves_no_drawing(
    client, drawn, monkeypatch
) -> None:
    """A request whose reads use up its time is told the API is busy and its
    picture is never drawn, though the drawing thread is free to finish it
    before the request can take it back. Five in a row for a player nobody
    knows are each told so, not that the API is busy: each gives its place of
    the 4 back."""
    def slow(*_, **__) -> SimpleNamespace:
        time.sleep(0.4)
        return SimpleNamespace(positions=lambda _tags: {})

    submit = picture._DRAWER.submit

    def finished(job) -> Future:
        drawing = submit(job)
        wait([drawing], 10)
        return drawing

    monkeypatch.setattr(picture._DRAWER, "submit", finished)
    monkeypatch.setattr(api_leaderboard.LiveBoardCache, "current", slow)
    monkeypatch.setattr(api_day_image, "DAY_IMAGE_SECONDS", 0.3)
    late = image(client)
    settle_drawings()
    assert (late.status_code, late.json(), drawn) == (503, {"error": "busy"}, [])
    monkeypatch.setattr(api_players, "read_player_page", lambda *_, **__: None)
    assert [image(client).json() for _ in range(5)] == [{"error": "player_not_found"}] * 5


def test_waiting_for_a_server_thread_uses_up_the_requests_time(
    client, drawn, monkeypatch
) -> None:
    """The website's 5 seconds run while a request waits for one of the
    server's threads. One with 0.3 seconds that gets a thread 0.4 seconds
    after it began to wait is told the API is busy and never drawn."""
    monkeypatch.setattr(api_day_image, "DAY_IMAGE_SECONDS", 0.3)
    server = client.portal
    threads = server.call(current_default_thread_limiter)
    server.call(setattr, threads, "total_tokens", 1)
    server.call(threads.acquire_on_behalf_of_nowait, "another request")
    with ThreadPoolExecutor(1) as visitor:
        late = visitor.submit(image, client)
        give_up = time.monotonic() + 10
        while not server.call(threads.statistics).tasks_waiting and time.monotonic() < give_up:
            time.sleep(0.01)
        time.sleep(0.4)
        server.call(threads.release_on_behalf_of, "another request")
        refused = late.result(10)
    settle_drawings()
    assert (refused.status_code, refused.json(), drawn) == (503, {"error": "busy"}, [])


@pytest.mark.parametrize("slow", ["connections", "player", "board"])
def test_a_slow_database_is_busy_inside_the_requests_own_time(
    database_url: str, monkeypatch, slow: str
) -> None:
    """The website stops waiting after 5 seconds, so a request gives up
    inside that: with 0.5 seconds of its own it is told the API is busy well
    before the pool's 5-second wait, the 2-second lock wait and the Live
    board's 4-second first wait are over."""
    monkeypatch.setattr(api_day_image, "DAY_IMAGE_SECONDS", 0.5)
    board_read = threading.Event()
    if slow == "board":
        monkeypatch.setattr(api_players, "read_player_page",
                            lambda _connection, tag, **_: page(tag, "Drift", []))
        monkeypatch.setattr(api_leaderboard, "_read_shared_live_board",
                            lambda *_: board_read.wait(20))
    with domain_database(database_url) as connection_info, ExitStack() as held:
        held.callback(board_read.set)
        database = ApiDatabase(as_api_role(connection_info))
        app = create_app(database, keys={("typescript-website", "current"): KEY},
                         clock=lambda: SIGNED_AT, now=lambda: NOW, dashboard_enabled=True)
        client = held.enter_context(TestClient(app))
        if slow == "connections":
            for _ in range(database.pool.max_size):
                held.enter_context(database.pool.connection())
        if slow == "player":
            blocker = held.enter_context(psycopg.connect(connection_info))
            blocker.execute("LOCK TABLE players IN ACCESS EXCLUSIVE MODE")
        began = time.monotonic()
        refused = image(client)
        waited = time.monotonic() - began
    assert (refused.status_code, refused.json()) == (503, {"error": "busy"})
    assert 0.4 < waited < 1.5


@pytest.mark.parametrize("client", [False], indirect=True)
def test_the_image_is_off_with_the_dashboard(client) -> None:
    refused = image(client)
    assert (refused.status_code, refused.json()) == (404, {"error": "dashboard_disabled"})
