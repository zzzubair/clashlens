"""Test DMs for the site owner, to see a change to the bot's DMs in Discord
before it ships: an attack alert or a Legend day summary, worded as the
alert and summary loops word them, each starting with TEST.

    python -m bot test-dm alert TAG --account ID --discord ID [--battle ID]
        [--picture FILE] [--note WORDS]
    python -m bot test-dm summary TAG [TAG ...] --account ID --discord ID [--note WORDS]

Every DM goes to the Discord connected to the site owner's Clash Lens
account (site_owner_accounts, migration 0138) and to no one else. Nothing
is sent unless exactly one site owner has Discord connected and it is the
Clash Lens account `--account` with the Discord user `--discord`, named by
the person running it each time rather than kept in this public code, so a
changed owner or Discord connection gets nothing.

`alert` sends the alert of the defense of TAG that `--battle` names, or of
its newest saved one, then adds the picture of that Legend day by editing
the DM, as the alert loop does: drawn as the loop draws it, in the owner's
chosen theme, or the PNG in FILE ("-" reads standard input), of at most
`PICTURE_BYTES`, to try a new picture before it ships. It has the army
buttons while CLASHLENS_DISCORD_ALERT_ARMY_ENABLED is true for this command,
whatever the running bot's setting. `summary` sends the
summary of the Legend day the latest Reset ended for the players named,
whatever their summary switches say. `--note` adds a few words after TEST.

The database is opened read only: no delivery is logged, so the loops send
their own DMs as before. Each DM is printed as soon as Discord takes it, and
each picture once added, so a run that stops part way says what went; one
Discord did not confirm may or may not have arrived, and is never tried
again. A DM or picture may take `SEND_SECONDS`, discord.py's own waits and
tries again included.
"""

from __future__ import annotations

import argparse
import asyncio
import secrets
import sys
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager, nullcontext
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

import discord
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from clashlens.api_db import ApiDatabase

from . import picture, replies
from .alerts import AlertStore, Messenger, Refused, Unreachable
from .commands import tag_text
from .discord_app import DiscordMessenger
from .replies import Reply, Site
from .store import Store, link_colours
from .summaries import Summaries

SEND_SECONDS = 60.0
PICTURE_BYTES = 8 * 2**20
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


class NotSent(Exception):
    """Why the test DMs stopped: before any was sent, or part way, naming
    the DM Discord refused or did not confirm, or the picture not added."""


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


def site_owner(database: ApiDatabase, account_id: int, discord_user_id: str) -> Owner:
    """The site owner's account, its Discord user and picture theme, when the
    one site owner with Discord connected is `account_id` with Discord user
    `discord_user_id`."""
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
    owner = Owner(int(rows[0][0]), str(rows[0][1]), bool(rows[0][2]))
    if (owner.account_id, owner.discord_user_id) != (account_id, discord_user_id):
        raise NotSent("the site owner's account or Discord is not the one named")
    return owner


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
    """Test DMs to the site owner, who must be account `account_id` with
    Discord user `discord_user_id` (`site_owner`). `report` hears what went
    and its message, as each DM is taken or picture added."""

    def __init__(
        self, messenger: Messenger, database: ApiDatabase, site: Site, account_id: int,
        discord_user_id: str, *, report: Callable[[str, Any], None],
        now: Any = lambda: datetime.now(UTC), armies: bool = False,
    ) -> None:
        self.owner = site_owner(database, account_id, discord_user_id)
        self.messenger = messenger
        self.store = Store(database)
        self.alerts = AlertStore(database, self.store)
        self.summaries = Summaries(database, self.store, site, now=now)
        self.site = site
        self.report = report
        self.now = now
        self.armies = armies

    async def _send(self, reply: Reply, what: str) -> Any:
        try:
            message = await asyncio.wait_for(
                self.messenger.send_dm(
                    self.owner.discord_user_id, reply, secrets.token_hex(8), SEND_SECONDS
                ),
                SEND_SECONDS,
            )
        except Refused as error:
            raise NotSent(f"Discord refused {what} ({error.reason})") from error
        except (Unreachable, TimeoutError) as error:
            raise NotSent(
                f"Discord did not confirm {what}, which may or may not have arrived"
            ) from error
        self.report(f"sent the site owner {what}", message)
        return message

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
            "army_share_code": event.get("army_share_code") if self.armies else None,
            "army_tag": page["tag"],
        }
        attacker = self.alerts.attacker(event["opponent"]["tag"], start, now)
        with self.store.database.pool.connection() as connection:
            colour = link_colours(connection, self.owner.account_id).get(page["tag"], replies.GOLD)
        reply = replies.attack_alert(self.site, alert, attacker, colour)
        return reply, event, picture.legend_day(page, start, event["battle_id"])

    async def alert(
        self, tag: str, *, battle: str | None = None, png: bytes | None = None,
        note: str | None = None,
    ) -> None:
        """Send the alert of TAG's defense, then add its picture."""
        reply, event, day = await asyncio.to_thread(self._alert, tag_text(tag), battle)
        message = await self._send(
            labelled(reply, note), f"a TEST alert, battle {event['battle_id']}"
        )
        if png is None and day is not None:
            png = await asyncio.wrap_future(
                picture.drawing(day, self.owner.dark_picture, alert=True)
            )
        if png is None:
            return
        try:
            await asyncio.wait_for(self.messenger.add_picture(message, png), SEND_SECONDS)
        except Exception as error:
            raise NotSent(f"the alert above went; its picture may not have: {error!r}") from error
        self.report("added its picture", message)

    async def summary(self, tags: list[str], *, note: str | None = None) -> None:
        """Send the summary of the day the latest Reset ended for `tags`."""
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
        for part, (reply, _) in enumerate(summary.parts, 1):
            await self._send(
                labelled(reply, note), f"a TEST summary, part {part} of {len(summary.parts)}"
            )


def _printed(what: str, message: discord.Message) -> None:
    print(f"{what}: {message.jump_url}", flush=True)


@asynccontextmanager
async def connected(
    token: str, database_url: str, origin: str, account_id: int, discord_user_id: str,
    *, armies: bool = False,
) -> AsyncIterator[OwnerDms]:
    """Test DMs sent by the bot, logged in to Discord's API only, with no
    live connection, as `python -m bot register` logs in, once the site owner
    is the one named."""
    database = ApiDatabase(read_only(database_url), min_size=1, max_size=2)
    try:
        client = discord.Client(
            intents=discord.Intents.none(), allowed_mentions=discord.AllowedMentions.none()
        )
        test = await asyncio.to_thread(
            OwnerDms, DiscordMessenger(client), database, Site(origin), account_id,
            discord_user_id, report=_printed, armies=armies,
        )
        async with client:
            await client.login(token)
            yield test
    finally:
        database.close()


def png_file(path: str) -> bytes:
    """The PNG at `path`, "-" for standard input, refused unread past
    `PICTURE_BYTES` or when it does not start as a PNG does."""
    try:
        with nullcontext(sys.stdin.buffer) if path == "-" else open(path, "rb") as file:
            data = file.read(PICTURE_BYTES + 1)
    except OSError as error:
        raise argparse.ArgumentTypeError(f"cannot read {path}: {error.strerror}") from error
    if len(data) > PICTURE_BYTES:
        raise argparse.ArgumentTypeError(f"{path} is over {PICTURE_BYTES // 2**20} MiB")
    if not data.startswith(PNG_SIGNATURE):
        raise argparse.ArgumentTypeError(f"{path} is not a PNG")
    return data


def add_arguments(parser: argparse.ArgumentParser) -> None:
    owner = argparse.ArgumentParser(add_help=False)
    owner.add_argument(
        "--account", type=int, required=True, help="the site owner's Clash Lens account id"
    )
    owner.add_argument(
        "--discord", required=True, help="the site owner's Discord user id; nothing else gets DMs"
    )
    owner.add_argument("--note")
    kinds = parser.add_subparsers(dest="kind", required=True)
    alert = kinds.add_parser("alert", parents=[owner], help="an attack alert with its picture")
    alert.add_argument("tag")
    alert.add_argument("--battle", help="the defense's battle id; the newest when left out")
    alert.add_argument("--picture", type=png_file, help='a PNG to show instead; "-" reads stdin')
    summary = kinds.add_parser(
        "summary", parents=[owner], help="the latest Reset's Legend day summary"
    )
    summary.add_argument("tags", nargs="+", metavar="tag")


async def run(
    token: str, database_url: str, origin: str, arguments: argparse.Namespace,
    *, armies: bool = False,
) -> int:
    try:
        async with connected(
            token, database_url, origin, arguments.account, arguments.discord, armies=armies
        ) as test:
            if arguments.kind == "alert":
                await test.alert(
                    arguments.tag, battle=arguments.battle, png=arguments.picture,
                    note=arguments.note,
                )
            else:
                await test.summary(arguments.tags, note=arguments.note)
    except NotSent as error:
        print(
            f"bot: test DMs stopped; only those Discord confirmed are printed above: {error}",
            file=sys.stderr,
        )
        return 1
    return 0
