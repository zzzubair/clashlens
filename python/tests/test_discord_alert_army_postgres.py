"""The army buttons of an attack alert end to end: saved game data through the
real worker, then the bot's alert loop, run as the bot's own database role,
sending through its real Discord client to a local stand-in for Discord.

Source: the request for Copy army and a link to the attacker's army on the
defense alert, behind a switch of its own that is off."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta

import psycopg
import pytest
from aiohttp import web
from discord_alerts_postgres_support import SITE, _switch
from discord_alerts_support import delivered, stand_in_discord
from discord_bot_postgres_support import DISCORD_ID, _account, _verify
from domain_test_support import as_api_role, as_bot_role, domain_database
from reset_scenarios_postgres_support import (
    SEASON,
    THROWER,
    Battle,
    Player,
    Story,
    _tag,
    day,
)

from bot.alerts import AlertLoop, AlertStore
from bot.discord_app import DiscordMessenger
from bot.store import Store
from clashlens.api_db import ApiDatabase

DAY = day(1)
HEROES = "h0p9e14_32d1x53u2x58-1x97s2x2"
COPY = "https://link.clashofclans.com/en?action=CopyArmy&army="


@contextmanager
def _alerts_for(
    connection_info: str, defender: str
) -> Iterator[tuple[ApiDatabase, ApiDatabase, int]]:
    """`defender` verified to an account with its attack alerts on: (API
    database, bot database, account)."""
    owner = ApiDatabase(connection_info)
    api = ApiDatabase(as_api_role(connection_info))
    bot = ApiDatabase(as_bot_role(connection_info))
    try:
        mine = _account(owner, "discord", DISCORD_ID, "drift")
        _verify(owner, mine, defender)
        assert _switch(api, mine, defender, True) == 200
        yield api, bot, mine
    finally:
        bot.close()
        api.close()
        owner.close()


def _loop(bot: ApiDatabase, client, *, armies: bool) -> AlertLoop:
    return AlertLoop(
        AlertStore(bot, Store(bot), armies=armies), DiscordMessenger(client), SITE,
        now=lambda: DAY + timedelta(hours=12),
    )


def _armies(role: str, battles: list[int]) -> dict[int, tuple[str | None, str]]:
    """What the alerts' army lookup gives that role for those battles: each
    one's army and the player whose report it comes from."""
    with psycopg.connect(role) as connection:
        return {
            battle: (army, tag)
            for battle, army, tag in connection.execute(
                "SELECT battle, army_share_code, army_tag FROM unnest(%s::bigint[]) AS battle,"
                " clashlens_discord_attack_alert_army(battle)",
                (battles,),
            )
        }


def _buttons(message: dict) -> dict[str, str]:
    return {
        button["label"]: button["url"]
        for row in message.get("components", [])
        for button in row["components"]
    }


def _open_battle(message: dict) -> tuple[str, int]:
    """The alert's Open battle link: its page and its battle."""
    stats = message["embeds"][0]["fields"][0]["value"]
    page, battle = re.search(r"\[Open battle\]\((\S+)#battle-(\d+)\)", stats).groups()
    return page, int(battle)


def test_an_alert_opens_the_army_that_hit_only_with_the_switch_on(
    database_url: str, archive_server, monkeypatch
) -> None:
    """With the switch off an alert has no buttons. With it on, two defenses
    by different armies, saved together, each get their own army's Copy army
    and a View army to their own battle, and the picture's edit leaves the
    buttons alone. A defense with no army, one whose army cannot be read, and
    one alerted on while the database refuses the army read still send their
    alert, with Open battle and no buttons. The army lookup the alerts use
    answers the bot only while the defender's alerts are on, and never the
    website's role."""
    defender = "#2PP"
    edits: list[dict] = []
    pictured: list[dict] = []
    with domain_database(database_url) as connection_info:
        story = Story(connection_info, archive_server, monkeypatch, {defender: Player(defender)})
        story.reset(DAY, {defender: (5000, SEASON)})
        story.reads(DAY + timedelta(minutes=20), {defender: 5000})
        story.run_worker()

        def attacked(hour: int, *hits: tuple[int, str]) -> None:
            story.players[defender].battles += [
                Battle(DAY + timedelta(hours=hour, minutes=10 * n), -lost, False, army=army)
                for n, (lost, army) in enumerate(hits)
            ]
            story.read(defender, DAY + timedelta(hours=hour + 1))
            story.run_worker()

        def allow_army_read(allowed: bool) -> None:
            change = "GRANT EXECUTE ON FUNCTION {} TO" if allowed else "REVOKE EXECUTE ON FUNCTION {} FROM"
            with psycopg.connect(connection_info, autocommit=True) as connection:
                connection.execute(
                    change.format("clashlens_discord_attack_alert_army(bigint)")
                    + " clashlens_discord_bot"
                )

        with _alerts_for(connection_info, defender) as (api, bot, mine):

            async def scenario() -> list[dict]:
                def answer(n: int) -> web.Response:
                    return delivered(n, embeds=sends[-1].get("embeds", []))

                async with stand_in_discord(monkeypatch, answer, edits) as (client, sends):
                    off, on = (_loop(bot, client, armies=armies) for armies in (False, True))
                    await off.tick()
                    await asyncio.to_thread(attacked, 1, (30, THROWER))
                    await off.tick()
                    await asyncio.to_thread(attacked, 3, (20, THROWER), (10, HEROES))
                    await on.tick()
                    await on.tick()
                    pictured.extend(edits)
                    await asyncio.to_thread(attacked, 5, (16, ""), (8, "no army"))
                    await on.tick()
                    await asyncio.to_thread(allow_army_read, False)
                    await asyncio.to_thread(attacked, 7, (40, THROWER))
                    await on.tick()
                return sends

            _confirmation, *alerts = asyncio.run(scenario())
            allow_army_read(True)
            by_loss = {body["embeds"][0]["title"].split("−")[1]: body for body in alerts}
            battles = {lost: _open_battle(body)[1] for lost, body in by_loss.items()}
            hit_by = _armies(as_bot_role(connection_info), list(battles.values()))
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                _armies(as_api_role(connection_info), list(battles.values()))
            assert _switch(api, mine, defender, False) == 200
            after_off = _armies(as_bot_role(connection_info), list(battles.values()))

    assert len(alerts) == len(by_loss) == len(set(battles.values())) == 6
    page = f"https://clashlens.test/players/%232PP?day={DAY.date().isoformat()}"
    assert {_open_battle(body)[0] for body in alerts} == {page}
    assert {lost: _buttons(body) for lost, body in by_loss.items()} == {
        "30": {},
        "20": {
            "Copy army": COPY + THROWER,
            "View army": f"{page}&army={battles['20']}#battle-{battles['20']}",
        },
        "10": {
            "Copy army": COPY + HEROES,
            "View army": f"{page}&army={battles['10']}#battle-{battles['10']}",
        },
        "16": {},
        "8": {},
        "40": {},
    }
    assert {lost for lost, body in by_loss.items() if "components" in body} == {"20", "10"}
    assert sorted(_open_battle(edit)[1] for edit in pictured) == sorted(
        [battles["20"], battles["10"]]
    )
    assert all("components" not in edit and edit["embeds"][0]["image"] for edit in pictured)
    assert {lost: (hit_by[battle][0] or "", hit_by[battle][1]) for lost, battle in battles.items()} == {
        "30": (THROWER, defender), "20": (THROWER, defender), "10": (HEROES, defender),
        "16": ("", defender), "8": ("no army", defender), "40": (THROWER, defender),
    }
    assert after_off == {}


def test_an_alert_from_the_attackers_report_keeps_that_reports_army(
    database_url: str, archive_server, monkeypatch
) -> None:
    """Clash Lens can read the attacker's log before the defender's. The
    alert then shows the attacker's report, Copy army has its army, and View
    army opens the attacker's page, the only one with that battle. The
    defender's own report, with another result and army, saved right after the
    bot reads its due alerts, changes none of that. The army lookup the
    alerts use gives nothing for the attacker's other battle, against a
    player with no alerts on."""
    attacker, defender = "#2PP", f"#{_tag(1)}"
    with domain_database(database_url) as connection_info:
        story = Story(connection_info, archive_server, monkeypatch, {
            attacker: Player(attacker),
            defender: Player(defender, [
                Battle(DAY + timedelta(hours=1), -16, False, army=THROWER, opponent_tag=attacker),
            ]),
        })
        story.reset(DAY, {attacker: (5000, SEASON)})
        story.reads(DAY + timedelta(minutes=20), {attacker: 5000})
        story.run_worker()
        with psycopg.connect(connection_info, autocommit=True) as connection:
            connection.execute(
                "INSERT INTO players (normalized_tag, active) VALUES (%s, false)", (defender,)
            )
        with _alerts_for(connection_info, defender) as (_api, bot, _mine):
            story.players[attacker].battles = [
                Battle(DAY + timedelta(hours=1), 40, True, army=HEROES),
                Battle(DAY + timedelta(hours=2), 30, True, army=THROWER),
            ]
            story.read(attacker, DAY + timedelta(hours=3))
            story.run_worker()
            with psycopg.connect(connection_info) as connection:
                battles = [row[0] for row in connection.execute("SELECT id FROM legend_battles")]
            before = _armies(as_bot_role(connection_info), battles)

            late = [defender]
            execute = psycopg.Connection.execute

            def then_the_defenders_report(connection, query, *rest, **options):
                answer = execute(connection, query, *rest, **options)
                if late and "clashlens_discord_attack_alerts_due" in str(query):
                    story.read(late.pop(), DAY + timedelta(hours=3))
                    story.run_worker()
                return answer

            async def scenario() -> list[dict]:
                async with stand_in_discord(monkeypatch, delivered) as (client, sends):
                    with monkeypatch.context() as patched:
                        patched.setattr(psycopg.Connection, "execute", then_the_defenders_report)
                        await _loop(bot, client, armies=True).tick()
                return sends

            sends = asyncio.run(scenario())
            after = _armies(as_bot_role(connection_info), battles)

    [alert] = [body for body in sends if "Attacker stats" in json.dumps(body)]
    page, battle = _open_battle(alert)
    query = f"?day={DAY.date().isoformat()}"
    assert len(battles) == 2
    assert before == {battle: (HEROES, attacker)}
    assert after == {battle: (THROWER, defender)}
    assert alert["embeds"][0]["title"].endswith("−40")
    assert page == SITE.player(defender) + query
    assert _buttons(alert) == {
        "Copy army": COPY + HEROES,
        "View army": f"{SITE.player(attacker)}{query}&army={battle}#battle-{battle}",
    }
