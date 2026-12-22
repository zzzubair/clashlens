from __future__ import annotations

import fcntl
import hashlib
import json
import os
import stat
import threading
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, ExitStack, contextmanager
from enum import Enum
from pathlib import Path
from time import time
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
    granted reservations and the temporary name, both changed only under the
    spool's lock.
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
    """Bounded private spool with one flock and actual-file reconciliation."""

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
        self._reservations: dict[int, SpoolReservation] = {}
        self._actual_counts = {key: 0 for key in self._COUNT_KEYS}
        self._temporary_sizes: dict[str, int | None] = {}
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
        if self._closed:
            return
        self._closed = True
        with self._capacity_mutex:
            self._reservations.clear()
            os.close(self._capacity)
            os.close(self._root_fd)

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

    def iter_handoffs(self) -> list[tuple[str, bytes]]:
        handoff_fd = self._sub_dir_fd(".handoff")
        try:
            records: list[tuple[str, bytes]] = []
            removed_temporary = False
            for name in sorted(os.listdir(handoff_fd)):
                self._handoff_name(name)
                if name.startswith("handoff-") and name.endswith(".tmp"):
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
        """Exclude publications and retirement while storage is checked."""
        with self._capacity_lock():
            yield

    def _cached_counts_locked(self) -> dict[str, int]:
        counts = self._actual_counts.copy()
        counts["reserved_bytes"] = sum(item.limit for item in self._reservations.values())
        counts["reserved_objects"] = len(self._reservations)
        logical = (
            counts["final_bytes"] + counts["temporary_bytes"] + counts["reserved_bytes"]
        )
        self._high_water_bytes = max(self._high_water_bytes, logical)
        counts["high_water_bytes"] = self._high_water_bytes
        return counts

    def _final_files_locked(self) -> list[tuple[str, int]]:
        files: list[tuple[str, int]] = []
        sha_fd = self._sub_dir_fd("sha256")
        try:
            for prefix in os.listdir(sha_fd):
                if len(prefix) != 2 or any(c not in "0123456789abcdef" for c in prefix):
                    raise SpoolError("unsafe final spool path")
                prefix_fd = self._sub_dir_fd("sha256", prefix)
                try:
                    for name in os.listdir(prefix_fd):
                        if (
                            len(name) != 64
                            or not name.startswith(prefix)
                            or any(c not in "0123456789abcdef" for c in name)
                        ):
                            raise SpoolError("unsafe final spool path")
                        info = os.stat(name, dir_fd=prefix_fd, follow_symlinks=False)
                        if not stat.S_ISREG(info.st_mode):
                            raise SpoolError("unsafe final spool path")
                        files.append((name, info.st_size))
                finally:
                    os.close(prefix_fd)
        finally:
            os.close(sha_fd)
        return files

    def final_hashes(self) -> set[str]:
        with self._capacity_lock():
            return {digest for digest, _size in self._final_files_locked()}

    def _scan_locked(self) -> dict[str, int]:
        counts = {key: 0 for key in self._COUNT_KEYS}
        tracked_temporary_sizes: dict[str, int | None] = {}
        for _digest, size in self._final_files_locked():
            counts["final_bytes"] += size
            counts["final_objects"] += 1
        tmp_fd = self._sub_dir_fd("tmp")
        try:
            for name in os.listdir(tmp_fd):
                info = os.stat(name, dir_fd=tmp_fd, follow_symlinks=False)
                if not stat.S_ISREG(info.st_mode):
                    raise SpoolError("unsafe temporary spool path")
                counts["temporary_bytes"] += info.st_size
                counts["temporary_objects"] += 1
                if name in self._temporary_sizes:
                    tracked_temporary_sizes[name] = info.st_size
        finally:
            os.close(tmp_fd)
        self._actual_counts = counts
        self._temporary_sizes = tracked_temporary_sizes
        return self._cached_counts_locked()

    def reconcile(self) -> dict[str, int]:
        """Recompute capacity from files; no durable ledger is involved."""
        with self._capacity_lock():
            return self._scan_locked()

    def _capacity_facts_locked(
        self, limit: int, *, reserved_bytes: int, reserved_objects: int
    ) -> None:
        # Every reservation runs this under the spool lock. The filesystem under
        # the open root cannot change, so its mount-table lookup runs until it
        # succeeds once; free space and inodes are still measured every time.
        capacity = filesystem_capacity(
            self.root, filesystem_type=self._filesystem_type
        )
        if capacity["filesystem_type"] != "unknown":
            self._filesystem_type = str(capacity["filesystem_type"])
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

    def _check_reservation_locked(self, limit: int, *, repair: bool = False) -> None:
        extra = REPAIR_ALLOWANCE if repair else 0
        counts = self._cached_counts_locked()
        bytes_used = (
            counts["final_bytes"] + counts["temporary_bytes"] + counts["reserved_bytes"]
        )
        objects_used = (
            counts["final_objects"]
            + counts["temporary_objects"]
            + counts["reserved_objects"]
        )
        if (
            bytes_used + limit > self.max_bytes + extra * self.max_body_bytes
            or objects_used + 1 > self.max_objects + extra
        ):
            raise SpoolError("degraded_capacity: spool reservation denied")
        self._capacity_facts_locked(
            limit,
            reserved_bytes=counts["reserved_bytes"],
            reserved_objects=counts["reserved_objects"],
        )

    def _activate_reservation(
        self, reservation: SpoolReservation, *, repair: bool = False
    ) -> None:
        if reservation.spool is not self:
            raise SpoolError("reservation belongs to another spool")
        if reservation.limit <= 0 or reservation.limit > self.max_body_bytes:
            raise SpoolError("reservation limit exceeds configured body limit")
        with self._capacity_lock():
            if reservation.active:
                return
            self._check_reservation_locked(reservation.limit, repair=repair)
            self._reservations[id(reservation)] = reservation

    def _release_reservation(self, reservation: SpoolReservation) -> None:
        if reservation.spool is not self:
            return
        with self._capacity_lock():
            self._reservations.pop(id(reservation), None)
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
        with self.reservation(size) as reservation:
            try:
                # Avoid a sparse or compressed all-zero file. This probe must
                # consume the same physical capacity as a worst-case response.
                self._write_temp(os.urandom(size), reservation)
            finally:
                temporary_name = reservation._temporary_name
                if temporary_name is not None:
                    with self._capacity_lock():
                        self._remove_temp_locked(temporary_name)
                    reservation._temporary_name = None

    def _write_temp(self, body: bytes, reservation: SpoolReservation) -> str:
        with self._capacity_lock():
            tmp_fd = self._sub_dir_fd("tmp")
            try:
                fd, name = self._open_unique_at(tmp_fd, "evidence-", ".tmp")
            finally:
                os.close(tmp_fd)
            reservation._temporary_name = name
            self._temporary_sizes[name] = None
        try:
            view = memoryview(body)
            while view:
                written = os.write(fd, view)
                if written <= 0:
                    raise SpoolError("short spool write")
                view = view[written:]
            os.fchmod(fd, 0o600)
            os.fsync(fd)
        except BaseException:
            try:
                os.close(fd)
            finally:
                with self._capacity_lock():
                    self._remove_temp_locked(name)
                reservation._temporary_name = None
            raise
        os.close(fd)
        with self._capacity_lock():
            previous_size = self._temporary_sizes.get(name)
            if previous_size is None:
                self._actual_counts["temporary_bytes"] += len(body)
                self._actual_counts["temporary_objects"] += 1
            else:
                self._actual_counts["temporary_bytes"] += len(body) - previous_size
            self._temporary_sizes[name] = len(body)
        return name

    def _unlink_temp_locked(self, name: str) -> None:
        size = self._temporary_sizes.pop(name, None)
        try:
            self._unlink_at(name, "tmp")
        except FileNotFoundError:
            pass
        if size is not None:
            self._actual_counts["temporary_bytes"] = max(
                0, self._actual_counts["temporary_bytes"] - size
            )
            self._actual_counts["temporary_objects"] = max(
                0, self._actual_counts["temporary_objects"] - 1
            )

    def _remove_temp_locked(self, name: str) -> None:
        self._unlink_temp_locked(name)
        tmp_fd = self._sub_dir_fd("tmp")
        try:
            _fsync_dir(tmp_fd)
        finally:
            os.close(tmp_fd)

    def _unlink_at(self, name: str, *parts: str) -> None:
        directory_fd = self._sub_dir_fd(*parts)
        try:
            os.unlink(name, dir_fd=directory_fd)
        finally:
            os.close(directory_fd)

    def _publish_reserved(
        self, body: bytes, digest: str, reservation: SpoolReservation
    ) -> None:
        existing_prefix_fd = None
        with self._capacity_lock():
            if self._verify_unlocked(digest, len(body)) is not None:
                existing_prefix_fd = self._sub_dir_fd("sha256", digest[:2])
                try:
                    prefix_parent_fd = self._sub_dir_fd("sha256")
                    try:
                        self._confirm_prefix_locked(digest[:2], prefix_parent_fd)
                    finally:
                        os.close(prefix_parent_fd)
                except BaseException:
                    os.close(existing_prefix_fd)
                    raise
        if existing_prefix_fd is not None:
            try:
                _fsync_dir(existing_prefix_fd)
            finally:
                os.close(existing_prefix_fd)
            return
        temporary_name = ""
        try:
            temporary_name = self._write_temp(body, reservation)
            with ExitStack() as prefix_fds:
                with self._capacity_lock():
                    prefix_parent_fd = self._sub_dir_fd("sha256")
                    try:
                        try:
                            os.mkdir(digest[:2], 0o700, dir_fd=prefix_parent_fd)
                            self._durable_prefixes.discard(digest[:2])
                        except FileExistsError:
                            pass
                        prefix_fd = self._sub_dir_fd("sha256", digest[:2])
                        prefix_fds.callback(os.close, prefix_fd)
                        winner = self._verify_unlocked(digest, len(body))
                        if winner is None:
                            link_tmp_fd = self._sub_dir_fd("tmp")
                            try:
                                try:
                                    os.link(
                                        temporary_name,
                                        digest,
                                        src_dir_fd=link_tmp_fd,
                                        dst_dir_fd=prefix_fd,
                                        follow_symlinks=False,
                                    )
                                except FileExistsError:
                                    if self._verify_unlocked(digest, len(body)) is None:
                                        try:
                                            info = os.stat(
                                                digest,
                                                dir_fd=prefix_fd,
                                                follow_symlinks=False,
                                            )
                                        except FileNotFoundError:
                                            os.link(
                                                temporary_name,
                                                digest,
                                                src_dir_fd=link_tmp_fd,
                                                dst_dir_fd=prefix_fd,
                                                follow_symlinks=False,
                                            )
                                            self._actual_counts["final_bytes"] += len(
                                                body
                                            )
                                            self._actual_counts["final_objects"] += 1
                                        else:
                                            if not stat.S_ISREG(info.st_mode):
                                                raise SpoolError(
                                                    "unsafe final spool path"
                                                )
                                            os.unlink(digest, dir_fd=prefix_fd)
                                            self._actual_counts["final_bytes"] = max(
                                                0,
                                                self._actual_counts["final_bytes"]
                                                - info.st_size,
                                            )
                                            self._actual_counts["final_objects"] = max(
                                                0,
                                                self._actual_counts["final_objects"]
                                                - 1,
                                            )
                                            os.link(
                                                temporary_name,
                                                digest,
                                                src_dir_fd=link_tmp_fd,
                                                dst_dir_fd=prefix_fd,
                                                follow_symlinks=False,
                                            )
                                            self._actual_counts["final_bytes"] += len(
                                                body
                                            )
                                            self._actual_counts["final_objects"] += 1
                                else:
                                    self._actual_counts["final_bytes"] += len(body)
                                    self._actual_counts["final_objects"] += 1
                            finally:
                                os.close(link_tmp_fd)
                    finally:
                        try:
                            self._confirm_prefix_locked(
                                digest[:2], prefix_parent_fd
                            )
                        finally:
                            os.close(prefix_parent_fd)
                _fsync_dir(prefix_fd)
            with self._capacity_lock():
                self._unlink_temp_locked(temporary_name)
                tmp_fd = self._sub_dir_fd("tmp")
            try:
                _fsync_dir(tmp_fd)
            finally:
                os.close(tmp_fd)
            reservation._temporary_name = None
        except BaseException:
            if temporary_name:
                try:
                    with self._capacity_lock():
                        self._remove_temp_locked(temporary_name)
                except (OSError, SpoolError):
                    pass
            reservation._temporary_name = None
            raise

    def _confirm_prefix_locked(self, prefix: str, prefix_parent_fd: int) -> None:
        if prefix in self._durable_prefixes:
            return
        _fsync_dir(prefix_parent_fd)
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
            with owned:
                self._publish_reserved(body, digest, owned)
            return
        if reservation.spool is not self or not reservation.active:
            raise SpoolError("invalid spool reservation")
        if len(body) > reservation.limit:
            raise SpoolError("body exceeds reservation limit")
        self._publish_reserved(body, digest, reservation)
        reservation.release()

    def publication(self) -> AbstractContextManager[None]:
        """Hold off spool cleanup while bytes are saved here and the database
        rows naming them commit, for a writer that keeps no sidecar: cleanup
        would delete bytes nothing names yet. A cleanup waits for it, and
        saves that start meanwhile wait behind that cleanup, so it must stay
        short."""
        return self._barrier.publication()

    def publish_handoff(
        self,
        body: bytes,
        digest: str,
        name: str,
        payload: bytes,
        reservation: SpoolReservation,
    ) -> None:
        with self._barrier.publication():
            self.publish(body, digest, reservation)
            self.write_handoff(name, payload)

    def _handoff_hashes_locked(self) -> set[str]:
        hashes: set[str] = set()
        for _name, payload in self.iter_handoffs():
            try:
                digest = json.loads(payload)["response_hash"]
                self._final(digest)
            except (KeyError, TypeError, ValueError) as error:
                raise SpoolError("invalid response handoff") from error
            hashes.add(digest)
        return hashes

    def _unlink_final_locked(self, digest: str, prefix_fd: int) -> bool:
        try:
            info = os.stat(digest, dir_fd=prefix_fd, follow_symlinks=False)
        except FileNotFoundError:
            return False
        try:
            os.unlink(digest, dir_fd=prefix_fd)
        except FileNotFoundError:
            return False
        if stat.S_ISREG(info.st_mode):
            self._actual_counts["final_bytes"] = max(
                0, self._actual_counts["final_bytes"] - info.st_size
            )
            self._actual_counts["final_objects"] = max(
                0, self._actual_counts["final_objects"] - 1
            )
        return True

    def _delete_locked(self, digest: str) -> bool:
        try:
            prefix_fd = self._sub_dir_fd("sha256", digest[:2])
        except FileNotFoundError:
            return False
        try:
            if not self._unlink_final_locked(digest, prefix_fd):
                return False
            _fsync_dir(prefix_fd)
            return True
        finally:
            os.close(prefix_fd)

    def _delete_many_locked(self, digests: set[str]) -> int:
        prefix_fds: dict[str, int] = {}
        deleted = 0
        try:
            delete_error: BaseException | None = None
            for digest in sorted(digests):
                try:
                    prefix = digest[:2]
                    prefix_fd = prefix_fds.get(prefix)
                    if prefix_fd is None:
                        try:
                            prefix_fd = self._sub_dir_fd("sha256", prefix)
                        except FileNotFoundError:
                            continue
                        prefix_fds[prefix] = prefix_fd
                    if self._unlink_final_locked(digest, prefix_fd):
                        deleted += 1
                except BaseException as error:  # noqa: BLE001
                    delete_error = error
                    break
            sync_error: BaseException | None = None
            for prefix in sorted(prefix_fds):
                try:
                    _fsync_dir(prefix_fds[prefix])
                except BaseException as error:  # noqa: BLE001
                    if sync_error is None:
                        sync_error = error
            if delete_error is not None:
                raise delete_error
            if sync_error is not None:
                raise sync_error
            return deleted
        finally:
            for prefix_fd in prefix_fds.values():
                os.close(prefix_fd)

    def delete_if_unreferenced(self, digest: str) -> bool:
        self._final(digest)
        with self._barrier.cleanup():
            with self._capacity_lock():
                stage = raw_body_stage(
                    handed_off=digest in self._handoff_hashes_locked(),
                    recorded=True,
                    finished=True,
                )
                if not may_delete(stage):
                    return False
                self._delete_locked(digest)
                return True

    @contextmanager
    def delete_unreferenced_batch(self) -> Iterator[Callable[[str], bool]]:
        """Hold one publication barrier across a batch of guarded deletions of
        bodies the database finds deletable."""
        active = True
        with self._barrier.cleanup():
            with self._capacity_lock():
                handed_off = self._handoff_hashes_locked()

            def delete(digest: str) -> bool:
                if not active:
                    raise SpoolError("spool deletion batch is no longer active")
                self._final(digest)
                stage = raw_body_stage(
                    handed_off=digest in handed_off, recorded=True, finished=True
                )
                if not may_delete(stage):
                    return False
                try:
                    prefix_fd = self._sub_dir_fd("sha256", digest[:2])
                except FileNotFoundError:
                    return True
                try:
                    with self._capacity_lock():
                        unlinked = self._unlink_final_locked(digest, prefix_fd)
                    # The publication barrier, not the capacity lock, keeps this
                    # digest from being republished while its removal is flushed.
                    if unlinked:
                        _fsync_dir(prefix_fd)
                    return True
                finally:
                    os.close(prefix_fd)

            try:
                yield delete
            finally:
                active = False

    def remove_unreferenced(self, referenced: Callable[[], set[str]]) -> int:
        with self._barrier.cleanup():
            # Both reads happen inside the barrier, sidecars first: a hash
            # whose sidecar was removed before this scan has its upload row
            # committed already, so the later database read sees it. A
            # snapshot taken outside the barrier can miss that commit and
            # delete a body a pending upload needs. The database read runs
            # without the capacity lock, as delete_unreferenced_batch does:
            # every readiness check, in this container and the worker's, takes
            # that lock, and a slow read held it past their health checks.
            with self._capacity_lock():
                handed_off = self._handoff_hashes_locked()
            recorded = referenced()
            with self._capacity_lock():
                orphaned = {
                    digest
                    for digest, _size in self._final_files_locked()
                    if may_delete(
                        raw_body_stage(
                            handed_off=digest in handed_off,
                            recorded=digest in recorded,
                        )
                    )
                }
                return self._delete_many_locked(orphaned)

    def delete(self, digest: str) -> bool:
        self._final(digest)
        with self._capacity_lock():
            return self._delete_locked(digest)

    def stats(self) -> dict[str, Any]:
        with self._capacity_lock():
            counts = self._cached_counts_locked()
            capacity = filesystem_capacity(self.root)
            block_size = max(1, int(capacity["block_size"]))
            counts.update(
                {
                    "filesystem_type": str(capacity["filesystem_type"]),
                    "inode_model": str(capacity["inode_model"]),
                    "free_inodes": int(capacity["free_inodes"]),
                    "free_bytes": int(capacity["free_bytes"]),
                    "allocated_blocks": (
                        counts["final_bytes"]
                        + counts["temporary_bytes"]
                        + block_size
                        - 1
                    )
                    // block_size,
                }
            )
            return counts.copy()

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
        if age_seconds <= 0:
            raise ValueError("stale age must be positive")
        removed = 0
        cutoff = time() - age_seconds
        with self._capacity_lock():
            tmp_fd = self._sub_dir_fd("tmp")
            try:
                active = {
                    reservation._temporary_name
                    for reservation in self._reservations.values()
                    if reservation.state is ReservationState.WRITING
                }
                for name in os.listdir(tmp_fd):
                    info = os.stat(name, dir_fd=tmp_fd, follow_symlinks=False)
                    if not stat.S_ISREG(info.st_mode):
                        raise SpoolError("unsafe temporary spool path")
                    if name in active or info.st_mtime > cutoff:
                        continue
                    os.unlink(name, dir_fd=tmp_fd)
                    self._temporary_sizes.pop(name, None)
                    self._actual_counts["temporary_bytes"] = max(
                        0, self._actual_counts["temporary_bytes"] - info.st_size
                    )
                    self._actual_counts["temporary_objects"] = max(
                        0, self._actual_counts["temporary_objects"] - 1
                    )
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
