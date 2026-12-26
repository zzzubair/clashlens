"""Attack alerts without a database: what Discord's refusals and outages
become, and the message itself."""

from __future__ import annotations

import asyncio
import io
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import aiohttp
import discord
import pytest
from aiohttp import web
from discord_alerts_support import (
    DARK,
    LIGHT,
    SITE,
    _rate_limited,
    a_day,
    delivered,
    stand_in_discord,
    theme,
)
from PIL import Image, ImageChops, ImageColor

from bot import alerts, picture
from bot.alerts import AlertLoop, AlertStore, Refused, Unreachable
from bot.discord_app import DiscordMessenger
from bot.replies import PLAYER_COLOURS, Reply, attack_alert, say
from clashlens.domain import ranked_day_for


class FakeClient:
    """Opens a DM channel whose send fails as Discord answered, or fails to
    open it when `opening` fails."""

    def __init__(self, error: Exception | None, opening: Exception | None = None) -> None:
        self.error = error
        self.opening = opening
        self.sent: list[dict] = []
        self.http = SimpleNamespace(max_ratelimit_timeout=None)

    async def create_dm(self, user: discord.abc.Snowflake) -> SimpleNamespace:
        if self.opening is not None:
            raise self.opening

        async def send(**message) -> None:
            if self.error is not None:
                raise self.error
            self.sent.append(message)

        return SimpleNamespace(send=send)


def _answer(status: int, code: int, headers: dict[str, str] | None = None) -> discord.HTTPException:
    response = SimpleNamespace(status=status, reason="refused", headers=headers or {})
    kind = {403: discord.Forbidden, 404: discord.NotFound}.get(
        status, discord.DiscordServerError if status >= 500 else discord.HTTPException
    )
    return kind(response, {"code": code, "message": "refused"})


@pytest.mark.parametrize(
    ("status", "code", "reason"),
    [
        (403, 50278, "no_shared_server"),
        (403, 50007, "dms_closed"),
        (404, 10013, "unknown_user"),
        (400, 50033, "unknown_user"),
        (400, 50035, "other"),
    ],
)
def test_discord_refusals_are_recorded_with_their_reason(status, code, reason) -> None:
    messenger = DiscordMessenger(FakeClient(_answer(status, code)))  # type: ignore[arg-type]
    with pytest.raises(Refused) as refused:
        asyncio.run(messenger.send_dm("100000000000000001", say("hi"), 1, 60.0))
    assert refused.value.reason == reason


def test_discord_outages_and_rate_limits_are_tried_again_not_refused() -> None:
    """Any failure but a refusal is tried again, whatever the cause: an
    outage, a rate limit, a timeout, an answer cut off, or a DM channel that
    could not be opened."""
    for client, wait in (
        (FakeClient(_answer(503, 0)), 0.0),
        (FakeClient(_answer(429, 0, {"Retry-After": "7.5"})), 7.5),
        (FakeClient(None, opening=TimeoutError()), 0.0),
        (FakeClient(TimeoutError()), 0.0),
        (FakeClient(aiohttp.ServerDisconnectedError()), 0.0),
    ):
        messenger = DiscordMessenger(client)  # type: ignore[arg-type]
        with pytest.raises(Unreachable) as outage:
            asyncio.run(
                messenger.send_dm("100000000000000001", say("hi"), 1, 60.0)
            )
        assert outage.value.retry_after == wait


def test_an_alert_is_one_box_whose_top_the_phone_notification_shows() -> None:
    """The message has no text of its own, so a phone's notification shows
    the box's top, without markup: the defender and the trophies lost as the
    box's bold title, with a right-to-left name kept from moving the number,
    then the attacker, stars and destruction. Under "Attacker stats" come
    their stats by icon and clan, without pings, then links to the battle
    and alert settings in place of buttons; the box is in the defender's
    colour."""
    client = FakeClient(None)
    reply = attack_alert(
        SITE,
        {
            "defender_tag": "#2PP",
            "defender_name": "صقر الشمال",
            "attacker_tag": "#8QQ",
            "attacker_name": "@everyone  *Drift*",
            "stars": 2,
            "destruction_percentage": 88,
            "trophies_lost": 24,
            "saved_at": datetime(2026, 10, 12, 6, tzinfo=UTC),
            "battle_id": 41,
            "ranked_day_start": datetime(2026, 10, 12, 5, tzinfo=UTC),
        },
        {"clan": "@here _Night_", "rank": 1204, "start_trophies": 5312, "hit_rate": "62%"},
        PLAYER_COLOURS[1],
    )
    asyncio.run(DiscordMessenger(client).send_dm("1", reply, 1, 60.0))  # type: ignore[arg-type]
    message = client.sent[0]
    assert "content" not in message and "view" not in message
    [box] = message["embeds"]
    assert (box.title, box.description) == (
        "\u2068صقر الشمال\u2069  −24", "\u2068@\u200beveryone \\*Drift\\*\u2069  ★★☆  88%")
    [stats] = box.fields
    assert stats.name == "Attacker stats"
    assert stats.value.splitlines() == [
        "🏆 **5,312**   🌍 **#1,204**   🎯 **62%**",
        "-# Clan \u2068@\u200bhere \\_Night\\_\u2069",
        (
            "-# [Open battle](https://clashlens.test/players/%232PP?day=2026-10-12#battle-41)"
            "  ·  [Alert settings](https://clashlens.test/account/discord-alerts)"
        ),
    ]
    assert box.colour.value == PLAYER_COLOURS[1]


def test_an_alert_leaves_out_what_is_not_known_about_the_attacker() -> None:
    """An attacker off the leaderboard shows no rank, and one Clash Lens has
    not tracked shows that in place of their stats; neither shows a clan
    they are not in."""
    def stats(attacker: dict) -> list[str]:
        alert = {"defender_tag": "#2PP", "defender_name": "Wanderer", "attacker_tag": "#8QQ",
                 "attacker_name": "Drift", "stars": 0, "destruction_percentage": 42,
                 "trophies_lost": 0, "saved_at": datetime(2026, 10, 12, 6, tzinfo=UTC),
                 "battle_id": 41, "ranked_day_start": datetime(2026, 10, 12, 5, tzinfo=UTC)}
        reply = attack_alert(SITE, alert, attacker, PLAYER_COLOURS[0])
        assert (reply.title, reply.cards[0].parts[0]) == (
            "\u2068Wanderer\u2069  0", "\u2068Drift\u2069  ☆☆☆  42%")
        return reply.cards[0].parts[1].splitlines()[:-1]

    assert stats({"clan": None, "rank": None, "start_trophies": 5203,
                  "hit_rate": "Unavailable"}) == [
        "Attacker stats", "🏆 **5,203**   🎯 **Unavailable**"]
    assert stats({"clan": None, "rank": None, "start_trophies": None,
                  "hit_rate": "not tracked yet"}) == [
        "Attacker stats", "Not tracked by Clash Lens yet"]


def test_the_picture_is_light_unless_the_clasher_chose_dark() -> None:
    """The picture is a light PNG, or a dark one when the Clasher chose dark,
    and it still draws for a day of more than 8 defenses and a day whose
    start rank is not known yet."""
    for dark, paper in ((False, LIGHT), (True, DARK)):
        for defenses in (1, 9):
            assert theme(picture.draw(a_day(defenses), dark)) == paper


@pytest.mark.parametrize("dark", [False, True])
def test_the_picture_wears_the_websites_own_colours_and_fonts(dark) -> None:
    """The owner asked for one look across every surface (25 December 2026),
    so the sky, signs, names, figures, gains, losses, "New" and the words on
    the land and soil are drawn in the colours the website's look.css gives
    them, light and dark, with the website's own font files."""
    site = Path(__file__).parents[2] / "website"
    look = (site / "app/look.css").read_text()
    themes = re.findall(r'(?ms)^:root\[data-look="a"\](?:\[data-theme="dark"\])? \{(.*?)^\}', look)
    website = dict(re.findall(r"--lk-([\w-]+): (#\w{6});", themes[dark]))
    with Image.open(io.BytesIO(picture.draw(a_day(), dark))) as drawn:
        colours = {colour for _count, colour in drawn.getcolors(drawn.width * drawn.height)}
    names = ("bar", "sheet", "inset", "raised", "edge", "lip", "ink", "soft", "up", "down",
             "link", "trophy", "on-land-soft", "rim-ink", "on-soil")
    assert {name for name in names if ImageColor.getrgb(website[name]) not in colours} == set()
    for font in ("tomorrow-700", "tomorrow-800", "saira", "reddit-sans"):
        copy = Path(picture.__file__).with_name("fonts") / f"{font}-latin.woff2"
        assert copy.read_bytes() == (site / "public/fonts" / copy.name).read_bytes()


def test_a_day_that_may_be_missing_battles_does_not_total_its_trophies() -> None:
    """A day with a +40 attack saved whose battles may not all be saved
    shows its trophies now as not known, not the start plus that attack,
    and still draws; once complete, they are the start plus every battle."""
    start = datetime(2026, 10, 12, 5, tzinfo=UTC)

    def event(battle_id: str, trophies: int) -> dict:
        return {"opponent": {"name": "Drift", "tag": "#8QQ"}, "stars": 3,
                "destruction_percentage": 100, "trophy_change": trophies,
                "battle_id": battle_id}

    def day(complete: bool, defenses: list[dict]) -> dict | None:
        page = {"name": "Wanderer", "tag": "#2PP", "rank": 1187, "screen_ready": {"days": [{
            "ranked_day_start": start.isoformat(), "season_day_number": 12,
            "start_trophies": 5000, "battles_complete": complete,
            "offense_events": [event("1", 40)], "defense_events": defenses}]}}
        return picture.legend_day(page, start, "2")

    partial = day(False, [])
    assert partial is not None
    assert (partial["start_trophies"], partial["trophies"], partial["complete"]) == (
        5000, None, False)
    assert theme(picture.draw(partial, False)) == LIGHT
    assert day(True, [event("2", -40)])["trophies"] == 5000  # type: ignore[index]


def test_trophies_not_known_are_not_worked_out_from_the_start() -> None:
    """The redesign shows no made-up number for trophies or net without a
    reading: a day whose trophies now are not known draws its upper half,
    where trophies, rank and net are, the same whatever its start and
    battles add up to."""
    day = {**a_day(1), "trophies": None}
    other = {**day, "start_trophies": 5100, "attacks": day["attacks"][:1]}
    with (Image.open(io.BytesIO(picture.draw(day, False))) as first,
          Image.open(io.BytesIO(picture.draw(other, False))) as second):
        changed = ImageChops.difference(first.convert("RGB"), second.convert("RGB")).getbbox()
    assert changed is not None
    assert changed[1] >= picture.HEIGHT / 2


def test_each_side_lists_its_newest_battle_first() -> None:
    """The chosen redesign lists each side newest first: renaming the newest
    of 8 defences changes the picture only in its right half and above its
    middle, where the defence tray's first row is, not in that tray's
    bottom row."""
    day = a_day(8)
    renamed = {**day, "defenses": [*day["defenses"][:-1], {**day["defenses"][-1], "name": "Kestrel"}]}
    with (Image.open(io.BytesIO(picture.draw(day, False))) as before,
          Image.open(io.BytesIO(picture.draw(renamed, False))) as after):
        changed = ImageChops.difference(before.convert("RGB"), after.convert("RGB")).getbbox()
    assert changed is not None
    left, _top, _right, bottom = changed
    assert left >= picture.WIDTH / 2 and bottom <= picture.HEIGHT / 2


def test_the_battle_marked_new_is_the_row_lit_up() -> None:
    """When two alerts arrive together, one picture marks the older defence
    New: that row is lit, across the defence tray in the right half from
    the name to the trophy change, as the newest defence's row is when that
    one is marked, and below it, not the newest row."""
    day = a_day(3)

    def drawn(new: int | None) -> Image.Image:
        marked = [{**battle, "new": index == new} for index, battle in enumerate(day["defenses"])]
        return Image.open(io.BytesIO(picture.draw({**day, "defenses": marked}, False))).convert("RGB")

    plain = drawn(None)
    newest, older = (ImageChops.difference(plain, drawn(new)).getbbox() for new in (2, 1))
    assert newest is not None and older is not None
    assert newest[0] < picture.WIDTH * 0.55 and newest[2] > picture.WIDTH * 0.95
    assert (older[0], older[2]) == (newest[0], newest[2])
    assert older[1] >= newest[3]


def test_a_slow_picture_does_not_hold_up_the_next_alert(monkeypatch) -> None:
    """Pictures are added only for a short time each round, oldest first, so
    an alert saved while 3 slow pictures wait goes out in the next round,
    before the last 2 pictures; a picture cut off by the round's end is
    added in a later round."""
    monkeypatch.setattr(alerts, "PICTURE_ROUND_SECONDS", 0.3)
    took: list[float] = []
    monkeypatch.setattr(picture, "draw", lambda *_: b"png")
    happened: list[tuple[str, int]] = []
    saved: list[dict] = []
    alert = {"account_id": 1, "defender_player_id": 2, "discord_user_id": "1",
             "defender_tag": "#2PP", "defender_name": "Wanderer", "attacker_tag": "#8QQ",
             "attacker_name": "Drift", "stars": 3, "destruction_percentage": 100,
             "trophies_lost": 40, "saved_at": datetime(2026, 10, 12, 6, tzinfo=UTC),
             "ranked_day_start": datetime(2026, 10, 12, 5, tzinfo=UTC),
             "colour": PLAYER_COLOURS[0], "dark_picture": False}
    attacker = {"clan": None, "rank": None, "start_trophies": None, "hit_rate": "not tracked yet"}
    store = SimpleNamespace(
        prune=lambda: None, still_due=lambda _delivery: True, confirmations_due=list,
        due=lambda: [saved.pop() for _ in list(saved)],
        attacker=lambda *_: attacker, claim=lambda delivery: delivery.battle_id,
        finish=lambda *_: None, legend_day=lambda *_: a_day(),
    )

    class SlowDiscord:
        async def send_dm(self, _user: str, _reply: Reply, nonce: int, _left: float) -> int:
            happened.append(("sent", nonce))
            return nonce

        async def add_picture(self, message: int, _png: bytes) -> None:
            await asyncio.sleep(0.2)
            happened.append(("picture", message))

    async def rounds() -> None:
        loop = AlertLoop(store, SlowDiscord(), SITE)  # type: ignore[arg-type]
        clock = asyncio.get_running_loop().time

        async def tick() -> None:
            started = clock()
            await loop.tick()
            took.append(clock() - started)

        saved.extend({**alert, "battle_id": battle} for battle in (3, 2, 1))
        await tick()
        await tick()
        saved.append({**alert, "battle_id": 4})
        await tick()

    asyncio.run(rounds())
    assert happened == [("sent", 1), ("sent", 2), ("sent", 3),
                            ("picture", 1), ("sent", 4), ("picture", 2)]
    # The second picture of each round is cut off at its end.
    assert max(took) < 0.3 + 0.15


@pytest.mark.parametrize("slow", ["read", "draw", "edit"])
def test_pictures_stop_in_time_for_a_dm_waiting_to_be_tried_again(monkeypatch, slow) -> None:
    """A DM Discord could not take, to be tried again in 0.3 seconds and with
    1 second left, is tried in time, and delivered, while an earlier alert's
    picture is slow to be read, drawn or edited; the picture waits."""
    happened: list[tuple] = []
    # Ends the slow read or drawing, left running when cut off.
    over = threading.Event()

    def legend_day(*_: object) -> dict:
        if slow == "read":
            over.wait(5)
        return a_day()

    def draw(day: dict, dark: bool, look: str) -> bytes:
        if slow == "draw":
            over.wait(5)
        return b"png"

    monkeypatch.setattr(picture, "draw", draw)
    store = SimpleNamespace(
        prune=lambda: None, still_due=lambda _delivery: True, confirmations_due=list,
        due=list, legend_day=legend_day,
        finish=lambda delivery_id, state, _reason: happened.append(
            ("finished", delivery_id, state)),
    )

    class SlowDiscord:
        async def send_dm(self, _user: str, _reply: Reply, nonce: int, _left: float) -> int:
            happened.append(("sent", nonce))
            return nonce

        async def add_picture(self, _message: int, _png: bytes) -> None:
            if slow == "edit":
                await asyncio.sleep(31)
            happened.append(("picture",))

    async def rounds() -> tuple[float, int]:
        loop = AlertLoop(store, SlowDiscord(), SITE)  # type: ignore[arg-type]
        clock = asyncio.get_running_loop().time
        started = clock()
        waiting = alerts.Delivery(1, 2, "1", 2, datetime.now(UTC), Reply(()))
        waiting.id, waiting.claimed_at = 2, started - 119
        loop._waiting.append((waiting, alerts.Waiting(started + 0.3, 0.0)))
        loop._pictures.append(
            alerts.PendingPicture(1, {"battle_id": 1, "dark_picture": False}, started + 300))
        running = asyncio.create_task(loop.run())
        try:
            while ("sent", 2) not in happened and clock() - started < 3:
                await asyncio.sleep(0.01)
            took = clock() - started
            while ("finished", 2, "sent") not in happened and clock() - started < 3:
                await asyncio.sleep(0.01)
        finally:
            running.cancel()
            over.set()
        return took, len(loop._pictures)

    took, pictures_waiting = asyncio.run(rounds())
    assert happened[:2] == [("sent", 2), ("finished", 2, "sent")] and took < 1.0
    assert pictures_waiting == 1, "the cut off picture waits for a later round"


def test_a_picture_read_cut_off_before_it_started_holds_up_no_later_one() -> None:
    """With every thread busy, a picture's read cut off by the round's end
    before it started never runs, and pictures are added again later."""
    added: list[int] = []
    store = SimpleNamespace(legend_day=lambda *_: a_day())

    class Discord:
        async def add_picture(self, message: int, _png: bytes) -> None:
            added.append(message)

    async def rounds() -> None:
        asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(1))
        busy = threading.Event()
        loop = AlertLoop(store, Discord(), SITE)  # type: ignore[arg-type]
        clock = asyncio.get_running_loop().time
        loop._pictures.append(
            alerts.PendingPicture(1, {"battle_id": 1, "dark_picture": False}, clock() + 300))
        held = asyncio.create_task(asyncio.to_thread(busy.wait, 5))
        await asyncio.sleep(0.05)  # the one thread is busy
        loop._waiting.append((None, alerts.Waiting(clock() + 0.1, 0.0)))  # type: ignore[arg-type]
        await loop._add_pictures(list(loop._pictures))
        busy.set()
        await held
        loop._waiting.clear()
        await loop._add_pictures(list(loop._pictures))

    picture._DRAWER.submit(lambda: None).result(5)
    asyncio.run(rounds())
    assert added == [1]


def test_pictures_are_drawn_on_one_thread_with_only_a_few_waiting(monkeypatch) -> None:
    """Pictures asked for from any thread are drawn one at a time on the same
    thread, as memory freed on a thread stays kept for it; with 6 drawn or
    waiting, another is not drawn, and /stats never takes the 2 kept for
    attack alerts."""
    drawn_on, go = set(), threading.Event()
    picture._DRAWER.submit(lambda: None).result(5)  # earlier tests' drawing has ended

    def draw(day: dict, dark: bool, look: str) -> bytes:
        drawn_on.add(threading.get_ident())
        go.wait(5)
        return b"png"

    monkeypatch.setattr(picture, "draw", draw)
    with ThreadPoolExecutor(6) as askers:
        waiting = list(askers.map(lambda _: picture.drawing(a_day(), False), range(4)))
    with pytest.raises(picture.Busy):
        picture.drawing(a_day(), False)
    waiting += [picture.drawing(a_day(), False, alert=True) for _ in range(2)]
    for alert in (True, False):
        with pytest.raises(picture.Busy):
            picture.drawing(a_day(), False, alert=alert)
    go.set()
    assert [future.result(5) for future in waiting] == [b"png"] * 6
    assert len(drawn_on) == 1 and threading.get_ident() not in drawn_on
    assert picture.drawing(a_day(), False).result(5) == b"png"
    assert picture.drawing(a_day(), False, alert=True).result(5) == b"png"


def test_the_picture_is_added_to_the_alert_by_editing_it() -> None:
    """The picture goes into the bottom of the sent alert's box by an edit,
    which sends no second notification."""
    edits: list[dict] = []
    box = discord.Embed(description="🛡️ Wanderer  −40 🏆")

    async def edit(**change: object) -> None:
        edits.append(change)

    message = SimpleNamespace(embeds=[box], edit=edit)
    asyncio.run(DiscordMessenger(FakeClient(None)).add_picture(message, b"png"))  # type: ignore[arg-type]
    [change] = edits
    assert change["embed"].image.url == "attachment://legend-day.png"
    [file] = change["attachments"]  # type: ignore[misc]
    assert (file.filename, file.fp.read()) == ("legend-day.png", b"png")


def test_a_rate_limit_longer_than_a_dms_time_left_fails_it_at_once(monkeypatch) -> None:
    """100 seconds into a DM's 2 minutes, Discord rate limits it for 60
    seconds. The DM's one request carried its nonce, which Discord is asked
    to check for repeats, and it fails at once, asking for that wait, instead
    of waiting out the 20 seconds left."""

    async def scenario() -> tuple[list[dict], Unreachable]:
        async with stand_in_discord(monkeypatch, lambda _n: _rate_limited(60.0)) as (
            client,
            sends,
        ):
            with pytest.raises(Unreachable) as outage:
                await asyncio.wait_for(
                    DiscordMessenger(client).send_dm(
                        "100000000000000001", say("hi"), 7, 20.0
                    ),
                    5.0,
                )
        return sends, outage.value

    sends, outage = asyncio.run(scenario())
    assert [(body["nonce"], body["enforce_nonce"]) for body in sends] == [("7", True)]
    assert outage.retry_after == 60.0


def test_a_dm_cut_off_in_a_wait_for_all_of_discord_holds_up_no_later_one(
    monkeypatch,
) -> None:
    """Discord answers the first DM by asking the bot to wait 5 seconds
    before any request. That DM runs out of time first, as one does when its
    2 minutes end during the wait, and the next DM still goes out at once."""

    def answer(n: int) -> web.Response:
        return _rate_limited(5.0, everything=True) if n == 1 else delivered(n)

    async def scenario() -> list[dict]:
        async with stand_in_discord(monkeypatch, answer) as (client, sends):
            messenger = DiscordMessenger(client)
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(
                    messenger.send_dm("100000000000000001", say("hi"), 7, 10.0),
                    0.3,
                )
            await asyncio.wait_for(
                messenger.send_dm("100000000000000001", say("hi"), 8, 10.0), 2.0
            )
        return sends

    assert [body["nonce"] for body in asyncio.run(scenario())] == ["7", "8"]


class SeasonPages:
    """Player pages as Clash Lens reads them at a moment: every Legend day of
    that moment's Season so far, 3 three-stars in 4 attacks a day in the
    Season before `season_start`, 1 in 1 from it."""

    def __init__(self, season_start: datetime) -> None:
        self.season_start = season_start

    def player_page(self, _tag: str, now: datetime) -> dict:
        day = ranked_day_for(now)
        stars, attacks = (1, 1) if day.season_start == self.season_start else (3, 4)
        starts = [
            (day.season_start + timedelta(days=offset)).isoformat()
            for offset in range(day.day_number)
        ]
        return {
            "screen_ready": {
                "season": {
                    "start": day.season_start.isoformat(),
                    "current_day_number": day.day_number,
                },
                "season_day_starts": starts,
                "stats_day_starts": starts,
                "days": [
                    {"ranked_day_start": start, "attack_count": attacks,
                     "attack_three_star_count": stars}
                    for start in starts
                ],
            }
        }


def test_an_alert_rates_the_attacker_over_the_attacks_season() -> None:
    """The attacker's hit rate is the one for the Season of the attack,
    whether the bot reads it after the Reset that ended that Season or in a
    round that began before the Reset that started it."""
    season = ranked_day_for(datetime(2026, 10, 13, 12, tzinfo=UTC)).season_start
    alerts = AlertStore(None, SeasonPages(season))  # type: ignore[arg-type]
    last_day = season - timedelta(days=1)
    assert alerts.attacker("#8QQ", last_day, season + timedelta(minutes=2))["hit_rate"] == "75%"
    assert alerts.attacker("#8QQ", season, season - timedelta(seconds=1))["hit_rate"] == "100%"
    assert alerts.attacker("#8QQ", season, season + timedelta(hours=1))["hit_rate"] == "100%"


class ResetRound(AlertStore):
    """The alert reads with no database: a confirmation, then an attack on
    the Legend day starting at `reset`, the Season's second, are due. The
    attacker made 3 three-stars in 4 attacks the day before and none in 1
    attack that day."""

    def __init__(self, reset: datetime) -> None:
        super().__init__(None, self)  # type: ignore[arg-type]
        self.reset = reset

    def prune(self) -> None:
        pass

    def confirmations_due(self) -> list[dict]:
        return [{"account_id": 1, "discord_user_id": "1", "player_id": 2, "tag": "#2PP",
                 "name": "Wanderer", "confirm_requested_at": self.reset,
                 "colour": PLAYER_COLOURS[0]}]

    def due(self) -> list[dict]:
        return [{"account_id": 1, "discord_user_id": "1", "battle_id": 3,
                 "defender_player_id": 2, "defender_tag": "#2PP", "defender_name": "Wanderer",
                 "attacker_tag": "#8QQ", "attacker_name": "Drift", "stars": 2,
                 "destruction_percentage": 87, "trophies_lost": 24, "saved_at": self.reset,
                 "ranked_day_start": self.reset, "colour": PLAYER_COLOURS[0]}]

    def claim(self, delivery: object) -> int:
        return 3 if delivery.battle_id else 2  # type: ignore[attr-defined]

    def finish(self, *_outcome: object) -> None:
        pass

    def player_page(self, _tag: str, now: datetime) -> dict:
        day = ranked_day_for(now)
        results = {self.reset - timedelta(days=1): (3, 4), self.reset: (0, 1)}
        starts = [day.season_start + timedelta(days=offset) for offset in range(day.day_number)]
        return {
            "screen_ready": {
                "season": {
                    "start": day.season_start.isoformat(),
                    "current_day_number": day.day_number,
                },
                "season_day_starts": [start.isoformat() for start in starts],
                "stats_day_starts": [start.isoformat() for start in starts],
                "days": [
                    {"ranked_day_start": start.isoformat(),
                     "attack_three_star_count": results[start][0],
                     "attack_count": results[start][1]}
                    for start in starts
                ],
            }
        }


def test_an_alert_rates_the_attacker_as_of_when_it_is_written() -> None:
    """A round begins 30 seconds before a Reset, and the confirmation before
    the alert takes 90 seconds to send. The alert written after it counts
    the attacker's Legend day that Reset began: 3 three-stars in 5 attacks,
    not 3 in 4 as at the start of the round."""
    reset = ranked_day_for(datetime(2026, 10, 13, 12, tzinfo=UTC)).season_start + timedelta(
        days=1)
    moment = [reset - timedelta(seconds=30)]
    sent: list[Reply] = []

    class SlowDiscord:
        async def send_dm(self, _user: str, reply: Reply, _nonce: int, _left: float) -> None:
            sent.append(reply)
            moment[0] += timedelta(seconds=90)

    loop = AlertLoop(ResetRound(reset), SlowDiscord(), SITE, now=lambda: moment[0])
    assert asyncio.run(loop.tick()) == 2
    assert "🎯 **60%**" in sent[1].text.splitlines()


def test_only_an_attacker_with_no_saved_days_is_not_tracked_yet() -> None:
    """An attacker Clash Lens never read, or read with no days saved, is not
    tracked yet. One with days saved whose rate cannot be worked out now, as
    while today's result awaits publishing with no earlier Season on record,
    is unavailable. The attacker's clan, live rank and trophies at the
    battle's Reset come from the same page read."""
    day = datetime(2026, 10, 13, 5, tzinfo=UTC)

    def rate(page: dict | None) -> str:
        store = SimpleNamespace(player_page=lambda _tag, _now: page)
        return AlertStore(None, store).attacker("#8QQ", day, day)["hit_rate"]  # type: ignore[arg-type]

    saved = {"ranked_day_start": day.isoformat(), "attack_count": 4,
             "attack_three_star_count": 3}
    assert rate(None) == "not tracked yet"
    assert rate({"tag": "#8QQ", "state": "known"}) == "not tracked yet"
    assert rate({"screen_ready": {"season": None, "season_day_starts": [], "days": []}}) == (
        "not tracked yet")
    assert rate({"screen_ready": {"season": None, "season_day_starts": [day.isoformat()],
                                  "days": [saved]}}) == "Unavailable"
    page = {"clan": "Night", "rank": 9,
            "screen_ready": {"season": None, "season_day_starts": [day.isoformat()],
                             "days": [{**saved, "start_trophies": 5312}]}}
    store = SimpleNamespace(player_page=lambda _tag, _now: page)
    assert AlertStore(None, store).attacker("#8QQ", day, day) == {  # type: ignore[arg-type]
        "clan": "Night", "rank": 9, "start_trophies": 5312, "hit_rate": "Unavailable"}


def test_a_try_moves_a_logged_dm_to_sent_refused_waiting_or_failed() -> None:
    """Each try's answer, with 100 seconds left: taken is sent; refused keeps
    Discord's reason; not reached waits 10 seconds, doubling to at most 120
    and at least as long as Discord asked, if that ends before the DM's last
    moment, else it fails; a try cut off, or any other fault, fails it."""

    def step(error: Exception | None, wait: float = 0.0, left: float = 100.0) -> object:
        return alerts.after_try(error, wait, left, 1000.0, 10.0, 120.0)

    assert step(None) == alerts.Finished(alerts.Logged.SENT)
    assert step(Refused("dms_closed")) == alerts.Finished(alerts.Logged.REFUSED, "dms_closed")
    assert step(Unreachable()) == alerts.Waiting(1010.0, 10.0)
    assert step(Unreachable(), wait=10.0) == alerts.Waiting(1020.0, 20.0)
    assert step(Unreachable(), wait=80.0, left=200.0) == alerts.Waiting(1120.0, 120.0)
    assert step(Unreachable(30.0)) == alerts.Waiting(1030.0, 10.0)
    assert step(Unreachable(), wait=80.0) == alerts.Finished(alerts.Logged.FAILED)
    assert step(Unreachable(100.0)) == alerts.Finished(alerts.Logged.FAILED)
    assert step(TimeoutError()) == alerts.Finished(alerts.Logged.FAILED)
    assert step(RuntimeError("fault")) == alerts.Finished(alerts.Logged.FAILED)


def test_a_dm_discord_did_not_take_waits_and_is_tried_again_only_while_due(
    monkeypatch,
) -> None:
    """A confirmation and an alert, each logged before its first try, which
    Discord cannot reach: neither is finished, both wait. In the next round
    the confirmation, whose switch went off meanwhile, is logged failed with
    no other try; the alert is tried again with the same nonce, logged sent,
    and its picture waits."""
    monkeypatch.setattr(alerts, "RETRY_SECONDS", 0.0)
    tries: list[int] = []
    finished: list[tuple] = []
    new: list[bool] = [True]
    confirmation = {"account_id": 1, "player_id": 3, "discord_user_id": "1", "tag": "#3PP",
                    "name": "Drift", "confirm_requested_at": datetime(2026, 10, 12, 6, tzinfo=UTC),
                    "colour": PLAYER_COLOURS[0]}
    attack = {"account_id": 1, "defender_player_id": 2, "discord_user_id": "1",
              "defender_tag": "#2PP", "defender_name": "Wanderer", "attacker_tag": "#8QQ",
              "attacker_name": "Drift", "stars": 3, "destruction_percentage": 100,
              "trophies_lost": 40, "saved_at": datetime(2026, 10, 12, 6, tzinfo=UTC),
              "ranked_day_start": datetime(2026, 10, 12, 5, tzinfo=UTC), "battle_id": 7,
              "colour": PLAYER_COLOURS[0], "dark_picture": False}
    store = SimpleNamespace(
        prune=lambda: None,
        confirmations_due=lambda: [confirmation] if new[0] else [],
        due=lambda: [attack] if new[0] else [],
        attacker=lambda *_: {"clan": None, "rank": None, "start_trophies": None,
                             "hit_rate": "not tracked yet"},
        claim=lambda delivery: delivery.battle_id or 100,
        still_due=lambda delivery: delivery.battle_id is not None,
        finish=lambda *outcome: finished.append(outcome),
        legend_day=lambda *_: None,
    )

    class Discord:
        """Cannot be reached for each DM's first try."""

        async def send_dm(self, _user: str, _reply: Reply, nonce: int, _left: float) -> int:
            tries.append(nonce)
            if tries.count(nonce) == 1:
                raise Unreachable
            return nonce

    async def rounds() -> tuple[int, list[tuple], int, int]:
        loop = AlertLoop(store, Discord(), SITE)  # type: ignore[arg-type]
        waiting = await loop.tick()
        after_first = (list(finished), len(loop._waiting))
        new[0] = False
        return waiting, *after_first, await loop.tick(), len(loop._pictures)  # type: ignore[return-value]

    assert asyncio.run(rounds()) == (0, [], 2, 1, 1)
    assert tries == [100, 7, 7]
    assert finished == [(100, "failed", None), (7, "sent", None)]


def test_a_pending_picture_waits_for_its_battle_and_is_left_out_once_failed_or_expired(
    monkeypatch,
) -> None:
    """Three delivered alerts wait for their pictures. In the first round
    battle 1 is not saved into its Legend day yet, so it waits; reading
    battle 2's day fails, so it is left out; battle 3 stopped waiting before
    the round and is left out unread. In the next round battle 1 is saved
    and its picture is edited in; nothing waits after."""
    monkeypatch.setattr(picture, "draw", lambda *_: b"png")
    picture._DRAWER.submit(lambda: None).result(5)  # earlier tests' drawing has ended
    reads: list[int] = []
    added: list[int] = []
    saved = [False]

    def legend_day(alert: dict, _now: datetime) -> dict | None:
        reads.append(alert["battle_id"])
        if alert["battle_id"] == 2:
            raise RuntimeError("read failed")
        return a_day() if saved[0] else None

    store = SimpleNamespace(prune=lambda: None, confirmations_due=list, due=list,
                            legend_day=legend_day)

    class Discord:
        async def add_picture(self, message: int, _png: bytes) -> None:
            added.append(message)

    async def rounds() -> list[list[int]]:
        loop = AlertLoop(store, Discord(), SITE)  # type: ignore[arg-type]
        clock = asyncio.get_running_loop().time
        for battle in (1, 2, 3):
            loop._pictures.append(alerts.PendingPicture(
                battle, {"battle_id": battle, "dark_picture": False},
                clock() + (-1 if battle == 3 else 300)))
        waiting = []
        for saved[0] in (False, True):
            await loop.tick()
            waiting.append([pending.message for pending in loop._pictures])
        return waiting

    assert asyncio.run(rounds()) == [[1], []]
    assert reads == [1, 2, 1] and added == [1]
