"""The dashboard's Legend day card as a picture a Clasher can paste anywhere:
today's Legend day with the numbers that card shows, drawn by the Discord
bot's image maker (`bot.picture`) for each request and never saved. It keeps
the lake look until CLASHLENS_NEW_LOOK is "true", the switch that moves the
website to Sundown.

One drawing takes about half a second of a processor and 70 MB while it runs,
far more than a page read. The image maker draws one at a time, with at most
4 drawn or waiting here, and a request takes its place before it reads
anything, so a burst past those is refused as busy at once and ordinary pages
keep the database connections. A request has `DAY_IMAGE_SECONDS`, inside the
website's 5, from its arrival, so any wait for one of the server's threads
counts: each read waits at most what is left of them, and a picture not
started by then is never drawn. The image maker loads with the first request,
as it adds about 20 MB that an API nobody asks for one does not need.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Mapping
from contextlib import ExitStack
from datetime import datetime
from typing import Any, Literal

from fastapi import FastAPI, Query, Request
from fastapi.responses import Response
from psycopg.errors import QueryCanceled, TransactionTimeout
from psycopg_pool import PoolTimeout

from . import api_leaderboard, api_players
from .analytics import PROFILE_FRESHNESS_SECONDS
from .api_db import ApiDatabase
from .api_http import ApiError, authorize, safe_tag
from .api_player_presentation import day_net
from .domain import ranked_day_for

DAY_IMAGE_SECONDS = 4.5


def _left(until: float) -> float:
    """Seconds until ``until``. Under a millisecond the request is refused, as
    the database counts whole ones and takes 0 for no limit at all."""
    left = until - time.monotonic()
    if left < 0.001:
        raise ApiError(503, "busy")
    return left


def _card_numbers(page: Mapping[str, Any], start: datetime) -> dict[str, Any]:
    """The numbers the dashboard's Legend day card shows (`legendDay` in the
    website's dashboard.server.ts and LegendDayCard.tsx), where Discord's
    picture adds the battles up from the start: the trophies of the player's
    last profile, the day's own net, each side's saved count, and each side's
    total only while no battle may be missing."""
    day = next(
        day for day in page["screen_ready"]["days"]
        if datetime.fromisoformat(day["ranked_day_start"]) == start
    )
    complete = day["battles_complete"]
    return {
        "trophies": None if page["season_reset_pending"] else page["trophies"],
        "net": day_net(day),
        "attack_head": (day["attack_count"], day["attack_gain"] if complete else None),
        "defense_head": (day["defense_count"], -day["defense_loss"] if complete else None),
    }


def register_day_image_route(
    app: FastAPI,
    *,
    database: ApiDatabase,
    live_board: api_leaderboard.LiveBoardCache,
    current_time: Callable[[], datetime],
    enabled: bool,
) -> None:
    @app.get("/v1/players/{tag}/day-image")
    def player_day_image(
        tag: str, request: Request, theme: Literal["light", "dark"] = Query()
    ) -> Response:
        until = request.state.arrived + DAY_IMAGE_SECONDS
        authorize(request, "player.read", database)
        if not enabled:
            raise ApiError(404, "dashboard_disabled")
        normalized_tag = safe_tag(tag)
        now = current_time()

        from bot import picture

        try:
            with ExitStack() as held:
                held.callback(picture.place())
                with database.pool.connection(timeout=_left(until)) as connection:
                    connection.execute(
                        "SELECT set_config('transaction_timeout', %s, true)",
                        (f"{int(_left(until) * 1000)}ms",),
                    )
                    page = api_players.read_player_page(
                        connection, normalized_tag, now=now,
                        freshness_seconds=PROFILE_FRESHNESS_SECONDS,
                    )
                if page is None:
                    raise ApiError(404, "player_not_found")
                start = ranked_day_for(now).start
                day = picture.legend_day({**page, "rank": None}, start)
                if day is None:
                    raise ApiError(404, "day_not_found")
                board = live_board.current(database, now, within=_left(until))
                day |= _card_numbers(page, start)
                day["rank"] = board.positions([normalized_tag]).get(normalized_tag)
                look = "sundown" if os.environ.get("CLASHLENS_NEW_LOOK") == "true" else "lake"
                drawing = picture.drawing(
                    day, theme == "dark", look=look, held=held.pop_all().close, until=until
                )
            try:
                png = drawing.result(max(0.0, until - time.monotonic()))
            except TimeoutError:
                drawing.cancel()
                raise
        except (picture.Busy, PoolTimeout, QueryCanceled, TransactionTimeout, TimeoutError):
            raise ApiError(503, "busy") from None
        return Response(png, media_type="image/png")
