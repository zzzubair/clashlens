"""Read every known Legend II and III group every 30 minutes, in shadow.

A task inside the collector on the group key and client (``league_group_api``),
off whenever they are. Nothing it saves is shown anywhere yet. Each pass
takes up to ``BATCH`` due groups (``league_group_store.due_groups``) and
starts one read per group; a group is never read twice at once. At most
``MAX_HELD`` reads are open at a time, each holding at most one answer,
fewer at a low rate so none waits long for its start; answers are saved
one at a time. A failed read is not retried for ``RETRY_SECONDS``, and the
next try asks with the next member. To tell which members' numbers changed,
it keeps ``league_group_store.standings_seen`` of each current group's last
saved answer: about 1 KB a group, cleared when a new week starts.

Quiet (``quiet``): no group request from 04:30 to 07:30 UTC every day; on a
Monday from 04:30 until the promotion list's re-check has asked everyone
(07:30 if that re-check is off); on the Reset that ends a Season from 04:30
until that Reset's Daily board is published; and whenever Legend I's
provider-outage pause is on. The group finder uses the same rule.

It prints one line counting what happened at most once a minute while it
works, and whenever it goes quiet, fails or stops.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import time
from array import array
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from . import league_group_store as store
from .async_runtime import wait_or_stop
from .collector_http import ProviderFailure
from .domain import is_season_boundary
from .league_group_api import (
    QUIET_FROM,
    GroupAnswerError,
    now,
    parse_group,
    quiet_hours,
)

if TYPE_CHECKING:
    from .collector import Collector

BATCH = 20
MAX_HELD = 50
IDLE_SECONDS = 5.0
QUIET_SECONDS = 30.0
LINK_SECONDS = 60.0
RETRY_SECONDS = 600.0
REPORT_SECONDS = 60.0
PROMOTION_RATE_SETTING = "CLASHLENS_PROMOTION_RECHECK_PER_SECOND"


async def quiet(collector: Collector, at: datetime) -> bool:
    """Whether group requests must wait now; True also during Legend I's
    outage pause. A Monday's re-check, once over, and a Season-end board,
    once published, are remembered so each is read from the database only
    until then."""
    if collector.client.provider_outage.active or quiet_hours(at):
        return True
    at = at.astimezone(UTC)
    if at.time() < QUIET_FROM:
        return False
    reset = at.replace(hour=5, minute=0, second=0, microsecond=0)
    settled = collector.group_settled
    if at.weekday() == 0 and ("scan", reset) not in settled:
        if _promotion_recheck_on() and await collector.database_call(
            store.promotion_scan_due, collector.database, reset
        ):
            return True
        settled.add(("scan", reset))
    if is_season_boundary(reset) and ("board", reset) not in settled:
        if not await collector.database_call(
            store.board_published, collector.database, reset
        ):
            return True
        settled.add(("board", reset))
    return False


def _promotion_recheck_on() -> bool:
    try:
        rate = float(os.environ.get(PROMOTION_RATE_SETTING, "20"))
    except ValueError:
        return False
    return 0 < rate < math.inf


async def run(
    collector: Collector, stop_requested: asyncio.Event, clock: Callable[[], datetime] = now
) -> None:
    """Read groups until stopped; never ends the collector early."""
    if collector.group_keys is None or collector.group_client is None:
        await stop_requested.wait()
        return
    await _Reader(collector, clock).run(stop_requested)


class _Reader:
    def __init__(self, collector: Collector, clock: Callable[[], datetime]) -> None:
        assert collector.group_keys is not None
        self.collector = collector
        self.clock = clock
        self.held = asyncio.Semaphore(min(MAX_HELD, 5 * collector.group_keys.starts_per_second))
        self.saving = asyncio.Lock()
        self.reading: dict[int, asyncio.Task[None]] = {}
        self.tried: dict[int, str] = {}
        self.retry_at: dict[int, float] = {}
        self.counts: Counter[str] = Counter()
        self.report_after = 0.0
        self.link_after = 0.0
        self.week: datetime | None = None
        self.seen: dict[int, array[int]] = {}

    async def run(self, stop_requested: asyncio.Event) -> None:
        try:
            while not stop_requested.is_set():
                try:
                    pause = await self.step(stop_requested)
                except Exception as error:  # noqa: BLE001 - tried again after a pause
                    self.report("failed", error=type(error).__name__)
                    pause = QUIET_SECONDS
                if pause:
                    await wait_or_stop(stop_requested, pause)
        finally:
            for task in self.reading.values():
                task.cancel()
            await asyncio.gather(*self.reading.values(), return_exceptions=True)
            self.report("stopped")

    async def step(self, stop_requested: asyncio.Event) -> float:
        at = self.clock()
        if await quiet(self.collector, at):
            self.report("quiet")
            return QUIET_SECONDS
        database = self.collector.database
        if store.week_start(at) != self.week:
            self.week = store.week_start(at)
            self.seen.clear()
        if time.monotonic() >= self.link_after:
            self.counts["linked"] += await self.collector.database_call(
                store.link_archives, database
            )
            self.link_after = time.monotonic() + LINK_SECONDS
        waiting = time.monotonic()
        self.retry_at = {g: t for g, t in self.retry_at.items() if t > waiting}
        skip = [*self.reading, *self.retry_at]
        due = await self.collector.database_call(store.due_groups, database, at, BATCH, skip)
        if not due:
            self.report("idle")
            return IDLE_SECONDS
        for group in due:
            await self.held.acquire()
            if stop_requested.is_set():
                self.held.release()
                break
            self.reading[group.id] = asyncio.create_task(self.read(group))
        return 0.0

    async def read(self, group: store.DueGroup) -> None:
        collector = self.collector
        assert collector.group_keys is not None and collector.group_client is not None
        try:
            member = group.asking_member(self.tried.get(group.id))
            self.tried[group.id] = member
            response = await collector.group_client.fetch_league_group(
                collector.group_keys, group.tag, group.week_start, member
            )
            if response.http_status != 200:
                self.failed(group, f"http_{response.http_status}")
                return
            read = store.GroupRead(
                group.id, member, self.clock(), response.body,
                hashlib.sha256(response.body).hexdigest(), parse_group(response.body),
                group.final,
            )
            async with self.saving:
                seen = self.seen.pop(group.id, None)
                outcome = await collector.database_call(
                    store.save_read, collector.database, collector.spool, read, seen
                )
                if not group.final:
                    self.seen[group.id] = store.standings_seen(read.answer)
            self.counts[outcome] += 1
            self.counts["finals"] += group.final
            self.retry_at.pop(group.id, None)
            self.tried.pop(group.id, None)
        except ProviderFailure as error:
            if error.category != "league_groups_paused":
                self.failed(group, error.category)
        except GroupAnswerError:
            self.failed(group, "unreadable_answer")
        except Exception as error:  # noqa: BLE001 - this group waits, the rest go on
            self.failed(group, type(error).__name__)
        finally:
            self.reading.pop(group.id, None)
            self.held.release()

    def failed(self, group: store.DueGroup, reason: str) -> None:
        self.counts[f"failed_{reason}"] += 1
        self.retry_at[group.id] = time.monotonic() + RETRY_SECONDS

    def report(self, status: str, **fields: object) -> None:
        counts = +self.counts
        if not counts and not fields:
            return
        if status == "idle" and time.monotonic() < self.report_after:
            return
        print(
            json.dumps({"event": "league_group_reader", "status": status,
                        **fields, **counts}),
            flush=True,
        )
        self.counts = Counter()
        self.report_after = time.monotonic() + REPORT_SECONDS
