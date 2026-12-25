"""Archive uploads, run in their own process beside the collector."""

from __future__ import annotations

import argparse
import asyncio
import errno
import gc
import hashlib
import json
import os
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest
from collector_support import _Client, _collector, _Spool, _Store
from conftest import _FixtureS3Handler

import clashlens.uploader as uploader_module
from clashlens import async_runtime, collector_liveness
from clashlens.archive import ArchiveReadError
from clashlens.collector_uploads import UploadClaim, WriteMayLand
from clashlens.uploader import Uploader, UploaderProcess, UploaderProcessState


def _uploader(spool: _Spool, store: _Store, archive: object) -> Uploader:
    return Uploader(
        database=store, spool=spool, archive=archive, archive_instance_id="fixture"
    )


def test_one_bad_archive_object_does_not_stop_other_uploads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spool = _Spool()
    spool.verify = lambda _digest, _size: b"body"  # type: ignore[attr-defined]
    store = _Store(spool)
    now = datetime.now(UTC)
    claims = [
        UploadClaim("a" * 64, "one", 4, "uploader", "one", now, 1),
        UploadClaim("b" * 64, "two", 4, "uploader", "two", now, 1),
    ]
    failures: list[tuple[str, str, bool]] = []
    monkeypatch.setattr(
        uploader_module.collector_uploads,
        "claim_upload",
        lambda _database, **_kwargs: claims.pop(0),
    )
    monkeypatch.setattr(
        uploader_module.collector_uploads,
        "renew_upload",
        lambda _database, _claim, **_kwargs: None,
    )
    monkeypatch.setattr(
        uploader_module.collector_uploads,
        "fail_upload",
        lambda _database, claim, *, category, retryable, **_kwargs: failures.append(
            (claim.response_hash, category, retryable)
        ),
    )

    class Archive:
        instance_config = None

        @staticmethod
        def check_marker_health() -> str:
            return "ready"

        @staticmethod
        def write_immutable(
            _body: bytes, _digest: str, *, generation: str | None = None
        ) -> str:
            raise ArchiveReadError(
                "archive_checksum_mismatch",
                "stored bytes differ",
                retryable=False,
            )

    uploader = _uploader(spool, store, Archive())

    assert asyncio.run(uploader.upload_once(owner="uploader")) is True
    assert asyncio.run(uploader.upload_once(owner="uploader")) is True
    assert failures == [
        ("a" * 64, "archive_checksum_mismatch", False),
        ("b" * 64, "archive_checksum_mismatch", False),
    ]
    assert uploader.archive_health == "degraded"


def test_a_marker_check_that_fails_meanwhile_keeps_a_terminal_stop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One owner's marker check cannot reach the archive while another
    owner's upload is refused permission: uploads stay stopped."""
    spool = _Spool()
    spool.verify = lambda _digest, _size: b"body"  # type: ignore[attr-defined]
    store = _Store(spool)
    claim = UploadClaim("a" * 64, "one", 4, "uploader", "one", datetime.now(UTC), 1)
    monkeypatch.setattr(
        uploader_module.collector_uploads, "claim_upload", lambda _database, **_kw: claim
    )
    monkeypatch.setattr(
        uploader_module.collector_uploads, "renew_upload", lambda *_a, **_kw: None
    )
    monkeypatch.setattr(
        uploader_module.collector_uploads, "fail_upload", lambda *_a, **_kw: None
    )
    checks = 0

    class Archive:
        instance_config = None

        @staticmethod
        def check_marker_health() -> str:
            nonlocal checks
            checks += 1
            if checks == 2:
                return "ready"
            deadline = time.monotonic() + 5
            while uploader.gate() != "archive_stopped" and time.monotonic() < deadline:
                time.sleep(0.01)
            return "degraded"

        @staticmethod
        def write_immutable(
            _body: bytes, _digest: str, *, generation: str | None = None
        ) -> str:
            raise ArchiveReadError(
                "archive_permission_denied", "access denied", retryable=False
            )

    uploader = _uploader(spool, store, Archive())

    async def both() -> None:
        await asyncio.gather(
            uploader.upload_once(owner="waiting"), uploader.upload_once(owner="refused")
        )

    asyncio.run(both())
    assert uploader.gate() == "archive_stopped"


def test_background_uploader_surfaces_unexpected_failure_without_hanging(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spool = _Spool()
    digest = "a" * 64
    spool.verify = lambda _digest, _size: b"body"  # type: ignore[attr-defined]
    store = _Store(spool)
    store.referenced.add(digest)
    claim = UploadClaim(
        digest,
        "sha256/aa/" + digest,
        4,
        "uploader",
        "token",
        datetime.now(UTC),
        1,
    )
    claim_lock = threading.Lock()

    def claim_upload(**_kwargs: object) -> UploadClaim | None:
        nonlocal claim
        with claim_lock:
            current, claim = claim, None  # type: ignore[assignment]
            return current

    def lose_lease(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("upload lease lost")

    monkeypatch.setattr(
        uploader_module.collector_uploads,
        "claim_upload",
        lambda _database, **kwargs: claim_upload(**kwargs),
    )
    monkeypatch.setattr(
        uploader_module.collector_uploads,
        "renew_upload",
        lambda _database, _claim, **_kwargs: None,
    )
    monkeypatch.setattr(
        uploader_module.collector_uploads,
        "complete_upload",
        lambda _database, *args, **kwargs: lose_lease(*args, **kwargs),
    )

    class Archive:
        instance_config = None

        @staticmethod
        def check_marker_health() -> str:
            return "ready"

        @staticmethod
        def write_immutable(
            _body: bytes, response_hash: str, *, generation: str | None = None
        ) -> str:
            return f"s3://evidence/sha256/{response_hash[:2]}/{response_hash}"

    uploader = _uploader(spool, store, Archive())

    async def run_uploader() -> None:
        with pytest.raises(RuntimeError, match="upload lease lost"):
            await asyncio.wait_for(
                uploader.run(asyncio.Event(), 0.01), timeout=2
            )

    asyncio.run(run_uploader())
    assert store.referenced == {digest}


def test_slow_upload_renews_its_lease_until_completion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spool = _Spool()
    spool.verify = lambda _digest, _size: b"body"  # type: ignore[attr-defined]
    store = _Store(spool)
    claim = UploadClaim(
        "a" * 64,
        "one",
        4,
        "uploader",
        "token",
        datetime.now(UTC),
        1,
    )
    renewals = 0
    renewed_during_write = threading.Event()
    completed: list[str] = []

    monkeypatch.setattr(uploader_module, "RENEW_INTERVAL", 0.01)
    monkeypatch.setattr(
        uploader_module.collector_uploads,
        "claim_upload",
        lambda _database, **_kwargs: claim,
    )

    def renew(_database: object, _claim: UploadClaim, **_kwargs: object) -> None:
        nonlocal renewals
        renewals += 1
        if renewals >= 2:
            renewed_during_write.set()

    monkeypatch.setattr(uploader_module.collector_uploads, "renew_upload", renew)
    monkeypatch.setattr(
        uploader_module.collector_uploads,
        "complete_upload",
        lambda _database, seen, **_kwargs: completed.append(seen.response_hash),
    )

    class Archive:
        instance_config = None

        @staticmethod
        def check_marker_health() -> str:
            return "ready"

        @staticmethod
        def write_immutable(
            _body: bytes, digest: str, *, generation: str | None = None
        ) -> str:
            assert renewed_during_write.wait(timeout=1)
            return f"archive/{digest}"

    uploader = _uploader(spool, store, Archive())

    assert asyncio.run(uploader.upload_once(owner="uploader")) is True
    # Renewed in the background while the write ran. No renewal is added
    # before or after the write while most of the lease is left.
    assert renewals >= 2
    assert completed == ["a" * 64]


def test_lost_renewal_finishes_immutable_write_without_committing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spool = _Spool()
    spool.verify = lambda _digest, _size: b"body"  # type: ignore[attr-defined]
    store = _Store(spool)
    claim = UploadClaim(
        "a" * 64,
        "one",
        4,
        "uploader",
        "token",
        datetime.now(UTC),
        1,
    )
    renewals = 0
    lease_lost = threading.Event()
    completed: list[str] = []

    monkeypatch.setattr(uploader_module, "RENEW_INTERVAL", 0.01)
    monkeypatch.setattr(
        uploader_module.collector_uploads,
        "claim_upload",
        lambda _database, **_kwargs: claim,
    )

    def renew(_database: object, _claim: UploadClaim, **_kwargs: object) -> None:
        nonlocal renewals
        renewals += 1
        if renewals >= 2:
            lease_lost.set()
            raise uploader_module.collector_uploads.UploadLeaseLost(
                "upload lease lost"
            )

    monkeypatch.setattr(uploader_module.collector_uploads, "renew_upload", renew)
    monkeypatch.setattr(
        uploader_module.collector_uploads,
        "complete_upload",
        lambda _database, seen, **_kwargs: completed.append(seen.response_hash),
    )

    class Archive:
        instance_config = None

        @staticmethod
        def check_marker_health() -> str:
            return "ready"

        @staticmethod
        def write_immutable(
            _body: bytes, digest: str, *, generation: str | None = None
        ) -> str:
            assert lease_lost.wait(timeout=1)
            return f"archive/{digest}"

    uploader = _uploader(spool, store, Archive())

    assert asyncio.run(uploader.upload_once(owner="uploader")) is True
    assert uploader.outcomes["upload_lease_lost"] == 1
    assert completed == []


def test_archive_failure_after_lost_renewal_does_not_fail_stale_claim(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spool = _Spool()
    spool.verify = lambda _digest, _size: b"body"  # type: ignore[attr-defined]
    store = _Store(spool)
    claim = UploadClaim(
        "a" * 64,
        "one",
        4,
        "uploader",
        "token",
        datetime.now(UTC),
        1,
    )
    lease_lost = threading.Event()
    failed: list[str] = []

    monkeypatch.setattr(uploader_module, "RENEW_INTERVAL", 0.01)
    monkeypatch.setattr(
        uploader_module.collector_uploads,
        "claim_upload",
        lambda _database, **_kwargs: claim,
    )

    def lose_renewal(_database: object, _claim: UploadClaim, **_kwargs: object) -> None:
        lease_lost.set()
        raise uploader_module.collector_uploads.UploadLeaseLost("upload lease lost")

    monkeypatch.setattr(
        uploader_module.collector_uploads, "renew_upload", lose_renewal
    )
    monkeypatch.setattr(
        uploader_module.collector_uploads,
        "fail_upload",
        lambda _database, seen, **_kwargs: failed.append(seen.response_hash),
    )

    class Archive:
        instance_config = None

        @staticmethod
        def check_marker_health() -> str:
            return "ready"

        @staticmethod
        def write_immutable(
            _body: bytes, _digest: str, *, generation: str | None = None
        ) -> str:
            assert lease_lost.wait(timeout=1)
            raise ArchiveReadError("archive_unavailable", "write timed out", retryable=True)

    uploader = _uploader(spool, store, Archive())

    assert asyncio.run(uploader.upload_once(owner="uploader")) is True
    assert uploader.outcomes["upload_lease_lost"] == 1
    assert failed == []


def test_upload_spool_io_failure_pauses_and_preserves_the_claim(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spool = _Spool()
    digest = "a" * 64
    store = _Store(spool)
    store.referenced.add(digest)
    claim = UploadClaim(
        digest,
        "sha256/aa/" + digest,
        4,
        "uploader",
        "token",
        datetime.now(UTC),
        1,
    )
    monkeypatch.setattr(
        uploader_module.collector_uploads,
        "claim_upload",
        lambda _database, **_kwargs: claim,
    )

    def failed_verify(_digest: str, _size: int) -> bytes:
        raise OSError(errno.EIO, "spool unavailable")

    spool.verify = failed_verify  # type: ignore[attr-defined]

    class Archive:
        instance_config = None

        @staticmethod
        def check_marker_health() -> str:
            return "ready"

    uploader = _uploader(spool, store, Archive())

    assert asyncio.run(uploader.upload_once(owner="uploader")) is True
    assert uploader.spool_io_failed is True
    assert store.referenced == {digest}


def test_uploads_use_at_most_four_database_connections(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spool = _Spool()
    spool.verify = lambda _digest, _size: b"body"  # type: ignore[attr-defined]
    store = _Store(spool)
    now = datetime.now(UTC)
    claims = [
        UploadClaim(f"{index:064x}", str(index), 4, "uploader", str(index), now, 1)
        for index in range(48)
    ]
    lock = threading.Lock()
    active = {"database": 0, "archive": 0}
    peak = {"database": 0, "archive": 0}
    completed = 0
    stop = asyncio.Event()

    def busy(kind: str, seconds: float) -> None:
        with lock:
            active[kind] += 1
            peak[kind] = max(peak[kind], active[kind])
        time.sleep(seconds)
        with lock:
            active[kind] -= 1

    def claim_upload(_database: object, **_kwargs: object) -> UploadClaim | None:
        busy("database", 0.01)
        with lock:
            return claims.pop() if claims else None

    def complete_upload(*_args: object, **_kwargs: object) -> None:
        nonlocal completed
        busy("database", 0.01)
        with lock:
            completed += 1
            if completed == 48:
                stop.set()

    monkeypatch.setattr(
        uploader_module.collector_uploads, "claim_upload", claim_upload
    )
    monkeypatch.setattr(
        uploader_module.collector_uploads,
        "renew_upload",
        lambda *_args, **_kwargs: busy("database", 0.01),
    )
    monkeypatch.setattr(
        uploader_module.collector_uploads, "complete_upload", complete_upload
    )

    class Archive:
        instance_config = None

        @staticmethod
        def check_marker_health() -> str:
            return "ready"

        @staticmethod
        def write_immutable(
            _body: bytes, digest: str, *, generation: str | None = None
        ) -> str:
            busy("archive", 0.1)
            return f"archive/{digest}"

    uploader = _uploader(spool, store, Archive())

    async def scenario() -> None:
        asyncio.get_running_loop().set_default_executor(
            ThreadPoolExecutor(max_workers=96)
        )
        await asyncio.wait_for(uploader.run(stop, 0.01), timeout=10)

    asyncio.run(scenario())

    assert completed == 48
    assert peak["database"] <= 4
    # Archive writes still overlap beyond the database limit.
    assert peak["archive"] > 4


def test_spool_failure_keeps_database_slots_until_cancelled_renewals_finish(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spool = _Spool()
    lock = threading.Lock()
    renewals_started = threading.Event()
    release_renewals = threading.Event()
    fail_spool_read = threading.Event()
    queued_claim_started = threading.Event()
    active = 0
    peak = 0
    now = datetime.now(UTC)

    def claim_upload(
        _database: object, *, owner: str, **_kwargs: object
    ) -> UploadClaim | None:
        nonlocal peak
        with lock:
            peak = max(peak, active + 1)
        if owner == "queued":
            queued_claim_started.set()
            return None
        return UploadClaim("a" * 64, "one", 4, owner, owner, now, 1)

    def renew_upload(*_args: object, **_kwargs: object) -> None:
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
            if active == 4:
                renewals_started.set()
        try:
            assert release_renewals.wait(timeout=5)
        finally:
            with lock:
                active -= 1

    def verify(_digest: str, _size: int) -> bytes:
        assert fail_spool_read.wait(timeout=5)
        raise OSError(errno.EIO, "spool unavailable")

    spool.verify = verify  # type: ignore[method-assign]
    monkeypatch.setattr(uploader_module, "RENEW_INTERVAL", 0.01)
    monkeypatch.setattr(
        uploader_module.collector_uploads, "claim_upload", claim_upload
    )
    monkeypatch.setattr(
        uploader_module.collector_uploads, "renew_upload", renew_upload
    )

    class Archive:
        instance_config = None

        @staticmethod
        def check_marker_health() -> str:
            return "ready"

    uploader = _uploader(spool, _Store(spool), Archive())

    async def scenario() -> None:
        asyncio.get_running_loop().set_default_executor(
            ThreadPoolExecutor(max_workers=96)
        )
        uploads = [
            asyncio.create_task(uploader.upload_once(owner=str(index)))
            for index in range(4)
        ]
        queued = None
        try:
            assert await asyncio.to_thread(renewals_started.wait, 2)
            fail_spool_read.set()
            queued = asyncio.create_task(uploader.upload_once(owner="queued"))
            await asyncio.sleep(0.05)
            assert not queued_claim_started.is_set()
            assert all(not task.done() for task in uploads)
        finally:
            fail_spool_read.set()
            release_renewals.set()
            results = await asyncio.gather(*uploads, return_exceptions=True)
            if queued is not None:
                queued_result = await asyncio.gather(queued, return_exceptions=True)
        assert results == [True] * 4
        assert queued_result == [False]

    asyncio.run(scenario())

    assert uploader.outcomes["spool_io_failure"] == 4
    assert queued_claim_started.is_set()
    assert peak == 4


class _ReadyArchive:
    instance_config = None
    bucket = "evidence"

    @staticmethod
    def check_marker_health() -> str:
        return "ready"

    @staticmethod
    def write_immutable(
        _body: bytes, digest: str, *, generation: str | None = None
    ) -> str:
        return f"s3://evidence/sha256/{digest[:2]}/{digest}"


def _one_claim(monkeypatch: pytest.MonkeyPatch, claim: UploadClaim) -> list[str]:
    calls: list[str] = []
    claims = [claim]
    patches = {
        "release_expired_uploads": lambda *_args, **_kwargs: calls.append("release"),
        "claim_upload": lambda *_args, **_kwargs: (
            calls.append("claim") or (claims.pop() if claims else None)
        ),
        "renew_upload": lambda *_args, **_kwargs: calls.append("renew"),
        "complete_upload": lambda _database, _claim, *, archive_reference, **_kwargs: (
            calls.append(f"complete:{archive_reference}")
        ),
        "fail_upload": lambda _database, _claim, *, category, retryable, **_kwargs: (
            calls.append(f"fail:{category}:{retryable}")
        ),
    }
    for name, replacement in patches.items():
        monkeypatch.setattr(uploader_module.collector_uploads, name, replacement)
    return calls


def test_an_upload_makes_two_database_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    # Each upload used to make four: claiming, renewing before and after the
    # archive write, and completing. After the 8 October 2026 Reset each call
    # was slow and uploads fell to 145-300 a minute.
    spool = _Spool()
    spool.verify = lambda _digest, _size: b"body"  # type: ignore[attr-defined]
    digest = "a" * 64
    claim = UploadClaim(digest, "one", 4, "uploader", "token", datetime.now(UTC), 1)
    calls = _one_claim(monkeypatch, claim)
    uploader = _uploader(spool, _Store(spool), _ReadyArchive())

    assert asyncio.run(uploader.upload_once(owner="uploader")) is True
    assert asyncio.run(uploader.upload_once(owner="uploader")) is False

    reference = f"s3://evidence/sha256/aa/{digest}"
    # Expired leases are returned once each half lease, not per upload.
    assert calls == ["release", "claim", f"complete:{reference}", "claim"]


@pytest.mark.parametrize("generation", ["", "b" * 32])
def test_a_lost_saved_copy_already_archived_completes_without_writing(
    monkeypatch: pytest.MonkeyPatch, generation: str
) -> None:
    # A database restored to before this upload finished still lists it as
    # pending, though the bytes reached the archive and spool cleanup then
    # removed the saved copy.
    spool = _Spool()
    spool.verify = lambda _digest, _size: None  # type: ignore[attr-defined]
    digest = "a" * 64
    claim = UploadClaim(
        digest, "one", 4, "uploader", "token", datetime.now(UTC), 1, generation
    )
    calls = _one_claim(monkeypatch, claim)
    location = f"s3://evidence/sha256/aa/{digest}" + (
        f"/generation/{generation}" if generation else ""
    )
    reads: list[str] = []

    class Archive(_ReadyArchive):
        @staticmethod
        def read_verified(reference: str, expected_hash: str) -> object:
            reads.append(reference)
            assert expected_hash == digest
            return SimpleNamespace(body=b"body", reference=reference)

        @staticmethod
        def write_immutable(*_args: object, **_kwargs: object) -> str:
            raise AssertionError("the archive already holds these bytes")

    uploader = _uploader(spool, _Store(spool), Archive())

    assert asyncio.run(uploader.upload_once(owner="uploader")) is True
    assert reads == [location]
    assert calls[-1] == f"complete:{location}"
    assert uploader.outcomes == {"archived_copy_found": 1, "uploaded": 1}


@pytest.mark.parametrize(
    ("archive_error", "attempt", "unresolved_write", "outcome"),
    [
        # Attempt 62 comes after the 30 attempts following attempt 31's write.
        (
            ArchiveReadError("archive_missing", "no such object", retryable=True),
            62,
            None,
            "fail:spool_missing:False",
        ),
        # A first attempt that finds no copy is tried again, so bytes saved
        # again meanwhile are picked up.
        (
            ArchiveReadError("archive_missing", "no such object", retryable=True),
            1,
            None,
            "fail:archive_missing:True",
        ),
        # The write of attempt 31 timed out and may still land.
        (
            ArchiveReadError("archive_missing", "no such object", retryable=True),
            40,
            31,
            "fail:archive_missing:True",
        ),
        (
            ArchiveReadError("archive_unavailable", "provider error", retryable=True),
            62,
            None,
            "fail:archive_unavailable:True",
        ),
    ],
    ids=["never-archived", "first-miss", "write-may-yet-land", "archive-unavailable"],
)
def test_a_lost_saved_copy_fails_for_good_only_when_the_archive_lacks_it(
    monkeypatch: pytest.MonkeyPatch,
    archive_error: ArchiveReadError,
    attempt: int,
    unresolved_write: int | None,
    outcome: str,
) -> None:
    spool = _Spool()
    spool.verify = lambda _digest, _size: None  # type: ignore[attr-defined]
    claim = UploadClaim(
        "a" * 64,
        "one",
        4,
        "uploader",
        "token",
        datetime.now(UTC),
        attempt,
        unresolved_write=None if unresolved_write is None else WriteMayLand(unresolved_write),
    )
    calls = _one_claim(monkeypatch, claim)

    class Archive(_ReadyArchive):
        @staticmethod
        def read_verified(_reference: str, _expected_hash: str) -> object:
            raise archive_error

    uploader = _uploader(spool, _Store(spool), Archive())

    assert asyncio.run(uploader.upload_once(owner="uploader")) is True
    assert calls[-1] == outcome


@pytest.mark.parametrize("generation", ["", "b" * 32])
@pytest.mark.parametrize("saved", [False, True])
def test_an_attempt_that_writes_nothing_keeps_counting_from_the_last_write(
    monkeypatch: pytest.MonkeyPatch, generation: str, saved: bool
) -> None:
    # Attempt 31's write may still land. Attempt 40 finds no saved copy and no
    # archived one, and names attempt 31 so the wait still counts from it; an
    # attempt that writes again starts the count afresh.
    digest = "a" * 64
    spool = _Spool()
    spool.verify = lambda _digest, _size: (  # type: ignore[attr-defined]
        b"body" if saved else None
    )
    claim = UploadClaim(
        digest,
        "one",
        4,
        "uploader",
        "token",
        datetime.now(UTC),
        40,
        generation,
        unresolved_write=WriteMayLand(31),
    )
    _one_claim(monkeypatch, claim)
    failures: list[tuple[str, str]] = []
    monkeypatch.setattr(
        uploader_module.collector_uploads,
        "fail_upload",
        lambda _database, _claim, *, category, detail, **_kwargs: failures.append(
            (category, detail)
        ),
    )
    reads: list[str] = []

    class Archive(_ReadyArchive):
        @staticmethod
        def read_verified(reference: str, _expected_hash: str) -> object:
            reads.append(reference)
            raise ArchiveReadError("archive_missing", "no such object", retryable=True)

        @staticmethod
        def write_immutable(*_args: object, **_kwargs: object) -> str:
            raise ArchiveReadError(
                "archive_unavailable", "write timed out", retryable=True
            )

    uploader = _uploader(spool, _Store(spool), Archive())

    assert asyncio.run(uploader.upload_once(owner="uploader")) is True
    if saved:
        assert failures == [("archive_unavailable", "archive_unavailable: write timed out")]
        return
    location = f"s3://evidence/sha256/aa/{digest}" + (
        f"/generation/{generation}" if generation else ""
    )
    assert reads == [location]
    assert failures == [
        (
            "archive_missing",
            "write attempt 31 may yet land: archive_missing: no such object",
        )
    ]


def test_upload_step_times_and_counts_show_on_the_collector_metrics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spool = _Spool()
    spool.verify = lambda _digest, _size: b"body"  # type: ignore[attr-defined]
    _one_claim(
        monkeypatch,
        UploadClaim("a" * 64, "one", 4, "uploader", "token", datetime.now(UTC), 1),
    )

    class SlowArchive(_ReadyArchive):
        @staticmethod
        def write_immutable(
            _body: bytes, digest: str, *, generation: str | None = None
        ) -> str:
            time.sleep(0.05)
            return f"s3://evidence/sha256/{digest[:2]}/{digest}"

    uploader = _uploader(spool, _Store(spool), SlowArchive())
    assert asyncio.run(uploader.upload_once(owner="uploader")) is True
    spool_store = _Spool()
    collector = _collector(spool_store, _Store(spool_store), _Client(spool_store))
    process = UploaderProcess(SimpleNamespace())

    process._apply(json.dumps(uploader.snapshot()).encode(), collector)
    lines = process.metric_lines()

    assert 'clashlens_uploader_uploads_total{outcome="uploaded"} 1' in lines
    for step in ("claim", "spool_read", "archive_write", "complete", "total"):
        assert f'clashlens_uploader_step_seconds_count{{step="{step}"}} 1' in lines
    write = next(
        line
        for line in lines
        if line.startswith('clashlens_uploader_step_seconds_sum{step="archive_write"}')
    )
    assert float(write.split()[-1]) >= 0.05
    assert collector.archive_health == "ready"


def test_a_spool_read_failure_in_the_uploads_process_pauses_collection() -> None:
    spool = _Spool()
    collector = _collector(spool, _Store(spool), _Client(spool))
    collector_liveness.mark(collector, "regular")
    collector_liveness.mark(collector, "intents")
    collector_liveness.mark(collector, "uploads")
    report = {"archive_health": "ready", "spool_io_failed": True, "outcomes": {}}

    UploaderProcess(SimpleNamespace())._apply(json.dumps(report).encode(), collector)

    assert collector_liveness.livez(collector) == (
        503,
        "text/plain",
        b"spool_io_failure\n",
    )


def _report_then_exit(_arguments: object, sender: object) -> None:
    report = {"archive_health": "ready", "outcomes": {"uploaded": 1}, "stages": {}}
    sender.send_bytes(json.dumps(report).encode())  # type: ignore[attr-defined]


def _report_then_wait(arguments: SimpleNamespace, sender: object) -> None:
    Path(arguments.pid_file).write_text(str(os.getpid()))
    sender.send_bytes(b"{}")  # type: ignore[attr-defined]
    time.sleep(60)


def _never_report(_arguments: object, _sender: object) -> None:
    time.sleep(60)


async def _run_until(
    process: UploaderProcess, collector: object, done: object, timeout: float = 60
) -> None:
    stop = asyncio.Event()
    task = asyncio.create_task(process.run(collector, stop))
    try:
        async with asyncio.timeout(timeout):
            while not done():  # type: ignore[operator]
                await asyncio.sleep(0.05)
    finally:
        stop.set()
        await asyncio.wait_for(task, timeout=uploader_module.STOP_SECONDS + 10)


def test_an_uploads_process_that_exits_is_started_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(uploader_module, "run_process", _report_then_exit)
    monkeypatch.setattr(uploader_module, "RESTART_SECONDS", 0.01)
    spool = _Spool()
    collector = _collector(spool, _Store(spool), _Client(spool))
    process = UploaderProcess(SimpleNamespace())

    asyncio.run(_run_until(process, collector, lambda: process.restarts >= 2))

    assert 'clashlens_uploader_uploads_total{outcome="uploaded"} 1' in (
        process.metric_lines()
    )
    assert collector.archive_health == "ready"


def test_the_first_uploads_process_shares_the_collectors_program(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Only a copy of this process can run a function defined here. It waits for
    the collector, and one that ends is followed by a fresh process."""
    first = tmp_path / "first"

    def run(arguments: object, sender: object) -> None:
        first.write_text(str(os.getpid()))
        _report_then_exit(arguments, sender)

    monkeypatch.setattr(uploader_module, "run_process", run)
    monkeypatch.setattr(uploader_module, "RESTART_SECONDS", 0.01)
    monkeypatch.setattr(threading, "active_count", lambda: 1)
    spool = _Spool()
    collector = _collector(spool, _Store(spool), _Client(spool))
    process = UploaderProcess(SimpleNamespace())
    try:
        process.prepare_first()
        time.sleep(0.2)
        assert not first.exists()
        copy = process._first[2].pid
        monkeypatch.setattr(uploader_module, "run_process", _report_then_exit)
        asyncio.run(_run_until(process, collector, lambda: process.restarts >= 2))
    finally:
        gc.unfreeze()

    assert first.read_text() == str(copy)
    assert collector.archive_health == "ready"


def test_the_collector_starts_when_it_cannot_copy_itself(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def no_fork() -> int:
        raise BlockingIOError("no process to spare")

    monkeypatch.setattr(uploader_module, "run_process", _report_then_exit)
    monkeypatch.setattr(uploader_module, "RESTART_SECONDS", 0.01)
    monkeypatch.setattr(threading, "active_count", lambda: 1)
    spool = _Spool()
    collector = _collector(spool, _Store(spool), _Client(spool))
    process = UploaderProcess(SimpleNamespace())
    with monkeypatch.context() as patch:
        patch.setattr(os, "fork", no_fork)
        try:
            process.prepare_first()
        finally:
            gc.unfreeze()

    asyncio.run(_run_until(process, collector, lambda: process.restarts >= 1))

    assert collector.archive_health == "ready"


def test_a_copy_never_told_to_upload_ends_with_its_collector(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ran = tmp_path / "ran"
    monkeypatch.setattr(uploader_module, "run_process", lambda *_: ran.touch())
    monkeypatch.setattr(threading, "active_count", lambda: 1)
    process = UploaderProcess(SimpleNamespace())
    try:
        process.prepare_first()
        copy = process._first[2]
        process._tell.close()
        copy.join(10)
    finally:
        gc.unfreeze()

    assert copy.exitcode == 0
    assert not ran.exists()


def test_a_silent_uploads_process_is_stopped_and_started_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(uploader_module, "run_process", _never_report)
    monkeypatch.setattr(uploader_module, "SILENT_SECONDS", 0.5)
    monkeypatch.setattr(uploader_module, "RESTART_SECONDS", 0.01)
    spool = _Spool()
    collector = _collector(spool, _Store(spool), _Client(spool))
    process = UploaderProcess(SimpleNamespace())

    started = time.monotonic()
    asyncio.run(_run_until(process, collector, lambda: process.restarts >= 1))

    # Stopped at once, not after the 60 seconds the process would have slept.
    assert time.monotonic() - started < 30


def test_stopping_the_collector_stops_the_uploads_process(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(uploader_module, "run_process", _report_then_wait)
    pid_file = tmp_path / "uploader.pid"
    spool = _Spool()
    collector = _collector(spool, _Store(spool), _Client(spool))
    process = UploaderProcess(SimpleNamespace(pid_file=str(pid_file)))

    asyncio.run(
        _run_until(
            process,
            collector,
            lambda: pid_file.exists() and process._reported_at is not None,
        )
    )

    pid = int(pid_file.read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
    assert process.restarts == 0
    assert process.state is UploaderProcessState.STOPPED


class _UploadArchive(_FixtureS3Handler):
    """The test archive, also taking immutable writes."""

    def do_PUT(self) -> None:
        key = self.path.split("?", 1)[0].removeprefix("/evidence/")
        body = self.rfile.read(int(self.headers["Content-Length"]))
        stored = type(self).objects.setdefault(key, body)
        self.send_response(200 if stored is body else 412)
        self.send_header("Content-Length", "0")
        self.end_headers()


@contextmanager
def _saved_responses(
    database_url: str, tmp_path: Path, handler: type[_UploadArchive]
) -> Iterator[tuple[str, argparse.Namespace, list[str]]]:
    """Saved responses waiting for upload, and the collector's settings for an
    archive served by ``handler`` that holds the archive's marker."""
    import psycopg
    from domain_test_support import domain_database
    from spool_full_recovery_postgres_support import TAGS, _save

    from clashlens import cli
    from clashlens.collector_db import CollectorDatabase
    from clashlens.spool import Spool

    marker = b'{"instance":"fixture-instance"}'
    marker_hash = hashlib.sha256(marker).hexdigest()
    handler.objects = {"clashlens/archive-instance.json": marker}
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
    )
    thread.start()
    endpoint = f"127.0.0.1:{server.server_port}"
    root = tmp_path / "spool"
    try:
        with domain_database(database_url) as connection_info:
            with psycopg.connect(connection_info) as connection:
                connection.execute(
                    "INSERT INTO archive_instances (instance_id, endpoint, region,"
                    " bucket, marker_key, marker_hash, marker_payload_version)"
                    " VALUES ('fixture-instance', %s, 'us-east-1', 'evidence',"
                    " 'clashlens/archive-instance.json', %s, 'v1')",
                    (endpoint, marker_hash),
                )
            database = CollectorDatabase(connection_info)
            spool = Spool(root, max_body_bytes=64 << 10)
            digests = [_save(connection_info, database, spool, tag) for tag in TAGS]
            spool.close()
            database.close()
            # The collector's own parsed settings, as cli passes them.
            arguments = cli.build_parser().parse_args(
                [
                    "collector",
                    f"--database-url={connection_info}",
                    f"--archive-endpoint={endpoint}",
                    "--archive-insecure-test-only",
                    "--archive-access-key=test",
                    "--archive-secret-key=test",
                    f"--spool-root={root}",
                    "--archive-instance-id=fixture-instance",
                    "--archive-marker-key=clashlens/archive-instance.json",
                    f"--archive-marker-hash={marker_hash}",
                    "--archive-marker-payload-version=v1",
                    f"--archive-max-body-bytes={64 << 10}",
                ]
            )
            yield connection_info, arguments, digests
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()


def _uploads(connection_info: str) -> list[tuple[str, str, int, str | None]]:
    import psycopg

    with psycopg.connect(connection_info) as connection:
        return connection.execute(
            "SELECT response_hash, state, attempt_count, archive_reference"
            " FROM collector_response_uploads ORDER BY response_hash"
        ).fetchall()


def test_the_uploads_process_archives_saved_responses(
    database_url: str, tmp_path: Path
) -> None:
    handler = type("UploadArchive", (_UploadArchive,), {"get_count": 0})
    with _saved_responses(database_url, tmp_path, handler) as (
        connection_info,
        arguments,
        digests,
    ):
        process = UploaderProcess(arguments)
        spool_store = _Spool()
        collector = _collector(spool_store, _Store(spool_store), _Client(spool_store))

        def uploaded() -> bool:
            return process.report.get("outcomes", {}).get("uploaded") == len(digests)

        asyncio.run(_run_until(process, collector, uploaded))
        rows = _uploads(connection_info)

    locations = {digest: f"sha256/{digest[:2]}/{digest}" for digest in digests}
    assert rows == [
        (digest, "complete", 1, f"s3://evidence/{locations[digest]}")
        for digest in sorted(digests)
    ]
    assert {key for key in handler.objects if key.startswith("sha256/")} == set(
        locations.values()
    )
    assert collector.archive_health == "ready"
    assert process.restarts == 0
    lines = process.metric_lines()
    assert f'clashlens_uploader_uploads_total{{outcome="uploaded"}} {len(digests)}' in lines
    assert (
        f'clashlens_uploader_step_seconds_count{{step="archive_write"}} {len(digests)}'
        in lines
    )


class _MarkerOutage(_UploadArchive):
    """The test archive, answering 503 for its marker while ``down``."""

    down = True
    marker_gets = 0

    def do_GET(self) -> None:
        if self.path.split("?", 1)[0].endswith("/clashlens/archive-instance.json"):
            type(self).marker_gets += 1
            if type(self).down:
                self.send_response(503)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
        super().do_GET()


def test_uploads_wait_out_an_archive_outage_without_claiming_responses(
    database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # On 4-5 November 2026 the unavailable-archive count rose by 24,650 over
    # three short interruptions. One failed marker check was reused for five
    # minutes, and each of 16 uploaders kept claiming saved responses only to
    # fail them. Now no response is claimed while the marker cannot be
    # checked, one shared re-check runs every MARKER_RETRY_SECONDS, and
    # uploads resume once it passes.
    from clashlens import archive as archive_module
    from clashlens import cli
    from clashlens.collector_db import CollectorDatabase

    monkeypatch.setattr(archive_module, "MARKER_RETRY_SECONDS", 0.5)
    handler = type("MarkerOutage", (_MarkerOutage,), {"get_count": 0})
    outage_seconds = 3.0
    with _saved_responses(database_url, tmp_path, handler) as (
        connection_info,
        arguments,
        digests,
    ):
        database = CollectorDatabase(
            connection_info, max_size=uploader_module.DATABASE_CONNECTIONS
        )
        reader = cli.open_archive(
            arguments,
            pool_size=uploader_module.UPLOADS_AT_ONCE,
            validate_archive_instance=False,
        )
        uploader = Uploader(
            database=database,
            spool=reader.spool,
            archive=reader.archive,
            archive_instance_id="fixture-instance",
        )

        async def scenario() -> tuple[int, list[tuple[str, str, int, str | None]]]:
            stop = asyncio.Event()
            task = asyncio.create_task(uploader.run(stop))
            try:
                await asyncio.sleep(outage_seconds)
                during = (handler.marker_gets, await asyncio.to_thread(_uploads, connection_info))
                handler.down = False
                async with asyncio.timeout(30):
                    while uploader.outcomes.get("uploaded", 0) < len(digests):
                        await asyncio.sleep(0.05)
            finally:
                stop.set()
                await asyncio.wait_for(task, timeout=30)
            return during

        try:
            marker_gets, during = asyncio.run(scenario())
            after = _uploads(connection_info)
        finally:
            reader.spool.close()
            database.close()

    # Not one saved response was claimed or failed during the outage.
    assert [(row[1], row[2]) for row in during] == [("pending", 0)] * len(digests)
    # One shared re-check each half second, not one per uploader.
    assert 2 <= marker_gets <= outage_seconds / 0.5 + 2
    assert [(row[1], row[2]) for row in after] == [("complete", 1)] * len(digests)
    assert "archive_unavailable" not in uploader.outcomes
    failure = uploader.archive_failure
    assert failure is not None and isinstance(failure.pop("at"), int)
    assert failure == {
        "stage": "marker_request",
        "error_type": "InvalidResponseError",
        "status": 503,
        "category": "archive_unavailable",
    }
    assert uploader.archive_health == "ready"


@pytest.mark.parametrize("caller", ["collector", "uploader"])
@pytest.mark.parametrize("failures, locked", [(0, False), (2, False), (3, False), (1, True)])
def test_collection_and_upload_database_retries_are_bounded(
    monkeypatch: pytest.MonkeyPatch, caller: str, failures: int, locked: bool,
) -> None:
    calls = []
    error = psycopg.errors.LockNotAvailable if locked else psycopg.OperationalError

    def database_operation(*_args, **_kwargs):
        calls.append(1)
        if len(calls) <= failures:
            raise error("database unavailable")

    monkeypatch.setattr(async_runtime, "retry_delay", lambda _attempt: 0)
    spool = _Spool()
    store = _Store(spool)
    if caller == "collector":
        owner = _collector(spool, store, _Client(spool))
        operation = owner.database_call(database_operation)
    else:
        monkeypatch.setattr(uploader_module.collector_uploads, "release_expired_uploads", database_operation)
        monkeypatch.setattr(uploader_module.collector_uploads, "claim_upload", lambda *_args, **_kwargs: None)
        owner = _uploader(spool, store, SimpleNamespace(check_marker_health=lambda: "ready"))
        operation = owner.upload_once(owner="uploader")
    if locked or failures == 3:
        with pytest.raises(error):
            asyncio.run(operation)
    else:
        asyncio.run(operation)
    assert len(calls) == (1 if locked else min(failures + 1, 3))
    assert owner.outcomes.get("database_failure", 0) == (0 if locked else failures)
