"""One saved answer every API request shares (Live board, known names)."""

from __future__ import annotations

import json
import math
import time
from collections.abc import Callable, Hashable
from datetime import datetime
from enum import StrEnum
from threading import Condition, Lock, Thread
from typing import Any

# After a shared copy's background read fails, the next for the same period
# (``key``) waits as long as the copy's own refresh interval, then twice as
# long after each further failure, never longer than this or than that interval
# when it is longer, and no wait once a read succeeds or the period changes. At
# this cap no read for that period starts for 300 seconds after each failure;
# each read holds a pool connection until its own statement timeout.
SHARED_COPY_RETRY_CAP_SECONDS = 300
# A request that finds no copy to serve waits this long for the read under
# way, then is refused as busy (a retryable 503). Waiting longer held one of
# the API's 40 request threads per visitor until they were all taken and even
# the health checks could not answer, though the database had connections free.
SHARED_COPY_WAIT_SECONDS = 0.05
# At most this many requests wait for a copy made with ``first_wait`` at once;
# more are refused as busy at once, so most request threads stay free.
SHARED_COPY_FIRST_WAITERS = 8


class CopyState(StrEnum):
    """How old the saved copy is for the period a request asks about.

    - ``MISSING``: no copy yet, or one read for another period (``key``, such
      as an earlier Legend day or Season). The request reads it itself.
    - ``FRESH``: younger than ``seconds``. Served as is.
    - ``STALE``: younger than ``longest``. Served at once while one
      background read replaces it; a caller giving ``stale_wait`` waits up to
      that long for the newer copy first.
    - ``EXPIRED``: ``longest`` or older, because background reads keep
      failing or running late. The request reads it itself.

    Events: a finished read makes the copy ``FRESH``, dated from when the
    read started; time moves it to ``STALE`` and then ``EXPIRED``; a new
    period makes it ``MISSING``. A failed background read is logged and
    leaves the old copy, still served until it is ``EXPIRED``; the next
    ``STALE`` request for that period after its wait
    (``SHARED_COPY_RETRY_CAP_SECONDS``) starts another. A failed request read reaches that
    visitor and changes nothing. Reads take turns, so requests that find the
    copy ``MISSING`` or ``EXPIRED`` wait for the one read under way, up to
    ``SHARED_COPY_WAIT_SECONDS``, and use it when it is ``FRESH``; past that
    wait they are refused as busy. The copy lives in memory only: a restart
    begins ``MISSING``.

    A copy made with ``first_wait`` is never read by a request: a request
    that finds it ``MISSING`` or ``EXPIRED`` starts one background read when
    none is under way and the wait after a failed one is over, and up to
    ``SHARED_COPY_FIRST_WAITERS`` requests wait for it, up to ``first_wait``
    seconds; one asking with ``wait`` None is not counted and waits until a
    read for its period ends. A read still running for an earlier period is
    waited out, then one for the request's period starts within the same
    wait. Once the read fails, or the wait is over, they are refused as busy.

    Owner: ``SharedCopy._state`` is the only place the state is decided.
    """

    MISSING = "missing"
    FRESH = "fresh"
    STALE = "stale"
    EXPIRED = "expired"


class CopyBusy(Exception):
    """No copy to serve, and the read under way did not finish within the
    request's wait. The API answers it with a retryable 503 ``busy``."""


def _start_thread(work: Callable[[], None]) -> None:
    Thread(target=work, name="clashlens-shared-copy", daemon=True).start()


class SharedCopy[Copy]:
    """One answer every request shares, read with ``current(database, now)``;
    see ``CopyState`` for when it is served, refreshed or read again."""

    def __init__(
        self,
        read: Callable[[Any, datetime], Copy],
        *,
        key: Callable[[datetime], Hashable],
        seconds: float,
        longest: float,
        name: str,
        clock: Callable[[], float] = time.monotonic,
        start: Callable[[Callable[[], None]], None] | None = None,
        first_wait: float | None = None,
    ) -> None:
        if not 0 < seconds <= longest:
            raise ValueError("a shared copy must refresh before it expires")
        # A background read replaces whatever copy is held, so a late one for
        # an earlier key leaves the current key's copy to be read again.
        self._first_wait = first_wait
        self._first_waiters = 0
        self._read = read
        self._key = key
        self._seconds = seconds
        self._longest = longest
        self._name = name
        self._clock = clock
        self._start = _start_thread if start is None else start
        self._lock = Lock()
        self._read_ended = Condition(self._lock)
        # Held for every read, so one runs at a time.
        self._reading = Lock()
        # (key, clock reading when its read started, copy)
        self._copy: tuple[Hashable, float, Copy] | None = None
        # True while the one background read started by a STALE copy runs.
        self._refreshing = False
        # No background read starts before this clock reading, which is
        # ``_retry_delay`` seconds after the last one, for ``_retry_key``, failed.
        self._retry_at = float("-inf")
        self._retry_delay = 0.0
        self._retry_key: Hashable = None

    def _state(self, key: Hashable) -> tuple[CopyState, Copy | None]:
        """The copy's state for ``key`` and the copy when it may be served.
        Call with ``_lock`` held."""
        copy = self._copy
        if copy is None or copy[0] != key:
            return CopyState.MISSING, None
        age = self._clock() - copy[1]
        if age < self._seconds:
            return CopyState.FRESH, copy[2]
        if age < self._longest:
            return CopyState.STALE, copy[2]
        return CopyState.EXPIRED, None

    def _may_start(self, key: Hashable) -> bool:
        """Whether a background read for ``key`` may start: none is under way
        and no wait after a failed read for ``key`` remains. Call with
        ``_lock`` held."""
        return not self._refreshing and (
            self._retry_key != key or self._clock() >= self._retry_at
        )

    def _load(self, database: Any, now: datetime) -> None:
        """Start the background read when there is no copy to serve for
        ``now``, none is under way and the wait after a failed one is over."""
        key = self._key(now)
        with self._lock:
            state, _ = self._state(key)
            start = state in (CopyState.MISSING, CopyState.EXPIRED) and self._may_start(
                key
            )
            self._refreshing = self._refreshing or start
        if start:
            self._begin(database, now, key)

    def current(
        self,
        database: Any,
        now: datetime,
        *,
        wait: float | None = SHARED_COPY_WAIT_SECONDS,
        within: float = math.inf,
        stale_wait: float = 0.0,
    ) -> Copy:
        """The copy for ``now``; with none to serve, waits up to ``wait``
        seconds (None: as long as it takes) for the read under way, then
        raises ``CopyBusy``. A copy made with ``first_wait`` waits up to that
        instead, or up to ``within`` seconds when the request has less left.
        A ``STALE`` copy is served once the read replacing it ends or
        ``stale_wait`` seconds pass, for a caller that asks too rarely to have
        had it refreshed by the request before; ``CopyBusy`` when it
        expired in that wait."""
        key = self._key(now)
        with self._lock:
            state, served = self._state(key)
            if state is CopyState.FRESH:
                return served  # type: ignore[return-value]
            refresh = state is CopyState.STALE and self._may_start(key)
            self._refreshing = self._refreshing or refresh
        if refresh:
            self._begin(database, now, key)
        if state is CopyState.STALE:
            if stale_wait > 0:
                with self._lock:
                    self._read_ended.wait_for(lambda: not self._refreshing, stale_wait)
                    _, served = self._state(key)
                if served is None:
                    raise CopyBusy
            return served  # type: ignore[return-value]
        if self._first_wait is not None:
            return self._await_read(
                database, now, None if wait is None else min(self._first_wait, within)
            )
        if not self._reading.acquire(timeout=-1 if wait is None else wait):
            raise CopyBusy
        try:
            with self._lock:
                # Read by another request while this one waited.
                state, served = self._state(key)
            if state is CopyState.FRESH:
                return served  # type: ignore[return-value]
            return self._read_copy(database, now, key)
        finally:
            self._reading.release()

    def _await_read(self, database: Any, now: datetime, wait: float | None) -> Copy:
        """The copy a background read for ``now`` makes, starting it when
        ``_load`` may, waiting up to ``wait`` seconds (None: uncounted, until
        a read for ``now`` ends); ``CopyBusy`` once it fails or the wait is
        over."""
        key = self._key(now)
        until = None if wait is None else time.monotonic() + wait
        with self._lock:
            state, served = self._state(key)
            if state in (CopyState.FRESH, CopyState.STALE):
                return served  # type: ignore[return-value]
            if wait is not None:
                if self._first_waiters >= SHARED_COPY_FIRST_WAITERS:
                    raise CopyBusy
                self._first_waiters += 1
        try:
            while True:
                self._load(database, now)
                with self._lock:
                    state, served = self._state(key)
                    if state in (CopyState.FRESH, CopyState.STALE):
                        return served  # type: ignore[return-value]
                    left = None if until is None else until - time.monotonic()
                    if left is not None and left <= 0:
                        raise CopyBusy
                    if self._refreshing:
                        self._read_ended.wait(left)
                    elif not self._may_start(key):
                        raise CopyBusy
        finally:
            if wait is not None:
                with self._lock:
                    self._first_waiters -= 1

    def _read_copy(self, database: Any, now: datetime, key: Hashable) -> Copy:
        started = self._clock()
        copy = self._read(database, now)
        with self._lock:
            self._copy = (key, started, copy)
            self._retry_at = float("-inf")
            self._retry_delay = 0.0
        return copy

    def _refresh(self, database: Any, now: datetime, key: Hashable) -> None:
        try:
            with self._reading:
                with self._lock:
                    # A request may already have read one for a later Legend
                    # day; with ``first_wait`` no request reads.
                    wanted = (
                        self._copy is not None and self._copy[0] == key
                        if self._first_wait is None
                        else self._state(key)[0] is not CopyState.FRESH
                    )
                if wanted:
                    self._read_copy(database, now, key)
        except Exception as error:  # noqa: BLE001 - a later request tries again
            self._failed(key, error)
        finally:
            with self._lock:
                self._refreshing = False
                self._read_ended.notify_all()

    def _begin(self, database: Any, now: datetime, key: Hashable) -> None:
        """Start the background read for ``key``; one that cannot start
        counts as a failed read, so waiters wake and a later request retries."""
        try:
            self._start(lambda: self._refresh(database, now, key))
        except Exception as error:  # noqa: BLE001 - a later request tries again
            self._failed(key, error)
            with self._lock:
                self._refreshing = False
                self._read_ended.notify_all()

    def _failed(self, key: Hashable, error: Exception) -> None:
        with self._lock:
            self._retry_delay = (
                min(
                    2 * self._retry_delay or self._seconds,
                    max(self._seconds, SHARED_COPY_RETRY_CAP_SECONDS),
                )
                if self._retry_key == key
                else self._seconds
            )
            self._retry_key = key
            self._retry_at = self._clock() + self._retry_delay
            retry_in = self._retry_delay
            copy_age = (
                None if self._copy is None else round(self._clock() - self._copy[1])
            )
        print(
            json.dumps(
                {
                    "event": self._name,
                    "status": "refresh_failed",
                    "error": type(error).__name__,
                    "copy_age_seconds": copy_age,
                    "retry_in_seconds": retry_in,
                }
            ),
            flush=True,
        )
