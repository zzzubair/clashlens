"""The owner's test DMs end to end (`python -m bot test-dm`): saved game data
through the real worker to a published Daily board, then the test DM code,
run as the bot's own database role, sending to a fake Discord. Test DMs
must never reach anyone but the site owner, so a changed owner or Discord
connection gets nothing; and a run cut short must say which DMs went, so
nobody sends one twice."""

from __future__ import annotations

import asyncio
from datetime import timedelta

import psycopg
import pytest
from discord_alerts_postgres_support import SITE, FakeDiscord, _summary_switch, _switch
from discord_bot_postgres_support import DISCORD_ID, _account, _verify
from domain_test_support import as_api_role, as_bot_role, domain_database
from owner_test_support import _record_owner
from reset_scenarios_postgres_support import (
    SEASON,
    THROWER,
    Player,
    Story,
    attacks,
    day,
    defenses,
)

from bot import test_dm
from bot.test_dm import NotSent, OwnerDms, read_only
from clashlens.api_db import ApiDatabase

FULL = "#2PP"
OWNER_DISCORD_ID = "100000000000000009"


def test_test_dms_go_to_the_named_site_owner_alone_marked_test_and_logged_nowhere(
    database_url: str, archive_server, monkeypatch
) -> None:
    """The Season that started on 5 October 2026. FULL is verified to
    another Clasher's account with Discord connected, its attack alerts and
    summary on; the site owner's account has Discord connected and no
    players. Before the owner is recorded, or with any other account or
    Discord named, nothing can be sent. Then the alert of FULL's newest
    defense, Day 2's last, once with the picture the alert loop draws and
    once with a picture handed in, and the summary of Day 2 go to the
    owner's Discord only, each starting with TEST and reported as it goes,
    and neither delivery log gains a row, so the loops' own DMs are
    unchanged. The first alert is sent with the army switch on, so it alone
    has the army buttons. An alert whose picture edit is cut off is still reported,
    and a send Discord leaves unanswered stops within `SEND_SECONDS`."""
    day_1, day_2, day_3 = day(1), day(2), day(3)
    with domain_database(database_url) as connection_info:
        story = Story(connection_info, archive_server, monkeypatch, {FULL: Player(FULL)})
        story.players[FULL].battles = (
            attacks(day_1, 40, 40, 40, 30) + defenses(day_1, *[10] * 8)
            + attacks(day_2, 40, 40, 20) + defenses(day_2, *[10] * 7, 40, army=THROWER)
        )
        story.reset(day_1, {FULL: (5000, SEASON)})
        story.reads(day_1 + timedelta(minutes=20), {FULL: 5000})
        story.run_worker()
        story.reads(day_2 - timedelta(minutes=10), {FULL: 5070})
        story.reset(day_2, {FULL: (5070, SEASON)})
        story.reads(day_2 + timedelta(minutes=20), {FULL: 5070})
        story.wait(timedelta(hours=1))
        story.reads(day_3 - timedelta(minutes=10), {FULL: 5060})
        story.reset(day_3, {FULL: (5060, SEASON)})
        story.reads(day_3 + timedelta(minutes=20), {FULL: 5060})
        story.run_worker()
        story.wait(timedelta(hours=1))
        assert story.served_board(day_3) is not None

        owner = ApiDatabase(connection_info)
        api = ApiDatabase(as_api_role(connection_info))
        bot = ApiDatabase(read_only(as_bot_role(connection_info)))
        discord = FakeDiscord()
        reported = []

        def owner_dms(
            account_id: int, discord_user_id: str, *, armies: bool = False
        ) -> OwnerDms:
            return OwnerDms(
                discord, bot, SITE, account_id, discord_user_id,
                report=lambda _, message: reported.append(message),
                now=lambda: day_3 + timedelta(minutes=30), armies=armies,
            )

        async def cut_off(_message, _png) -> None:
            raise TimeoutError

        async def unanswered(*_) -> str:
            await asyncio.sleep(2)
            return "answered too late"

        try:
            other = _account(owner, "discord", DISCORD_ID, "drift")
            _verify(owner, other, FULL)
            assert _switch(api, other, FULL, True) == 200
            assert _summary_switch(api, other, FULL, True) == 200
            site = _account(owner, "discord", OWNER_DISCORD_ID, "keeper")
            with pytest.raises(NotSent):
                owner_dms(site, OWNER_DISCORD_ID)
            _record_owner(connection_info, site)
            for named in ((site, DISCORD_ID), (other, OWNER_DISCORD_ID), (other, DISCORD_ID)):
                with pytest.raises(NotSent):
                    owner_dms(*named)

            test = owner_dms(site, OWNER_DISCORD_ID)
            asyncio.run(owner_dms(site, OWNER_DISCORD_ID, armies=True).alert(FULL))
            asyncio.run(test.alert(FULL, png=b"handed-in picture", note="mock"))
            asyncio.run(test.summary([FULL]))
            with psycopg.connect(connection_info) as connection:
                logged = connection.execute(
                    "SELECT (SELECT count(*) FROM discord_attack_alert_deliveries),"
                    " (SELECT count(*) FROM discord_day_summary_deliveries)"
                ).fetchone()
            sent = list(discord.tries)

            discord.add_picture = cut_off
            with pytest.raises(NotSent):
                asyncio.run(test.alert(FULL))
            picture_cut_off = (list(reported), discord.tries[-1])
            monkeypatch.setattr(test_dm, "SEND_SECONDS", 0.1)
            discord.send_dm = unanswered
            with pytest.raises(NotSent):
                asyncio.run(test.summary([FULL]))
        finally:
            bot.close()
            api.close()
            owner.close()

    assert [user for user, _ in discord.sent] == [OWNER_DISCORD_ID] * 4
    alert, mock, summary, _ = (reply for _, reply in discord.sent)
    assert alert.title.startswith("TEST ") and "40" in alert.title
    assert mock.title.startswith("TEST (mock) ") and "40" in mock.title
    assert [link.label for link in alert.links] == ["Copy army", "View army"]
    assert alert.links[0].url.endswith(f"army={THROWER}")
    assert alert.links[1].url.startswith("https://clashlens.test/players/%232PP?")
    assert mock.links == ()
    assert summary.notice.startswith("TEST ") and "Day 2" in summary.notice
    drawn, handed, summarised = sent
    [(drawn_message, png), (handed_message, handed_png)] = discord.pictures
    assert (drawn_message, handed_message) == (drawn, handed)
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    assert handed_png == b"handed-in picture"
    assert logged == (0, 0)
    reported_before_cut_off, cut_off_alert = picture_cut_off
    assert reported_before_cut_off == [drawn, drawn, handed, handed, summarised, cut_off_alert]
    assert reported == reported_before_cut_off
