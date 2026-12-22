"""Clash Lens data for the bot, read with the private API's own code.

The bot connects with its own database role, which may read what these reads
need, and calls the same reads the website's pages use, so a number in
Discord matches the number on the site.
It writes nothing: the default player is chosen on the website. Every read takes the moment
of the command, so one reply never mixes two Legend days.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from clashlens import (
    api_accounts,
    api_discord_alerts,
    api_leaderboard,
    api_player_lookup,
    api_players,
    league_week,
    live_board,
)
from clashlens.api_db import ApiDatabase
from clashlens.api_requests import AccountContext
from clashlens.domain import SEASON_START_TROPHIES
from clashlens.shared_copy import CopyBusy

from . import replies

FRESHNESS_SECONDS = 900
MAX_SEARCH_LENGTH = 80
MOST_SAVED_MATCHES = 25


def link_colours(connection: Any, account_id: int) -> dict[str, int]:
    """Each of the account's verified players' colour, by the order they were
    linked, so a player keeps its colour in every message."""
    rows = connection.execute(
        """
        SELECT player.normalized_tag
        FROM verified_player_links AS link
        JOIN players AS player ON player.id = link.player_id
        WHERE link.account_id = %s
        ORDER BY link.verified_at, link.player_id
        """,
        (account_id,),
    ).fetchall()
    return replies.colours([str(row[0]) for row in rows])


def _off_the_board(page: dict[str, Any], now: datetime) -> bool:
    """Whether the player page, which can be newer than the Live board copy,
    shows a player the Live board leaves out (`_live_candidates_sql`)."""
    return (
        not page["active"]
        or page["profile_not_found_at"] is not None
        or page["season_reset_pending"]
        or any(
            week["league"] == "below_legend_i"
            and datetime.fromisoformat(week["week_start"]) == league_week.week_start(now)
            for week in page["screen_ready"]["season_weeks"]
        )
    )


class Store:
    def __init__(self, database: ApiDatabase) -> None:
        self.database = database
        self.live_board = api_leaderboard.LiveBoardCache()

    def account(self, discord_id: str) -> AccountContext | None:
        """The Clash Lens account this Discord user connected, if any."""
        return api_accounts.resolve_account(self.database, "discord", discord_id)

    def alert_switches(self, account: AccountContext) -> list[dict[str, Any]]:
        """Each verified player's attack alert and Legend day summary switch,
        read with the website's Discord alerts page's own code."""
        return api_discord_alerts.get_attack_alerts(self.database, account.internal_id)[
            "players"
        ]

    def dark_picture(self, account: AccountContext) -> bool:
        """Whether the account chose the Legend day picture dark."""
        with self.database.pool.connection() as connection:
            return connection.execute(
                "SELECT EXISTS (SELECT 1 FROM discord_alert_dark_picture WHERE account_id = %s)",
                (account.internal_id,),
            ).fetchone()[0]

    def colours(self, account: AccountContext) -> dict[str, int]:
        with self.database.pool.connection() as connection:
            return link_colours(connection, account.internal_id)

    def players(self, account: AccountContext, now: datetime) -> list[dict[str, Any]]:
        """Each verified player's card, read with the website's own code, and
        when its saved profile was last seen, both from one database snapshot
        so the time always belongs to the numbers. A player who has not played
        yet this Season shows the profile that ranks them at 5,000, as their
        page and the Live Leaderboard do."""
        with self.database.pool.connection() as connection:
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            cards = api_players.player_cards(
                connection,
                api_players.linked_players(connection, account.internal_id, limit=None),
                now=now,
            )
            seen = dict(
                connection.execute(
                    """
                    SELECT normalized_tag,
                           GREATEST(current_observed_at, current_profile_confirmed_at)
                    FROM players
                    WHERE normalized_tag = ANY(%s)
                    """,
                    ([card["tag"] for card in cards],),
                ).fetchall()
            )
            for card in cards:
                if (
                    card["state"] != "tracking"
                    or card["reason"] not in (None, "pending")
                    or card["trophies"] not in (None, SEASON_START_TROPHIES)
                ):
                    continue
                unplayed = connection.execute(
                    api_leaderboard.UNPLAYED_PROFILE_SQL,
                    {**live_board.season_params(now), "tag": card["tag"]},
                ).fetchone()
                if unplayed is None:
                    continue
                seen[card["tag"]] = unplayed[1]
                if card["trophies"] is None:
                    card.update(
                        reason=None,
                        trophies=SEASON_START_TROPHIES,
                        season_reset_pending=False,
                    )
        for card in cards:
            card["observed_at"] = seen.get(card["tag"])
        return cards

    def default_tag(self, account: AccountContext) -> str | None:
        """The default player chosen on the website, while still verified,
        otherwise the first verified player Clash Lens tracks; None when there
        is neither."""
        with self.database.pool.connection() as connection:
            return api_accounts.default_player_tag(connection, account.internal_id)

    def player_page(
        self, tag: str, now: datetime, *, rank: bool = True
    ) -> dict[str, Any] | None:
        """The website's player page with the player's lookup state and reason,
        from one read-only database snapshot, and, unless `rank` is False,
        their live board position. The position comes from the shared Live
        board copy, so it can be about 20 seconds older than the page, or up
        to 10 minutes while the board cannot be read in time; None while
        there is no copy, as for a player off the board. Ranking every
        tracked player inside this read ran past its 10 seconds near the
        Resets of 19 to 21 December 2026.
        A known player with no page gets only their lookup state; None when
        Clash Lens has never heard of the tag."""
        with self.database.pool.connection() as connection:
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            page = api_players.read_player_page(
                connection,
                tag,
                now=now,
                freshness_seconds=FRESHNESS_SECONDS,
            )
            lookup = api_player_lookup.read_lookup(connection, tag)
            if page is None:
                if lookup["state"] == "unknown":
                    return None
                profile = lookup.get("profile") or {}
                return {
                    "tag": tag,
                    "name": profile.get("name"),
                    "clan": profile.get("clan"),
                    "trophies": None,
                    "season_reset_pending": False,
                    "observed_at": None,
                    "state": lookup["state"],
                    "reason": lookup.get("reason"),
                    "rank": None,
                }
        position = None
        if rank and not _off_the_board(page, now):
            try:
                board = self.live_board.current(
                    self.database, now,
                    stale_wait=api_leaderboard.LIVE_BOARD_FIRST_WAIT_SECONDS,
                )
                position = board.positions([tag]).get(tag)
            except CopyBusy:
                pass
        return {
            **page,
            "observed_at": datetime.fromisoformat(page["observed_at"]),
            "state": lookup["state"],
            "reason": lookup.get("reason"),
            "rank": position,
        }

    def search(self, query: str, now: datetime) -> list[dict[str, Any]]:
        """Known players whose name matches, exact name first, as the website's
        search, each named by the profile their page shows: for a player who
        has not played yet this Season, the profile that ranks them at 5,000.
        Those players are found from the worker's saved list of them, as
        finding them all live took 17 s on 11 October 2026."""
        if len(query) > MAX_SEARCH_LENGTH:
            return []
        escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        params = {
            **live_board.season_params(now),
            "pattern": f"%{escaped}%",
            "query": query,
            "most": MOST_SAVED_MATCHES,
        }
        exact = query.casefold()
        website = {
            item["tag"]: item
            for item in api_players.search_known_players(
                self.database, query, now=now, freshness_seconds=FRESHNESS_SECONDS, limit=25
            )
        }
        found: list[dict[str, Any]] = []
        with self.database.pool.connection() as connection:
            saved = connection.execute(
                """
                SELECT player.normalized_tag, saved.name
                FROM live_unplayed_profiles AS saved
                JOIN players AS player ON player.id = saved.player_id
                WHERE saved.official_season_id = %(season_id)s
                  AND saved.name ILIKE %(pattern)s ESCAPE '\\'
                ORDER BY lower(saved.name) = lower(%(query)s) DESC,
                         lower(saved.name), player.normalized_tag
                LIMIT %(most)s
                """,
                params,
            ).fetchall()
            candidates = sorted(
                [(item["tag"], item["name"]) for item in website.values()] + saved,
                key=lambda candidate: (candidate[1] or "").casefold() != exact,
            )
            for tag in dict.fromkeys(tag for tag, _name in candidates):
                if len(found) == 25:
                    break
                unplayed = connection.execute(
                    api_leaderboard.UNPLAYED_PROFILE_SQL, {**params, "tag": tag}
                ).fetchone()
                if unplayed is None:
                    if tag in website:
                        found.append(website[tag])
                    continue
                name, clan, matches = connection.execute(
                    """
                    SELECT name, profile_json -> 'clan' ->> 'name',
                           name ILIKE %(pattern)s ESCAPE '\\'
                    FROM player_profile_versions
                    WHERE id = %(id)s
                    """,
                    {**params, "id": unplayed[0]},
                ).fetchone()
                if matches:
                    found.append(
                        {"tag": tag, "name": name, "clan": clan, "trophies": SEASON_START_TROPHIES}
                    )
        found.sort(key=lambda item: (item["name"] or "").casefold() != exact)
        return found
