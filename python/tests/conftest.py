from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import pytest
from alerts_support import runtime  # noqa: F401 - shared pytest fixture
from discord_bot_support import store  # noqa: F401 - shared pytest fixture
from ops_keep_running_support import stack  # noqa: F401 - shared pytest fixture

FIXTURE = Path(__file__).parents[1] / "testdata" / "legend_i_profile_v1.json"


def pytest_collection_modifyitems(config, items) -> None:
    """Keep only one of N equal groups of tests: CLASHLENS_TEST_GROUP=3/16.

    A file stays together unless ci_test_durations.json times one of its
    tests on its own. The longest go first, each to the group with the least
    work so far, and a file it does not list still runs once.
    """
    group = os.environ.get("CLASHLENS_TEST_GROUP")
    if group is None:
        return
    wanted = re.fullmatch(r"([1-9]\d*)/([1-9]\d*)", group)
    if wanted is None or int(wanted[1]) > int(wanted[2]):
        raise pytest.UsageError("CLASHLENS_TEST_GROUP must be one of N groups, such as 3/16")

    durations = json.loads(
        Path(__file__).with_name("ci_test_durations.json").read_text(encoding="utf-8")
    )

    def unit(item) -> str:
        test = item.nodeid.removeprefix("tests/")
        return test if test in durations else item.path.name

    totals = [0.0] * int(wanted[2])
    assigned = {}
    for name in sorted({unit(item) for item in items},
                       key=lambda name: (-durations.get(name, 1.0), name)):
        assigned[name] = totals.index(min(totals))
        totals[assigned[name]] += durations.get(name, 1.0)
    mine = int(wanted[1]) - 1
    config.hook.pytest_deselected(
        items=[item for item in items if assigned[unit(item)] != mine])
    items[:] = [item for item in items if assigned[unit(item)] == mine]


class _FixtureS3Handler(BaseHTTPRequestHandler):
    objects: ClassVar[dict[str, bytes]] = {}
    get_count = 0
    put_count = 0

    def log_message(self, format: str, *args: object) -> None:
        del format, args

    def do_GET(self) -> None:
        if self.path.split("?", 1)[0].rstrip("/") == "/evidence":
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        key = self.path.split("?", 1)[0].removeprefix("/evidence/")
        body = type(self).objects.get(key)
        if body is None:
            self.send_response(404)
            self.end_headers()
            return
        type(self).get_count += 1
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Amz-Meta-Sha256", hashlib.sha256(body).hexdigest())
        self.end_headers()
        self.wfile.write(body)

    def do_HEAD(self) -> None:
        if self.path.split("?", 1)[0].rstrip("/") == "/evidence":
            self.send_response(200)
            self.end_headers()
            return
        key = self.path.split("?", 1)[0].removeprefix("/evidence/")
        body = type(self).objects.get(key)
        if body is None and key:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        if body is not None:
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Amz-Meta-Sha256", hashlib.sha256(body).hexdigest())
        self.end_headers()


    def do_PUT(self) -> None:
        key = self.path.split("?", 1)[0].removeprefix("/evidence/")
        if key in self.objects:
            self.send_response(412)
            self.end_headers()
            return
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        type(self).put_count += 1
        self.objects[key] = body
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()


@pytest.fixture()
def archive_server():
    body = FIXTURE.read_bytes()
    digest = hashlib.sha256(body).hexdigest()
    key = f"sha256/{digest[:2]}/{digest}"
    handler = type(
        "FixtureS3Handler",
        (_FixtureS3Handler,),
        {"objects": {key: body}, "get_count": 0, "put_count": 0},
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    # A short poll interval lets shutdown() return in milliseconds instead of
    # the 0.5-second default; requests still go through this real server.
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
    )
    thread.start()
    try:
        yield f"127.0.0.1:{server.server_port}", f"s3://evidence/{key}", digest, handler
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()


@pytest.fixture(autouse=True)
def worker_progress_file(tmp_path, monkeypatch) -> None:
    # One test's worker run must not make another's health check skip its
    # database checks.
    from clashlens import worker_liveness

    monkeypatch.setattr(
        worker_liveness, "PROGRESS_FILE", str(tmp_path / "worker-progress")
    )


@pytest.fixture(scope="session")
def database_url() -> str:
    value = os.environ.get("CLASHLENS_TEST_DATABASE_URL")
    if not value:
        pytest.skip("set CLASHLENS_TEST_DATABASE_URL for PostgreSQL integration tests")
    return value


@pytest.fixture
def worker_maintenance_services(monkeypatch):
    """Isolate queue/lifecycle unit tests from independent database maintenance."""
    from types import SimpleNamespace

    from clashlens import worker

    permit = SimpleNamespace(acquire=lambda: True, close=lambda: None)
    monkeypatch.setattr(worker, "MaintenancePermit", lambda _conninfo: permit)
    for target, name in (
        (worker.boundary_publication, "reevaluate_boundary_publications"),
        (worker.league_decider, "decide_until"),
        (worker.late_battle_sweep.LateBattleSweep, "run_when_due"),
        (worker.queue_refresh.DailyRecheck, "run_when_due"),
        (worker.army_rank_bands, "refresh_rank_band_totals"),
        (worker.army_types, "refresh_army_types"),
        (worker.projected_place, "refresh_remaining_changes"),
        (worker.rank_history, "refresh"),
        (worker.rank_predictor, "refresh_accuracy"),
        (worker.analytics, "refresh_live_attack_tallies"),
        (worker.live_board, "refresh_live_unplayed"),
    ):
        monkeypatch.setattr(target, name, lambda *_args, **_kwargs: None)


@pytest.fixture
def site(database_url: str):
    from crews_postgres_support import Site
    from domain_test_support import domain_database

    with domain_database(database_url) as connection_info:
        built = Site(connection_info)
        try:
            yield built
        finally:
            built.close()


@pytest.fixture
def fixed_clock(request, monkeypatch):
    import sys
    from datetime import UTC, datetime

    from clock_test_support import TestClock

    # The date has ordinary Legend days on both sides, outside a Season edge.
    hour, minute = map(int, os.environ.get("CLASHLENS_TEST_CLOCK", "12:00").split(":"))
    clock = TestClock(datetime(2026, 10, 14, hour, minute, tzinfo=UTC))
    modules = [
        module for name, module in list(sys.modules.items())
        if (name.startswith("clashlens.") or name.endswith("_support")
            or module is request.module)
        and getattr(module, "datetime", None) is datetime
    ]
    clock.patch(monkeypatch, *modules)
    return clock
