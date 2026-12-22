"""The collector's loops query the database less while nothing is due, and
still start due work at once (CLAS-195 audit, finding 3)."""

from __future__ import annotations

import asyncio
import importlib
import time
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from collector_support import _Client, _collector, _Spool, _Store

from clashlens.collector_db import CollectorIntent, CollectorWork

collector_module = importlib.import_module("clashlens.collector")


class _IntentStore(_Store):
    def __init__(self, spool: _Spool) -> None:
        super().__init__(spool)
        self.admissions = 0
        self.polls = {True: 0, False: 0}
        self.due: dict[bool, list[CollectorIntent]] = {True: [], False: []}
        self.sweep_from = float("inf")
        self.sweeps: list[float] = []

    def admit_discovery_profiles(self, _now: datetime) -> None:
        self.admissions += 1

    def pending_intents(
        self, limit: int, _now: datetime | None = None, *,
        interactive: bool | None = None, **_kwargs: object,
    ) -> list[CollectorIntent]:
        assert interactive is not None
        self.polls[interactive] += 1
        return self.due[interactive][:limit]

    def begin_reset(self, _boundary: datetime, *, local_regular_inflight: int) -> int | None:
        if time.monotonic() < self.sweep_from:
            return None
        self.sweeps.append(time.monotonic())
        self.due[False] = [CollectorIntent("reset_baseline", _boundary, 2, "#2", work_id=2, sweep_id=1)]
        return 1

    @staticmethod
    def expire_settlement_checks(_now: datetime) -> int:
        return 0


def _intent_collector(store: _IntentStore) -> tuple[object, dict[int, float]]:
    collector = _collector(store.spool, store, _Client(store.spool))
    started: dict[int, float] = {}

    async def collect_intent(intent: CollectorIntent) -> str:
        assert intent.work_id is not None
        started[intent.work_id] = time.monotonic()
        store.due = {flag: [i for i in due if i is not intent] for flag, due in store.due.items()}
        return "complete"

    collector.intents.collect = collect_intent  # type: ignore[method-assign]
    return collector, started


def test_idle_intent_loop_backs_off_and_a_new_refresh_still_starts_within_half_a_second() -> None:
    """In 1.25 s idle: one discovery admission (one per 2 s, not one per pass),
    one query for other intent work (one per 2 s), and one Refresh query per 0.5 s."""
    store = _IntentStore(_Spool())
    collector, started = _intent_collector(store)

    async def run() -> float:
        stop = asyncio.Event()
        task = asyncio.create_task(collector._intent_loop(stop, False, 0.001))
        try:
            await asyncio.sleep(1.25)
            idle = (store.admissions, dict(store.polls))
            store.due[True] = [CollectorIntent("live_refresh", datetime.now(UTC), 1, "#1", work_id=1)]
            due_at = time.monotonic()
            async with asyncio.timeout(2):
                while 1 not in started:
                    await asyncio.sleep(0.001)
            assert idle[0] == 1
            assert idle[1][False] == 1
            assert 2 <= idle[1][True] <= 4
            return started[1] - due_at
        finally:
            stop.set()
            await task

    assert asyncio.run(run()) < 0.6


def test_reset_work_starts_on_the_pass_its_sweep_begins(monkeypatch: pytest.MonkeyPatch) -> None:
    """Other intent work is idle and backed off for 2 s when the Reset begins."""
    reset = datetime.now(UTC).replace(hour=5, minute=0, second=1, microsecond=0)

    class Clock(datetime):
        @classmethod
        def now(cls, tz: object = None) -> datetime:  # type: ignore[override]
            return reset

    monkeypatch.setattr(collector_module, "datetime", Clock)
    store = _IntentStore(_Spool())
    store.sweep_from = time.monotonic() + 0.5
    collector, started = _intent_collector(store)

    async def run() -> None:
        stop = asyncio.Event()
        task = asyncio.create_task(collector._intent_loop(stop, False, 0.001))
        try:
            async with asyncio.timeout(2):
                while 2 not in started:
                    await asyncio.sleep(0.001)
        finally:
            stop.set()
            await task

    asyncio.run(run())

    assert started[2] - store.sweeps[0] < 0.1


class _ClaimStore(_Store):
    def __init__(self, spool: _Spool, due: int) -> None:
        super().__init__(spool)
        self.due = due
        self.rounds = 0

    def claim_due_players(
        self, limit: int, now: datetime | None = None, *,
        first_battle_pending: bool | None = None, **_kwargs: object,
    ) -> list[CollectorWork]:
        if first_battle_pending is None:
            self.rounds += 1
        count = min(limit, self.due)
        self.due -= count
        return [CollectorWork(index, f"#{index}", now) for index in range(count)]


def test_a_caught_up_regular_lane_claims_once_a_second() -> None:
    store = _ClaimStore(_Spool(), due=0)
    collector = _collector(store.spool, store, _Client(store.spool))

    async def run() -> None:
        stop = asyncio.Event()
        task = asyncio.create_task(collector._regular_loop(stop, 0.001))
        await asyncio.sleep(1.5)
        stop.set()
        await task

    asyncio.run(run())

    assert store.rounds == 2


def _timed_checks(collector: object, seconds: float) -> list[float]:
    finished: list[float] = []

    async def check(_work: CollectorWork, *, lane: str, **_kwargs: object) -> list[str]:
        await asyncio.sleep(seconds)
        finished.append(time.monotonic())
        return ["recorded"]

    collector.collect_player = check  # type: ignore[method-assign]
    return finished


def test_freed_slots_refill_at_once_while_keys_could_start_more() -> None:
    """Never slow quiet players: with no request waiting for a key, a slot is
    never left empty while players are due. 4 slots of 10 ms checks fit 200 in
    0.5 s; one claim a second would allow 8."""
    store = _ClaimStore(_Spool(), due=10_000)
    collector = _collector(store.spool, store, _Client(store.spool))
    collector.regular_parallelism = 4
    finished = _timed_checks(collector, 0.01)

    async def run() -> None:
        stop = asyncio.Event()
        task = asyncio.create_task(collector._regular_loop(stop, 0.001))
        await asyncio.sleep(0.5)
        stop.set()
        await task

    asyncio.run(run())

    assert len(finished) >= 120


def test_while_every_key_is_busy_freed_slots_are_claimed_together() -> None:
    """A claim per 4 freed slots (a quarter of 16), not one per freed slot."""
    store = _ClaimStore(_Spool(), due=10_000)
    collector = _collector(store.spool, store, _Client(store.spool))
    collector.regular_parallelism = 16
    collector.regular_keys = SimpleNamespace(waiting=3)  # type: ignore[assignment]
    releases: list[asyncio.Event] = []
    inflight: list[int] = []

    async def check(_work: CollectorWork, *, lane: str, **_kwargs: object) -> list[str]:
        release = asyncio.Event()
        releases.append(release)
        await release.wait()
        return ["recorded"]

    collector.collect_player = check  # type: ignore[method-assign]

    async def run() -> None:
        stop = asyncio.Event()
        task = asyncio.create_task(collector._regular_loop(stop, 0.001))
        await asyncio.sleep(0.05)
        for index in range(12):
            releases[index].set()
            await asyncio.sleep(0.05)
            inflight.append(collector.regular_inflight)
        stop.set()
        for release in releases:
            release.set()
        await task

    asyncio.run(run())

    assert store.rounds == 4
    assert min(inflight) >= 12
