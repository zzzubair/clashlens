"""Start the Clash Lens Discord bot.

    python -m bot run         answer slash commands until stopped
    python -m bot register    send the commands to Discord
    python -m bot test-dm     send the site owner a TEST alert or summary (see test_dm)

The bot opens one connection out to Discord and serves nothing itself.
Settings come from the environment:

    CLASHLENS_DISCORD_BOT_TOKEN_FILE  file holding the bot token
    CLASHLENS_DATABASE_URL_FILE       file holding the database address
    CLASHLENS_PUBLIC_ORIGIN           the website, for links in replies
    CLASHLENS_DISCORD_ALERT_ARMY_ENABLED
                                      "true" adds Copy army and View army to
                                      attack alerts; off when left out

While it runs it also sends the attack alert and Legend day summary DMs
Clashers turned on.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit

from clashlens.api_db import ApiDatabase
from clashlens.bootstrap import BootstrapError, read_secret_file
from clashlens.filesystem import SECRET_FILE_MAX_BYTES, read_small_file

from . import test_dm
from .alerts import AlertLoop, AlertStore
from .commands import Commands
from .discord_app import READ_SLOTS, DiscordMessenger, build_client
from .replies import Site
from .store import Store
from .summaries import Summaries, SummaryLoop

log = logging.getLogger("clashlens.bot")


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Config:
    token_file: str
    database_url_file: str
    origin: str
    alert_armies: bool


def load_config(environ: Mapping[str, str]) -> Config:
    values = {
        name: environ.get(name, "").strip()
        for name in (
            "CLASHLENS_DISCORD_BOT_TOKEN_FILE",
            "CLASHLENS_DATABASE_URL_FILE",
            "CLASHLENS_PUBLIC_ORIGIN",
        )
    }
    missing = [name for name, value in values.items() if not value]
    if missing:
        raise ConfigError(f"missing settings: {', '.join(missing)}")
    origin = values["CLASHLENS_PUBLIC_ORIGIN"]
    parts = urlsplit(origin)
    if parts.scheme not in {"https", "http"} or not parts.netloc or parts.path not in {"", "/"}:
        raise ConfigError("CLASHLENS_PUBLIC_ORIGIN must be one website origin, like https://example.com")
    return Config(
        values["CLASHLENS_DISCORD_BOT_TOKEN_FILE"],
        values["CLASHLENS_DATABASE_URL_FILE"],
        origin.rstrip("/"),
        environ.get("CLASHLENS_DISCORD_ALERT_ARMY_ENABLED", "").strip() == "true",
    )


def read_token(path: str) -> str:
    """The bot token, checked for shape only; it is never printed or logged."""
    try:
        token = read_small_file(path, SECRET_FILE_MAX_BYTES).decode("utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise ConfigError("the Discord bot token file cannot be read") from error
    token = token.strip()
    if not token or len(token) >= 512 or any(char.isspace() for char in token):
        raise ConfigError("the Discord bot token file must hold one token")
    return token


def _database_url(config: Config) -> str:
    try:
        return read_secret_file(config.database_url_file)
    except BootstrapError as error:
        raise ConfigError("the database address file cannot be read") from error


def _commands(config: Config) -> Commands:
    """The pool holds, beside the commands' reads, the alert loop, the summary
    loop and the Live board copy's background read, which can take a minute."""
    database = ApiDatabase(_database_url(config), min_size=1, max_size=READ_SLOTS + 3)
    return Commands(Store(database), Site(config.origin))


def run(config: Config) -> None:
    token = read_token(config.token_file)
    commands = _commands(config)
    client, _tree = build_client(commands)

    @client.event
    async def on_ready() -> None:
        log.info("connected to Discord as application %s", client.application_id)

    store = commands.store
    assert isinstance(store, Store)
    messenger = DiscordMessenger(client)
    loop = AlertLoop(
        AlertStore(store.database, store, armies=config.alert_armies), messenger, commands.site
    )
    summaries = SummaryLoop(Summaries(store.database, store, commands.site), messenger)

    running: list[asyncio.Task[None]] = []

    async def start_alerts() -> None:
        # Runs once after login, so a reconnect never starts a second loop.
        running.append(asyncio.create_task(loop.run()))
        running.append(asyncio.create_task(summaries.run()))
        log.info("attack alerts and Legend day summaries on")

    client.setup_hook = start_alerts  # type: ignore[method-assign]

    # discord.py reconnects on its own after network drops.
    client.run(token, log_handler=None)


async def register(config: Config) -> int:
    token = read_token(config.token_file)
    commands = _commands(config)
    store = commands.store
    assert isinstance(store, Store)
    try:
        client, tree = build_client(commands)
        async with client:
            await client.login(token)
            synced = await tree.sync()
    finally:
        store.database.close()
    print(f"registered {len(synced)} commands: {', '.join(sorted(c.name for c in synced))}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m bot")
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("run")
    actions.add_parser("register")
    test_dm.add_arguments(actions.add_parser("test-dm"))
    arguments = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    try:
        config = load_config(os.environ)
        if arguments.action == "register":
            return asyncio.run(register(config))
        if arguments.action == "test-dm":
            token = read_token(config.token_file)
            return asyncio.run(
                test_dm.run(
                    token, _database_url(config), config.origin, arguments,
                    armies=config.alert_armies,
                )
            )
        run(config)
    except ConfigError as error:
        print(f"bot: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
