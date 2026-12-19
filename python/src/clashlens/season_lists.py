"""Official Legend finishers, separate from the sweep that decides Day 28."""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import os
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import psycopg
from psycopg_pool import PoolTimeout

from .async_runtime import drain_to_thread, wait_or_stop
from .collector_http import SEASON_PAGE_LIMIT, FetchedResponse, ProviderFailure
from .domain import SEASON_DURATION, ranked_day_for
from .profile import normalize_player_tag

if TYPE_CHECKING:
    from .collector import Collector
    from .collector_db import CollectorDatabase

FIRST_END = datetime(2025, 11, 3, 5, tzinfo=UTC)
FIRST_WEEK_LABEL = datetime(2026, 5, 18, 5, tzinfo=UTC)
POLL = timedelta(minutes=1)
MAX_PAGES = 16
MAX_LIST_BYTES = 256 << 20


def enabled() -> bool:
    return os.environ.get("CLASHLENS_SEASON_LISTS_ENABLED") == "true"


def game_id(end: datetime) -> str:
    """Older lists use the end date. Newer ones name the start of the last week."""
    if end < FIRST_WEEK_LABEL:
        return end.date().isoformat()
    return (end - timedelta(days=7)).strftime("v2-%Y-%m-%dT%H:%M:%SZ")


def missing(database: CollectorDatabase, latest: datetime) -> list[datetime]:
    with database.connection() as connection:
        saved = {row[0] for row in connection.execute(
            "SELECT season_end FROM season_list_pages WHERE page_number = 1"
        )}
    ends = (latest - offset * SEASON_DURATION
            for offset in range((latest - FIRST_END) // SEASON_DURATION + 1))
    return [end for end in ends if end not in saved]


@dataclass(frozen=True, slots=True)
class Page:
    after: str | None
    requested_at: datetime
    completed_at: datetime
    digest: bytes
    compressed: bytes
    finishes: list[tuple[str, int, int]]


def _page(
    response: FetchedResponse, after: str | None, previous: int, tags: set[str], end: datetime
) -> tuple[Page, str | None]:
    """The dated lists skip ranks, even inside a single page. Never renumber them."""
    document = json.loads(response.body)
    items = document["items"]
    cursors = document["paging"]["cursors"]
    if not isinstance(items, list) or not 0 < len(items) <= SEASON_PAGE_LIMIT:
        raise ValueError("empty or oversized Season list")
    if not isinstance(cursors, dict):
        raise TypeError("missing page information")
    next_page = cursors.get("after")
    if "after" in cursors and (not isinstance(next_page, str) or not next_page):
        raise ValueError("invalid next page")
    finishes = []
    for row in items:
        rank, trophies = row["rank"], row["trophies"]
        if type(rank) is not int or not previous < rank < 2**31:
            raise ValueError("invalid Season rank")
        if (not previous or end >= FIRST_WEEK_LABEL) and rank != previous + 1:
            raise ValueError("missing Season rank")
        previous = rank
        if type(trophies) is not int or not 0 <= trophies < 2**31:
            raise ValueError("invalid final trophies")
        if not isinstance(row["tag"], str):
            raise TypeError("invalid finisher tag")
        tag = normalize_player_tag(row["tag"])
        if tag in tags:
            raise ValueError("repeated finisher")
        tags.add(tag)
        finishes.append((tag, rank, trophies))
    return Page(
        after, response.request_started_at, response.response_completed_at,
        hashlib.sha256(response.body).digest(), gzip.compress(response.body, 1, mtime=0),
        finishes,
    ), next_page


def _save(database: CollectorDatabase, end: datetime, pages: list[Page]) -> None:
    """Publish all pages together, without holding a connection while the game answers."""
    with database.connection() as connection, connection.transaction():
        for number, page in enumerate(pages, 1):
            inserted = connection.execute(
                """
                INSERT INTO season_list_pages (
                    season_end, page_number, game_season_id, requested_after,
                    requested_at, completed_at, body_sha256, body_gzip
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (season_end, page_number) DO NOTHING RETURNING page_number
                """,
                (end, number, game_id(end), page.after, page.requested_at,
                 page.completed_at, page.digest, page.compressed),
            ).fetchone()
            if inserted is None:
                if number == 1:
                    return
                raise ValueError("orphaned Season page")
        with connection.cursor().copy(
            "COPY season_list_finishes (season_end, page_number, normalized_tag, placement, trophies) FROM STDIN"
        ) as copy:
            for number, page in enumerate(pages, 1):
                for row in page.finishes:
                    copy.write_row((end, number, *row))


async def collect(collector: Collector, end: datetime) -> int:
    pages: list[Page] = []
    tags: set[str] = set()
    after = None
    remaining = MAX_LIST_BYTES
    while not collector.stopping.is_set():
        if len(pages) >= MAX_PAGES:
            raise ValueError("too many Season pages")
        response = await collector.client.fetch_season_list(
            collector.regular_keys, game_id(end), after
        )
        if response.http_status != 200:
            raise ProviderFailure(
                f"http_{response.http_status}", retryable=True, http_status=response.http_status
            )
        remaining -= len(response.body)
        if remaining < 0:
            raise ValueError("Season list too large")
        previous = pages[-1].finishes[-1][1] if pages else 0
        page, after = await drain_to_thread(_page, response, after, previous, tags, end)
        del response
        pages.append(page)
        if after is None:
            await collector.database_call(_save, collector.database, end, pages)
            return len(tags)
        if any(page.after == after for page in pages):
            raise ValueError("repeated Season cursor")
        await wait_or_stop(collector.stopping, 1)
    return 0


async def pull_due(
    collector: Collector, now: datetime, retries: dict[datetime, datetime]
) -> datetime:
    day = ranked_day_for(now)
    pending = await collector.database_call(missing, collector.database, day.season_start)
    wake = day.season_end
    for end in pending:
        if collector.stopping.is_set():
            break
        if retries.get(end, end) > now:
            wake = min(wake, retries[end])
            continue
        event = {"event": "season_list", "season_end": end.isoformat()}
        try:
            count = await collect(collector, end)
        except (ProviderFailure, KeyError, TypeError, ValueError, psycopg.Error, PoolTimeout) as error:
            if isinstance(error, ProviderFailure) and error.http_status in {401, 403}:
                print(json.dumps({**event, "suspended": error.category}), flush=True)
                return now + timedelta(hours=1)
            age = now - end
            if age < timedelta(hours=1):
                interval = POLL
            elif age < timedelta(days=1):
                interval = timedelta(minutes=15)
            else:
                interval = timedelta(days=1)
            retries[end] = now + interval
            wake = min(wake, retries[end])
            reason = error.category if isinstance(error, ProviderFailure) else type(error).__name__
            print(json.dumps({**event, "retry": reason}), flush=True)
        else:
            if count:
                retries.pop(end, None)
                print(json.dumps({**event, "finishers": count}), flush=True)
        if end != pending[-1]:
            await wait_or_stop(collector.stopping, 1)
    return wake


async def run(collector: Collector, stop_requested: asyncio.Event) -> None:
    if not enabled():
        await stop_requested.wait()
        return
    retries: dict[datetime, datetime] = {}
    while not stop_requested.is_set():
        now = datetime.now(UTC)
        try:
            wake = await pull_due(collector, now, retries)
        except Exception as error:  # noqa: BLE001 - exiting this task would stop the Reset collector
            print(json.dumps({"event": "season_list", "retry": type(error).__name__}), flush=True)
            wake = now + POLL
        delay = (wake - datetime.now(UTC)).total_seconds()
        await wait_or_stop(stop_requested, max(1, min(3600, delay)))
