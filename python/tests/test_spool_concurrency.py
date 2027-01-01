"""Many saves, deletions and checks sharing one spool at once."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import random
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor, wait
from functools import partial
from pathlib import Path

import pytest

import clashlens.spool as spool_module
from clashlens.spool import Spool, SpoolError

STUCK = 10
"""Seconds: long enough that only a wait that never ends reaches it."""


def _digest(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def _bodies(count: int, *, prefix: str = "", size: int = 64) -> list[bytes]:
    """Different bodies of ``size`` bytes, filed in folder ``prefix`` if given."""
    found, number = [], 0
    while len(found) < count:
        body = str(number).encode().ljust(size, b".")
        number += 1
        if _digest(body).startswith(prefix):
            found.append(body)
    return found


def _save(spool: Spool, body: bytes) -> None:
    with spool.reserve() as reservation:
        reservation.publish(body, _digest(body))


def _counted(spool: Spool) -> dict[str, int]:
    stats = spool.stats()
    return {key: stats[key] for key in (
        "final_bytes", "final_objects", "temporary_bytes", "temporary_objects")}


def _in_another_thread(call: Callable[[], object]) -> object:
    """Run ``call`` to its end in another thread while this one holds whatever
    it holds: it fails if ``call`` has to wait for this thread."""
    pool = ThreadPoolExecutor(1)
    try:
        return pool.submit(call).result(timeout=STUCK)
    finally:
        pool.shutdown(wait=False)


def _wrap(monkeypatch: pytest.MonkeyPatch, names: tuple[str, ...],
          wrapper: Callable[..., object]) -> None:
    """Send each ``os`` function in ``names`` through ``wrapper(original, *args)``."""
    for name in names:
        monkeypatch.setattr(os, name, partial(wrapper, getattr(os, name)))


def _once(monkeypatch: pytest.MonkeyPatch, owner: object, name: str,
          before: Callable[..., object]) -> list[str]:
    """Run ``before`` ahead of the first call of ``owner.name``."""
    original, calls = getattr(owner, name), []

    def call(*args, **kwargs):
        calls.append(name)
        if len(calls) == 1:
            before(*args, **kwargs)
        return original(*args, **kwargs)

    monkeypatch.setattr(owner, name, call)
    return calls


@pytest.mark.parametrize("slow", [
    (os, "mkdir"), (os, "link"), (os, "rename"), (os, "unlink"), (os, "fsync"),
    (spool_module, "filesystem_capacity"),
], ids=lambda slow: slow[1])
def test_no_file_call_of_a_save_or_deletion_blocks_a_reservation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, slow: tuple[object, str]
) -> None:
    spool = Spool(tmp_path / "spool", max_body_bytes=64)
    body, corrupt, deleted = _bodies(3)
    for saved in (corrupt, deleted):
        _save(spool, saved)
    (spool.root / "sha256" / _digest(corrupt)[:2] / _digest(corrupt)).write_bytes(b"x" * 64)

    def reserve_and_check() -> None:
        with spool.reserve():
            assert spool.readiness() == (True, "ready")

    calls = _once(monkeypatch, *slow, lambda *_a, **_k: _in_another_thread(reserve_and_check))
    if slow[1] != "unlink":
        _save(spool, body)
        _save(spool, corrupt)
        assert spool.verify(_digest(body)) == body
        assert spool.verify(_digest(corrupt)) == corrupt
    assert spool.delete(_digest(deleted))
    assert calls


def test_a_slow_deletion_does_not_block_a_save(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spool = Spool(tmp_path / "spool", max_body_bytes=64)
    deleted, body = _bodies(1, prefix="a") + _bodies(1, prefix="b")
    _save(spool, deleted)
    _once(monkeypatch, os, "unlink",
          lambda *_a, **_k: _in_another_thread(lambda: _save(spool, body)))

    assert spool.delete(_digest(deleted))

    assert spool.verify(_digest(body)) == body
    assert spool.verify(_digest(deleted)) is None


def test_files_can_go_while_another_process_counts_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    collector = Spool(tmp_path / "spool", max_body_bytes=64)
    gone, kept = _bodies(2)
    for body in (gone, kept):
        _save(collector, body)
    original = os.stat
    started = []

    def stat_after_deletion(path, *args, **kwargs):
        if path == _digest(gone) and not started:
            started.append(path)
            _in_another_thread(lambda: collector.delete(_digest(gone)))
        return original(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", stat_after_deletion)
    worker = Spool(tmp_path / "spool", max_body_bytes=64)

    assert started
    assert _counted(worker)["final_objects"] == _counted(collector)["final_objects"] == 1


def test_the_sweep_lists_files_without_holding_off_a_save(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A response saved while it lists keeps its bytes, by its sidecar or, once
    that is gone, by its database row."""
    spool = Spool(tmp_path / "spool", max_body_bytes=64)
    orphan, sighted, committed = _bodies(3)
    _save(spool, orphan)
    _save(spool, sighted)

    def save_both(*_args, **_kwargs) -> None:
        for body, name in ((sighted, "sighted"), (committed, "committed")):
            with spool.reserve() as reservation:
                spool.publish_handoff(body, _digest(body), name, json.dumps(
                    {"response_hash": _digest(body)}).encode(), reservation)
        spool.remove_handoff("committed")

    _once(monkeypatch, os, "listdir", lambda *_a, **_k: _in_another_thread(save_both))

    assert spool.remove_unreferenced(lambda *_: {_digest(committed)}) == 1

    assert spool.final_hashes() == {_digest(sighted), _digest(committed)}


def test_saves_go_on_while_a_long_sweep_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each file is asked about once more, in its own turn: one a save named
    since the sweep began stays. 1,200 files must take more than one turn."""
    spool = Spool(tmp_path / "spool", max_body_bytes=64)
    bodies = _bodies(1_201)
    new, orphans = bodies[0], sorted(map(_digest, bodies[1:]))
    for body in bodies[1:]:
        path = spool.root / "sha256" / _digest(body)[:2] / _digest(body)
        path.parent.mkdir(mode=0o700, exist_ok=True)
        path.write_bytes(body)
    spool.reconcile()
    last = next(body for body in bodies if _digest(body) == orphans[-1])
    saved: list[Future[None]] = []
    found_done: list[bool] = []
    monkeypatch.setattr(
        spool_module, "sleep", lambda _pause: saved[0].result(timeout=STUCK), raising=False)

    def save_both() -> None:
        for body, name in ((new, "new"), (last, "last")):
            with spool.reserve() as reservation:
                spool.publish_handoff(body, _digest(body), name, json.dumps(
                    {"response_hash": _digest(body)}).encode(), reservation)

    with ThreadPoolExecutor(1) as pool:
        def referenced(_among: list[str] | None = None) -> set[str]:
            found_done.append(bool(saved) and saved[0].done())
            if spool._barrier._cleaning and not saved:
                saved.append(pool.submit(save_both))
            return set()

        assert spool.remove_unreferenced(referenced) == 1_199

    assert found_done[-1], "the save waited for the whole sweep"
    assert spool.final_hashes() == {_digest(new), _digest(last)}
    assert _counted(spool) == {
        "final_bytes": 128, "final_objects": 2, "temporary_bytes": 0, "temporary_objects": 0}


def _disk(spool: Spool, size: int, inodes: int, seen: list[tuple[int, int]]):
    """A disk of ``size`` bytes and ``inodes`` files holding only this spool's
    files: what is free on it now. Saved files are listed last, so one on its
    way from ``tmp/`` is always seen."""
    def measure(_root, **_kwargs):
        used = {}
        for folder in ("tmp", "sha256"):
            for parent, _folders, names in os.walk(spool.root / folder):
                for name in names:
                    try:
                        info = os.stat(Path(parent) / name)
                    except FileNotFoundError:
                        continue
                    used[info.st_ino] = info.st_size
        free = size - sum(used.values()), inodes - len(used)
        seen.append(free)
        return {"filesystem_type": "ext4", "inode_model": "finite", "free_bytes": free[0],
                "free_inodes": free[1], "inode_total": inodes, "block_size": 1}
    return measure


@pytest.mark.parametrize("limit", ["bytes", "objects", "free space", "free inodes"])
def test_many_saves_at_once_never_pass_a_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limit: str
) -> None:
    room, big = 24, 1 << 30
    spool = Spool(
        tmp_path / "spool", max_body_bytes=64,
        max_bytes=room * 64 if limit == "bytes" else big,
        max_objects=room if limit == "objects" else big,
        free_space_floor=640, free_inode_floor=10,
    )
    seen: list[tuple[int, int]] = []
    monkeypatch.setattr(spool_module, "filesystem_capacity", _disk(
        spool, 640 + (room * 64 if limit == "free space" else big),
        10 + (room if limit == "free inodes" else big), seen))

    def try_to_save(body: bytes) -> bool:
        try:
            _save(spool, body)
        except SpoolError as error:
            assert "degraded_capacity" in str(error)
            return False
        return True

    bodies = _bodies(160)
    with ThreadPoolExecutor(16) as pool:
        together = sum(pool.map(try_to_save, bodies[:120]))
    assert 0 < together <= room
    one_at_a_time = sum(map(try_to_save, bodies[120:]))
    assert together + one_at_a_time == room, "room is still held, or was overfilled"
    spool.stats()
    assert min(free for free, _inodes in seen) >= 640
    assert min(inodes for _free, inodes in seen) >= 10
    assert _counted(spool) == _counted(Spool(spool.root, max_body_bytes=64))


@pytest.mark.parametrize("short", ["bytes", "inodes"])
def test_a_save_that_finishes_after_free_space_was_read_still_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, short: str
) -> None:
    spool = Spool(tmp_path / "spool", max_body_bytes=64, free_space_floor=1, free_inode_floor=1)
    first, second = _bodies(2)
    measure = _disk(spool, 1 + (64 if short == "bytes" else 1 << 20),
                    1 + (1 if short == "inodes" else 1 << 20), [])
    monkeypatch.setattr(spool_module, "filesystem_capacity", measure)
    early = spool.reserve()

    def read_then_finish_the_first_save(root, **kwargs):
        reading = measure(root, **kwargs)
        monkeypatch.setattr(spool_module, "filesystem_capacity", measure)
        early.publish(first, _digest(first))
        assert not early.active
        return reading

    monkeypatch.setattr(spool_module, "filesystem_capacity", read_then_finish_the_first_save)
    with pytest.raises(SpoolError, match="degraded_capacity"):
        _save(spool, second)
    assert spool.verify(_digest(first)) == first


def _full_files(original, *args, **kwargs):
    """``os.open`` as it is once the process has no file descriptor left."""
    raise OSError(errno.EMFILE, "Too many open files")


def test_a_temporary_file_never_made_takes_no_room(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Descriptors run out just as the file would be made: nothing more can be
    opened, so nothing can be looked at or removed either."""
    spool = Spool(tmp_path / "spool", max_body_bytes=64, max_objects=1)
    (body,) = _bodies(1)
    original = os.open

    def run_out(path, flags, *args, **kwargs):
        if str(path).endswith(".tmp"):
            monkeypatch.setattr(os, "open", partial(_full_files, original))
            raise OSError(errno.EMFILE, "Too many open files")
        return original(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", run_out)
    with pytest.raises(OSError, match="Too many open files"):
        _save(spool, body)
    monkeypatch.setattr(os, "open", original)

    assert _counted(spool) == dict.fromkeys(_counted(spool), 0)
    _save(spool, body)
    assert spool.verify(_digest(body)) == body


@pytest.mark.parametrize("gone", [False, True])
@pytest.mark.parametrize("broken", ["open", "unlink", "fsync"])
def test_a_failed_clean_up_counts_the_file_exactly_while_it_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, broken: str, gone: bool
) -> None:
    """A write stops half way and the file's removal fails too. What is left
    counts until it is gone, and a recount gives its real size."""
    spool = Spool(tmp_path / "spool", max_body_bytes=64)
    (body,) = _bodies(1)
    original = os.write

    def half_then_fail(fd, payload):
        original(fd, bytes(payload)[:32])
        monkeypatch.setattr(os, broken, partial(_full_files, None))
        raise OSError(errno.EIO, "disk error")

    with monkeypatch.context() as patch:
        kept = {name: getattr(os, name) for name in ("open", "unlink", "fsync")}
        patch.setattr(os, "write", half_then_fail)
        with pytest.raises(OSError):
            _save(spool, body)
    for name, call in kept.items():
        monkeypatch.setattr(os, name, call)
    left = list((spool.root / "tmp").iterdir())
    assert len(left) == (0 if broken == "fsync" else 1)
    assert _counted(spool)["temporary_objects"] == len(left)
    if gone:
        for path in left:
            path.unlink()
        left = []

    spool.reconcile()

    assert _counted(spool) == _counted(Spool(spool.root, max_body_bytes=64))
    assert _counted(spool)["temporary_bytes"] == 32 * len(left)
    for path in left:
        os.utime(path, (0, 0))
    assert spool.cleanup_stale(60) == len(left)
    assert _counted(spool) == dict.fromkeys(_counted(spool), 0)


@pytest.mark.parametrize("kind", ["symlink", "pipe"])
def test_the_sweep_refuses_a_name_that_is_no_regular_file(tmp_path: Path, kind: str) -> None:
    spool = Spool(tmp_path / "spool", max_body_bytes=64)
    (body,) = _bodies(1)
    outside = tmp_path / "outside"
    outside.write_bytes(body)
    path = spool.root / "sha256" / _digest(body)[:2] / _digest(body)
    path.parent.mkdir(mode=0o700)
    if kind == "symlink":
        path.symlink_to(outside)
    else:
        os.mkfifo(path)

    with pytest.raises(SpoolError, match="unsafe final spool path"):
        spool.remove_unreferenced(lambda *_: set())

    assert os.path.lexists(path)
    assert outside.read_bytes() == body


def test_no_reservation_is_granted_once_the_spool_closes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spool = Spool(tmp_path / "spool", max_body_bytes=64)
    _once(monkeypatch, spool_module, "filesystem_capacity", lambda *_a, **_k: spool.close())

    with pytest.raises(SpoolError, match="closed"):
        spool.reserve()

    assert not spool._reservations


def _save_named(spool: Spool, body: bytes, name: str) -> None:
    with spool.reserve() as reservation:
        spool.publish_handoff(body, _digest(body), name, json.dumps(
            {"response_hash": _digest(body)}).encode(), reservation)


def _delete_in_a_batch(spool: Spool, *digests: str) -> None:
    with spool.delete_unreferenced_batch() as delete, ThreadPoolExecutor(1) as pool:
        for digest in digests:
            pool.submit(delete, digest).result()


REMOVALS: dict[str, Callable[[Spool, bytes], object]] = {
    "sweep": lambda spool, _body: spool.remove_unreferenced(lambda *_: set()),
    "one unreferenced": lambda spool, body: spool.delete_if_unreferenced(_digest(body)),
    "one": lambda spool, body: spool.delete(_digest(body)),
    "batch": lambda spool, body: _delete_in_a_batch(spool, _digest(body)),
    "stale files": lambda spool, _body: spool.cleanup_stale(60),
    "a save's own file": lambda spool, _body: _save(spool, _bodies(2)[1]),
    "a probe's own file": lambda spool, _body: spool.probe_writable(),
}


@pytest.mark.parametrize("path", REMOVALS)
def test_closing_waits_for_every_running_removal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    """A removal stops just before its unlink. Meanwhile the spool is closed
    and reopened, and the same answer is saved again with a new sidecar."""
    spool = Spool(tmp_path / "spool", max_body_bytes=64)
    (body,) = _bodies(1)
    _save(spool, body)
    if path == "stale files":
        stale = spool.root / "tmp" / "left.tmp"
        stale.write_bytes(body)
        os.utime(stale, (0, 0))
        spool.reconcile()
    stopped, go_on = threading.Event(), threading.Event()

    def stop(*_args, **_kwargs) -> None:
        stopped.set()
        assert go_on.wait(timeout=STUCK)

    _once(monkeypatch, os, "unlink", stop)

    def close_and_save_again() -> Spool:
        spool.close()
        reopened = Spool(spool.root, max_body_bytes=64)
        _save_named(reopened, body, "again")
        return reopened

    with ThreadPoolExecutor(2) as pool:
        removal = pool.submit(REMOVALS[path], spool, body)
        assert stopped.wait(timeout=STUCK)
        closing = pool.submit(close_and_save_again)
        wait([closing], timeout=0.5)
        go_on.set()
        removal.result(timeout=STUCK)
        reopened = closing.result(timeout=STUCK)

    assert [name for name, _payload in reopened.iter_handoffs()] == ["again"]
    assert reopened.verify(_digest(body)) == body
    counted = _counted(reopened)
    reopened.reconcile()
    assert counted == _counted(reopened)
    spool.close()


def test_a_begun_save_finishes_while_closing_waits_and_a_new_one_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spool = Spool(tmp_path / "spool", max_body_bytes=64)
    begun, late = _bodies(2)
    reservation = spool.reserve()
    pool = ThreadPoolExecutor(2)
    closing = []

    def start_closing(*_args, **_kwargs) -> None:
        closing.append(pool.submit(spool.close))
        give_up = time.monotonic() + STUCK
        while not spool._closed and time.monotonic() < give_up:
            time.sleep(0.001)
        with pytest.raises(SpoolError, match="closed"):
            pool.submit(spool.publish, late, _digest(late), reservation).result(timeout=STUCK)

    _once(monkeypatch, spool, "publish", start_closing)
    _save_named(spool, begun, "begun")
    closing[0].result(timeout=STUCK)
    pool.shutdown()

    reopened = Spool(spool.root, max_body_bytes=64)
    assert [name for name, _payload in reopened.iter_handoffs()] == ["begun"]
    assert reopened.final_hashes() == {_digest(begun)}


def test_closing_waits_for_a_save_to_write_its_sidecar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Otherwise the reopened spool's sweep finds bytes nothing names yet, and
    the sidecar that follows names bytes that are gone."""
    spool = Spool(tmp_path / "spool", max_body_bytes=64)
    (body,) = _bodies(1)
    stopped, go_on = threading.Event(), threading.Event()
    original = spool.write_handoff

    def write_later(name: str, payload: bytes) -> None:
        folder = os.open(spool.root / ".handoff", os.O_RDONLY)
        stopped.set()
        assert go_on.wait(timeout=STUCK)
        monkeypatch.setattr(spool, "_sub_dir_fd", lambda *_parts: folder)
        original(name, payload)
        monkeypatch.undo()

    monkeypatch.setattr(spool, "write_handoff", write_later)

    def close_and_sweep() -> Spool:
        spool.close()
        reopened = Spool(spool.root, max_body_bytes=64)
        reopened.remove_unreferenced(lambda *_: set())
        return reopened

    with ThreadPoolExecutor(2) as pool:
        save = pool.submit(_save_named, spool, body, "one")
        assert stopped.wait(timeout=STUCK)
        closing = pool.submit(close_and_sweep)
        wait([closing], timeout=0.5)
        go_on.set()
        save.result(timeout=STUCK)
        reopened = closing.result(timeout=STUCK)

    assert [name for name, _payload in reopened.iter_handoffs()] == ["one"]
    assert reopened.verify(_digest(body)) == body


@pytest.mark.parametrize("fails", [False, True])
def test_a_running_turn_ends_before_closing_and_nothing_new_begins(
    tmp_path: Path, fails: bool
) -> None:
    """Its threads still delete what they were given. A close from inside it
    is refused, not left waiting for itself, and one that raises has ended."""
    spool = Spool(tmp_path / "spool", max_body_bytes=64)
    first, second, kept = _bodies(3)
    for body in (first, second, kept):
        _save(spool, body)
    pool = ThreadPoolExecutor(2)
    try:
        with spool.delete_unreferenced_batch() as delete:
            with pytest.raises(SpoolError, match="inside its own work"):
                spool.close()
            assert delete(_digest(first))
            closing = pool.submit(spool.close)
            give_up = time.monotonic() + STUCK
            while not spool._closed and time.monotonic() < give_up:
                time.sleep(0.001)
            for begin in (
                lambda: spool.delete(_digest(kept)),
                lambda: spool.cleanup_stale(60),
                lambda: _save(spool, first),
            ):
                with pytest.raises(SpoolError, match="closed"):
                    pool.submit(begin).result(timeout=STUCK)
            assert not closing.done()
            assert pool.submit(delete, _digest(second)).result(timeout=STUCK)
            assert not closing.done()
            if fails:
                raise LookupError
    except LookupError:
        assert fails
    closing.result(timeout=STUCK)
    pool.shutdown()

    for path in ("sweep", "one unreferenced", "batch", "stale files", "a probe's own file"):
        with pytest.raises((SpoolError, OSError)):
            REMOVALS[path](spool, kept)
    with pytest.raises(SpoolError, match="no longer active"):
        delete(_digest(kept))
    assert Spool(spool.root, max_body_bytes=64).final_hashes() == {_digest(kept)}


def test_answers_waiting_for_the_database_add_no_sweep_turns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """1,200 waiting and one orphan: each sidecar is read twice, once to leave
    its body out and once in the orphan's turn. A half-written one, which a
    save may still be writing, goes only in a turn, as saves wait then."""
    spool = Spool(tmp_path / "spool", max_body_bytes=64)
    *waiting, orphan = _bodies(1_201)
    for index, body in enumerate(waiting):
        digest = _digest(body)
        folder = spool.root / "sha256" / digest[:2]
        folder.mkdir(mode=0o700, exist_ok=True)
        (folder / digest).write_bytes(body)
        (spool.root / ".handoff" / f"{index:04}").write_text(json.dumps({"response_hash": digest}))
    half_written = spool.root / ".handoff" / "handoff-save.tmp"
    half_written.write_bytes(b"{")
    original, reads = Spool._read_all, []

    def read(fd, limit=None):
        reads.append(fd)
        return original(fd, limit)

    monkeypatch.setattr(Spool, "_read_all", staticmethod(read))
    asked = []

    def referenced(among: list[str] | None = None) -> set[str]:
        asked.append(among)
        return set()

    assert spool.remove_unreferenced(referenced) == 0
    assert asked == [None] and len(reads) == 1_200
    assert half_written.exists()

    _save(spool, orphan)
    reads.clear()
    assert spool.remove_unreferenced(referenced) == 1
    assert asked == [None, None, [_digest(orphan)]] and len(reads) == 2_400
    assert not half_written.exists()
    assert spool.final_hashes() == set(map(_digest, waiting))


@pytest.mark.parametrize("seed", range(4))
def test_counts_match_the_files_after_any_mix_of_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seed: int
) -> None:
    spool = Spool(tmp_path / "spool", max_body_bytes=64)
    kept, churned = _bodies(60)[:20], _bodies(60)[20:]
    failing = threading.local()

    def fail_sometimes(original, *args, **kwargs):
        if getattr(failing, "chance", None) and failing.chance.random() < 0.05:
            raise OSError(errno.EIO, "disk error")
        return original(*args, **kwargs)

    _wrap(monkeypatch, ("open", "write", "link", "rename", "unlink", "fsync"), fail_sometimes)

    def work(number: int) -> set[bytes]:
        chance = random.Random(seed * 100 + number)
        saved = set()
        for _ in range(120):
            failing.chance = chance if chance.random() < 0.3 else None
            body = chance.choice(churned)
            path = spool.root / "sha256" / _digest(body)[:2] / _digest(body)
            try:
                match chance.randrange(8):
                    case 0 | 1:
                        _save(spool, body)
                    case 2:
                        body = chance.choice(kept)
                        _save(spool, body)
                        saved.add(body)
                    case 3 | 4:
                        spool.delete(_digest(body))
                    case 5:
                        with open(path, "r+b") as file:
                            file.write(b"x" * 64)
                    case 6:
                        spool.publish(body, _digest(body))
                    case 7:
                        spool.cleanup_stale(60)
                        spool.reconcile()
            except (OSError, SpoolError) as error:
                cause = error if isinstance(error, OSError) else error.__cause__
                assert cause.errno in {errno.EIO, errno.ENOENT}
        failing.chance = None
        return saved

    with ThreadPoolExecutor(8) as pool:
        saved = set().union(*pool.map(work, range(8)))

    assert saved
    assert all(spool.verify(_digest(body)) == body for body in saved)
    counted, files = _counted(spool), _counted(Spool(spool.root, max_body_bytes=64))
    half_written = counted.pop("temporary_bytes") - files["temporary_bytes"]
    assert counted.items() <= files.items() and half_written >= 0
    spool.reconcile()
    assert _counted(spool) == files
    assert spool.stats()["reserved_objects"] == 0


def _is_folder(fd: int, path: Path) -> bool:
    return path.exists() and os.path.samestat(os.fstat(fd), path.stat())


def _wait_for(condition: Callable[[], bool]) -> None:
    deadline = time.monotonic() + STUCK
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(0.001)


@pytest.mark.parametrize("same_bytes", [True, False])
@pytest.mark.parametrize("fails", [False, True])
def test_no_save_relies_on_a_folder_flush_that_has_not_finished(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, same_bytes: bool, fails: bool
) -> None:
    """Two saves make the same new folder, and the second arrives while the
    first is still flushing its parent."""
    spool = Spool(tmp_path / "spool", max_body_bytes=64)
    first, second = _bodies(2, prefix="a")
    second = first if same_bytes else _bodies(3, prefix=_digest(first)[:2])[-1]
    folder = spool.root / "sha256" / _digest(first)[:2]
    original, events, pool, other = spool_module._fsync_dir, [], ThreadPoolExecutor(1), []

    def save_second() -> None:
        _save(spool, second)
        events.append("second saved")

    def flush(fd: int) -> None:
        if _is_folder(fd, spool.root / "sha256") and not other:
            other.append(pool.submit(save_second))
            _wait_for(lambda: len(asked) == 2 or other[0].done())
            time.sleep(0.05)
            if fails:
                events.append("parent flush failed")
                raise OSError(errno.EIO, "disk error")
        original(fd)
        if _is_folder(fd, spool.root / "sha256"):
            events.append("parent flushed")
        elif _is_folder(fd, folder):
            events.append(f"folder flushed by {threading.current_thread().name}")

    monkeypatch.setattr(spool_module, "_fsync_dir", flush)
    asked, lock = [], spool._prefix_lock
    monkeypatch.setattr(spool, "_prefix_lock", lambda digest: asked.append(digest) or lock(digest))
    if fails:
        with pytest.raises(OSError, match="disk error"):
            _save(spool, first)
    else:
        _save(spool, first)
    other[0].result(timeout=STUCK)
    pool.shutdown()

    assert events.index("parent flushed") < events.index("second saved")
    before_second_saved = events[:events.index("second saved")]
    assert any(event.startswith("folder flushed by ThreadPool")
               for event in before_second_saved), "the second save relied on the first's flush"
    assert spool.verify(_digest(second)) == second
    assert _counted(spool) == _counted(Spool(spool.root, max_body_bytes=64))


def test_replacing_corrupt_bytes_never_leaves_the_name_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spool = Spool(tmp_path / "spool", max_body_bytes=64)
    (body,) = _bodies(1)
    _save(spool, body)
    path = spool.root / "sha256" / _digest(body)[:2] / _digest(body)
    path.write_bytes(b"short")
    spool.reconcile()
    present = []

    def look_after(original, *args, **kwargs):
        try:
            return original(*args, **kwargs)
        finally:
            present.append(path.exists())

    _wrap(monkeypatch, ("unlink", "link", "rename"), look_after)

    _save(spool, body)

    assert present and all(present)
    assert spool.verify(_digest(body)) == body
    assert _counted(spool) == {"final_bytes": 64, "final_objects": 1,
                               "temporary_bytes": 0, "temporary_objects": 0}


def test_stale_removal_leaves_a_file_still_being_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """However old it looks, from the moment it exists until it is linked."""
    spool = Spool(tmp_path / "spool", max_body_bytes=64)
    (body,) = _bodies(1)
    swept = []

    def sweep() -> None:
        for path in (spool.root / "tmp").iterdir():
            os.utime(path, (0, 0))
            swept.append(path.name)
        assert _in_another_thread(lambda: spool.cleanup_stale(60)) == 0

    for owner, name in ((os, "write"), (os, "fchmod"), (os, "fsync"), (os, "link")):
        _once(monkeypatch, owner, name, lambda *_a, **_k: sweep())
    _save(spool, body)

    assert len(swept) == 4
    assert spool.verify(_digest(body)) == body
    assert not list((spool.root / "tmp").iterdir())


def _crash_after(left: Iterator[int], original, *args, **kwargs):
    if next(left, None) is None:
        os._exit(9)
    return original(*args, **kwargs)


@pytest.mark.filterwarnings("ignore:.*fork:DeprecationWarning")
@pytest.mark.parametrize("start", ["new", "corrupt", "saved"])
def test_a_crash_at_any_file_call_loses_nothing_acknowledged(tmp_path: Path, start: str) -> None:
    """Kill the process at every file call of one save in turn."""
    (body,) = _bodies(1)
    digest = _digest(body)
    record = json.dumps({"response_hash": digest}).encode()
    crashed = 0
    for call_number in range(1, 500):
        spool = Spool(tmp_path / str(call_number), max_body_bytes=64)
        if start != "new":
            _save(spool, body)
        if start == "corrupt":
            (spool.root / "sha256" / digest[:2] / digest).write_bytes(b"x")
        child = os.fork()
        if child == 0:
            try:
                _wrap(pytest.MonkeyPatch(), (
                    "open", "write", "fsync", "link", "rename", "unlink", "mkdir",
                ), partial(_crash_after, iter(range(call_number - 1))))
                with spool.reserve() as reservation:
                    spool.publish_handoff(body, digest, "one", record, reservation)
                os._exit(0)
            finally:
                os._exit(1)
        status = os.waitstatus_to_exitcode(os.waitpid(child, 0)[1])
        assert status in {0, 9}
        spool.close()
        reopened = Spool(spool.root, max_body_bytes=64)
        named = reopened.iter_handoffs()
        assert named in ([], [("one", record)])
        if named or status == 0 or start == "saved":
            assert reopened.verify(digest) == body
        _save(reopened, body)
        assert reopened.verify(digest) == body
        reopened.close()
        if status == 0:
            assert named
            break
        crashed += 1
    assert status == 0 and crashed > 5


def test_locks_are_taken_in_order_and_counts_without_file_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spool = Spool(tmp_path / "spool", max_body_bytes=64)
    held = threading.local()
    taken = set()

    class Ordered:
        """A lock that may only be taken while holding lower-numbered ones."""

        def __init__(self, lock, rank: int) -> None:
            self.lock, self.rank = lock, rank

        def __enter__(self):
            held.ranks = ranks = getattr(held, "ranks", [])
            assert not ranks or self.rank >= max(ranks), (self.rank, ranks)
            counting_every_file = 2 in ranks
            assert self.rank != 3 or 3 not in ranks or counting_every_file
            self.lock.__enter__()
            ranks.append(self.rank)
            taken.add(self.rank)
            return self

        def __exit__(self, *error):
            held.ranks.remove(self.rank)
            return self.lock.__exit__(*error)

    barrier, capacity = spool._barrier, spool._capacity_lock
    monkeypatch.setattr(barrier, "publication", lambda: Ordered(
        type(barrier).publication(barrier), 1))
    monkeypatch.setattr(barrier, "cleanup", lambda: Ordered(type(barrier).cleanup(barrier), 1))
    monkeypatch.setattr(spool, "_capacity_lock", lambda: Ordered(capacity(), 2))
    monkeypatch.setattr(
        spool, "_prefix_locks", tuple(Ordered(lock, 3) for lock in spool._prefix_locks))
    monkeypatch.setattr(spool, "_counts_lock", Ordered(spool._counts_lock, 4))

    def never_while_counting(original, *args, **kwargs):
        assert 4 not in getattr(held, "ranks", []), f"os.{original.__name__} while counting"
        return original(*args, **kwargs)

    _wrap(monkeypatch, (
        "open", "close", "read", "write", "fsync", "link", "rename", "unlink", "mkdir",
        "stat", "fstat", "statvfs", "listdir", "fchmod", "dup", "urandom",
    ), never_while_counting)

    first, second, third = _bodies(3)
    with spool.reserve() as reservation:
        spool.publish_handoff(first, _digest(first), "one", json.dumps(
            {"response_hash": _digest(first)}).encode(), reservation)
    _save(spool, second)
    (spool.root / "sha256" / _digest(second)[:2] / _digest(second)).write_bytes(b"x" * 64)
    _save(spool, second)
    spool.publish(third, _digest(third))
    assert not spool.delete_if_unreferenced(_digest(first))
    assert spool.delete_if_unreferenced(_digest(second))
    assert spool.remove_unreferenced(lambda *_: set()) == 1
    spool.probe_writable()
    spool.reconcile()
    assert spool.cleanup_stale(60) == 0
    assert spool.readiness() == (True, "ready")
    with spool.storage_lock():
        assert spool.final_hashes() == {_digest(first)}
    assert taken == {1, 2, 3, 4}
