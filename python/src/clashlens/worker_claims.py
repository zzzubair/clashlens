"""Which claims one worker process holds, and whether a lane has started each.

A job leased in the database is not always running: a batch transaction
leases several at once, and each waits here until a lane frees up.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Collection
from enum import StrEnum
from threading import Lock
from time import monotonic
from typing import Any

from .db import Claim, LeaseLost


class ClaimStage(StrEnum):
    """Where one claim this worker process holds stands.

    ``BUFFERED``: a batch transaction leased it; it waits for a lane and
    counts against no lane yet. ``RUNNING``: a lane holds it, counting
    against its kind's lanes until the job ends.

    Events, all owned by ``ClaimLedger`` (one per worker process):

    - ``fill``: a lane finds its kind's batch empty and leases a new one,
      every claim ``BUFFERED``. Those beyond the free lanes are leased ahead:
      they wait for busy lanes.
    - ``take``: a lane takes the oldest ``BUFFERED`` claim, now ``RUNNING``.
      One that waited half its lease is renewed first; if the lease was lost
      meanwhile it is dropped, as another worker or queue maintenance owns
      the job. A failed renewal for any other reason leaves it ``BUFFERED``.
    - ``start_alone``: a claim made on its own, unbatched, is ``RUNNING`` from
      before it is made; it is refused while its kind has ``BUFFERED`` claims
      not leased ahead, so those start first. Claims leased ahead never hold
      it up, or a full batch would keep the board's build waiting for as long
      as day results do.
    - ``finish``: the job's outcome, retry or failure is now in the database;
      the process no longer holds it.
    - ``give_back``: every lane was busy for half the lease of a ``BUFFERED``
      claim. It is given back before the lease runs out, which would use up
      one of the job's tries although no lane started it.
    - ``release``: on stop, lanes finish what is ``RUNNING`` and claim nothing
      more, and every ``BUFFERED`` claim is given back and is claimable at once.

    Nothing here survives a crash or restart: the database still shows the
    jobs leased, their leases run out and queue maintenance retries them.
    A ``BUFFERED`` claim whose return failed is given back again until the
    database takes it, but its lease may run out first.
    """

    BUFFERED = "buffered"
    RUNNING = "running"


Kind = tuple[str, ...]


class ClaimLedger:
    """Each kind's ``BUFFERED`` claims, oldest first, and ``RUNNING`` count.

    ``lanes`` is how many lanes of each kind may run a job.
    """

    def __init__(self, kinds: Collection[Kind]) -> None:
        self._buffered: dict[Kind, deque[tuple[float, Claim]]] = {
            kind: deque() for kind in kinds
        }
        self._locks = {kind: Lock() for kind in kinds}
        self._running = dict.fromkeys(kinds, 0)
        self._ahead = dict.fromkeys(kinds, 0)
        self._count_lock = Lock()
        self.lanes = dict.fromkeys(kinds, 1)

    def __contains__(self, kind: object) -> bool:
        return kind in self._buffered

    def held(self, kind: Kind) -> dict[ClaimStage, int]:
        with self._count_lock:
            running = self._running[kind]
        return {ClaimStage.BUFFERED: len(self._buffered[kind]), ClaimStage.RUNNING: running}

    def free_lanes(self, kind: Kind) -> int:
        """Lanes not ``RUNNING`` a job, counting at least the one that asks."""
        return max(1, self.lanes[kind] - self.held(kind)[ClaimStage.RUNNING])

    def start_alone(self, kind: Kind) -> bool:
        """Count an unbatched claim ``RUNNING``, unless claims wait that were
        not leased ahead."""
        with self._locks[kind]:
            if self.held(kind)[ClaimStage.BUFFERED] > self._ahead[kind]:
                return False
            self._count(kind, 1)
            return True

    def take(
        self,
        kind: Kind,
        *,
        lease_seconds: int,
        fill: Callable[[int], list[Claim]],
        renew: Callable[[Claim], Any],
    ) -> Claim | None:
        """The oldest ``BUFFERED`` claim, now ``RUNNING``; None if none.

        ``fill`` is told how many lanes are free. The same count says which
        claims are leased ahead: another lane may free up during the fill.
        """
        with self._locks[kind]:
            batch = self._buffered[kind]
            if not batch:
                claimed_at, free = monotonic(), self.free_lanes(kind)
                batch.extend((claimed_at, claim) for claim in fill(free))
                self._ahead[kind] = max(0, len(batch) - free)
            while batch:
                claimed_at, claim = batch[0]
                if monotonic() - claimed_at >= lease_seconds / 2:
                    # Slow jobs ahead of it, such as army redecodes, used
                    # half its lease: renew it before it starts, unless it
                    # is lost. It stays buffered until renewed.
                    try:
                        renew(claim)
                    except LeaseLost:
                        batch.popleft()
                        continue
                batch.popleft()
                self._count(kind, 1)
                return claim
            return None

    def take_alike(self, kind: Kind, first: Claim, alike: Callable[[list[Claim]], bool],
                   *, lease_seconds: int) -> list[Claim]:
        """The ``BUFFERED`` claims one lane can work out in step with ``first``,
        which it took: each that keeps ``alike`` true of them all. Together
        they count as the one ``RUNNING``, as they end together."""
        if not alike([first]):
            return []
        with self._locks[kind]:
            batch = self._buffered[kind]
            taken, left = [], []
            for claimed_at, claim in batch:
                fresh = monotonic() - claimed_at < lease_seconds / 2
                if fresh and alike([first, *taken, claim]):
                    taken.append(claim)
                else:
                    left.append((claimed_at, claim))
            batch.clear()
            batch.extend(left)
            self._ahead[kind] = min(self._ahead[kind], len(left))
            return taken

    def finish(self, kind: Kind) -> None:
        self._count(kind, -1)

    def give_back(self, waited_seconds: float) -> list[Claim]:
        """Each ``BUFFERED`` claim that waited this long, no longer held. A kind
        a lane is taking from or filling now is skipped, not waited for."""
        claims: list[Claim] = []
        for kind, batch in self._buffered.items():
            if not self._locks[kind].acquire(blocking=False):
                continue
            try:
                while batch and monotonic() - batch[0][0] >= waited_seconds:
                    claims.append(batch.popleft()[1])
            finally:
                self._locks[kind].release()
        return claims

    def release(self) -> list[Claim]:
        """Every ``BUFFERED`` claim, no longer held, to give back."""
        claims: list[Claim] = []
        for kind, batch in self._buffered.items():
            with self._locks[kind]:
                claims.extend(claim for _claimed_at, claim in batch)
                batch.clear()
        return claims

    def _count(self, kind: Kind, change: int) -> None:
        with self._count_lock:
            self._running[kind] += change
