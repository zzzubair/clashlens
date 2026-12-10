from __future__ import annotations

import asyncio
import bisect
import gzip
import json
import socket
import threading
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from time import monotonic, sleep
from typing import ClassVar

import pytest

from clashlens import collector_http
from clashlens.collector_http import (
    ApiKey,
    KeyPool,
    OfficialApiClient,
    ProviderFailure,
)


def _most_starts_within(starts: list[float], seconds: float) -> int:
    ordered = sorted(starts)
    return max(
        bisect.bisect_left(ordered, at + seconds) - index
        for index, at in enumerate(ordered)
    )


@pytest.mark.parametrize("rate", [0, 30, 31])
def test_key_pool_rejects_rates_outside_one_to_twenty_nine(rate: int) -> None:
    with pytest.raises(ValueError, match="between 1 and 29"):
        KeyPool(
            [ApiKey("normal-1", "fixture")],
            starts_per_second=rate,
            concurrency_per_key=1,
        )


def test_regular_keys_limit_starts_and_concurrency_per_key() -> None:
    pool = KeyPool(
        [ApiKey("regular-1", "one"), ApiKey("regular-2", "two")],
        starts_per_second=20,
        concurrency_per_key=2,
    )
    starts: dict[str, list[float]] = defaultdict(list)
    active: dict[str, int] = defaultdict(int)
    maximum: dict[str, int] = defaultdict(int)

    async def request(key: ApiKey, start_request) -> None:
        await start_request()
        starts[key.label].append(monotonic())
        active[key.label] += 1
        maximum[key.label] = max(maximum[key.label], active[key.label])
        await asyncio.sleep(0.08)
        active[key.label] -= 1

    async def run_requests() -> None:
        await asyncio.gather(*(pool.run(request) for _ in range(48)))

    asyncio.run(run_requests())

    assert {label: len(times) for label, times in starts.items()} == {
        "regular-1": 24,
        "regular-2": 24,
    }
    assert maximum == {"regular-1": 2, "regular-2": 2}
    for key_starts in starts.values():
        assert _most_starts_within(key_starts, 0.985) <= 20


def test_late_wakeups_keep_a_key_at_its_rate_and_no_second_over_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Production woke each paced start ~20 ms late, and each start restarted
    # its gap from then: keys set to 28 requests a second made 18.
    clock = [1000.0]
    starts: list[float] = []

    async def late_sleep(delay: float) -> None:
        # The 100th wait also stalls 0.6 s, so later starts must catch up.
        clock[0] += delay + (0.6 if len(starts) == 100 else 0.02)

    monkeypatch.setattr(collector_http, "monotonic", lambda: clock[0])
    monkeypatch.setattr(collector_http.asyncio, "sleep", late_sleep)
    limiter = collector_http._StartLimiter(28)

    async def start(count: int) -> None:
        for _ in range(count):
            await limiter.wait()
            limiter.started()
            starts.append(clock[0])

    asyncio.run(start(280))
    assert starts[-1] - starts[0] < 10.5
    assert _most_starts_within(starts, 1.0) <= 28
    # After a key idles, its next starts are paced again, not caught up.
    clock[0] += 5.0
    asyncio.run(start(2))
    assert starts[-1] - starts[-2] >= 1 / 28


def test_shared_permit_is_taken_before_each_interactive_start() -> None:
    events: list[str] = []

    async def permit() -> None:
        events.append("permit")

    pool = KeyPool(
        [ApiKey("interactive-1", "one")],
        starts_per_second=25,
        concurrency_per_key=1,
        before_start=permit,
    )

    async def request(_key: ApiKey, start_request) -> None:
        await start_request()
        events.append("request")

    asyncio.run(pool.run(request))

    assert events == ["permit", "request"]


def test_paused_key_is_skipped_while_another_key_is_ready() -> None:
    pool = KeyPool(
        [ApiKey("regular-1", "one"), ApiKey("regular-2", "two")],
        starts_per_second=25,
        concurrency_per_key=1,
    )
    pool.pause("regular-1", 60)
    used: list[str] = []

    async def request(key: ApiKey, start_request) -> None:
        await start_request()
        used.append(key.label)

    asyncio.run(pool.run(request))

    assert used == ["regular-2"]


@pytest.mark.parametrize("state_change", ["quarantine", "pause"])
def test_key_state_is_rechecked_after_waiting_to_start(state_change: str) -> None:
    pool = KeyPool(
        [ApiKey("regular-1", "one")],
        starts_per_second=25,
        concurrency_per_key=2,
    )
    starts: list[float] = []

    async def request(_key: ApiKey, start_request) -> None:
        await start_request()
        starts.append(monotonic())

    async def run() -> float:
        await pool.run(request)
        started = monotonic()
        waiting = asyncio.create_task(pool.run(request))
        await asyncio.sleep(0.005)
        if state_change == "quarantine":
            pool.quarantine("regular-1")
            with pytest.raises(ProviderFailure, match="no_healthy_api_key"):
                await waiting
        else:
            pool.pause("regular-1", 1)
            await waiting
        return monotonic() - started

    elapsed = asyncio.run(run())

    if state_change == "quarantine":
        assert len(starts) == 1
    else:
        assert len(starts) == 2
        assert elapsed >= 0.9


class _TimedNetworkClient(OfficialApiClient):
    """The real client with only its network call replaced by a timed wait."""

    def _request(self, url, key_value, deadline, loop, start_request):
        if not deadline.begin():
            raise ProviderFailure("timeout", retryable=True)
        # The slow request runs well past the 0.15 second limit and, like a real
        # one, keeps its key's slot until the network call actually ends.
        sleep({"%23SLOW": 0.4, "%23BRIEF": 0.05}.get(url.rsplit("/", 1)[1], 0.001))
        return 200, b"{}", {}


@pytest.mark.parametrize(
    ("other_key", "expected"),
    [
        ("free", (200, "regular-2")),
        ("frees_soon", (200, "regular-2")),
        ("slow", ("timeout", "unassigned")),
    ],
)
def test_waiting_request_takes_whichever_key_is_free(
    other_key: str, expected: tuple[object, str]
) -> None:
    client = _TimedNetworkClient(
        "https://example.invalid", max_connections=4, total_timeout_seconds=0.15
    )
    pool = KeyPool(
        [ApiKey("regular-1", "one"), ApiKey("regular-2", "two")],
        starts_per_second=25,
        concurrency_per_key=1,
    )

    async def fetch(tag: str) -> tuple[object, str]:
        try:
            response = await client.fetch_player(pool, tag, "profile")
        except ProviderFailure as error:
            return error.category, error.key_label or "unassigned"
        return response.http_status, response.key_label

    async def run() -> tuple[tuple[object, str], tuple[object, str]]:
        holding = [asyncio.create_task(fetch("#SLOW"))]
        await asyncio.sleep(0.005)
        if other_key == "free":
            assert await fetch("#FAST") == (200, "regular-2")
        else:
            tag = "#BRIEF" if other_key == "frees_soon" else "#SLOW"
            holding.append(asyncio.create_task(fetch(tag)))
            await asyncio.sleep(0.005)
        queued = await fetch("#FAST")
        await asyncio.gather(*holding)
        await asyncio.sleep(0.3)
        return queued, await fetch("#AFTER")

    queued, after = asyncio.run(run())

    # Old code tied the queued request to busy regular-1 and it expired unsent.
    assert queued == expected
    # Every slot, including a timed-out waiter's, came back for later work.
    assert after[0] == 200


def test_waiting_request_takes_a_key_when_its_pause_ends() -> None:
    pool = KeyPool(
        [ApiKey("regular-1", "one"), ApiKey("regular-2", "two")],
        starts_per_second=25,
        concurrency_per_key=1,
    )
    used: list[str] = []

    async def run() -> float:
        release = asyncio.Event()

        async def hold(_key: ApiKey, start_request) -> None:
            await start_request()
            await release.wait()

        async def request(key: ApiKey, start_request) -> None:
            await start_request()
            used.append(key.label)

        holding = asyncio.create_task(pool.run(hold))
        await asyncio.sleep(0)
        pool.pause("regular-2", 1)
        started = monotonic()
        await asyncio.wait_for(pool.run(request), timeout=3)
        elapsed = monotonic() - started
        release.set()
        await holding
        return elapsed

    elapsed = asyncio.run(run())

    # Old code queued it behind busy regular-1, which never freed in time.
    assert used == ["regular-2"]
    assert 0.9 <= elapsed < 2


def test_queued_request_waits_for_the_first_key_to_leave_its_pause() -> None:
    pool = KeyPool(
        [ApiKey("regular-1", "one"), ApiKey("regular-2", "two")],
        starts_per_second=25,
        concurrency_per_key=1,
    )
    used: list[str] = []

    async def run() -> float:
        releases = {"regular-1": asyncio.Event(), "regular-2": asyncio.Event()}

        async def hold(key: ApiKey, start_request) -> None:
            await start_request()
            await releases[key.label].wait()

        async def request(key: ApiKey, start_request) -> None:
            await start_request()
            used.append(key.label)

        holding = [asyncio.create_task(pool.run(hold)) for _ in range(2)]
        await asyncio.sleep(0.01)
        queued = asyncio.create_task(pool.run(request))
        await asyncio.sleep(0)
        pool.pause("regular-1", 1)
        pool.pause("regular-2", 60)
        started = monotonic()
        releases["regular-2"].set()
        await holding[1]
        releases["regular-1"].set()
        await holding[0]
        await asyncio.wait_for(queued, timeout=5)
        return monotonic() - started

    elapsed = asyncio.run(run())

    # Old code handed the queued request to regular-2 the moment it freed,
    # leaving it asleep for 60 seconds while regular-1 recovered after one.
    assert used == ["regular-1"]
    assert 0.9 <= elapsed < 2


class _OfficialHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    authorization = ""
    accept_encoding = ""
    paths_started: ClassVar[dict[str, list[float]]] = defaultdict(list)
    cancel_calls = 0
    cancel_started = threading.Event()
    state_lock = threading.Lock()

    def log_message(self, _format: str, *_args: object) -> None:
        return

    def do_GET(self) -> None:
        type(self).authorization = self.headers.get("Authorization", "")
        type(self).accept_encoding = self.headers.get("Accept-Encoding", "")
        with type(self).state_lock:
            type(self).paths_started[self.path].append(monotonic())
        if self.path.endswith("%23SLOWHEADERS"):
            try:
                self.connection.sendall(b"HTTP/1.1 200 OK\r\nX-Slow: ")
                for _ in range(10):
                    self.connection.sendall(b"x")
                    sleep(0.06)
            except OSError:
                pass
            return
        if self.path.endswith("%23SLOWBODY"):
            self.send_response(200)
            self.send_header("Content-Length", "10")
            self.end_headers()
            try:
                for _ in range(10):
                    self.wfile.write(b"x")
                    self.wfile.flush()
                    sleep(0.06)
            except OSError:
                pass
            return
        if self.path.endswith("%23REDIRECTONE"):
            sleep(0.18)
            self.send_response(302)
            self.send_header("Location", "/v1/players/%23REDIRECTTWO")
            self.send_header("Content-Length", "5")
            self.end_headers()
            return
        if self.path.endswith("%23REDIRECTTWO"):
            sleep(0.18)
            body = b"redirected"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.endswith("%23REDIRECT"):
            self.send_response(302)
            self.send_header("Location", "/v1/players/%23SMALL")
            self.send_header("Content-Length", "5")
            self.end_headers()
            return
        if self.path.endswith("%23SMALL"):
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")
            return
        if self.path.endswith("%23CHUNKED"):
            self.send_response(200)
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            self.wfile.write(b"b\r\nxxxxxxxxxxx\r\n0\r\n\r\n")
            return
        if self.path.endswith("%23COMPRESSED"):
            body = gzip.compress(b'{"tag":"#COMPRESSED"}', mtime=0)
            self.send_response(200)
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.endswith("%23GZIPMULTI"):
            body = gzip.compress(b'{"tag":', mtime=0) + gzip.compress(
                b'"#GZIPMULTI"}', mtime=0
            )
            self.send_response(200)
            self.send_header("Content-Encoding", "GZIP")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.endswith("%23GZIPBOMB"):
            body = gzip.compress(b"a" * 1024, mtime=0)
            self.send_response(200)
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.endswith("%23GZIPCORRUPT"):
            body = gzip.compress(b'{"tag":"#GZIPCORRUPT"}', mtime=0)[:-4]
            self.send_response(200)
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.endswith("%23GZIPTRAILING"):
            body = gzip.compress(b'{"tag":"#OK"}', mtime=0) + b"trailing"
            self.send_response(200)
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.endswith("%23UNREQUESTED"):
            body = b"raw-unrequested-bytes"
            self.send_response(200)
            self.send_header("Content-Encoding", "br")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.endswith("%23CANCEL"):
            with type(self).state_lock:
                type(self).cancel_calls += 1
                call_number = type(self).cancel_calls
            if call_number == 1:
                type(self).cancel_started.set()
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"x")
                self.wfile.flush()
                sleep(0.6)
                try:
                    self.wfile.write(b"y")
                except OSError:
                    pass
                return
        body = (
            b"x" * 11
            if self.path.endswith("/battlelog")
            else json.dumps({"tag": "#2PP"}).encode()
        )
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("ETag", '"fixture"')
        self.send_header("Last-Modified", "Sat, 13 Sep 2026 00:00:00 GMT")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture()
def official_server():
    _OfficialHandler.paths_started = defaultdict(list)
    _OfficialHandler.cancel_calls = 0
    _OfficialHandler.cancel_started = threading.Event()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _OfficialHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def test_official_client_returns_exact_bytes_and_safe_request_proof(
    official_server: str,
) -> None:
    client = OfficialApiClient(
        official_server,
        allow_insecure_test_origin=True,
        max_body_bytes=1024,
    )
    pool = KeyPool(
        [ApiKey("regular-1", "secret")],
        starts_per_second=25,
        concurrency_per_key=1,
    )

    response = asyncio.run(client.fetch_player(pool, "#2PP", "profile"))

    assert response.body == b'{"tag": "#2PP"}'
    assert response.http_status == 200
    assert response.key_label == "regular-1"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["content-type"] == "application/json"
    assert response.headers["etag"] == '"fixture"'
    assert response.headers["last-modified"] == "Sat, 13 Sep 2026 00:00:00 GMT"
    assert set(response.headers) <= {
        "cache-control",
        "content-type",
        "date",
        "etag",
        "last-modified",
        "retry-after",
    }
    assert _OfficialHandler.authorization == "Bearer secret"


def test_official_client_rejects_a_response_over_the_raw_response_limit(
    official_server: str,
) -> None:
    client = OfficialApiClient(
        official_server, allow_insecure_test_origin=True, max_body_bytes=10
    )
    pool = KeyPool(
        [ApiKey("regular-1", "secret")],
        starts_per_second=25,
        concurrency_per_key=1,
    )

    with pytest.raises(ProviderFailure, match="response_too_large"):
        asyncio.run(client.fetch_player(pool, "#2PP", "battle_log"))


@pytest.mark.parametrize("tag", ["#SLOWHEADERS", "#SLOWBODY"])
def test_official_client_enforces_total_deadline_while_bytes_keep_arriving(
    official_server: str, tag: str
) -> None:
    client = OfficialApiClient(
        official_server,
        allow_insecure_test_origin=True,
        connection_timeout_seconds=0.2,
        response_timeout_seconds=0.12,
        total_timeout_seconds=0.25,
    )
    pool = KeyPool(
        [ApiKey("regular-1", "secret")],
        starts_per_second=25,
        concurrency_per_key=1,
    )

    started = monotonic()
    with pytest.raises(ProviderFailure, match="timeout") as raised:
        asyncio.run(client.fetch_player(pool, tag, "profile"))

    assert raised.value.retryable is True
    assert monotonic() - started < 0.6


def test_redirects_share_one_total_deadline(official_server: str) -> None:
    client = OfficialApiClient(
        official_server,
        allow_insecure_test_origin=True,
        connection_timeout_seconds=0.25,
        response_timeout_seconds=0.25,
        total_timeout_seconds=0.3,
    )
    pool = KeyPool(
        [ApiKey("regular-1", "secret")],
        starts_per_second=25,
        concurrency_per_key=1,
    )

    with pytest.raises(ProviderFailure, match="timeout"):
        asyncio.run(client.fetch_player(pool, "#REDIRECTONE", "profile"))

    assert "/v1/players/%23REDIRECTTWO" in _OfficialHandler.paths_started


def test_redirect_hop_uses_another_rate_and_shared_permit(
    official_server: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = 100.0
    permit_times: list[float] = []
    real_sleep = asyncio.sleep

    async def advance_clock(delay: float) -> None:
        nonlocal clock
        clock += delay
        await real_sleep(0)

    # Server arrival times also include thread scheduling and transport delays.
    # Control the limiter's clock so each hop must spend its own rate interval.
    monkeypatch.setattr("clashlens.collector_http.monotonic", lambda: clock)
    monkeypatch.setattr("clashlens.collector_http.asyncio.sleep", advance_clock)

    async def permit() -> None:
        permit_times.append(clock)

    client = OfficialApiClient(
        official_server,
        allow_insecure_test_origin=True,
        max_connections=1,
    )
    pool = KeyPool(
        [ApiKey("interactive-1", "secret")],
        starts_per_second=25,
        concurrency_per_key=1,
        before_start=permit,
    )

    response = asyncio.run(client.fetch_player(pool, "#REDIRECT", "profile"))

    assert response.body == b"ok"
    assert len(permit_times) == 2
    assert permit_times[1] - permit_times[0] == pytest.approx(1 / 25)


def test_unread_responses_do_not_poison_or_drain_single_connection_pool(
    official_server: str,
) -> None:
    client = OfficialApiClient(
        official_server,
        allow_insecure_test_origin=True,
        max_body_bytes=10,
        max_connections=1,
    )
    pool = KeyPool(
        [ApiKey("regular-1", "secret")],
        starts_per_second=25,
        concurrency_per_key=1,
    )

    with pytest.raises(ProviderFailure, match="response_too_large"):
        asyncio.run(client.fetch_player(pool, "#2PP", "battle_log"))
    with pytest.raises(ProviderFailure, match="response_too_large"):
        asyncio.run(client.fetch_player(pool, "#CHUNKED", "profile"))
    redirected = asyncio.run(client.fetch_player(pool, "#REDIRECT", "profile"))
    following = asyncio.run(client.fetch_player(pool, "#SMALL", "profile"))

    assert redirected.body == b"ok"
    assert following.body == b"ok"


def test_official_client_requests_and_decodes_gzip_responses(
    official_server: str,
) -> None:
    client = OfficialApiClient(official_server, allow_insecure_test_origin=True)
    pool = KeyPool(
        [ApiKey("regular-1", "secret")],
        starts_per_second=25,
        concurrency_per_key=1,
    )

    compressed = asyncio.run(client.fetch_player(pool, "#COMPRESSED", "profile"))
    assert _OfficialHandler.accept_encoding == "gzip"
    assert compressed.body == b'{"tag":"#COMPRESSED"}'
    assert "content-encoding" not in compressed.headers

    multi = asyncio.run(client.fetch_player(pool, "#GZIPMULTI", "profile"))
    assert multi.body == b'{"tag":"#GZIPMULTI"}'

    plain = asyncio.run(client.fetch_player(pool, "#2PP", "profile"))
    assert plain.body == b'{"tag": "#2PP"}'

    unrequested = asyncio.run(client.fetch_player(pool, "#UNREQUESTED", "profile"))
    assert unrequested.body == b"raw-unrequested-bytes"


def test_official_client_rejects_gzip_bomb_and_corrupt_gzip(
    official_server: str,
) -> None:
    client = OfficialApiClient(
        official_server,
        allow_insecure_test_origin=True,
        max_body_bytes=64,
        max_connections=1,
    )
    pool = KeyPool(
        [ApiKey("regular-1", "secret")],
        starts_per_second=25,
        concurrency_per_key=1,
    )

    with pytest.raises(ProviderFailure, match="response_too_large") as bomb:
        asyncio.run(client.fetch_player(pool, "#GZIPBOMB", "profile"))
    assert bomb.value.retryable is False

    for tag in ("#GZIPCORRUPT", "#GZIPTRAILING"):
        with pytest.raises(
            ProviderFailure, match="invalid_provider_response"
        ) as corrupt:
            asyncio.run(client.fetch_player(pool, tag, "profile"))
        assert corrupt.value.retryable is False

    following = asyncio.run(client.fetch_player(pool, "#SMALL", "profile"))
    assert following.body == b"ok"


def test_cancellation_keeps_key_permit_until_blocking_request_ends(
    official_server: str,
) -> None:
    client = OfficialApiClient(
        official_server,
        allow_insecure_test_origin=True,
        response_timeout_seconds=1,
        total_timeout_seconds=0.25,
    )
    pool = KeyPool(
        [ApiKey("regular-1", "secret")],
        starts_per_second=25,
        concurrency_per_key=1,
    )
    original_request = client._request
    request_unwinding = threading.Event()
    allow_request_end = threading.Event()
    request_ended_at: list[float] = []

    def tracked_request(*args: object):
        try:
            return original_request(*args)
        finally:
            request_unwinding.set()
            allow_request_end.wait(1)
            request_ended_at.append(monotonic())

    client._request = tracked_request

    async def run() -> None:
        first = asyncio.create_task(client.fetch_player(pool, "#CANCEL", "profile"))
        await asyncio.to_thread(_OfficialHandler.cancel_started.wait, 1)
        first.cancel()
        await asyncio.to_thread(request_unwinding.wait, 1)
        first.cancel()
        second = asyncio.create_task(client.fetch_player(pool, "#CANCEL", "profile"))
        await asyncio.sleep(0.05)
        assert len(_OfficialHandler.paths_started["/v1/players/%23CANCEL"]) == 1
        allow_request_end.set()
        with pytest.raises(asyncio.CancelledError):
            await first
        response = await second
        assert response.body == b'{"tag": "#2PP"}'

    asyncio.run(run())

    starts = _OfficialHandler.paths_started["/v1/players/%23CANCEL"]
    assert len(starts) == 2
    assert starts[1] >= request_ended_at[0]


def test_actual_network_starts_stay_limited_when_default_executor_is_busy(
    official_server: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = 1000.0
    starts: list[float] = []
    monkeypatch.setattr(collector_http, "monotonic", lambda: clock)
    client = OfficialApiClient(
        official_server,
        allow_insecure_test_origin=True,
        max_connections=3,
    )
    pool = KeyPool(
        [ApiKey("regular-1", "secret")],
        starts_per_second=2,
        concurrency_per_key=3,
    )
    blocker_release = threading.Event()

    async def run() -> None:
        loop = asyncio.get_running_loop()
        loop.set_default_executor(ThreadPoolExecutor(max_workers=3))
        blockers_started: asyncio.Queue[None] = asyncio.Queue()
        requests_started: asyncio.Queue[None] = asyncio.Queue()

        original_request = collector_http._DeadlineHTTPConnection.request

        def tracked_request(connection, *args, **kwargs):
            starts.append(clock)
            loop.call_soon_threadsafe(requests_started.put_nowait, None)
            return original_request(connection, *args, **kwargs)

        async def advance_clock(delay: float) -> None:
            nonlocal clock
            # Do not advance past a permitted request still waiting for its
            # network thread. Runner delays must not change its recorded time.
            await requests_started.get()
            clock += delay

        monkeypatch.setattr(
            collector_http._DeadlineHTTPConnection, "request", tracked_request
        )
        monkeypatch.setattr(collector_http.asyncio, "sleep", advance_clock)

        def block_executor() -> None:
            loop.call_soon_threadsafe(blockers_started.put_nowait, None)
            blocker_release.wait()

        blockers = [
            loop.run_in_executor(None, block_executor) for _ in range(3)
        ]
        try:
            # The timeout only bounds a broken test; it does not measure pacing.
            async with asyncio.timeout(30):
                for _ in blockers:
                    await blockers_started.get()
                responses = await asyncio.gather(
                    *(client.fetch_player(pool, "#SMALL", "profile") for _ in range(3))
                )
            assert [response.body for response in responses] == [b"ok"] * 3
            assert all(not blocker.done() for blocker in blockers)
        finally:
            blocker_release.set()
            await asyncio.gather(*blockers)

    asyncio.run(run())

    assert len(_OfficialHandler.paths_started["/v1/players/%23SMALL"]) == 3
    assert starts == [1000.0, 1000.5, 1001.0]
    assert _most_starts_within(starts, 1.0) <= 2


def test_shared_permits_are_serialized_next_to_actual_network_starts(
    official_server: str,
) -> None:
    permit_times: list[float] = []

    async def permit() -> None:
        permit_times.append(monotonic())

    client = OfficialApiClient(
        official_server,
        allow_insecure_test_origin=True,
        max_connections=3,
    )
    pool = KeyPool(
        [ApiKey("interactive-1", "secret")],
        starts_per_second=2,
        concurrency_per_key=3,
        before_start=permit,
    )

    async def run() -> None:
        responses = await asyncio.gather(
            *(client.fetch_player(pool, "#SMALL", "profile") for _ in range(3))
        )
        assert [response.body for response in responses] == [b"ok"] * 3

    asyncio.run(run())

    starts = _OfficialHandler.paths_started["/v1/players/%23SMALL"]
    assert len(permit_times) == len(starts) == 3
    assert _most_starts_within(permit_times, 0.985) <= 2
    assert all(0 <= start - permit < 0.025 for permit, start in zip(permit_times, starts))


def test_dns_past_deadline_cannot_start_network_and_keeps_capacity(
    official_server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    origin = official_server.replace("127.0.0.1", "localhost")
    client = OfficialApiClient(
        origin,
        allow_insecure_test_origin=True,
        total_timeout_seconds=0.1,
        max_connections=1,
    )
    pool = KeyPool(
        [ApiKey("regular-1", "secret")],
        starts_per_second=25,
        concurrency_per_key=1,
    )
    resolver_started = threading.Event()
    release_resolver = threading.Event()
    original_getaddrinfo = socket.getaddrinfo
    first_resolution = True

    def blocked_getaddrinfo(*args: object, **kwargs: object):
        nonlocal first_resolution
        if first_resolution:
            first_resolution = False
            resolver_started.set()
            release_resolver.wait(1)
        return original_getaddrinfo(*args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", blocked_getaddrinfo)

    async def run() -> float:
        started = monotonic()
        first = asyncio.create_task(client.fetch_player(pool, "#SMALL", "profile"))
        while not resolver_started.is_set():
            await asyncio.sleep(0.001)
        with pytest.raises(ProviderFailure, match="timeout"):
            await first
        elapsed = monotonic() - started
        second = asyncio.create_task(client.fetch_player(pool, "#SMALL", "profile"))
        await asyncio.sleep(0.05)
        assert not second.done()
        assert "/v1/players/%23SMALL" not in _OfficialHandler.paths_started
        release_resolver.set()
        response = await second
        assert response.body == b"ok"
        return elapsed

    elapsed = asyncio.run(run())

    assert elapsed < 0.3
    assert len(_OfficialHandler.paths_started["/v1/players/%23SMALL"]) == 1


def test_key_conditions_pause_recover_and_quarantine_wins(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [1000.0]
    monkeypatch.setattr(collector_http, "monotonic", lambda: clock[0])
    pool = KeyPool(
        [ApiKey("regular-1", "one"), ApiKey("regular-2", "two")],
        starts_per_second=25,
        concurrency_per_key=3,
    )
    assert pool.free_ready_slots() == 6
    pool.pause("regular-1", 0.2)  # a pause lasts at least one second
    pool.pause("regular-1", 0.5)  # a shorter later 429 never shortens it
    assert pool.health() == {"configured": 2, "healthy": 2, "paused": 1}
    assert pool.free_ready_slots() == 3
    clock[0] += 1
    assert pool.health()["paused"] == 0
    assert pool.free_ready_slots() == 6
    pool.pause("regular-2", 30)
    pool.quarantine("regular-2")
    # A quarantined key is not counted as paused, but its metric still shows it.
    assert pool.health() == {"configured": 2, "healthy": 1, "paused": 0}
    assert pool.key_health() == [
        ("regular-1", True, False, 0),
        ("regular-2", False, True, 0),
    ]
    clock[0] += 60
    assert pool.free_ready_slots() == 3
    pool.quarantine("regular-1")
    with pytest.raises(ProviderFailure, match="no_healthy_api_key"):
        asyncio.run(pool.run(lambda _key, _start: asyncio.sleep(0)))


def test_key_slot_is_released_once_or_drains_until_the_network_call_ends() -> None:
    pool = KeyPool([ApiKey("regular-1", "one")], starts_per_second=25, concurrency_per_key=2)

    async def run() -> None:
        async def fails(_key: ApiKey, start_request) -> None:
            await start_request()
            raise ProviderFailure("network_failure", retryable=True)

        with pytest.raises(ProviderFailure):
            await pool.run(fails)
        assert pool.free_ready_slots() == 2

        network_call_ended = asyncio.get_running_loop().create_future()

        async def times_out(_key: ApiKey, start_request) -> None:
            await start_request()
            raise collector_http._DetachedTimeout(network_call_ended)

        with pytest.raises(ProviderFailure, match="timeout"):
            await pool.run(times_out)
        # The caller has its timeout, but the slot is still draining.
        assert pool.free_ready_slots() == 1
        network_call_ended.set_result(None)
        await asyncio.sleep(0)
        assert pool.free_ready_slots() == 2

        hold = asyncio.Event()

        async def holds(_key: ApiKey, start_request) -> None:
            await start_request()
            await hold.wait()

        holding = [asyncio.create_task(pool.run(holds)) for _ in range(2)]
        await asyncio.sleep(0.01)
        queued = asyncio.create_task(pool.run(holds))
        await asyncio.sleep(0.01)
        # A request cancelled while queued never held a slot.
        queued.cancel()
        await asyncio.gather(queued, return_exceptions=True)
        assert pool.free_ready_slots() == 0
        hold.set()
        await asyncio.gather(*holding)
        assert pool.free_ready_slots() == 2

    asyncio.run(run())


def test_timed_out_request_keeps_its_slots_until_the_blocking_call_ends() -> None:
    client = _TimedNetworkClient(
        "https://example.invalid", max_connections=1, total_timeout_seconds=0.15
    )
    pool = KeyPool([ApiKey("regular-1", "one")], starts_per_second=25, concurrency_per_key=1)

    async def run() -> None:
        started = monotonic()
        with pytest.raises(ProviderFailure, match="timeout"):
            await client.fetch_player(pool, "#SLOW", "profile")
        assert monotonic() - started < 0.3
        assert pool.free_ready_slots() == 0
        assert client.metric_lines()[0].endswith(" 1")
        while pool.free_ready_slots() == 0:
            await asyncio.sleep(0.01)
        assert monotonic() - started >= 0.35
        assert client.metric_lines()[0].endswith(" 0")

    asyncio.run(run())


def _deadline(seconds: float = 30.0):
    loop = asyncio.new_event_loop()
    signalled = loop.create_future()
    return loop, signalled, collector_http._RequestDeadline(seconds, loop, signalled)


def test_deadline_phases_from_waiting_to_finished_or_abandoned() -> None:
    loop, signalled, deadline = _deadline()
    try:
        assert not deadline.started and not deadline.expired
        assert deadline.begin()
        assert deadline.started
        deadline.complete()
        # A request that already finished cannot time out afterwards.
        deadline.expire()
        loop.run_until_complete(asyncio.sleep(0))
        assert not deadline.expired and not signalled.done()
        assert not deadline.cancel_before_start()
    finally:
        loop.close()

    loop, signalled, deadline = _deadline()
    try:
        # A cancellation before the network thread begins abandons it.
        assert deadline.cancel_before_start()
        assert deadline.expired
        assert not deadline.begin() and not deadline.started
    finally:
        loop.close()

    loop, signalled, deadline = _deadline()
    try:
        # The budget running out before the thread begins tells the caller.
        deadline.expire()
        loop.run_until_complete(asyncio.wait_for(signalled, 1))
        assert deadline.expired and not deadline.started
        assert not deadline.begin()
    finally:
        loop.close()

    loop, _signalled, deadline = _deadline()
    try:
        deadline.finish()
        assert deadline.expired and not deadline.begin()
    finally:
        loop.close()


def test_deadline_interrupts_a_running_request_and_refuses_new_sockets() -> None:
    loop, signalled, deadline = _deadline()
    first, peer = socket.socketpair()
    late, late_peer = socket.socketpair()
    try:
        assert deadline.begin()
        deadline.register(first)
        deadline.expire()
        loop.run_until_complete(asyncio.wait_for(signalled, 1))
        assert deadline.started and deadline.expired
        assert first.fileno() == -1
        # The caller is told to keep its slots draining, not to cancel.
        assert not deadline.cancel_before_start()
        deadline.register(late)
        assert late.fileno() == -1
        with pytest.raises(ProviderFailure, match="timeout"):
            deadline.guard_connected_socket(late)
        deadline.finish()
        assert deadline.started and deadline.expired
    finally:
        for item in (first, peer, late, late_peer):
            item.close()
        loop.close()

    loop, signalled, deadline = _deadline(0.01)
    try:
        assert deadline.begin()
        sleep(0.02)
        # Answering after the budget is a timeout even with the bytes in hand.
        with pytest.raises(ProviderFailure, match="timeout"):
            deadline.complete()
        assert deadline.started and deadline.expired
        loop.run_until_complete(asyncio.sleep(0))
        assert not signalled.done()
    finally:
        loop.close()
