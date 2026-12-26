"""The worker's health check fails for a stuck worker, never a slow database.

On 7 Oct 2026 the check waited on the spool lock while the collector held it,
and Podman killed a working worker four times in 17 minutes.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from argparse import Namespace
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest

from clashlens import cli, worker_liveness
from clashlens.spool import Spool
from clashlens.worker import (
    ObservationProcessor,
    ProcessResult,
    process_until_stopped,
    run_processes,
)


class _SlowDatabase:
    """A database too slow to answer inside Podman's 20-second limit."""

    def __init__(self, _url: str) -> None:
        raise AssertionError("a running worker's health check opened the database")


class _ReadyDatabase:
    def __init__(self, _url: str) -> None:
        pass

    def is_ready(self, *, expected_contract_version: int) -> bool:
        return expected_contract_version == 5

    def close(self) -> None:
        pass


def _arguments(tmp_path, *, spool_root) -> Namespace:
    return Namespace(
        database_url="postgresql://stub",
        database_url_file="",
        expected_contract_version=5,
        spool_root=str(spool_root),
    )


def _ready(arguments, capsys) -> tuple[int, dict]:
    exit_code = cli._run_ready(arguments)
    return exit_code, json.loads(capsys.readouterr().out)


def test_running_worker_stays_healthy_while_the_lock_is_held_and_the_database_slow(
    tmp_path, monkeypatch, capsys
) -> None:
    root = tmp_path / "spool"
    collector = Spool(root, max_body_bytes=1024)
    worker_liveness.ProgressMark()()
    monkeypatch.setattr(cli, "Database", _SlowDatabase)
    holding, release = threading.Event(), threading.Event()

    def hold_lock() -> None:
        with collector._capacity_lock():
            holding.set()
            assert release.wait(timeout=10)

    with ThreadPoolExecutor(max_workers=2) as executor:
        holder = executor.submit(hold_lock)
        try:
            assert holding.wait(timeout=2)
            started = time.monotonic()
            exit_code, payload = _ready(_arguments(tmp_path, spool_root=root), capsys)
            assert time.monotonic() - started < 2
        finally:
            release.set()
        holder.result(timeout=2)
    assert exit_code == 0
    assert payload["status"] == "ready"


def test_worker_without_progress_for_20_minutes_fails_its_health_check(
    tmp_path, monkeypatch, capsys
) -> None:
    root = tmp_path / "spool"
    Spool(root, max_body_bytes=1024)
    progress = Path(worker_liveness.PROGRESS_FILE)
    progress.touch()
    monkeypatch.setattr(cli, "Database", _SlowDatabase)
    arguments = _arguments(tmp_path, spool_root=root)

    nineteen_minutes_ago = time.time() - 19 * 60
    os.utime(progress, (nineteen_minutes_ago, nineteen_minutes_ago))
    assert _ready(arguments, capsys)[0] == 0

    twenty_minutes_ago = time.time() - 20 * 60
    os.utime(progress, (twenty_minutes_ago, twenty_minutes_ago))
    exit_code, payload = _ready(arguments, capsys)
    assert exit_code == 1
    assert payload["reason"] == "worker_stuck"


def _command(tmp_path, progress: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    Spool(tmp_path / "spool", max_body_bytes=1024)
    return subprocess.run(
        [sys.executable, "-c", """
import runpy, sys
from clashlens import worker_liveness
worker_liveness.PROGRESS_FILE = sys.argv.pop(1)
try:
    runpy.run_module("clashlens.cli", run_name="__main__")
finally:
    if "clashlens.worker" in sys.modules or "psycopg" in sys.modules:
        print("loaded worker services", file=sys.stderr)
""", str(progress), *arguments],
        env={"CLASHLENS_SPOOL_ROOT": str(tmp_path / "spool"),
             "PYTHONPATH": str(Path(cli.__file__).parents[1])},
        capture_output=True, text=True, timeout=60, check=False,
    )


PODMAN_CHECK = ("ready", "--expected-contract-version", str(cli.CONTRACT_VERSION))


@pytest.mark.parametrize(("minutes_ago", "exit_code"), [(1, 0), (21, 1)])
def test_a_running_workers_check_answers_without_loading_the_program(
    tmp_path, minutes_ago: int, exit_code: int
) -> None:
    """Podman's half-minute check must spot a single stalled lane without starting services."""
    progress = tmp_path / "progress"
    now = time.time()
    progress.write_text(json.dumps({
        "lane-1": [now - 60 * minutes_ago, worker_liveness.STUCK_SECONDS],
        "lane-2": [now, worker_liveness.STUCK_SECONDS],
    }))
    check = _command(tmp_path, progress, *PODMAN_CHECK)
    assert (check.returncode, check.stderr) == (exit_code, "")
    payload = json.loads(check.stdout)
    assert payload["status"] == ("not_ready" if exit_code else "ready")
    assert payload.get("stuck_thread") == ("lane-1" if exit_code else None)


def test_the_shortcut_preserves_argument_and_progress_errors(tmp_path) -> None:
    """The service shortcut must not turn an invalid command into a healthy reply."""
    progress = tmp_path / "progress"
    progress.write_text(json.dumps({"lane-1": [time.time(), worker_liveness.STUCK_SECONDS]}))
    for arguments, exit_code in (
        (("ready", "--expected-contract-version", "five"), 2),
        (("ready", "--spool", "/missing"), 2),
        (("ready", "--spool-root", "/missing"), 1),
    ):
        check = _command(tmp_path, progress, *arguments)
        assert check.returncode == exit_code
    unreadable = tmp_path / "unreadable"
    unreadable.symlink_to(unreadable)
    check = _command(tmp_path, unreadable, *PODMAN_CHECK)
    assert check.returncode == 1
    assert "OSError" in check.stderr and str(unreadable) not in check.stderr


def test_starting_worker_proves_its_dependencies_without_the_spool_lock(
    tmp_path, monkeypatch, capsys
) -> None:
    root = tmp_path / "spool"
    collector = Spool(root, max_body_bytes=1024)
    opened = []

    class Archive:
        def check_ready(self) -> bool:
            raise AssertionError("the remote archive is not the worker's readiness")

        def check_marker_health(self) -> str:
            return "ready"

    def open_archive(arguments, **_kwargs):
        opened.append(arguments.spool_root)
        return Archive()

    monkeypatch.setattr(cli, "Database", _ReadyDatabase)
    monkeypatch.setattr(cli, "open_archive", open_archive)
    holding, release = threading.Event(), threading.Event()

    def hold_lock() -> None:
        with collector._capacity_lock():
            holding.set()
            assert release.wait(timeout=10)

    with ThreadPoolExecutor(max_workers=2) as executor:
        holder = executor.submit(hold_lock)
        try:
            assert holding.wait(timeout=2)
            exit_code, payload = _ready(_arguments(tmp_path, spool_root=root), capsys)
        finally:
            release.set()
        holder.result(timeout=2)
    assert (exit_code, payload["status"]) == (0, "ready")
    assert opened == [""]


def test_starting_worker_fails_when_saved_responses_cannot_be_read(
    tmp_path, monkeypatch, capsys
) -> None:
    monkeypatch.setattr(cli, "Database", _ReadyDatabase)
    exit_code, payload = _ready(
        _arguments(tmp_path, spool_root=tmp_path / "missing"), capsys
    )
    assert exit_code == 1
    assert payload["spool"]["ready"] is False


def _mark_as(progress: worker_liveness.ProgressMark, thread_name: str) -> None:
    thread = threading.Thread(target=progress, name=thread_name)
    thread.start()
    thread.join()


def test_one_stuck_lane_fails_the_check_while_the_other_lanes_keep_working(
    tmp_path, monkeypatch, capsys
) -> None:
    # Until 8 Oct 2026 the check read one file that any lane touched, so 11
    # working lanes hid a 12th that had stopped.
    root = tmp_path / "spool"
    Spool(root, max_body_bytes=1024)
    monkeypatch.setattr(cli, "Database", _SlowDatabase)
    monkeypatch.setattr(worker_liveness, "PROGRESS_FILE", str(tmp_path / "progress"))
    monkeypatch.setattr(worker_liveness, "MARK_INTERVAL_SECONDS", 0.0)
    now = [time.time()]
    monkeypatch.setattr(
        worker_liveness,
        "time",
        SimpleNamespace(time=lambda: now[0], monotonic=time.monotonic),
    )
    builds = "clashlens-worker-lane-9"
    progress = worker_liveness.ProgressMark(long_running=[builds])
    arguments = _arguments(tmp_path, spool_root=root)

    # Lane 3 and the build lane last came round 21 minutes ago; the rest now.
    now[0] -= 21 * 60
    _mark_as(progress, "clashlens-worker-lane-3")
    _mark_as(progress, builds)
    now[0] += 21 * 60
    for lane in (1, 2, 4):
        _mark_as(progress, f"clashlens-worker-lane-{lane}")
    exit_code, payload = _ready(arguments, capsys)
    assert (exit_code, payload["reason"]) == (1, "worker_stuck")
    assert payload["stuck_thread"] == "clashlens-worker-lane-3"

    # A build may run longer, but not past an hour.
    _mark_as(progress, "clashlens-worker-lane-3")
    assert _ready(arguments, capsys)[0] == 0
    now[0] += 39 * 60
    for lane in (1, 2, 3, 4):
        _mark_as(progress, f"clashlens-worker-lane-{lane}")
    exit_code, payload = _ready(arguments, capsys)
    assert (exit_code, payload.get("stuck_thread")) == (1, builds)


def test_a_lone_thread_running_a_long_build_keeps_its_hour(
    tmp_path, monkeypatch, capsys
) -> None:
    # With one worker thread, nothing else writes the progress file while it
    # runs a build, so the file's own age must not overrule the thread's hour.
    root = tmp_path / "spool"
    Spool(root, max_body_bytes=1024)
    monkeypatch.setattr(cli, "Database", _SlowDatabase)
    progress_file = tmp_path / "progress"
    monkeypatch.setattr(worker_liveness, "PROGRESS_FILE", str(progress_file))
    monkeypatch.setattr(worker_liveness, "MARK_INTERVAL_SECONDS", 0.0)
    now = [time.time()]
    monkeypatch.setattr(
        worker_liveness,
        "time",
        SimpleNamespace(time=lambda: now[0], monotonic=time.monotonic),
    )
    progress = worker_liveness.ProgressMark(long_running=["MainThread"])
    arguments = _arguments(tmp_path, spool_root=root)

    _mark_as(progress, "MainThread")
    now[0] += 25 * 60
    os.utime(progress_file, (now[0] - 25 * 60, now[0] - 25 * 60))
    exit_code, payload = _ready(arguments, capsys)
    assert (exit_code, payload["reason"]) == (0, "worker_progressing")

    now[0] += 36 * 60
    exit_code, payload = _ready(arguments, capsys)
    assert (exit_code, payload.get("stuck_thread")) == (1, "MainThread")


def test_lanes_and_the_timer_each_report_their_own_progress() -> None:
    stop = Event()
    lanes_stuck = Event()
    marks = []
    maintenance_ticks = []
    jobs_started = threading.Semaphore(0)

    class Processor:
        def process_once(self, **_kwargs):
            if lanes_stuck.is_set():
                jobs_started.release()
                stop.wait(timeout=10)  # A job that never finishes.
            # Otherwise the queue is empty.

    worker = threading.Thread(
        target=process_until_stopped,
        args=(Processor(),),
        kwargs={
            "concurrency": 2,
            "owner": "test-worker",
            "lease_seconds": 30,
            "stop_requested": stop,
            "idle_seconds": 0.01,
            "claims_ready": lambda: True,
            "maintain": lambda _turns: maintenance_ticks.append(1),
            "on_result": lambda _result: None,
            "progress": lambda: marks.append(threading.current_thread().name),
        },
        daemon=True,
    )
    worker.start()
    lanes = {"clashlens-worker-lane-1", "clashlens-worker-lane-2"}
    try:
        deadline = time.monotonic() + 2
        while len(marks) < 20 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert lanes <= set(marks), "idle lanes must keep reporting progress"
        lanes_stuck.set()
        assert jobs_started.acquire(timeout=2) and jobs_started.acquire(timeout=2)
        stuck_marks, stuck_ticks = len(marks), len(maintenance_ticks)
        time.sleep(0.2)
        assert len(maintenance_ticks) > stuck_ticks
        # Only the timer still reports; the stuck lanes do not.
        assert set(marks[stuck_marks:]) == {"clashlens-worker-maintenance"}
    finally:
        stop.set()
        worker.join(timeout=5)


def test_one_lane_reports_progress_before_every_job_in_a_batch() -> None:
    # One lane runs batches of up to 100 jobs; at 20 s a job one batch outlasts
    # the 20 minutes after which the health check calls the worker stuck.
    events = []

    class Processor(ObservationProcessor):
        def __init__(self) -> None:
            pass

        def process_once(self, **_kwargs):
            events.append("job")
            return ProcessResult(len(events), "processed")

    Processor().process_until_idle(
        owner="test-worker", max_jobs=3, progress=lambda: events.append("progress")
    )
    assert events == ["progress", "job"] * 3


def test_one_stuck_worker_process_fails_the_health_check_while_another_works(
    tmp_path, monkeypatch, capsys
) -> None:
    root = tmp_path / "spool"
    Spool(root, max_body_bytes=1024)
    monkeypatch.setattr(cli, "Database", _SlowDatabase)
    worker_liveness.ProgressMark(worker_liveness.progress_file(1))()
    stuck = Path(worker_liveness.progress_file(2))
    stuck.touch()
    twenty_minutes_ago = time.time() - 20 * 60
    os.utime(stuck, (twenty_minutes_ago, twenty_minutes_ago))
    exit_code, payload = _ready(_arguments(tmp_path, spool_root=root), capsys)
    assert exit_code == 1
    assert payload["reason"] == "worker_stuck"


def test_a_worker_process_stuck_before_its_first_job_still_fails_the_health_check(
    tmp_path, monkeypatch, capsys
) -> None:
    root = tmp_path / "spool"
    Spool(root, max_body_bytes=1024)
    monkeypatch.setattr(cli, "Database", _SlowDatabase)
    # Neither process ever reaches a job, so neither touches its own file.
    assert run_processes([[sys.executable, "-c", "pass"]] * 2, Event()) == 1
    capsys.readouterr()
    worker_liveness.ProgressMark(worker_liveness.progress_file(1))()
    stuck = Path(worker_liveness.progress_file(2))
    twenty_minutes_ago = time.time() - 20 * 60
    os.utime(stuck, (twenty_minutes_ago, twenty_minutes_ago))
    exit_code, payload = _ready(_arguments(tmp_path, spool_root=root), capsys)
    assert exit_code == 1
    assert payload["reason"] == "worker_stuck"


def test_progress_is_written_only_into_a_folder_no_one_else_can_open(
    tmp_path, monkeypatch
) -> None:
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o777)
    monkeypatch.setattr(worker_liveness, "PROGRESS_FILE", str(shared / "progress"))
    worker_liveness.ProgressMark()()
    assert list(shared.iterdir()) == []

    private = tmp_path / "private" / "progress"
    monkeypatch.setattr(worker_liveness, "PROGRESS_FILE", str(private))
    worker_liveness.touch_progress_file(1)
    worker_liveness.ProgressMark()()
    assert private.parent.stat().st_mode & 0o777 == 0o700
    assert sorted(path.name for path in private.parent.iterdir()) == ["progress", "progress-1"]
    assert "MainThread" in json.loads(private.read_text())
