"""Test DMs for the site owner, to see a change to the bot's DMs in Discord
before it ships: an attack alert or a Legend day summary, worded as the
alert and summary loops word them, each starting with TEST.

    python -m bot test-dm alert TAG [--battle ID] [--picture FILE] [--note WORDS]
    python -m bot test-dm summary TAG [TAG ...] [--note WORDS]

Every DM goes to the Discord connected to the site owner's Clash Lens
account (site_owner_accounts, migration 0138) and to no one else: nothing
names who gets it, and unless exactly one site owner has Discord connected
nothing is sent.

`alert` sends the alert of the defense of TAG that `--battle` names, or of
its newest saved one, then adds the picture of that Legend day by editing
the DM, as the alert loop does: drawn as the loop draws it, in the owner's
chosen theme, or the PNG in FILE ("-" reads standard input), to try a new
picture before it ships. `summary` sends the summary of the Legend day the
latest Reset ended for the players named, whatever their summary switches
say. `--note` adds a few words after TEST.

The database is opened read only: no delivery is logged, so the loops send
their own DMs as before.
"""

from __future__ import annotations

import argparse
import asyncio
import secrets
import sys
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

import discord
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from clashlens.api_db import ApiDatabase

from . import picture, replies
from .alerts import AlertStore, Messenger
from .commands import tag_text
from .discord_app import DiscordMessenger
from .replies import Reply, Site
from .store import Store, link_colours
from .summaries import Summaries

SEND_SECONDS = 60.0


class NotSent(Exception):
    """Why no test DM was sent."""


@dataclass(frozen=True)
class Owner:
    account_id: int
    discord_user_id: str
    dark_picture: bool


def read_only(database_url: str) -> str:
    """`database_url` with every transaction read only, keeping its own options."""
    options = conninfo_to_dict(database_url).get("options") or ""
    return make_conninfo(
        database_url, options=f"{options} -c default_transaction_read_only=on".strip()
    )


def site_owner(database: ApiDatabase) -> Owner:
    """The site owner's account, its Discord user and picture theme."""
    with database.pool.connection() as connection:
        rows = connection.execute(
            """
            SELECT owner.account_id, identity.provider_subject, EXISTS (
                SELECT 1 FROM discord_alert_dark_picture AS dark
                WHERE dark.account_id = owner.account_id
            )
            FROM site_owner_accounts AS owner
            JOIN account_provider_identities AS identity
                ON identity.account_id = owner.account_id AND identity.provider = 'discord'
            """
        ).fetchall()
    if len(rows) != 1:
        raise NotSent(
            f"test DMs go only to the site owner, and {len(rows)} site owners"
            " have Discord connected, not 1"
        )
    account_id, discord_user_id, dark = rows[0]
    return Owner(int(account_id), str(discord_user_id), bool(dark))


def labelled(reply: Reply, note: str | None) -> Reply:
    """`reply` with TEST, and `note`, starting the line a phone's
    notification shows: an alert box's title, else the notice."""
    label = f"TEST ({note})" if note else "TEST"
    if reply.boxed:
        return replace(reply, title=f"{label} · {reply.title}")
    return replace(reply, notice=f"{label} · {reply.notice}" if reply.notice else label)


def _defense(
    page: Mapping[str, Any], battle: str | None
) -> tuple[datetime, Mapping[str, Any]] | None:
    """The start of the Legend day of the defense `battle` names, or of the
    newest one saved, and that defense. Each day lists its defenses oldest
    first."""
    days = sorted(
        (page.get("screen_ready") or {}).get("days", ()),
        key=lambda day: datetime.fromisoformat(day["ranked_day_start"]),
        reverse=True,
    )
    for day in days:
        for event in reversed(day["defense_events"]):
            if battle is None or event["battle_id"] == battle:
                return datetime.fromisoformat(day["ranked_day_start"]), event
    return None


class OwnerDms:
    """Test DMs to the site owner. Each DM may take `SEND_SECONDS`,
    discord.py's own waits and tries again included."""

    def __init__(
        self, messenger: Messenger, database: ApiDatabase, site: Site, owner: Owner,
        *, now: Any = lambda: datetime.now(UTC),
    ) -> None:
        self.messenger = messenger
        self.store = Store(database)
        self.alerts = AlertStore(database, self.store)
        self.summaries = Summaries(database, self.store, site, now=now)
        self.site = site
        self.owner = owner
        self.now = now

    async def _send(self, reply: Reply) -> Any:
        return await self.messenger.send_dm(
            self.owner.discord_user_id, reply, secrets.token_hex(8), SEND_SECONDS
        )

    def _alert(
        self, tag: str, battle: str | None
    ) -> tuple[Reply, Mapping[str, Any], dict[str, Any] | None]:
        """The alert of the defense, its battle and the picture's day."""
        now = self.now()
        page = self.store.player_page(tag, now)
        if page is None:
            raise NotSent(f"Clash Lens has no player {tag}")
        found = _defense(page, battle)
        if found is None:
            raise NotSent(f"no saved defense of {tag}" + (f" is battle {battle}" if battle else ""))
        start, event = found
        alert = {
            "defender_tag": page["tag"],
            "defender_name": page["name"],
            "attacker_name": event["opponent"]["name"] or event["opponent"]["tag"],
            "stars": event["stars"],
            "destruction_percentage": event["destruction_percentage"],
            "trophies_lost": -event["trophy_change"],
            "battle_id": int(event["battle_id"]),
            "ranked_day_start": start,
        }
        attacker = self.alerts.attacker(event["opponent"]["tag"], start, now)
        with self.store.database.pool.connection() as connection:
            colour = link_colours(connection, self.owner.account_id).get(page["tag"], replies.GOLD)
        reply = replies.attack_alert(self.site, alert, attacker, colour)
        return reply, event, picture.legend_day(page, start, event["battle_id"])

    async def alert(
        self, tag: str, *, battle: str | None = None, png: bytes | None = None,
        note: str | None = None,
    ) -> tuple[Any, str]:
        """Send the alert of TAG's defense with its picture; the DM and the
        battle's id."""
        reply, event, day = await asyncio.to_thread(self._alert, tag_text(tag), battle)
        message = await self._send(labelled(reply, note))
        if png is None and day is not None:
            png = await asyncio.wrap_future(
                picture.drawing(day, self.owner.dark_picture, alert=True)
            )
        if png is not None:
            await self.messenger.add_picture(message, png)
        return message, event["battle_id"]

    async def summary(self, tags: list[str], *, note: str | None = None) -> list[Any]:
        """Send the summary of the day the latest Reset ended for `tags`; its DMs."""
        summary = await asyncio.to_thread(
            self.summaries.latest, self.owner.account_id, self.owner.discord_user_id,
            [tag_text(tag) for tag in tags],
        )
        if summary is None:
            raise NotSent(
                "the latest Reset's Daily board is not published yet, or the days"
                " could not be read (see the log above)"
            )
        if not summary.parts:
            raise NotSent("none of these players has a finished day ending at the latest Reset")
        return [await self._send(labelled(reply, note)) for reply, _ in summary.parts]


@asynccontextmanager
async def connected(token: str, database_url: str, origin: str) -> AsyncIterator[OwnerDms]:
    """Test DMs sent by the bot, logged in to Discord's API only, with no
    live connection, as `python -m bot register` logs in."""
    database = ApiDatabase(read_only(database_url), min_size=1, max_size=2)
    try:
        owner = await asyncio.to_thread(site_owner, database)
        client = discord.Client(
            intents=discord.Intents.none(), allowed_mentions=discord.AllowedMentions.none()
        )
        async with client:
            await client.login(token)
            yield OwnerDms(DiscordMessenger(client), database, Site(origin), owner)
    finally:
        database.close()


def add_arguments(parser: argparse.ArgumentParser) -> None:
    kinds = parser.add_subparsers(dest="kind", required=True)
    alert = kinds.add_parser("alert", help="an attack alert with its picture")
    alert.add_argument("tag")
    alert.add_argument("--battle", help="the defense's battle id; the newest when left out")
    alert.add_argument(
        "--picture", type=argparse.FileType("rb"), help='a PNG to show instead; "-" reads stdin'
    )
    alert.add_argument("--note")
    summary = kinds.add_parser("summary", help="the latest Reset's Legend day summary")
    summary.add_argument("tags", nargs="+", metavar="tag")
    summary.add_argument("--note")


async def run(token: str, database_url: str, origin: str, arguments: argparse.Namespace) -> int:
    try:
        async with connected(token, database_url, origin) as test:
            if arguments.kind == "alert":
                png = arguments.picture.read() if arguments.picture else None
                message, battle = await test.alert(
                    arguments.tag, battle=arguments.battle, png=png, note=arguments.note
                )
                print(f"sent the site owner a TEST alert, battle {battle}: {message.jump_url}")
            else:
                for message in await test.summary(arguments.tags, note=arguments.note):
                    print(f"sent the site owner a TEST summary: {message.jump_url}")
    except NotSent as error:
        print(f"bot: no test DM sent: {error}", file=sys.stderr)
        return 1
    return 0
