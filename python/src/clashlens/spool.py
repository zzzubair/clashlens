from __future__ import annotations

import fcntl
import hashlib
import json
import os
import stat
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from enum import Enum
from itertools import batched, groupby
from pathlib import Path
from time import sleep, time
from typing import Any, Self

from .filesystem import filesystem_capacity
from .raw_body import may_delete, raw_body_stage


class SpoolError(RuntimeError):
    """A spool admission, integrity, or safety failure."""


# A lost-copy repair may pass the folder limits by this many objects and as
# many largest bodies: one per concurrent worker job (worker.MAX_CONCURRENCY).
# Repairs cannot see reservations held in the collector's process, and are
# rare, so a bounded overrun stands in for sharing them.
REPAIR_ALLOWANCE = 32
_SWEEP_BATCH_SIZE, _SWEEP_THREADS = 500, 40


def _fsync_dir(fd: int) -> None:
    os.fsync(fd)


def validate_root(root: str | Path) -> Path:
    path = Path(root)
    if not path.is_absolute() or path == Path("/"):
        raise ValueError("spool root must be an absolute non-root path")
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current /= part
        try:
            info = os.lstat(current)
        except FileNotFoundError:
            break
        if stat.S_ISLNK(info.st_mode):
            raise ValueError("spool root must not traverse a symlink")
    if path.exists() and (path.is_symlink() or not path.is_dir()):
        raise ValueError("spool root must be a real directory")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink() or not path.is_dir():
        raise ValueError("spool root must be a real directory")
    os.chmod(path, 0o700)
    return path


def read_readiness(root: str | Path) -> tuple[bool, str]:
    """Report whether saved responses can be read, without the spool lock.

    Reads take no lock (see ``Spool.verify``), so proving they can run must
    not wait for one either: the worker health check calls this every 30 s.
    """
    try:
        os.close(
            os.open(
                Path(root) / "sha256", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
            )
        )
    except OSError as error:
        return False, f"storage_error:{type(error).__name__}"
    return True, "ready"


class ReservationState(Enum):
    """Where one spool reservation stands; only its ``Spool`` moves it.

    - ``UNRESERVED``: holds no capacity: never granted, released, or its spool
      closed.
    - ``RESERVED``: its limit counts against the spool's byte and object limits
      and free-space and inode floors. Granting fails with a
      ``degraded_capacity`` error when it would pass one.
    - ``WRITING``: its body is in a temporary file under ``tmp/``, which
      ``cleanup_stale`` leaves alone. Publishing links that file into
      ``sha256/`` and removes it; a failed write removes it too.

    Publishing with it, ``release`` or leaving its ``with`` block return it to
    ``UNRESERVED``. Nothing is stored on disk, so after a crash nothing is
    held: capacity is counted again from the files, and temporary files older
    than 60 s are removed. The state is derived from the spool's registry of
    granted reservations and the temporary name, both changed only under
    ``Spool._counts_lock``.
    """

    UNRESERVED = "unreserved"
    RESERVED = "reserved"
    WRITING = "writing"


class SpoolReservation:
    def __init__(self, spool: Spool, limit: int) -> None:
        self.spool = spool
        self.limit = limit
        self._temporary_name: str | None = None

    @property
    def state(self) -> ReservationState:
        if self.spool._reservations.get(id(self)) is not self:
            return ReservationState.UNRESERVED
        if self._temporary_name is None:
            return ReservationState.RESERVED
        return ReservationState.WRITING

    @property
    def active(self) -> bool:
        return self.state is not ReservationState.UNRESERVED

    def __enter__(self) -> Self:
        if not self.active:
            self.spool._activate_reservation(self)
        return self

    def __exit__(
        self, _exception_type: object, _exception: object, _traceback: object
    ) -> None:
        self.release()

    def release(self) -> None:
        self.spool._release_reservation(self)

    def publish(self, body: bytes, digest: str) -> None:
        self.spool.publish(body, digest, reservation=self)


class BarrierState(Enum):
    """Who may change ``sha256/``: saving new responses or deleting old ones.

    - ``IDLE``: neither runs.
    - ``PUBLISHING``: one or more saves run, each a body plus its sidecar.
    - ``DRAINING``: a cleanup waits for running saves to finish; new saves
      wait behind it, so a cleanup is never starved.
    - ``CLEANING``: one cleanup runs; saves and other cleanups wait.

    A save never overlaps a cleanup, so a cleanup that reads the sidecars and
    the database once sees every body a save has made. ``PublicationBarrier``
    owns the state; it lives in memory, and a crash releases it.
    """

    IDLE = "idle"
    PUBLISHING = "publishing"
    DRAINING = "draining"
    CLEANING = "cleaning"


class PublicationBarrier:
    def __init__(self) -> None:
        self.condition = threading.Condition()
        self._publications = 0
        self._cleaning = False
        self._cleanup_waiters = 0

    def _state_locked(self) -> BarrierState:
        if self._cleaning:
            return BarrierState.CLEANING
        if self._cleanup_waiters:
            return BarrierState.DRAINING
        if self._publications:
            return BarrierState.PUBLISHING
        return BarrierState.IDLE

    @contextmanager
    def publication(self) -> Iterator[None]:
        with self.condition:
            while self._state_locked() in {BarrierState.DRAINING, BarrierState.CLEANING}:
                self.condition.wait()
            self._publications += 1
        try:
            yield
        finally:
            with self.condition:
                self._publications -= 1
                if self._publications == 0:
                    self.condition.notify_all()

    @contextmanager
    def cleanup(self) -> Iterator[None]:
        with self.condition:
            self._cleanup_waiters += 1
            try:
                # This cleanup counts as a waiter itself, so it waits on the
                # parts, not on DRAINING.
                while self._cleaning or self._publications:
                    self.condition.wait()
                self._cleaning = True
            finally:
                self._cleanup_waiters -= 1
                self.condition.notify_all()
        try:
            yield
        finally:
            with self.condition:
                self._cleaning = False
                self.condition.notify_all()


class Spool:
    """Bounded private spool, counted from its files when it opens.

    Every file call lets another Python thread run, and its caller then waits
    its turn to go on. On 1 January 2027 one lock held across the collector's
    file calls took about 1 s to get, and a save took it five times. So what
    saves and checks share is held briefly, in this order, never the reverse:

    1. ``_barrier``: saves with a sidecar run together, never with a cleanup.
    2. ``_capacity_lock``, shared with other processes by flock: counting
       every file (at start and for a repair), stale-file removal and
       ``storage_lock``. Saves, deletions, reservations and readiness never
       take it, so a file can come or go while another process counts.
    3. ``_prefix_locks``, one per folder of ``sha256/``: making the folder,
       linking, replacing or unlinking one of its files, and counting that.
       Flushes of a file or its folder run outside it. Counting every file
       holds them all.
    4. ``_counts_lock``: the counts and reservations, in memory only. No file
       call runs under it. This spool's own temporary files go by name in
       ``_temporary_sizes``, each with its body's size, from before it exists;
       ``_actual_counts`` holds the final files and everyone else's temporary
       ones. ``_busy`` names each thread ``close`` must wait for.

    Another process can save or delete the same bytes at any moment, so a
    name in ``sha256/`` only ever changes in one step (link, rename or
    unlink), from one whole, flushed file to another or to none.
    """

    _COUNT_KEYS = (
        "final_bytes",
        "final_objects",
        "temporary_bytes",
        "temporary_objects",
        "abandoned_temp_bytes",
        "abandoned_temp_objects",
    )

    def __init__(
        self,
        root: str | Path,
        *,
        max_body_bytes: int,
        max_bytes: int = 16 << 30,
        max_objects: int = 1_000_000,
        free_space_floor: int = 0,
        free_inode_floor: int = 0,
    ) -> None:
        if max_body_bytes <= 0 or max_bytes <= 0 or max_objects <= 0:
            raise ValueError("spool limits must be positive")
        if free_space_floor < 0 or free_inode_floor < 0:
            raise ValueError("spool floors must not be negative")
        self.root = validate_root(root)
        self.max_body_bytes = max_body_bytes
        self.max_bytes = max_bytes
        self.max_objects = max_objects
        self.free_space_floor = free_space_floor
        self.free_inode_floor = free_inode_floor
        self._root_fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        self._capacity_mutex = threading.RLock()
        self._capacity_depth = 0
        self._barrier = PublicationBarrier()
        self._prefix_locks = tuple(threading.Lock() for _ in range(256))
        self._counts_lock = threading.Lock()
        self._idle = threading.Condition(self._counts_lock)
        self._busy: list[int] = []
        self._reservations: dict[int, SpoolReservation] = {}
        self._released_bytes = self._released_objects = 0
        self._temporary_prefix = f"evidence-{os.getpid()}-{os.urandom(6).hex()}-"
        self._temporary_sizes: dict[str, int] = {}
        self._actual_counts = {key: 0 for key in self._COUNT_KEYS}
        self._durable_prefixes: set[str] = set()
        self._high_water_bytes = 0
        self._filesystem_type: str | None = None
        self._closed = False
        try:
            self._ensure_descendants()
            self._capacity = self._child_fd(
                "capacity.lock", os.O_CREAT | os.O_RDWR, ".control"
            )
            self.reconcile()
        except BaseException:
            os.close(self._root_fd)
            raise

    def _ensure_descendants(self) -> None:
        for chain in ((".control",), (".handoff",), ("tmp",), ("sha256",)):
            fd = os.dup(self._root_fd)
            try:
                for part in chain:
                    try:
                        os.mkdir(part, 0o700, dir_fd=fd)
                    except FileExistsError:
                        pass
                    nxt = os.open(
                        part,
                        os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                        dir_fd=fd,
                    )
                    os.fchmod(nxt, 0o700)
                    os.close(fd)
                    fd = nxt
            finally:
                os.close(fd)
        control_fd = self._sub_dir_fd(".control")
        try:
            descriptor = os.open(
                "capacity.lock",
                os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW,
                0o600,
                dir_fd=control_fd,
            )
            os.fchmod(descriptor, 0o600)
            os.close(descriptor)
        finally:
            os.close(control_fd)

    def close(self) -> None:
        """Let no new save, deletion or cleanup turn begin, wait for those
        running, with all their threads, then close. A reopened spool may hold
        the same bytes again, which a deletion still running would remove.

        The thread that began one would wait for itself, so it is refused and
        the spool stays open; a helper thread it waits for must not close the
        spool. One that raises has ended like any other.
        """
        with self._idle:
            if threading.get_ident() in self._busy:
                raise SpoolError("spool cannot close inside its own work")
            self._closed = True
            while self._busy:
                self._idle.wait()
            self._reservations.clear()
        with self._capacity_mutex:
            if self._root_fd >= 0:
                os.close(self._capacity)
                root_fd, self._root_fd = self._root_fd, -1
                os.close(root_fd)

    @contextmanager
    def _working(self, turn: Callable[[], bool] | None = None) -> Iterator[None]:
        """Have ``close`` wait for this. While it waits, only parts of running
        work may begin: in the same thread, or while ``turn``, for another
        thread's part of a deletion batch, says that the batch goes on."""
        with self._idle:
            nested = threading.get_ident() in self._busy
            if turn is None and self._closed and not nested:
                raise SpoolError("spool is closed")
            if turn is not None and not turn():
                raise SpoolError("spool deletion batch is no longer active")
            self._busy.append(threading.get_ident())
        try:
            yield
        finally:
            with self._idle:
                self._busy.remove(threading.get_ident())
                self._idle.notify_all()

    def _sub_dir_fd(self, *parts: str) -> int:
        fd = os.dup(self._root_fd)
        try:
            for part in parts:
                nxt = os.open(
                    part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd
                )
                os.close(fd)
                fd = nxt
            return fd
        except BaseException:
            os.close(fd)
            raise

    def _child_fd(self, name: str, flags: int, *parts: str, mode: int = 0o600) -> int:
        directory_fd = self._sub_dir_fd(*parts)
        try:
            return os.open(name, flags | os.O_NOFOLLOW, mode, dir_fd=directory_fd)
        finally:
            os.close(directory_fd)

    def _open_unique_at(
        self, parent_fd: int, prefix: str, suffix: str, mode: int = 0o600
    ) -> tuple[int, str]:
        for _ in range(32):
            name = f"{prefix}{os.getpid()}-{os.urandom(12).hex()}{suffix}"
            try:
                return (
                    os.open(
                        name,
                        os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW,
                        mode,
                        dir_fd=parent_fd,
                    ),
                    name,
                )
            except FileExistsError:
                continue
        raise SpoolError("could not allocate a private spool name")

    @staticmethod
    def _write_all(fd: int, payload: bytes) -> None:
        view = memoryview(payload)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise SpoolError("short spool write")
            view = view[written:]

    @staticmethod
    def _read_all(fd: int, limit: int | None = None) -> bytes | None:
        chunks: list[bytes] = []
        size = 0
        while chunk := os.read(fd, 65536):
            chunks.append(chunk)
            size += len(chunk)
            if limit is not None and size > limit:
                return None
        return b"".join(chunks)

    @staticmethod
    def _handoff_name(name: str) -> str:
        if (
            not isinstance(name, str)
            or not name
            or name in {".", ".."}
            or "/" in name
            or "\\" in name
            or "\x00" in name
        ):
            raise SpoolError("invalid handoff name")
        return name

    def write_handoff(self, name: str, payload: bytes) -> None:
        name = self._handoff_name(name)
        handoff_fd = self._sub_dir_fd(".handoff")
        temporary = ""
        try:
            fd, temporary = self._open_unique_at(handoff_fd, "handoff-", ".tmp")
            try:
                self._write_all(fd, payload)
                os.fchmod(fd, 0o600)
                os.fsync(fd)
            finally:
                os.close(fd)
            os.rename(temporary, name, src_dir_fd=handoff_fd, dst_dir_fd=handoff_fd)
            _fsync_dir(handoff_fd)
        except BaseException:
            if temporary:
                try:
                    os.unlink(temporary, dir_fd=handoff_fd)
                except FileNotFoundError:
                    pass
            raise
        finally:
            os.close(handoff_fd)

    def iter_handoffs(self, *, tidy: bool = True) -> list[tuple[str, bytes]]:
        """Each sidecar. ``tidy`` removes half-written ones, so a caller that
        doesn't hold saves off turns it off."""
        handoff_fd = self._sub_dir_fd(".handoff")
        try:
            records: list[tuple[str, bytes]] = []
            removed_temporary = False
            for name in sorted(os.listdir(handoff_fd)):
                self._handoff_name(name)
                if name.startswith("handoff-") and name.endswith(".tmp"):
                    if not tidy:
                        continue
                    try:
                        os.unlink(name, dir_fd=handoff_fd)
                        removed_temporary = True
                    except FileNotFoundError:
                        pass
                    continue
                try:
                    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=handoff_fd)
                except FileNotFoundError:
                    continue
                try:
                    if not stat.S_ISREG(os.fstat(fd).st_mode):
                        raise SpoolError("unsafe handoff path")
                    payload = self._read_all(fd)
                    assert payload is not None
                    records.append((name, payload))
                finally:
                    os.close(fd)
            if removed_temporary:
                _fsync_dir(handoff_fd)
            return records
        finally:
            os.close(handoff_fd)

    def remove_handoff(self, name: str) -> None:
        name = self._handoff_name(name)
        handoff_fd = self._sub_dir_fd(".handoff")
        try:
            try:
                os.unlink(name, dir_fd=handoff_fd)
            except FileNotFoundError:
                return
            _fsync_dir(handoff_fd)
        finally:
            os.close(handoff_fd)

    def _final(self, digest: str) -> Path:
        if (
            not isinstance(digest, str)
            or len(digest) != 64
            or any(character not in "0123456789abcdef" for character in digest)
        ):
            raise SpoolError("invalid evidence hash")
        return self.root / "sha256" / digest[:2] / digest

    @contextmanager
    def _capacity_lock(self) -> Iterator[None]:
        with self._capacity_mutex:
            outermost = self._capacity_depth == 0
            if outermost:
                if self._closed:
                    raise SpoolError("spool is closed")
                fcntl.flock(self._capacity, fcntl.LOCK_EX)
            self._capacity_depth += 1
            try:
                yield
            finally:
                self._capacity_depth -= 1
                if outermost:
                    fcntl.flock(self._capacity, fcntl.LOCK_UN)

    @contextmanager
    def storage_lock(self) -> Iterator[None]:
        """Exclude repairs and another retirement while storage is checked.
        The collector's saves and deletions carry on: each commits to the
        database outside this lock, as it always has, so only the database's
        own locks keep a new sighting and a retirement apart."""
        with self._capacity_lock():
            yield

    def _cached_counts_locked(self) -> dict[str, int]:
        counts = self._actual_counts.copy()
        counts["temporary_bytes"] += sum(self._temporary_sizes.values())
        counts["temporary_objects"] += len(self._temporary_sizes)
        counts["reserved_bytes"] = sum(item.limit for item in self._reservations.values())
        counts["reserved_objects"] = len(self._reservations)
        logical = (
            counts["final_bytes"] + counts["temporary_bytes"] + counts["reserved_bytes"]
        )
        self._high_water_bytes = max(self._high_water_bytes, logical)
        counts["high_water_bytes"] = self._high_water_bytes
        return counts

    def _final_folders(self) -> Iterator[tuple[int, list[str]]]:
        """Each folder of ``sha256/``, open, with its file names."""
        sha_fd = self._sub_dir_fd("sha256")
        try:
            for prefix in os.listdir(sha_fd):
                if len(prefix) != 2 or any(c not in "0123456789abcdef" for c in prefix):
                    raise SpoolError("unsafe final spool path")
                prefix_fd = self._sub_dir_fd("sha256", prefix)
                try:
                    names = os.listdir(prefix_fd)
                    if any(
                        len(name) != 64
                        or not name.startswith(prefix)
                        or any(c not in "0123456789abcdef" for c in name)
                        for name in names
                    ):
                        raise SpoolError("unsafe final spool path")
                    yield prefix_fd, names
                finally:
                    os.close(prefix_fd)
        finally:
            os.close(sha_fd)

    def final_hashes(self) -> set[str]:
        return {name for _folder, names in self._final_folders() for name in names}

    def _scan_locked(self) -> dict[str, int]:
        """Count every file again. A temporary file of this spool's own that
        no save uses any more is a leftover of a failed removal: it counts as
        what is on disk, or not at all once gone."""
        counts = {key: 0 for key in self._COUNT_KEYS}
        with ExitStack() as held:
            for lock in self._prefix_locks:
                held.enter_context(lock)
            for prefix_fd, names in self._final_folders():
                for name in names:
                    try:
                        info = os.stat(name, dir_fd=prefix_fd, follow_symlinks=False)
                    except FileNotFoundError:
                        continue  # Another process deleted it meanwhile.
                    if not stat.S_ISREG(info.st_mode):
                        raise SpoolError("unsafe final spool path")
                    counts["final_bytes"] += info.st_size
                    counts["final_objects"] += 1
            with self._counts_lock:
                in_use = {item._temporary_name for item in self._reservations.values()}
                unused = self._temporary_sizes.keys() - in_use
            left: dict[str, int] = {}
            tmp_fd = self._sub_dir_fd("tmp")
            try:
                for name in os.listdir(tmp_fd):
                    if name.startswith(self._temporary_prefix) and name not in unused:
                        continue
                    try:
                        info = os.stat(name, dir_fd=tmp_fd, follow_symlinks=False)
                    except FileNotFoundError:
                        continue
                    if not stat.S_ISREG(info.st_mode):
                        raise SpoolError("unsafe temporary spool path")
                    if name in unused:
                        left[name] = info.st_size
                        continue
                    counts["temporary_bytes"] += info.st_size
                    counts["temporary_objects"] += 1
            finally:
                os.close(tmp_fd)
            with self._counts_lock:
                for name in unused:
                    self._temporary_sizes.pop(name, None)
                self._temporary_sizes.update(left)
                self._actual_counts = counts
                return self._cached_counts_locked()

    def reconcile(self) -> dict[str, int]:
        """Recompute capacity from files; no durable ledger is involved."""
        with self._capacity_lock():
            return self._scan_locked()

    def _check_reservation_locked(
        self, limit: int, capacity: dict[str, Any], released: tuple[int, int], *, repair: bool
    ) -> None:
        """Refuse a reservation that could pass a limit or floor.

        A save may have written its file after ``capacity`` was measured and
        given its reservation back since. Every reservation given back since
        ``released`` was read, just before the measurement, still counts as
        held, so those bytes are never missing from both sides.
        """
        extra = REPAIR_ALLOWANCE if repair else 0
        counts = self._cached_counts_locked()
        reserved_bytes, reserved_objects = counts["reserved_bytes"], counts["reserved_objects"]
        if (
            counts["final_bytes"] + counts["temporary_bytes"] + reserved_bytes + limit
            > self.max_bytes + extra * self.max_body_bytes
            or counts["final_objects"] + counts["temporary_objects"] + reserved_objects + 1
            > self.max_objects + extra
        ):
            raise SpoolError("degraded_capacity: spool reservation denied")
        reserved_bytes += self._released_bytes - released[0]
        reserved_objects += self._released_objects - released[1]
        if capacity["inode_model"] == "unknown":
            raise SpoolError("degraded_capacity: spool unknown filesystem capacity")
        if (
            self.free_space_floor
            and int(capacity["free_bytes"])
            < self.free_space_floor + reserved_bytes + limit
        ):
            raise SpoolError("degraded_capacity: spool free-space floor reached")
        if (
            capacity["inode_model"] == "finite"
            and int(capacity["free_inodes"])
            < self.free_inode_floor + reserved_objects + 1
        ):
            raise SpoolError("degraded_capacity: spool free-inode floor reached")

    def _activate_reservation(
        self, reservation: SpoolReservation, *, repair: bool = False
    ) -> None:
        if reservation.spool is not self:
            raise SpoolError("reservation belongs to another spool")
        if reservation.limit <= 0 or reservation.limit > self.max_body_bytes:
            raise SpoolError("reservation limit exceeds configured body limit")
        if reservation.active:
            return
        with self._counts_lock:
            released = self._released_bytes, self._released_objects
        # The filesystem under the open root cannot change, so its mount-table
        # lookup runs until it succeeds once; free space and inodes are still
        # measured every time.
        capacity = filesystem_capacity(self.root, filesystem_type=self._filesystem_type)
        if capacity["filesystem_type"] != "unknown":
            self._filesystem_type = str(capacity["filesystem_type"])
        with self._counts_lock:
            if self._closed:
                raise SpoolError("spool is closed")
            if not reservation.active:
                self._check_reservation_locked(
                    reservation.limit, capacity, released, repair=repair
                )
                self._reservations[id(reservation)] = reservation

    def _release_reservation(self, reservation: SpoolReservation) -> None:
        if reservation.spool is not self:
            return
        with self._counts_lock:
            if self._reservations.pop(id(reservation), None) is not None:
                self._released_bytes += reservation.limit
                self._released_objects += 1
            reservation._temporary_name = None

    def reserve(self, limit: int | None = None) -> SpoolReservation:
        reservation = SpoolReservation(
            self, self.max_body_bytes if limit is None else limit
        )
        self._activate_reservation(reservation)
        return reservation

    def reservation(self, limit: int | None = None) -> SpoolReservation:
        return self.reserve(limit)

    def _verify_unlocked(
        self, digest: str, expected_size: int | None = None
    ) -> bytes | None:
        self._final(digest)
        try:
            parent_fd = self._sub_dir_fd("sha256", digest[:2])
            try:
                fd = os.open(digest, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=parent_fd)
            finally:
                os.close(parent_fd)
        except FileNotFoundError:
            return None
        except OSError as error:
            raise SpoolError("unsafe final spool path") from error
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise SpoolError("unsafe final spool path")
            chunks: list[bytes] = []
            size = 0
            while True:
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                chunks.append(chunk)
                size += len(chunk)
                if size > self.max_body_bytes:
                    return None
            body = b"".join(chunks)
        finally:
            os.close(fd)
        if expected_size is not None and len(body) != expected_size:
            return None
        return body if hashlib.sha256(body).hexdigest() == digest else None

    def verify(self, digest: str, expected_size: int | None = None) -> bytes | None:
        # No lock: a saved file never changes. Publishing links a finished,
        # fsynced temporary file into place and deletion only unlinks, so an
        # open descriptor reads the whole file or nothing, and the hash check
        # rejects anything else. The lock is shared with the collector, and
        # one slow holder stalled every worker read on 7 Oct 2026.
        return self._verify_unlocked(digest, expected_size)

    def probe_writable(self, limit: int | None = None) -> None:
        """Prove a full-size response can be durably written and removed."""
        size = self.max_body_bytes if limit is None else limit
        with self.reservation(size) as reservation, self._working():
            try:
                # Avoid a sparse or compressed all-zero file. This probe must
                # consume the same physical capacity as a worst-case response.
                self._write_temp(os.urandom(size), reservation)
            finally:
                if reservation._temporary_name is not None:
                    self._remove_temp(reservation)

    def _write_temp(self, body: bytes, reservation: SpoolReservation) -> str:
        """Write ``body`` to a temporary file, counted until it is gone: one
        never made is forgotten at once, and one a failed removal leaves stays
        counted until ``cleanup_stale`` removes it."""
        name = f"{self._temporary_prefix}{os.urandom(12).hex()}.tmp"
        flags = os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW
        tmp_fd = self._sub_dir_fd("tmp")
        try:
            with self._counts_lock:
                reservation._temporary_name = name
                self._temporary_sizes[name] = len(body)
            try:
                fd = os.open(name, flags, 0o600, dir_fd=tmp_fd)
            except BaseException:
                with self._counts_lock:
                    del self._temporary_sizes[name]
                    reservation._temporary_name = None
                raise
        finally:
            os.close(tmp_fd)
        try:
            try:
                self._write_all(fd, body)
                os.fchmod(fd, 0o600)
                os.fsync(fd)
            finally:
                os.close(fd)
        except BaseException:
            self._remove_temp(reservation)
            raise
        return name

    def _remove_temp(self, reservation: SpoolReservation) -> None:
        name = reservation._temporary_name
        assert name is not None
        tmp_fd = self._sub_dir_fd("tmp")
        try:
            try:
                os.unlink(name, dir_fd=tmp_fd)
            except FileNotFoundError:
                pass
            with self._counts_lock:
                self._temporary_sizes.pop(name, None)
            _fsync_dir(tmp_fd)
        finally:
            os.close(tmp_fd)
        reservation._temporary_name = None

    def _prefix_lock(self, digest: str) -> threading.Lock:
        return self._prefix_locks[int(digest[:2], 16)]

    def _count_final(self, *, added: int | None = None, removed: int | None = None) -> None:
        with self._counts_lock:
            for size, step in ((added, 1), (removed, -1)):
                if size is not None:
                    for key, change in (("final_bytes", size), ("final_objects", 1)):
                        self._actual_counts[key] = max(0, self._actual_counts[key] + step * change)

    def _link_final_locked(self, temporary_name: str, body: bytes, digest: str) -> int:
        """Put the written file at ``digest``; return its folder, open.

        Corrupt bytes there, or a whole copy another process made since, are
        renamed over, which never leaves the name without bytes.
        """
        prefix_parent_fd = self._sub_dir_fd("sha256")
        try:
            try:
                os.mkdir(digest[:2], 0o700, dir_fd=prefix_parent_fd)
                self._durable_prefixes.discard(digest[:2])
            except FileExistsError:
                pass
        finally:
            os.close(prefix_parent_fd)
        prefix_fd = self._sub_dir_fd("sha256", digest[:2])
        try:
            if self._verify_unlocked(digest, len(body)) is None:
                tmp_fd = self._sub_dir_fd("tmp")
                try:
                    try:
                        corrupt_size = os.stat(
                            digest, dir_fd=prefix_fd, follow_symlinks=False
                        ).st_size
                    except FileNotFoundError:
                        corrupt_size = None
                    try:
                        os.link(
                            temporary_name, digest, src_dir_fd=tmp_fd,
                            dst_dir_fd=prefix_fd, follow_symlinks=False,
                        )
                        self._count_final(added=len(body))
                    except FileExistsError:
                        os.rename(
                            temporary_name, digest, src_dir_fd=tmp_fd, dst_dir_fd=prefix_fd
                        )
                        self._count_final(added=len(body), removed=corrupt_size)
                        with self._counts_lock:
                            self._temporary_sizes.pop(temporary_name, None)
                finally:
                    os.close(tmp_fd)
            self._confirm_prefix_locked(digest[:2])
        except BaseException:
            os.close(prefix_fd)
            raise
        return prefix_fd

    def _publish_reserved(
        self, body: bytes, digest: str, reservation: SpoolReservation
    ) -> None:
        if self._verify_unlocked(digest, len(body)) is not None:
            with self._prefix_lock(digest):
                self._confirm_prefix_locked(digest[:2])
            self._flush_prefix(digest)
            return
        temporary_name = self._write_temp(body, reservation)
        try:
            with self._prefix_lock(digest):
                prefix_fd = self._link_final_locked(temporary_name, body, digest)
            try:
                _fsync_dir(prefix_fd)
            finally:
                os.close(prefix_fd)
            self._remove_temp(reservation)
        except BaseException:
            try:
                self._remove_temp(reservation)
            except (OSError, SpoolError):
                pass
            reservation._temporary_name = None
            raise

    def _flush_prefix(self, digest: str) -> None:
        prefix_fd = self._sub_dir_fd("sha256", digest[:2])
        try:
            _fsync_dir(prefix_fd)
        finally:
            os.close(prefix_fd)

    def _confirm_prefix_locked(self, prefix: str) -> None:
        """Flush ``sha256/`` once for this folder. Under the folder's lock, so
        no save sees it marked durable before that flush has finished."""
        if prefix in self._durable_prefixes:
            return
        prefix_parent_fd = self._sub_dir_fd("sha256")
        try:
            _fsync_dir(prefix_parent_fd)
        finally:
            os.close(prefix_parent_fd)
        self._durable_prefixes.add(prefix)

    def publish(
        self,
        body: bytes,
        digest: str,
        reservation: SpoolReservation | None = None,
    ) -> None:
        if len(body) > self.max_body_bytes:
            raise SpoolError("archive body exceeds configured limit")
        if hashlib.sha256(body).hexdigest() != digest:
            raise SpoolError("archive checksum mismatch")
        if reservation is None:
            # Another process may have saved or removed files since this one
            # last counted, so a publication of its own counts them again.
            with self._capacity_lock():
                self._scan_locked()
                owned = SpoolReservation(self, self.max_body_bytes)
                self._activate_reservation(owned, repair=True)
            with owned, self._working():
                self._publish_reserved(body, digest, owned)
            return
        if reservation.spool is not self or not reservation.active:
            raise SpoolError("invalid spool reservation")
        if len(body) > reservation.limit:
            raise SpoolError("body exceeds reservation limit")
        with self._working():
            self._publish_reserved(body, digest, reservation)
        reservation.release()

    @contextmanager
    def publication(self) -> Iterator[None]:
        """Hold off spool cleanup while bytes are saved here and the database
        rows naming them commit, for a writer that keeps no sidecar: cleanup
        would delete bytes nothing names yet. A cleanup waits for it, and
        saves that start meanwhile wait behind that cleanup, so it must stay
        short. ``close`` waits for it too."""
        with self._barrier.publication(), self._working():
            yield

    def publish_handoff(
        self,
        body: bytes,
        digest: str,
        name: str,
        payload: bytes,
        reservation: SpoolReservation,
    ) -> None:
        with self.publication():
            self.publish(body, digest, reservation)
            self.write_handoff(name, payload)

    def _handoff_hashes(self, *, tidy: bool = True) -> set[str]:
        hashes: set[str] = set()
        for _name, payload in self.iter_handoffs(tidy=tidy):
            try:
                digest = json.loads(payload)["response_hash"]
                self._final(digest)
            except (KeyError, TypeError, ValueError) as error:
                raise SpoolError("invalid response handoff") from error
            hashes.add(digest)
        return hashes

    def _unlink_final(self, digest: str, prefix_fd: int) -> bool:
        with self._prefix_lock(digest):
            try:
                info = os.stat(digest, dir_fd=prefix_fd, follow_symlinks=False)
                if not stat.S_ISREG(info.st_mode):
                    raise SpoolError("unsafe final spool path")
                os.unlink(digest, dir_fd=prefix_fd)
            except FileNotFoundError:
                return False
            self._count_final(removed=info.st_size)
        return True

    def _delete_in_folder(self, names: list[str]) -> int:
        """Unlink files of one folder, then flush it once, even after an error."""
        try:
            prefix_fd = self._sub_dir_fd("sha256", names[0][:2])
        except FileNotFoundError:
            return 0
        try:
            try:
                return sum(self._unlink_final(digest, prefix_fd) for digest in names)
            finally:
                _fsync_dir(prefix_fd)
        finally:
            os.close(prefix_fd)

    def delete_if_unreferenced(self, digest: str) -> bool:
        self._final(digest)
        with self.delete_unreferenced_batch() as delete:
            return delete(digest)

    @contextmanager
    def delete_unreferenced_batch(self) -> Iterator[Callable[[str], bool]]:
        """Hold one publication barrier across a batch of guarded deletions of
        bodies the database finds deletable."""
        active = True
        with self._barrier.cleanup(), self._working():
            handed_off = self._handoff_hashes()

            def delete(digest: str) -> bool:
                self._final(digest)
                with self._working(lambda: active):
                    stage = raw_body_stage(
                        handed_off=digest in handed_off, recorded=True, finished=True
                    )
                    if not may_delete(stage):
                        return False
                    # The barrier keeps this digest from being saved again
                    # while its removal is flushed.
                    self._delete_in_folder([digest])
                return True

            try:
                yield delete
            finally:
                active = False

    def remove_unreferenced(self, referenced: Callable[..., set[str]]) -> int:
        """Delete every body no sidecar or database row names.

        Listing every file and asking about them all only says which to ask
        about again, so saves go on meanwhile. Those go in turns, and saves go
        on between two turns: on 1 January 2027 one turn for them all held
        saves off for up to 71 s on a busy machine. A body a sidecar names is
        left out at once, so answers waiting for the database add no turns.

        Both answers that count are read inside the barrier, sidecars first: a
        hash whose sidecar was removed before this scan has its upload row
        committed already, so the later database read sees it. Answers read
        outside the barrier can miss that commit and delete a body an upload
        still needs.
        """
        unnamed = self.final_hashes() - self._handoff_hashes(tidy=False)
        unnamed -= referenced()
        deleted = 0
        for index, turn in enumerate(batched(sorted(unnamed), _SWEEP_BATCH_SIZE)):
            if index:
                sleep(0.1)
            with self._barrier.cleanup(), self._working():
                handed_off = self._handoff_hashes()
                recorded = referenced(list(turn))
                orphans = [
                    digest
                    for digest in turn
                    if may_delete(
                        raw_body_stage(
                            handed_off=digest in handed_off, recorded=digest in recorded
                        )
                    )
                ]
                folders = [list(names) for _, names in groupby(orphans, lambda name: name[:2])]
                with ThreadPoolExecutor(_SWEEP_THREADS) as pool:
                    deleted += sum(pool.map(self._delete_in_folder, folders))
        return deleted

    def delete(self, digest: str) -> bool:
        self._final(digest)
        with self._working():
            return bool(self._delete_in_folder([digest]))

    def stats(self) -> dict[str, Any]:
        with self._counts_lock:
            counts: dict[str, Any] = self._cached_counts_locked()
        capacity = filesystem_capacity(self.root)
        block_size = max(1, int(capacity["block_size"]))
        counts.update(
            {
                "filesystem_type": str(capacity["filesystem_type"]),
                "inode_model": str(capacity["inode_model"]),
                "free_inodes": int(capacity["free_inodes"]),
                "free_bytes": int(capacity["free_bytes"]),
                "allocated_blocks": (
                    counts["final_bytes"] + counts["temporary_bytes"] + block_size - 1
                )
                // block_size,
            }
        )
        return counts

    def readiness(self, *, admission: bool = True) -> tuple[bool, str]:
        """Report whether the spool can admit a new response.

        With ``admission=False`` report only whether saved responses can still
        be read: a full spool must not stop the worker that drains it.
        """
        if not admission:
            return read_readiness(self.root)
        try:
            stats = self.stats()
        except (OSError, ValueError, SpoolError) as error:
            return False, f"storage_error:{type(error).__name__}"
        logical = (
            stats["final_bytes"] + stats["temporary_bytes"] + stats["reserved_bytes"]
        )
        objects = (
            stats["final_objects"]
            + stats["temporary_objects"]
            + stats["reserved_objects"]
        )
        if (
            logical + self.max_body_bytes > self.max_bytes
            or objects + 1 > self.max_objects
        ):
            return False, "degraded_capacity"
        if stats["free_bytes"] < self.free_space_floor + self.max_body_bytes:
            return False, "degraded_free_space"
        if stats["inode_model"] == "unknown":
            return False, "degraded_capacity"
        if (
            stats["inode_model"] != "dynamic"
            and stats["free_inodes"] < self.free_inode_floor + 1
        ):
            return False, "degraded_free_inodes"
        return True, "ready"

    def cleanup_stale(self, age_seconds: float) -> int:
        """Remove old temporary files no running save uses.

        They are listed before asking which are in use: a save names its file
        before making it, so a listed one is in use or finished.
        """
        if age_seconds <= 0:
            raise ValueError("stale age must be positive")
        removed = 0
        cutoff = time() - age_seconds
        with self._capacity_lock():
            tmp_fd = self._sub_dir_fd("tmp")
            try:
                names = os.listdir(tmp_fd)
                with self._counts_lock:
                    active = {
                        reservation._temporary_name
                        for reservation in self._reservations.values()
                    }
                for name in names:
                    if name in active:
                        continue
                    try:
                        info = os.stat(name, dir_fd=tmp_fd, follow_symlinks=False)
                        if not stat.S_ISREG(info.st_mode):
                            raise SpoolError("unsafe temporary spool path")
                        if info.st_mtime > cutoff:
                            continue
                        os.unlink(name, dir_fd=tmp_fd)
                    except FileNotFoundError:
                        continue
                    with self._counts_lock:
                        if name.startswith(self._temporary_prefix):
                            self._temporary_sizes.pop(name, None)
                        else:
                            counts = self._actual_counts
                            counts["temporary_bytes"] = max(
                                0, counts["temporary_bytes"] - info.st_size
                            )
                            counts["temporary_objects"] = max(0, counts["temporary_objects"] - 1)
                    removed += 1
                if removed:
                    _fsync_dir(tmp_fd)
            finally:
                os.close(tmp_fd)
        return removed


__all__ = [
    "BarrierState",
    "PublicationBarrier",
    "ReservationState",
    "Spool",
    "SpoolError",
    "SpoolReservation",
    "read_readiness",
    "validate_root",
]
