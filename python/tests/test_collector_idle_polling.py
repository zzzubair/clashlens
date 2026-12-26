"""The collector's loops query the database less while nothing is due, and
still start due work at once (Dec 2026 audit of idle database polling)."""

from __future__ import annotations

import asyncio
import importlib
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import psycopg
import pytest
from collector_support import _Client, _collector, _Spool, _Store

from clashlens import collector_reset
from clashlens.collector_db import CollectorIntent, CollectorWork, DueClaim

collector_module = importlib.import_module("clashlens.collector")


class _IntentStore(_Store):
    def __init__(self, spool: _Spool) -> None:
        super().__init__(spool)
        self.admissions: list[float] = []
        self.failed_admissions = 0
        self.polls = {True: 0, False: 0}
        self.due: dict[bool, list[CollectorIntent]] = {True: [], False: []}
        self.reset_work: dict[int, tuple[str, timedelta]] = {}
        self.sweeps = 0

    def admit_discovery_profiles(self, _now: datetime) -> None:
        self.admissions.append(time.monotonic())
        if len(self.admissions) <= self.failed_admissions:
            raise psycopg.errors.QueryCanceled("canceling statement due to statement timeout")

    def pending_intents(
        self, limit: int, now: datetime, *,
        interactive: bool | None = None, **_kwargs: object,
    ) -> list[CollectorIntent]:
        assert interactive is not None
        self.polls[interactive] += 1
        due = [intent for intent in self.due[interactive] if intent.due_at is None or intent.due_at <= now]
        return due[:limit]

    def begin_reset(self, boundary: datetime, *, local_regular_inflight: int) -> int | None:
        if not self.reset_work:
            return None
        self.sweeps += 1
        self.due[False] = [
            CollectorIntent(kind, boundary, work_id, f"#{work_id}", work_id=work_id, sweep_id=1, due_at=boundary + after)
            for work_id, (kind, after) in self.reset_work.items()
        ]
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
            idle = (list(store.admissions), dict(store.polls))
            store.due[True] = [CollectorIntent("live_refresh", datetime.now(UTC), 1, "#1", work_id=1)]
            due_at = time.monotonic()
            async with asyncio.timeout(2):
                while 1 not in started:
                    await asyncio.sleep(0.001)
            assert len(idle[0]) == 1
            assert idle[1][False] == 1
            assert 2 <= idle[1][True] <= 4
            return started[1] - due_at
        finally:
            stop.set()
            await task

    assert asyncio.run(run()) < 0.6


def test_a_failed_discovery_admission_is_tried_again_two_seconds_after_it_began() -> None:
    store = _IntentStore(_Spool())
    store.failed_admissions = 1
    collector, _started = _intent_collector(store)

    async def run() -> None:
        stop = asyncio.Event()
        task = asyncio.create_task(collector._intent_loop(stop, False, 0.001))
        await asyncio.sleep(2.3)
        stop.set()
        await task

    asyncio.run(run())

    assert len(store.admissions) == 2
    assert 1.95 <= store.admissions[1] - store.admissions[0] < 2.2


def test_reset_work_starts_on_the_pass_it_comes_due(monkeypatch: pytest.MonkeyPatch) -> None:
    """The Reset's profiles come due 3 min 40 s after it begins, its battle
    logs at 7 min 20 s and its settlement checks at 20 min, each while other
    intent work is idle and backed off for 2 s."""
    boundary = datetime.now(UTC).replace(hour=5, minute=0, second=0, microsecond=0)
    clock = [boundary + timedelta(seconds=1)]

    class Clock(datetime):
        @classmethod
        def now(cls, tz: object = None) -> datetime:  # type: ignore[override]
            return clock[0]

    monkeypatch.setattr(collector_module, "datetime", Clock)
    store = _IntentStore(_Spool())
    store.reset_work = {
        2: ("reset_baseline", collector_reset.PROFILE_PASS_FROM),
        3: ("reset_baseline", collector_reset.BATTLE_LOG_PASS_FROM),
        4: ("reset_settlement", collector_reset.SETTLEMENT_DELAY),
    }
    collector, started = _intent_collector(store)

    async def run() -> list[float]:
        stop = asyncio.Event()
        task = asyncio.create_task(collector._intent_loop(stop, False, 0.001))
        delays = []
        try:
            for work_id, (_kind, after) in store.reset_work.items():
                await asyncio.sleep(0.3)
                polls = store.polls[False]
                await asyncio.sleep(0.3)
                assert (store.polls[False], work_id in started) == (polls, False)
                clock[0] = boundary + after
                due_at = time.monotonic()
                async with asyncio.timeout(2):
                    while work_id not in started:
                        await asyncio.sleep(0.001)
                delays.append(started[work_id] - due_at)
            return delays
        finally:
            stop.set()
            await task

    delays = asyncio.run(run())

    assert store.sweeps == 1
    assert max(delays) < 0.1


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


class _HeldChecks:
    """Player checks that end only when released. Once closed, every check,
    one that starts later included, ends at once, so the loop can drain."""

    def __init__(self, collector: object) -> None:
        self.releases: list[asyncio.Event] = []
        self.starts: list[float] = []
        self.closed = False
        collector.collect_player = self.check  # type: ignore[attr-defined]

    async def check(self, _work: CollectorWork, *, lane: str, **_kwargs: object) -> list[str]:
        release = asyncio.Event()
        if self.closed:
            release.set()
        self.releases.append(release)
        self.starts.append(time.monotonic())
        await release.wait()
        return ["recorded"]

    def close(self) -> None:
        self.closed = True
        for release in self.releases:
            release.set()


def test_while_every_key_is_busy_freed_slots_are_claimed_together() -> None:
    """A claim per 4 freed slots (a quarter of 16), not one per freed slot."""
    store = _ClaimStore(_Spool(), due=10_000)
    collector = _collector(store.spool, store, _Client(store.spool))
    collector.regular_parallelism = 16
    collector.regular_keys = SimpleNamespace(waiting=3)  # type: ignore[assignment]
    checks = _HeldChecks(collector)
    inflight: list[int] = []

    async def run() -> None:
        stop = asyncio.Event()
        task = asyncio.create_task(collector._regular_loop(stop, 0.001))
        try:
            await asyncio.sleep(0.05)
            for index in range(12):
                checks.releases[index].set()
                await asyncio.sleep(0.05)
                inflight.append(collector.regular_inflight)
        finally:
            stop.set()
            checks.close()
            await task

    asyncio.run(run())

    assert store.rounds == 4
    assert min(inflight) >= 12


def test_one_freed_slot_is_claimed_at_once_when_the_key_queue_drains() -> None:
    """While requests wait for keys one freed slot of 16 waits for the round;
    once no request waits, its next check starts within 0.1 s, not up to 1 s
    later."""
    store = _ClaimStore(_Spool(), due=10_000)
    collector = _collector(store.spool, store, _Client(store.spool))
    collector.regular_parallelism = 16
    keys = SimpleNamespace(waiting=3)
    collector.regular_keys = keys  # type: ignore[assignment]
    checks = _HeldChecks(collector)

    async def run() -> tuple[tuple[int, int], float]:
        stop = asyncio.Event()
        task = asyncio.create_task(collector._regular_loop(stop, 0.001))
        try:
            await asyncio.sleep(0.05)
            checks.releases[0].set()
            await asyncio.sleep(0.2)
            held = (len(checks.starts), collector.regular_inflight)
            keys.waiting = 0
            drained = time.monotonic()
            async with asyncio.timeout(1):
                while len(checks.starts) < 17:
                    await asyncio.sleep(0.001)
            return held, checks.starts[16] - drained
        finally:
            stop.set()
            checks.close()
            await task

    held, started_after = asyncio.run(run())

    assert held == (16, 15)
    assert started_after < 0.1


class _LockedPlayerStore(_Store):
    """One quiet player is due, but another update holds its row until
    `released_at`; claims that could take it skip it meanwhile and say so.
    With `overlay`, only the overlay claim (one given `only`) can see it."""

    def __init__(self, spool: _Spool, *, overlay: bool) -> None:
        super().__init__(spool)
        self.overlay = overlay
        self.released_at = float("inf")
        self.claimed = False

    def claim_due_players(
        self, limit: int, now: datetime | None = None, *,
        only: list[int] | None = None, **_kwargs: object,
    ) -> DueClaim:
        claim = DueClaim()
        if self.claimed or self.overlay != (only is not None):
            return claim
        if time.monotonic() < self.released_at:
            claim.held = True
            return claim
        self.claimed = True
        claim.append(CollectorWork(1, "#QUIET", now))
        return claim


@pytest.mark.parametrize("overlay", [False, True], ids=["ordinary", "overlay"])
def test_a_quiet_player_another_update_held_starts_soon_after_release(overlay: bool) -> None:
    """Never slow quiet players: a claim that skipped a held due player is
    retried within 0.1 s, so the check starts soon after the row is released,
    not at the next once-a-second round. An overlay player is due 60 s before
    the ordinary claim would see it, so its claim's report counts too."""
    store = _LockedPlayerStore(_Spool(), overlay=overlay)
    collector = _collector(store.spool, store, _Client(store.spool))

    async def overlay_players(_now: datetime) -> list[int]:
        return [1] if overlay else []

    collector._open_overlays = overlay_players  # type: ignore[method-assign]
    checks = _HeldChecks(collector)

    async def run() -> float:
        stop = asyncio.Event()
        store.released_at = time.monotonic() + 0.3
        task = asyncio.create_task(collector._regular_loop(stop, 0.001))
        try:
            async with asyncio.timeout(2):
                while not checks.starts:
                    await asyncio.sleep(0.001)
            return checks.starts[0] - store.released_at
        finally:
            stop.set()
            checks.close()
            await task

    started_after = asyncio.run(run())

    assert 0 <= started_after < 0.1
