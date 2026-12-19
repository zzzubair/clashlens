"""Official spellings for known league numbers. Never infer rank from a name."""

from __future__ import annotations

import asyncio
import json
import os
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any

from .async_runtime import wait_or_stop
from .collector_http import ProviderFailure
from .domain import ranked_day_for
from .profile import LEGEND_I_TIER_ID, RECOGNIZED_NON_LEGEND_TIERS_V1

if TYPE_CHECKING:
    from .collector import Collector

_UNRANKED = 105000000
_EXPECTED = {_UNRANKED, LEGEND_I_TIER_ID, *RECOGNIZED_NON_LEGEND_TIERS_V1}


def enabled() -> bool:
    return os.environ.get("CLASHLENS_LEAGUE_TIERS_ENABLED") == "true"


class CollectorNames:
    """A fresh sighting takes priority over the last claim's pending name.
    Without another sighting, only one retry can cross Reset."""

    def __init__(self) -> None:
        self.saved: set[tuple[int, str]] | None = None
        self.missing: tuple[int, str] | None = None
        self.pending: tuple[int, str] | None = None
        self.attempted_on: date | None = None
        self.attempts = 0
        self.retry_at: datetime | None = None
        self.last_read_ok: bool | None = None

    def __contains__(self, pair: tuple[int, str]) -> bool:
        if self.saved is not None and pair in self.saved:
            return True
        if 0 < len(pair[1]) <= 128 and pair[1].isprintable() and pair[1].strip() == pair[1]:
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
        if type(tier) is int and tier not in _EXPECTED:
            continue
        if (type(tier) is not int or tier in names or not isinstance(name, str)
                or not 0 < len(name) <= 128 or not name.isprintable() or name.strip() != name):
            raise ValueError("invalid league number or name")
        names[tier] = name
    if not _EXPECTED.issubset(names) or len(set(names.values())) != len(names):
        raise ValueError("incomplete or ambiguous league list")
    return names


def _load(database: Any) -> tuple[set[tuple[int, str]], tuple]:
    with database.connection() as connection:
        row = connection.execute(
            "SELECT attempted_on, attempts, retry_at, pending_id, pending_name, last_read_ok "
            "FROM league_tier_refresh"
        ).fetchone()
        return set(connection.execute("SELECT tier_id, name FROM league_tiers")), row


async def load(collector: Collector) -> None:
    state = collector.tier_names
    saved, row = await collector.database_call(_load, collector.database)
    state.attempted_on, state.attempts, state.retry_at, number, name, state.last_read_ok = row
    state.saved = saved
    state.pending = (number, name) if number is not None and (number, name) not in saved else None
    if state.missing in state.saved:
        state.missing = None


def _claim(database: Any, now: datetime, limit: int, retry_at: datetime | None,
           pending: tuple[int, str] | None) -> int | None:
    day = ranked_day_for(now)
    number, name = pending or (None, None)
    with database.connection() as connection:
        row = connection.execute(
            """
            UPDATE league_tier_refresh SET
                attempts = CASE WHEN attempted_on = %(day)s THEN attempts + 1 ELSE 1 END,
                attempted_on = %(day)s, pending_id = %(number)s, pending_name = %(name)s,
                retry_at = %(retry)s, last_read_ok = false
            WHERE (attempted_on IS NULL OR attempted_on < %(day)s
                   OR (attempted_on = %(day)s AND %(rename)s AND attempts < %(limit)s))
              AND (NOT %(rename)s OR retry_at IS NULL OR retry_at <= %(now)s)
            RETURNING attempts
            """, {"day": day.start.date(), "number": number, "name": name,
                  "rename": retry_at is not None, "now": now, "limit": limit, "retry": retry_at},
        ).fetchone()
        return row[0] if row else None


def _save(database: Any, day: date, attempt: int, received_at: datetime, body: bytes,
          added: dict[int, str], proven: bool) -> None:
    with database.connection() as connection, connection.transaction():
        if proven:
            connection.execute(
                "UPDATE league_tier_refresh SET last_read_ok = true, pending_id = NULL, "
                "pending_name = NULL WHERE attempted_on = %s AND attempts = %s", (day, attempt),
            )
        if not added:
            return
        connection.execute(
            "INSERT INTO league_tier_lists (received_at, body) VALUES (%s, %s)",
            (received_at, body),
        )
        connection.execute(
            """
            INSERT INTO league_tiers (tier_id, name, first_list_at)
            SELECT tier, name, %s FROM unnest(%s::integer[], %s::text[]) AS item(tier, name)
            ON CONFLICT (tier_id, name) DO NOTHING
            """, (received_at, list(added), list(added.values())),
        )


async def refresh(collector: Collector, now: datetime) -> None:
    """Read once on ordinary days. Only a spelling awaiting proof may use
    the Reset window or retry, at most six total claims per Legend day."""
    state = collector.tier_names
    if not enabled():
        state.saved = None
        return
    if state.saved is None:
        await load(collector)
    day = ranked_day_for(now)
    today = state.attempted_on == day.start.date()
    if state.attempted_on and state.attempted_on < day.start.date() - timedelta(days=1):
        state.pending = None
    missing = state.missing or state.pending
    fallback = day.end - timedelta(minutes=90)
    limit = 5 if now < fallback else 6
    if collector.stopping.is_set() or (today and state.attempts >= limit):
        return
    if missing is None:
        if today or not fallback <= now < day.end - timedelta(minutes=30):
            return
    elif state.retry_at is not None and now < state.retry_at:
        return
    pending = missing if today else state.missing
    retry_at = now + timedelta(minutes=30) if missing else None
    attempt = await collector.database_call(_claim, collector.database, now, limit, retry_at, pending)
    if attempt is None:
        await load(collector)
        return
    state.attempted_on = day.start.date()
    state.attempts = attempt
    state.retry_at = retry_at
    state.pending = pending
    if state.missing == missing:
        state.missing = None
    state.last_read_ok = False
    if collector.stopping.is_set():
        return
    response = await collector.client.fetch_league_tiers(collector.regular_keys, start_before=day.end)
    if response.http_status != 200:
        raise ProviderFailure("http_status", retryable=False, http_status=response.http_status)
    names = _read(response.body)
    added = dict(names.items() - state.saved)
    proven = missing is None or missing in names.items()
    await collector.database_call(
        _save, collector.database, day.start.date(), attempt, response.response_completed_at,
        response.body, added, proven,
    )
    state.saved.update(added.items())
    if state.pending in state.saved:
        state.pending = None
    if state.missing in state.saved:
        state.missing = None
    state.last_read_ok = proven
    print(json.dumps({"event": "league_tiers", "status": "read" if proven else "unconfirmed",
                      "attempt": attempt, "added": len(added)}), flush=True)


async def check(collector: Collector, now: datetime | None = None) -> None:
    try:
        if now is None:
            await load(collector)
        else:
            await refresh(collector, now)
    except Exception as error:  # noqa: BLE001 - a list failure must not stop player reads
        collector.tier_names.last_read_ok = False
        category = type(error).__name__
        if isinstance(error, ProviderFailure):
            category = error.category
        elif isinstance(error, (TypeError, ValueError)):
            category = "invalid_list"
        print(json.dumps({"event": "league_tiers", "status": "failed", "error": category,
                          "http_status": getattr(error, "http_status", None)}), flush=True)


async def run(collector: Collector, stop_requested: asyncio.Event) -> None:
    while not stop_requested.is_set():
        await check(collector, datetime.now(UTC))
        await wait_or_stop(stop_requested, 60)
