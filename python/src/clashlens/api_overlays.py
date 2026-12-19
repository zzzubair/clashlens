"""OBS overlay: one per account, set up on the website's Stream overlay page and
shown in OBS through one private link (migration 0113).

The overlay shows one of the account's verified players; a player that leaves
the account stops being shown. Saving bumps the version, which an open
overlay reads every few seconds to apply the change. Making a new link
replaces the old one in place, so the old one shows nothing from then on.
Each read through the link marks the overlay open, at most once a minute,
and the collector then checks its player first (collector_overlays.py).

Where a link stands is `LinkState`; whether OBS is watching is
`ViewerPresence`.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from collections.abc import Callable
from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from psycopg.types.json import Jsonb
from pydantic import Field

from . import api_leaderboard, api_requests
from . import live_board as live_board_sql
from .api_db import ApiDatabase
from .api_http import (
    ApiError,
    StrictBody,
    authorize,
    etag_matches,
    operation_response,
    request_binding,
    safe_tag,
)
from .api_player_presentation import (
    daily_log,
    day_net,
    player_confidence,
    screen_daily_log_with_events,
)
from .api_players import linked_players
from .api_requests import OperationResult, RequestBinding
from .collector_overlays import PRESENCE_SQL, ViewerPresence
from .db_rows import text_value
from .domain import SEASON_DAY_COUNT
from .shared_copy import CopyBusy

_LINK = re.compile(r"[A-Za-z0-9_-]{22}")
# Each setting and the values it may take; numbers are stream pixels.
_CHOICES = {
    "text": {"light", "dark"},
    "bg": {"card", "tint", "none"},
    "fit": {"screen", "overlay"},
    "font": {"clashlens", "clean", "esports", "tech", "arcade"},
    "snap": {"tl", "tc", "tr", "bl", "bc", "br"},
    "popup": {"0"},
    "demo": {"1"},
}
NUMERIC_MAX = 4000
_NUMBERS = {"w", "h", "x", "y", "cw", "ch"}
_PARTS = {"trophies", "rank", "attacks", "defenses", "net", "day", "updated"}
DEFAULTS = {"w": "366", "h": "222", "x": "40", "y": "40", "fit": "screen",
            "cw": "1920", "ch": "1080", "text": "light", "bg": "card", "snap": "tl"}


class LinkState(StrEnum):
    """Where one link id stands against an account's overlay.

    ABSENT: the account has no overlay yet, so no link; the first
    `get_overlay` makes it with its first link, CURRENT. CURRENT: the
    overlay's one link, which `read_link` answers. RETIRED: any other id,
    replaced, never made or malformed; it answers nothing for good, since
    links are random and never reused.

    `new_link` is the only move: given the CURRENT link it makes a new one
    CURRENT and the given one RETIRED, bumping the version and clearing the
    viewer presence; given a RETIRED one, such as a repeat of a request that
    already replaced it, it changes nothing and answers the overlay as it is;
    with ABSENT it answers overlay_not_found. Each move is one statement on
    the overlay row, so a failure leaves it as it was and a retry or restart
    reads the row again; nothing is held in memory.
    """

    ABSENT = "absent"
    CURRENT = "current"
    RETIRED = "retired"


def link_state(row: Any, link_id: str) -> LinkState:
    """Where `link_id` stands against the overlay `row` it was looked up
    with: ABSENT with no row, else CURRENT when it is the row's link and
    RETIRED when not. Looked up by the id itself, no row reads like a
    RETIRED one: nothing."""
    if row is None:
        return LinkState.ABSENT
    return LinkState.CURRENT if text_value(row[0]) == link_id else LinkState.RETIRED


# Longer than any allowed value, every part of `show` included, so a full
# set of settings stays well inside the overlay row's 2,048 bytes.
_SettingText = Annotated[str, Field(max_length=64)]


class OverlayBody(StrictBody):
    tag: str | None = Field(default=None, min_length=1, max_length=16)
    settings: dict[_SettingText, _SettingText] = Field(max_length=20)


class NewLinkBody(StrictBody):
    # The link being replaced: asking twice makes one new link, not two.
    replaces: str = Field(min_length=22, max_length=22)


def clean_settings(raw: dict[str, str]) -> dict[str, str]:
    """Only the known settings, each with an allowed value."""
    out = {}
    for key, value in raw.items():
        if value in _CHOICES.get(key, ()):
            out[key] = value
        elif (key in _NUMBERS and value.isascii() and value.isdigit()
              and int(value) <= NUMERIC_MAX):
            out[key] = str(int(value))
        elif key == "show" and set(filter(None, value.split(","))) <= _PARTS:
            out[key] = value
    return out


def get_overlay(database: ApiDatabase, account_id: int) -> dict[str, Any]:
    """The account's overlay, made on first ask (ABSENT to CURRENT,
    `LinkState`; an overlay already made stays as it is), and its verified
    players."""
    with database.pool.connection() as connection:
        connection.execute(
            """
            INSERT INTO obs_overlays (account_id, link_id, settings)
            VALUES (%s, %s, %s) ON CONFLICT (account_id) DO NOTHING
            """,
            (account_id, secrets.token_urlsafe(16), Jsonb(DEFAULTS)),
        )
        row = connection.execute(_OVERLAY_SQL + " WHERE overlay.account_id = %s",
                                 (account_id,)).fetchone()
        players = linked_players(connection, account_id, None)
    return {
        "kind": "obs-overlay",
        "settings_contract": settings_contract(),
        **_overlay(row),
        "players": [
            {"tag": tag, "name": name, "league": league}
            for _id, tag, name, _clan, league in players
        ],
    }


def save_overlay(
    database: ApiDatabase,
    binding: RequestBinding,
    *,
    tag: str | None,
    settings: dict[str, str],
) -> OperationResult:
    """Save the overlay's player and settings. A repeated request gets the
    first one's answer."""
    with database.pool.connection() as connection:
        with connection.transaction():
            existing = api_requests.reserve_request(connection, binding)
            if existing is not None:
                return existing
            result = _save(connection, binding.account_id, tag, settings)
            api_requests.complete_request(connection, binding.request_id, result)
            return result


def _save(
    connection: Any, account_id: int | None, tag: str | None, settings: dict[str, str]
) -> OperationResult:
    player_id = None
    if tag is not None:
        link = connection.execute(
            """
            SELECT link.player_id FROM verified_player_links AS link
            JOIN players AS player ON player.id = link.player_id
            WHERE player.normalized_tag = %s AND link.account_id = %s
            """,
            (tag, account_id),
        ).fetchone()
        if link is None:
            return OperationResult(404, {"error": "player_not_verified"})
        player_id = int(link[0])
    row = connection.execute(
        """
        UPDATE obs_overlays
        SET player_id = %s, settings = %s, version = version + 1,
            updated_at = clock_timestamp()
        WHERE account_id = %s
        RETURNING version
        """,
        (player_id, Jsonb(clean_settings(settings)), account_id),
    ).fetchone()
    if row is None:
        return OperationResult(404, {"error": "overlay_not_found"})
    return OperationResult(200, {"kind": "obs-overlay-saved", "version": int(row[0])})


def new_link(database: ApiDatabase, account_id: int, *, replaces: str) -> dict[str, Any]:
    """Replace the account's link, when `replaces` is CURRENT (`LinkState`),
    and make the overlay CLOSED (`ViewerPresence`) until OBS reads the new
    one; a RETIRED `replaces` changes nothing."""
    with database.pool.connection() as connection:
        moved = connection.execute(
            """
            UPDATE obs_overlays SET link_id = %s, version = version + 1,
                updated_at = clock_timestamp(), last_seen_at = NULL
            WHERE account_id = %s AND link_id = %s
            """,
            (secrets.token_urlsafe(16), account_id, replaces),
        ).rowcount
        row = connection.execute(_OVERLAY_SQL + " WHERE overlay.account_id = %s",
                                 (account_id,)).fetchone()
    was = LinkState.CURRENT if moved else link_state(row, replaces)
    if was is LinkState.ABSENT:
        raise ApiError(404, "overlay_not_found")
    return {"kind": "obs-overlay", **_overlay(row)}


def read_link(
    database: ApiDatabase,
    link_id: str,
    *,
    include_contract: bool = True,
) -> dict[str, Any] | None:
    """What an overlay in OBS shows, by its private link, or None for a link
    that does not exist or was replaced. Marks the overlay open."""
    with database.pool.connection() as connection:
        row = connection.execute(_OVERLAY_SQL + " WHERE overlay.link_id = %s",
                                 (link_id,)).fetchone()
        if link_state(row, link_id) is not LinkState.CURRENT:
            return None
        # Seen now, while a player is chosen: one write a minute per link at
        # most, as a JUST_SEEN overlay writes nothing.
        connection.execute(
            f"""
            UPDATE obs_overlays AS overlay SET last_seen_at = clock_timestamp()
            WHERE overlay.link_id = %s AND overlay.player_id IS NOT NULL
              AND {PRESENCE_SQL} <> '{ViewerPresence.JUST_SEEN}'
            """,
            (link_id,),
        )
    result = _overlay(row)
    del result["link"]
    if include_contract:
        return {"kind": "obs-overlay-link", "settings_contract": settings_contract(), **result}
    return {"kind": "obs-overlay-link", **result}


def _overlay_etag(version: int, tag: str | None) -> str:
    suffix = f"-{tag.removeprefix('#')}" if tag else ""
    return f'W/"v{version}{suffix}"'


def _overlay_battle(event: dict[str, Any], kind: str) -> dict[str, Any]:
    return {
        "id": f"{kind}-{event['battle_id']}",
        "kind": kind,
        "at": event["battle_timestamp"],
        "stars": event["stars"],
        "destruction": event["destruction_percentage"],
        "trophies": event["trophy_change"],
        "opponent": event["opponent"]["name"] or None,
    }


def read_player_overlay(
    database: ApiDatabase,
    normalized_tag: str,
    *,
    now: datetime,
    live_board: api_leaderboard.LiveBoardCache | None = None,
) -> dict[str, Any] | None:
    """One player's live profile, current Legend day and Live Leaderboard rank
    for the OBS overlay, without reading past days or army data."""
    now_utc = now.astimezone(UTC)
    with database.pool.connection() as connection:
        unplayed = connection.execute(
            api_leaderboard.UNPLAYED_PROFILE_SQL,
            {**live_board_sql.season_params(now_utc), "tag": normalized_tag},
        ).fetchone()
        unplayed_id = None if unplayed is None else int(unplayed[0])
        row = connection.execute(
            """
            SELECT player.id, player.normalized_tag, player.active,
                   player.eligibility_state, profile.name, profile.trophies,
                   player.current_observed_at, player.current_profile_confirmed_at
            FROM players AS player
            JOIN player_profile_versions AS profile
                ON profile.id = COALESCE(%s::bigint, player.current_profile_version_id)
            WHERE player.normalized_tag = %s
              AND (profile.source_contract_state = 'accepted'
                   OR profile.id = %s::bigint)
            """,
            (unplayed_id, normalized_tag, unplayed_id),
        ).fetchone()
        if row is None:
            return None
        player_id = int(row[0])
        daily_row = connection.execute(
            """
            SELECT ranked_day_start, ranked_day_end, official_season_id,
                   season_day_number, version, state, coverage, confidence,
                   attack_count, attack_three_star_count, attack_gain,
                   defense_count, defense_three_star_count, defense_loss,
                   net_trophy_change, adjustments, battles, partial_reasons
            FROM api_player_daily_logs
            WHERE player_id = %s
              AND ranked_day_start <= %s
              AND ranked_day_end > %s
            ORDER BY ranked_day_start DESC, version DESC
            LIMIT 1
            """,
            (player_id, now_utc, now_utc),
        ).fetchone()

    active = bool(row[2])
    eligibility = text_value(row[3])
    state = (
        "legend"
        if active
        else "not_in_legend"
        if eligibility == "ineligible"
        else "uncertain"
    )
    observed_at = (
        max(row[6], row[7] or row[6]) if unplayed is None else unplayed[1]
    ).astimezone(UTC)

    day_payload: dict[str, Any] | None = None
    if daily_row is not None:
        public_confidence = player_confidence(active, eligibility)
        screen_day = screen_daily_log_with_events(
            daily_log((*daily_row, None, None)), public_confidence, now_utc
        )
        battles = sorted(
            [
                *(_overlay_battle(event, "attack") for event in screen_day["offense_events"]),
                *(_overlay_battle(event, "defense") for event in screen_day["defense_events"]),
            ],
            key=lambda item: item["at"],
        )
        complete = bool(screen_day["battles_complete"])
        day_payload = {
            "number": screen_day["season_day_number"],
            "of": SEASON_DAY_COUNT,
            "gained": screen_day["attack_gain"] if complete else None,
            "lost": screen_day["defense_loss"] if complete else None,
            "net": day_net(screen_day),
            "battles": battles,
        }

    rank: int | None = None
    if state == "legend":
        if live_board is not None:
            try:
                rank = live_board.current(database, now_utc).positions([normalized_tag]).get(
                    normalized_tag
                )
            except CopyBusy:
                rank = None
        else:
            with database.pool.connection() as connection:
                rank = api_leaderboard.live_positions(
                    connection, [normalized_tag], now=now_utc
                ).get(normalized_tag)

    return {
        "kind": "obs-overlay-player",
        "tag": text_value(row[1]),
        "state": state,
        "name": text_value(row[4]),
        "trophies": int(row[5]),
        "profile_read_at": observed_at.isoformat(),
        "rank": rank,
        "day": day_payload,
    }


_OVERLAY_SQL = """
    SELECT overlay.link_id, overlay.settings, overlay.version,
           CASE WHEN link.player_id IS NOT NULL THEN player.normalized_tag END
    FROM obs_overlays AS overlay
    LEFT JOIN verified_player_links AS link
        ON link.player_id = overlay.player_id AND link.account_id = overlay.account_id
    LEFT JOIN players AS player ON player.id = overlay.player_id
"""


def _overlay(row: Any) -> dict[str, Any]:
    return {
        "link": text_value(row[0]),
        "settings": dict(row[1]),
        "version": int(row[2]),
        "tag": None if row[3] is None else text_value(row[3]),
    }


def register_overlay_routes(
    app: FastAPI,
    *,
    database: ApiDatabase | None,
    current_time: Callable[[], datetime] = lambda: datetime.now(UTC),
    live_board: api_leaderboard.LiveBoardCache | None = None,
) -> None:
    def account(request: Request, operation: str) -> int:
        context = authorize(request, operation, database)
        assert database is not None and context.account is not None
        return context.account.internal_id

    @app.get("/v1/account/obs-overlay")
    def overlay(request: Request) -> JSONResponse:
        account_id = account(request, "account.read")
        assert database is not None
        return JSONResponse(content=get_overlay(database, account_id))

    @app.post("/v1/account/obs-overlay")
    def save(body: OverlayBody, request: Request) -> JSONResponse:
        context = authorize(request, "account.update", database)
        assert database is not None and context.account is not None
        tag = None if body.tag is None else safe_tag(body.tag)
        # The settings by their digest: a full set can outgrow the replay record.
        settings = json.dumps(body.settings, sort_keys=True, separators=(",", ":"))
        binding = request_binding(
            request, context, "account.update",
            {"obs_overlay": tag, "settings": hashlib.sha256(settings.encode()).hexdigest()},
        )
        return operation_response(
            save_overlay(database, binding, tag=tag, settings=body.settings)
        )

    @app.post("/v1/account/obs-overlay/link")
    def replace(body: NewLinkBody, request: Request) -> JSONResponse:
        account_id = account(request, "account.update")
        assert database is not None
        return JSONResponse(content=new_link(
            database, account_id, replaces=_link(body.replaces)
        ))

    @app.get("/v1/overlays/{link_id}")
    def by_link(
        link_id: str,
        request: Request,
        include_contract: bool = True,
    ) -> Response:
        authorize(request, "overlay.read", database)
        if database is None:
            raise ApiError(404, "overlay_not_found")
        result = read_link(database, _link(link_id), include_contract=include_contract)
        if result is None:
            raise ApiError(404, "overlay_not_found")
        etag = _overlay_etag(result["version"], result["tag"])
        if etag_matches(request.headers.get("if-none-match"), etag):
            return Response(status_code=304, headers={"ETag": etag})
        return JSONResponse(content=result, headers={"ETag": etag})

    @app.get("/v1/players/{tag}/overlay")
    def player_overlay(tag: str, request: Request) -> JSONResponse:
        authorize(request, "player.read", database)
        normalized_tag = safe_tag(tag)
        if database is None:
            raise ApiError(404, "player_not_found")
        result = read_player_overlay(
            database,
            normalized_tag,
            now=current_time(),
            live_board=live_board,
        )
        if result is None:
            raise ApiError(404, "player_not_found")
        return JSONResponse(content=result)


def _link(value: str) -> str:
    # Checked before any database read, so a malformed link costs nothing.
    if not _LINK.fullmatch(value):
        raise ApiError(404, "overlay_not_found")
    return value


def settings_contract() -> dict[str, Any]:
    return {"choices": {key: sorted(values) for key, values in _CHOICES.items()},
            "numeric_keys": sorted(_NUMBERS), "numeric_max": NUMERIC_MAX,
            "parts": sorted(_PARTS), "defaults": dict(DEFAULTS)}
