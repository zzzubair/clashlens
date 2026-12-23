"""The Legend day card as a picture a Clasher can paste anywhere: today's
Legend day, drawn by the Discord bot's image maker (`bot.picture`) for each
request and never saved.

One drawing takes about half a second of a processor and 70 MB while it runs,
far more than a page read. `picture.drawing` draws one at a time, with at most
4 drawn or waiting here, so a request past those is refused as busy at once.
So is one whose picture is not ready `DAY_IMAGE_SECONDS` after it arrived,
inside the website's 5 seconds, and a picture still waiting then is never
drawn. The image maker loads with the first picture, as it adds about 20 MB
that an API nobody asks for one does not need.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime
from typing import Literal

from fastapi import FastAPI, Query, Request
from fastapi.responses import Response

from . import api_leaderboard, api_players
from .analytics import PROFILE_FRESHNESS_SECONDS
from .api_db import ApiDatabase
from .api_http import ApiError, authorize, safe_tag
from .domain import ranked_day_for

DAY_IMAGE_SECONDS = 4.5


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
        until = time.monotonic() + DAY_IMAGE_SECONDS
        authorize(request, "player.read", database)
        if not enabled:
            raise ApiError(404, "dashboard_disabled")
        normalized_tag = safe_tag(tag)
        now = current_time()
        with database.pool.connection() as connection:
            page = api_players.read_player_page(
                connection, normalized_tag, now=now,
                freshness_seconds=PROFILE_FRESHNESS_SECONDS,
            )
        if page is None:
            raise ApiError(404, "player_not_found")

        from bot import picture

        day = picture.legend_day({**page, "rank": None}, ranked_day_for(now).start)
        if day is None:
            raise ApiError(404, "day_not_found")
        ranks = live_board.current(database, now).positions([normalized_tag])
        day["rank"] = ranks.get(normalized_tag)
        try:
            drawing = picture.drawing(day, theme == "dark")
        except picture.Busy:
            raise ApiError(503, "busy") from None
        try:
            png = drawing.result(max(0.0, until - time.monotonic()))
        except TimeoutError:
            drawing.cancel()
            raise ApiError(503, "busy") from None
        return Response(png, media_type="image/png")
