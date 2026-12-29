"""Read every known Legend II and III group every 30 minutes, in shadow.

A task inside the collector on the group key and client (``league_group_api``),
off whenever they are. Nothing it saves is shown anywhere yet. Each pass
takes up to ``BATCH`` due groups (``league_group_store.due_groups``) and
starts one read per group; a group is never read twice at once. At most
``MAX_HELD`` reads are open at a time, each holding at most one answer: room
for a minute of the 1.6 answers a second that 2,800 groups give, about 8 MB.
At a low rate fewer are still being asked, so none waits long for its start.
Answers that arrive while others are being saved wait and are saved together
(``_Reader.saved``): on a busy day new bytes wait for a spool cleanup of many
seconds, whether they are one answer's or forty's.

A failed read is not retried for ``RETRY_SECONDS``, and the next try asks
with the next member; a finished week's group whose final read fails
``FINAL_TRIES`` times is left until the collector restarts or its week is too
old to be read (``league_group_store.FINALS_WITHIN``), when the reader
forgets it. Each failed read counts once, whatever else fails while it is
handled. A request no key started asked the game nothing: it costs no try,
keeps its member and waits ``QUIET_SECONDS``. An answer that is an error,
cannot be read or does not list its asker saves no read: only its bytes are
kept (``league_group_store.keep_answers``). To tell which members' numbers
changed, it keeps ``league_group_store.standings_seen`` of each current
group's last saved answer: about 1 KB a group, cleared when a new week
starts.

Nothing is asked or saved while the spool is closed to new answers, as it is
for Legend I. When the collector stops, no new request starts, and the
answers already asked for are saved before the reader ends.

Quiet (``quiet``): no group request from 04:30 to 07:30 UTC every day; on a
Monday from 04:30 until the promotion list's re-check has asked everyone
(07:30 if that re-check is off, or retired because the groups decide
promotions: ``promotion_recheck.groups_decide``); on the Reset that ends a
Season from 04:30 until that Reset's Daily board is final
(``league_group_store.season_end_final``), both however many days that
takes; and whenever Legend I's provider-outage pause is on. The group
finder uses the same rule.

It prints one line counting what happened at most once a minute while it
works, and whenever it goes quiet, fails or stops, naming the newest kept
answer of each failure.
"""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import json
import math
import os
import time
from array import array
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from . import league_group_store as store
from . import promotion_recheck
from .async_runtime import drain_awaitable, wait_or_stop
from .collector_http import FetchedResponse, ProviderFailure
from .domain import ranked_day_for
from .league_group_api import (
    QUIET_FROM,
    GroupAnswerError,
    now,
    parse_group,
    quiet_hours,
)
from .spool import SpoolError

if TYPE_CHECKING:
    from .collector import Collector

BATCH = 20
MAX_HELD = 100
IDLE_SECONDS = 5.0
QUIET_SECONDS = 30.0
LINK_SECONDS = 60.0
RETRY_SECONDS = 600.0
FINAL_TRIES = 5
REPORT_SECONDS = 60.0
PROMOTION_RATE_SETTING = "CLASHLENS_PROMOTION_RECHECK_PER_SECOND"


async def quiet(collector: Collector, at: datetime) -> bool:
    """Whether group requests must wait now; True also during Legend I's
    outage pause. The latest Monday's re-check and the latest Season end's
    board, each from 04:30 on its day, hold until done, past midnight and
    the next days' quiet hours too: the database says whether each is done,
    so a restart keeps the wait. Each, once done, is remembered so it is
    read from the database only until then; a later Monday or Season end
    replaces it."""
    if collector.client.provider_outage.active or quiet_hours(at):
        return True
    at = at.astimezone(UTC)
    reset = at.replace(hour=5, minute=0, second=0, microsecond=0)
    if at.time() < QUIET_FROM:
        reset -= timedelta(days=1)
    monday = reset - timedelta(days=reset.weekday())
    season_end = ranked_day_for(reset).season_start
    settled = collector.group_settled
    if ("scan", monday) not in settled:
        if _promotion_recheck_on(collector) and await collector.database_call(
            store.promotion_scan_due, collector.database, monday
        ):
            return True
        settled.add(("scan", monday))
    if ("board", season_end) not in settled:
        if not await collector.database_call(
            store.season_end_final, collector.database, season_end
        ):
            return True
        settled.add(("board", season_end))
    return False


def _promotion_recheck_on(collector: Collector) -> bool:
    if promotion_recheck.groups_decide(collector):
        return False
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


Unsaved = tuple[store.GroupRead, "asyncio.Future[str | None]"]


class _Reader:
    def __init__(self, collector: Collector, clock: Callable[[], datetime]) -> None:
        assert collector.group_keys is not None
        self.collector = collector
        self.clock = clock
        self.held = asyncio.Semaphore(MAX_HELD)
        self.asking = asyncio.Semaphore(min(MAX_HELD, 5 * collector.group_keys.starts_per_second))
        self.saving = asyncio.Lock()
        self.unsaved: list[Unsaved] = []
        self.reading: dict[int, asyncio.Task[None]] = {}
        self.tried: dict[int, str] = {}
        self.group_weeks: dict[int, datetime] = {}
        self.retry_at: dict[int, float] = {}
        self.final_failures: Counter[int] = Counter()
        self.counts: Counter[str] = Counter()
        self.kept: dict[str, str] = {}
        self.report_after = 0.0
        self.link_after = 0.0
        self.week: datetime | None = None
        self.seen: dict[int, array[int]] = {}

    async def run(self, stop_requested: asyncio.Event) -> None:
        graceful = False
        try:
            while not stop_requested.is_set():
                try:
                    pause = await self.step(stop_requested)
                except Exception as error:  # noqa: BLE001 - tried again after a pause
                    self.report("failed", error=type(error).__name__)
                    pause = QUIET_SECONDS
                if pause:
                    await wait_or_stop(stop_requested, pause)
            graceful = True
        finally:
            if not graceful:
                for task in self.reading.values():
                    task.cancel()
            await drain_awaitable(
                asyncio.gather(*self.reading.values(), return_exceptions=True)
            )
            self.report("stopped")

    async def step(self, stop_requested: asyncio.Event) -> float:
        at = self.clock()
        if await quiet(self.collector, at):
            self.report("quiet")
            return QUIET_SECONDS
        if not await self.collector._spool_available():
            self.report("spool_paused")
            return QUIET_SECONDS
        database = self.collector.database
        if store.week_start(at) != self.week:
            self.week = store.week_start(at)
            self.seen.clear()
            self.forget(self.week - store.FINALS_WITHIN)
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
        self.report("reading")
        for group in due:
            await self.held.acquire()
            await self.asking.acquire()
            if stop_requested.is_set():
                self.asking.release()
                self.held.release()
                break
            self.reading[group.id] = asyncio.create_task(self.read(group))
        return 0.0

    async def read(self, group: store.DueGroup) -> None:
        collector = self.collector
        assert collector.group_keys is not None and collector.group_client is not None
        last_tried = self.tried.get(group.id)
        try:
            self.group_weeks[group.id] = group.week_start
            member = group.asking_member(last_tried)
            self.tried[group.id] = member
            try:
                response = await collector.group_client.fetch_league_group(
                    collector.group_keys, group.tag, group.week_start, member
                )
            finally:
                self.asking.release()
            read = store.GroupRead(
                group.id, member, self.clock(), response.body,
                hashlib.sha256(response.body).hexdigest(), None, group.final,
            )
            if response.http_status != 200:
                await self.keep(group, read, response, f"http_{response.http_status}")
                return
            try:
                answer = parse_group(response.body)
            except GroupAnswerError:
                await self.keep(group, read, response, "unreadable_answer")
                return
            if member not in {listed.tag for listed in answer.members}:
                await self.keep(group, read, response, "asker_not_listed")
                return
            await self.save(group, dataclasses.replace(read, answer=answer))
        except ProviderFailure as error:
            if error.sent:
                self.failed(group, error.category)
            else:
                self.unstarted(group, last_tried, error.category)
        except (OSError, SpoolError) as error:
            collector.spool_health.record_failure(error)
            self.failed(group, "spool")
        except Exception as error:  # noqa: BLE001 - this group waits, the rest go on
            self.failed(group, type(error).__name__)
        finally:
            self.reading.pop(group.id, None)
            self.held.release()

    async def save(self, group: store.DueGroup, read: store.GroupRead) -> None:
        outcome = await self.saved(read)
        if outcome is None:
            self.failed(group, "spool_paused")
            return
        self.counts[outcome] += 1
        self.counts["finals"] += group.final
        self.retry_at.pop(group.id, None)
        self.tried.pop(group.id, None)
        self.final_failures.pop(group.id, None)
        self.group_weeks.pop(group.id, None)

    async def saved(self, read: store.GroupRead) -> str | None:
        """Save an answer together with those that wait when its turn comes;
        ``league_group_store.keep_answers``'s word for it, or None while the
        spool is closed. One batch has a thread for each answer: with more,
        some would be flushed after the others, and the next spool cleanup and
        every Legend I save behind it would wait for them."""
        outcome = asyncio.get_running_loop().create_future()
        self.unsaved.append((read, outcome))
        async with self.saving:
            while not outcome.done():
                batch = self.unsaved[:store.SPOOL_FLUSH_THREADS]
                del self.unsaved[:store.SPOOL_FLUSH_THREADS]
                await self.save_batch(batch)
        return await outcome

    async def save_batch(self, batch: list[Unsaved]) -> None:
        """Settle every answer of ``batch``. Bytes that cannot be kept fail
        them all; a read that cannot be saved fails alone, and its group's
        ``seen`` stays dropped, since the failed call may have committed."""
        collector = self.collector
        kept: list[str] | list[None] = [None] * len(batch)
        try:
            if await collector._spool_available():
                kept = await drain_awaitable(collector.database_call(
                    store.keep_answers, collector.database, collector.spool,
                    [read for read, _ in batch],
                ))
        except Exception as error:  # noqa: BLE001 - raised to each answer's read
            for _, outcome in batch:
                outcome.set_exception(error)
            return
        for (read, outcome), word in zip(batch, kept, strict=True):
            if word is not None and read.answer is not None:
                seen = self.seen.pop(read.group_id, None)
                try:
                    await drain_awaitable(collector.database_call(
                        store.save_read, collector.database, read, seen
                    ))
                    if not read.final:
                        self.seen[read.group_id] = store.standings_seen(read.answer)
                except Exception as error:  # noqa: BLE001 - raised to this answer's read
                    outcome.set_exception(error)
                    continue
            outcome.set_result(word)

    async def keep(
        self, group: store.DueGroup, read: store.GroupRead, response: FetchedResponse,
        reason: str,
    ) -> None:
        """Keep the bytes of an answer that saves no read, then wait as any
        failed read does. If keeping them fails, that failure is the read's
        one failure (``read``)."""
        if response.body and await self.saved(read) == "changed":
            self.kept[reason] = read.response_hash
        self.failed(group, reason)

    def unstarted(
        self, group: store.DueGroup, last_tried: str | None, reason: str
    ) -> None:
        """A request no key started (a pause, a key the game refused, no
        start in time) asked the game nothing: no try is charged and the same
        member asks next time."""
        self.counts[f"unstarted_{reason}"] += 1
        if last_tried is None:
            self.tried.pop(group.id, None)
        else:
            self.tried[group.id] = last_tried
        self.retry_at[group.id] = time.monotonic() + QUIET_SECONDS

    def failed(self, group: store.DueGroup, reason: str) -> None:
        self.counts[f"failed_{reason}"] += 1
        wait = RETRY_SECONDS
        if group.final:
            self.final_failures[group.id] += 1
            if self.final_failures[group.id] >= FINAL_TRIES:
                self.counts["finals_left"] += 1
                wait = math.inf
        self.retry_at[group.id] = time.monotonic() + wait

    def forget(self, oldest: datetime) -> None:
        """Drop what the reader keeps about groups from before ``oldest``,
        which are never due again, so their ids stop going to the database
        as groups to pass over."""
        for group_id in [g for g, week in self.group_weeks.items() if week < oldest]:
            for state in (self.group_weeks, self.tried, self.retry_at, self.final_failures):
                state.pop(group_id, None)

    def report(self, status: str, **fields: object) -> None:
        counts = +self.counts
        if not counts and not fields:
            return
        if status in {"idle", "reading"} and time.monotonic() < self.report_after:
            return
        kept = {"kept": self.kept} if self.kept else {}
        print(
            json.dumps({"event": "league_group_reader", "status": status,
                        **fields, **counts, **kept}),
            flush=True,
        )
        self.counts = Counter()
        self.kept = {}
        self.report_after = time.monotonic() + REPORT_SECONDS
