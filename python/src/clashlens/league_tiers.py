"""Official spellings for known league numbers. Never infer rank from a name."""

from __future__ import annotations

import asyncio
import json
import os
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any

from .async_runtime import wait_or_stop
from .domain import ranked_day_for
from .profile import LEGEND_I_TIER_ID, RECOGNIZED_NON_LEGEND_TIERS_V1

if TYPE_CHECKING:
    from .collector import Collector

_UNRANKED = 105000000
_EXPECTED = {_UNRANKED, LEGEND_I_TIER_ID, *RECOGNIZED_NON_LEGEND_TIERS_V1}


def enabled() -> bool:
    return os.environ.get("CLASHLENS_LEAGUE_TIERS_ENABLED") == "true"


class CollectorNames:
    """The first unfamiliar ranked spelling seen by any collector reader
    brings the daily read forward. Keep at most one signal, not every profile."""

    def __init__(self) -> None:
        self.saved: set[tuple[int, str]] | None = None
        self.missing: tuple[int, str] | None = None
        self.attempted_on: date | None = None

    def __contains__(self, pair: tuple[int, str]) -> bool:
        if self.saved is not None and pair in self.saved:
            return True
        if self.missing is None and pair[1].isprintable() and pair[1].strip() == pair[1]:
            self.missing = pair
        return False


class WorkerNames:
    """Only consult the database for an unfamiliar spelling. Remember positive
    answers for this worker, never a miss: the next list may confirm it."""

    def __init__(self, database: Any) -> None:
        self.database = database
        self.confirmed: set[tuple[int, str]] = set()

    def __contains__(self, pair: tuple[int, str]) -> bool:
        if not enabled():
            return False
        if pair not in self.confirmed:
            with self.database.connection() as connection:
                if not connection.execute(
                    "SELECT 1 FROM league_tiers WHERE tier_id = %s AND name = %s", pair
                ).fetchone():
                    return False
            self.confirmed.add(pair)
        return True


def _read(body: bytes) -> dict[int, str]:
    if len(body) > 262144:
        raise ValueError("oversized league list")
    answer = json.loads(body)
    if not isinstance(answer, dict) or not isinstance(answer.get("items"), list):
        raise TypeError("missing league list")
    names = {}
    for item in answer["items"]:
        if not isinstance(item, dict):
            raise TypeError("invalid league")
        tier, name = item.get("id"), item.get("name")
        if (type(tier) is not int or tier in names or not isinstance(name, str)
                or not 0 < len(name) <= 128 or not name.isprintable() or name.strip() != name):
            raise ValueError("invalid league number or name")
        names[tier] = name
    if not _EXPECTED.issubset(names) or len(set(names.values())) != len(names):
        raise ValueError("incomplete or ambiguous league list")
    return {tier: names[tier] for tier in _EXPECTED}


def _claim(database: Any, day: date) -> bool:
    with database.connection() as connection:
        return bool(connection.execute(
            """
            INSERT INTO league_tier_refresh (attempted_on) VALUES (%s)
            ON CONFLICT (singleton) DO UPDATE SET attempted_on = EXCLUDED.attempted_on
            WHERE league_tier_refresh.attempted_on < EXCLUDED.attempted_on
            RETURNING attempted_on
            """, (day,),
        ).fetchone())


def _load(database: Any) -> set[tuple[int, str]]:
    with database.connection() as connection:
        return set(connection.execute("SELECT tier_id, name FROM league_tiers").fetchall())


def _save(database: Any, received_at: datetime, body: bytes, names: dict[int, str]) -> None:
    with database.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO league_tier_lists (received_at, body) VALUES (%s, %s)",
            (received_at, body),
        )
        connection.execute(
            """
            INSERT INTO league_tiers (tier_id, name, first_list_at)
            SELECT tier, name, %s FROM unnest(%s::integer[], %s::text[]) AS item(tier, name)
            ON CONFLICT (tier_id, name) DO NOTHING
            """, (received_at, list(names), list(names.values())),
        )


async def refresh(collector: Collector, now: datetime) -> None:
    """Reserve the request for a rename until 90 minutes before Reset. Even
    when the game is quiet this leaves an hour to collect fresh profiles
    before the quiet window, which runs from 04:30 to 07:30 UTC."""
    state = collector.tier_names
    if not enabled():
        state.saved = None
        return
    if state.saved is None:
        state.saved = await collector.database_call(_load, collector.database)
        if state.missing in state.saved:
            state.missing = None
    day = ranked_day_for(now)
    if (state.attempted_on == day.start.date() or collector.stopping.is_set()
            or now < day.start + timedelta(hours=2, minutes=30)
            or now >= day.end - timedelta(minutes=30)
            or (state.missing is None and now < day.end - timedelta(minutes=90))):
        return
    claimed = await collector.database_call(_claim, collector.database, day.start.date())
    state.attempted_on = day.start.date()
    state.missing = None
    if not claimed or collector.stopping.is_set():
        return
    response = await collector.client.fetch_league_tiers(collector.regular_keys)
    if response.http_status != 200:
        raise ValueError(f"league list returned {response.http_status}")
    names = _read(response.body)
    added = names.items() - state.saved
    if added:
        await collector.database_call(
            _save, collector.database, response.response_completed_at, response.body, names
        )
        state.saved.update(added)
        if state.missing in state.saved:
            state.missing = None
    print(json.dumps({"event": "league_tiers", "status": "read", "added": len(added)}), flush=True)


async def run(collector: Collector, stop_requested: asyncio.Event) -> None:
    while not stop_requested.is_set():
        try:
            await refresh(collector, datetime.now(UTC))
        except Exception as error:  # noqa: BLE001 - a list failure must not stop player reads
            print(json.dumps({"event": "league_tiers", "status": "failed",
                              "error": type(error).__name__}), flush=True)
        await wait_or_stop(stop_requested, 60)
