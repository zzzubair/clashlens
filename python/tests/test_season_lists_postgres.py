"""The game's final list fills player history but must not decide Day 28.

The development game serves extracts of the 23 February, 10 August and
5 October 2026 official lists. Ranks and trophies are as published. Tags
are local aliases, and October is split to exercise the next-page cursor.
"""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import runpy
import threading
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import partial
from http.server import ThreadingHTTPServer
from pathlib import Path

import psycopg
import pytest
from domain_test_support import _as_role, as_api_role, domain_database
from fastapi.testclient import TestClient
from private_api_support import NOW_SECONDS, TS_CURRENT, signed_headers
from reset_scenarios_postgres_support import (
    PREVIOUS_SEASON,
    SEASON,
    _ranked,
    _story,
    day,
)
from reset_settlement_collection_postgres_support import _collector

from clashlens import api_db, api_leaderboard, season_lists
from clashlens.api import create_app
from clashlens.api_db import ApiDatabase
from clashlens.api_players import get_player_season_summary
from clashlens.clashking import ClashKingClient, get_past_seasons
from clashlens.collector_db import CollectorDatabase
from clashlens.collector_http import ApiKey, KeyPool

GAME = runpy.run_path(str(Path(__file__).parents[2] / "development/fixtures.py"))["ClashHandler"]
OCTOBER = "v2-2026-09-28T05:00:00Z"
FEBRUARY = datetime(2026, 2, 23, 5, tzinfo=UTC)
AUGUST = datetime(2026, 8, 10, 5, tzinfo=UTC)
SWITCH = "CLASHLENS_SEASON_LISTS_ENABLED"


@contextmanager
def _reader(info, tmp_path):
    game = type("Seasons", (GAME,), {"season_lists": deepcopy(GAME.season_lists)})
    with ThreadingHTTPServer(("127.0.0.1", 0), game) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        database = CollectorDatabase(_as_role(info, "clashlens_collector"))
        try:
            reader = _collector(f"http://127.0.0.1:{server.server_port}", database, tmp_path)
            yield reader, game.season_lists
        finally:
            database.close()
            server.shutdown()
            thread.join()


def test_off_sends_nothing_and_restart_only_retries_unpublished_seasons(
    database_url, tmp_path, monkeypatch
):
    class October(datetime):
        @classmethod
        def now(cls, tz):
            return SEASON.astimezone(tz)

    class StopAtNextPoll(asyncio.Event):
        async def wait(self):
            self.set()
            return True

    monkeypatch.setattr(season_lists, "datetime", October)
    monkeypatch.setattr(season_lists, "FIRST_END", AUGUST)
    with (
        domain_database(database_url) as info,
        _reader(info, tmp_path) as (reader, _),
        asyncio.Runner() as loop,
    ):
        requests = []
        fetch = reader.client.fetch_season_list

        async def record(pool, label, after):
            requests.append((label, after))
            return await fetch(pool, label, after)

        monkeypatch.setattr(reader.client, "fetch_season_list", record)
        monkeypatch.delenv(SWITCH, raising=False)
        loop.run(season_lists.run(reader, StopAtNextPoll()))
        assert requests == []
        monkeypatch.setenv(SWITCH, "true")
        loop.run(season_lists.run(reader, StopAtNextPoll()))
        assert season_lists.missing(reader.database, SEASON) == [PREVIOUS_SEASON]
        requests.clear()
        loop.run(season_lists.run(reader, StopAtNextPoll()))
        assert requests == [("v2-2026-08-31T05:00:00Z", None)]


def test_late_list_waits_for_every_page_then_keeps_the_exact_answers(
    database_url, tmp_path, monkeypatch
):
    with domain_database(database_url) as info, _reader(info, tmp_path) as (reader, answers):
        ends = season_lists.missing(reader.database, datetime(2026, 11, 30, 5, tzinfo=UTC))
        assert len(ends) == 15 and ends[-1] == datetime(2025, 11, 3, 5, tzinfo=UTC)
        monkeypatch.setattr(season_lists, "FIRST_END", SEASON)
        pages = answers.pop(OCTOBER)
        fetch = reader.client.fetch_season_list
        observed = SEASON + timedelta(minutes=3, seconds=2)

        async def timed_fetch(*args):
            response = await fetch(*args)
            return replace(response, request_started_at=observed - timedelta(seconds=1),
                           response_completed_at=observed)

        monkeypatch.setattr(reader.client, "fetch_season_list", timed_fetch)

        async def publish():
            retries = {}
            minute = timedelta(minutes=1)
            assert await season_lists.pull_due(reader, SEASON - minute, retries) == SEASON
            assert await season_lists.pull_due(reader, SEASON, retries) == SEASON + minute
            answers[OCTOBER] = {"": pages[""]}
            assert await season_lists.pull_due(reader, SEASON + minute, retries) == SEASON + 2 * minute
            with psycopg.connect(info) as connection:
                assert connection.execute("SELECT count(*) FROM season_list_pages").fetchone() == (0,)
                assert connection.execute("SELECT count(*) FROM season_list_finishes").fetchone() == (0,)
            answers[OCTOBER] = pages
            await season_lists.pull_due(reader, SEASON + 3 * minute, retries)
            assert not retries
            assert season_lists.missing(reader.database, SEASON) == []

        asyncio.run(publish())
        with psycopg.connect(info) as connection:
            proof = connection.execute(
                "SELECT requested_after, body_sha256, body_gzip FROM season_list_pages ORDER BY page_number"
            ).fetchall()
            assert len(proof) == 2
            for (after, digest, body), (cursor, page) in zip(proof, pages.items(), strict=True):
                expected = json.dumps(page, separators=(",", ":")).encode()
                assert after == (cursor or None)
                assert gzip.decompress(body) == expected
                assert digest == hashlib.sha256(expected).digest()
            assert connection.execute(
                "SELECT first_seen_delay, list_count, list_only, sweep_count FROM season_list_comparisons"
            ).fetchall() == [(timedelta(seconds=182), 4, 4, 0)]
            assert connection.execute("SELECT count(*) FROM players").fetchone() == (0,)


@pytest.mark.parametrize("denial", [401, 403])
def test_list_denial_suspends_only_lists_not_the_regular_sweep(
    database_url, tmp_path, monkeypatch, denial
):
    requests = []
    normal = GAME.do_GET

    def deny_list(handler):
        if handler.path.startswith("/v1/leagues/29000022/seasons/"):
            requests.append(handler.path)
            handler.send_json(denial, {"reason": "accessDenied"})
        else:
            normal(handler)

    monkeypatch.setattr(GAME, "do_GET", deny_list)
    monkeypatch.setattr(GAME, "tag_indexes", {"#2PP": 0})
    monkeypatch.setattr(season_lists, "FIRST_END", AUGUST)
    with domain_database(database_url) as info, _reader(info, tmp_path) as (reader, _):
        async def sweep():
            wake = await season_lists.pull_due(reader, SEASON, {})
            assert len(requests) == 1
            assert wake > SEASON + timedelta(minutes=1)
            response = await reader.client.fetch_player(reader.regular_keys, "#2PP", "league_history")
            assert response.http_status == 200
            assert "items" in json.loads(response.body)

        asyncio.run(sweep())


@pytest.mark.parametrize("catalogue", [True, False], ids=["catalogue", "page"])
def test_one_rate_limit_stops_lists_but_leaves_a_key_for_the_sweep(
    database_url, tmp_path, monkeypatch, catalogue
):
    refused = []
    normal = GAME.do_GET
    base = "/v1/leagues/29000022/seasons"

    def limited(handler):
        if handler.path == base and catalogue or handler.path.startswith(base + "/"):
            refused.append(handler.path)
            handler.send_response(429)
            handler.send_header("Retry-After", "120")
            handler.send_header("Content-Length", "0")
            handler.end_headers()
        else:
            normal(handler)

    monkeypatch.setattr(GAME, "do_GET", limited)
    monkeypatch.setattr(GAME, "tag_indexes", {"#2PP": 0})
    monkeypatch.setattr(season_lists, "FIRST_END", AUGUST)
    with domain_database(database_url) as info, _reader(info, tmp_path) as (reader, _):
        reader.regular_keys = KeyPool(
            [ApiKey("regular-1", "fixture-1"), ApiKey("regular-2", "fixture-2")],
            starts_per_second=25, concurrency_per_key=1,
        )

        async def sweep():
            before = datetime.now(UTC)
            async with asyncio.timeout(5):
                wake = await season_lists.pull_due(reader, SEASON, {})
                assert len(refused) == 1
                assert wake >= before + timedelta(seconds=120)
                assert reader.regular_keys.health()["paused"] == 1
                response = await reader.client.fetch_player(reader.regular_keys, "#2PP", "league_history")
                assert response.http_status == 200

        asyncio.run(sweep())


@pytest.mark.parametrize("failure", ["timeout", "malformed"])
def test_unreadable_catalogue_still_polls_the_newest_finished_season(
    database_url, tmp_path, monkeypatch, failure
):
    monkeypatch.setattr(season_lists, "FIRST_END", SEASON)
    with domain_database(database_url) as info, _reader(info, tmp_path) as (reader, _):
        catalogue = reader.client.fetch_season_catalogue

        async def unreadable(pool):
            if failure == "timeout":
                raise TimeoutError
            return replace(await catalogue(pool), body=b'{"items":[')

        monkeypatch.setattr(reader.client, "fetch_season_catalogue", unreadable)
        asyncio.run(season_lists.pull_due(reader, SEASON, {}))
        with psycopg.connect(info) as connection:
            assert connection.execute(
                "SELECT season_end, list_count FROM season_list_comparisons"
            ).fetchall() == [(SEASON, 4)]


@pytest.mark.parametrize("limit", ["MAX_PAGES", "MAX_LIST_BYTES"])
def test_excess_pages_or_bytes_leave_no_partial_result_and_do_not_block_august(
    database_url, tmp_path, monkeypatch, limit
):
    monkeypatch.setattr(season_lists, "FIRST_END", AUGUST)
    with domain_database(database_url) as info, _reader(info, tmp_path) as (reader, answers):
        first = answers[OCTOBER][""]
        size = len(json.dumps(first, separators=(",", ":")).encode())
        monkeypatch.setattr(season_lists, limit, 1 if limit == "MAX_PAGES" else size)
        asyncio.run(season_lists.pull_due(reader, SEASON, {}))
        with psycopg.connect(info) as connection:
            assert connection.execute(
                "SELECT season_end FROM season_list_pages"
            ).fetchall() == [(AUGUST,)]
            assert connection.execute(
                "SELECT season_end, count(*) FROM season_list_finishes GROUP BY season_end"
            ).fetchall() == [(AUGUST, 2)]


def test_large_plain_and_gzip_pages_preserve_exact_bytes_and_report_gaps(
    database_url, tmp_path, monkeypatch
):
    """Use the measured April page size with the anonymous saved October extract."""
    requests = []
    send = GAME.send_json
    raw = []

    def serve(handler, status, payload):
        requests.append(handler.headers.get("Accept-Encoding"))
        if not handler.path.startswith("/v1/leagues/29000022/seasons/"):
            return send(handler, status, payload)
        body = json.dumps(payload, separators=(",", ":")).encode().ljust(19_648_821)
        handler.send_response(status)
        if raw:
            body = gzip.compress(body, 1, mtime=123)
            handler.send_header("Content-Encoding", "gzip")
        raw.append(body)
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)
        return None

    monkeypatch.setattr(GAME, "send_json", serve)
    with domain_database(database_url) as info, _reader(info, tmp_path) as (reader, answers):
        pages = answers.pop(OCTOBER)
        answers["2026-10-05"] = pages
        second = pages[pages[""]["paging"]["cursors"]["after"]]
        second["items"] = second["items"][1:]
        assert asyncio.run(season_lists.collect(reader, SEASON)) == 3
        assert requests[0] != "gzip" and requests[1:] == ["gzip", "gzip"]
        with psycopg.connect(info) as connection:
            proof = connection.execute(
                "SELECT game_season_id, received_gzip, body_sha256, body_gzip, completed_at - requested_at "
                "FROM season_list_pages ORDER BY page_number"
            ).fetchall()
            assert [row[1] for row in proof] == [False, True]
            for (label, compressed, digest, saved, elapsed), received in zip(proof, raw, strict=True):
                assert label == "2026-10-05"
                assert (saved if compressed else gzip.decompress(saved)) == received
                assert digest == hashlib.sha256(received).digest()
                assert elapsed < timedelta(seconds=20)
            assert connection.execute(
                "SELECT list_count, skipped_ranks FROM season_list_comparisons"
            ).fetchall() == [(3, 1)]
            assert connection.execute(
                "SELECT placement FROM season_list_finishes ORDER BY placement"
            ).fetchall() == [(1,), (2,), (4,)]


def test_unexpected_error_retries_only_the_failed_season_on_its_schedule(
    database_url, tmp_path, monkeypatch
):
    monkeypatch.setattr(season_lists, "FIRST_END", AUGUST)
    with domain_database(database_url) as info, _reader(info, tmp_path) as (reader, _):
        fetch = reader.client.fetch_season_list
        attempts = []

        async def interrupted(pool, label, after):
            if label == OCTOBER and after:
                attempts.append(after)
                raise EOFError("truncated gzip stream")
            return await fetch(pool, label, after)

        monkeypatch.setattr(reader.client, "fetch_season_list", interrupted)
        retries = {}
        now = SEASON + timedelta(days=2)
        with asyncio.Runner() as loop:
            loop.run(season_lists.pull_due(reader, now, retries))
            loop.run(season_lists.pull_due(reader, now + timedelta(minutes=1), retries))
        assert retries[SEASON] == now + timedelta(days=1)
        assert len(attempts) == 1
        assert season_lists.missing(reader.database, SEASON) == [SEASON, PREVIOUS_SEASON]


def test_repeated_cursor_player_or_bad_modern_rank_never_publishes(
    database_url, tmp_path, monkeypatch
):
    with (
        domain_database(database_url) as info,
        _reader(info, tmp_path) as (reader, answers),
        asyncio.Runner() as loop,
    ):
        first = answers[OCTOBER][""]
        second = answers[OCTOBER][first["paging"]["cursors"]["after"]]
        fetch = reader.client.fetch_season_list
        requested = []

        async def record(pool, label, after):
            requested.append(after)
            return await fetch(pool, label, after)

        monkeypatch.setattr(reader.client, "fetch_season_list", record)
        for broken in (
            {"paging": first["paging"]},
            {"items": [dict(second["items"][0], tag=first["items"][0]["tag"])]},
            {"items": [dict(second["items"][0], rank=2)]},
            {"items": []},
            {"paging": {}},
        ):
            requested.clear()
            cursor = first["paging"]["cursors"]["after"]
            answers[OCTOBER][cursor] = {**second, **broken}
            with pytest.raises((ValueError, KeyError)):
                loop.run(season_lists.collect(reader, SEASON))
            assert requested == [None, cursor]
        with psycopg.connect(info) as connection:
            assert connection.execute("SELECT count(*) FROM season_list_pages").fetchone() == (0,)


@pytest.mark.parametrize("early", [True, False], ids=["before-sweep", "after-settlement"])
def test_list_does_not_replace_the_sweep_or_reopen_a_day(
    database_url, archive_server, tmp_path, monkeypatch, early
):
    monkeypatch.setenv(SWITCH, "true")
    with domain_database(database_url) as info, _reader(info, tmp_path) as (reader, _):
        story = _story(info, archive_server, monkeypatch, "#2PP")
        for number in (27, 28):
            story.reset(day(number, PREVIOUS_SEASON), {"#2PP": (5418, PREVIOUS_SEASON)})
        story.reads(SEASON - timedelta(minutes=10), {"#2PP": 5418}, PREVIOUS_SEASON)
        story.reset(SEASON, {"#2PP": (5000, SEASON)}, run=False)
        if early:
            assert asyncio.run(season_lists.collect(reader, SEASON)) == 4
        story.history(SEASON + timedelta(minutes=34), SEASON, {"#2PP": 5418}, {"#2PP": 208})
        story.run_worker()
        story.reads(SEASON + timedelta(minutes=20), {"#2PP": 5000})
        story.wait(timedelta(hours=1))
        before = story.saved_day("#2PP", day(28, PREVIOUS_SEASON))
        monkeypatch.setattr(
            api_leaderboard, "get_frozen_leaderboard",
            partial(api_leaderboard.get_frozen_leaderboard, now=story.clock),
        )
        board = story.served_board(SEASON)
        assert before["state"] == "Complete" and _ranked(board) == {"#2PP": 5418}
        with psycopg.connect(info) as connection:
            versions = connection.execute("SELECT count(*) FROM ranked_day_versions").fetchone()
        if not early:
            assert asyncio.run(season_lists.collect(reader, SEASON)) == 4
        story.run_worker()
        assert story.unfinished_jobs() == []
        assert story.saved_day("#2PP", day(28, PREVIOUS_SEASON)) == before
        assert story.served_board(SEASON) == board
        with psycopg.connect(info) as connection:
            assert connection.execute("SELECT count(*) FROM ranked_day_versions").fetchone() == versions
            assert connection.execute(
                "SELECT placement, league_trophies FROM player_league_history_entries"
            ).fetchall() == [(208, 5418)]
            assert connection.execute(
                "SELECT list_only, sweep_only, disagreements FROM season_list_comparisons"
            ).fetchall() == [(3, 0, 1)]
        database = ApiDatabase(as_api_role(info))
        try:
            result = get_player_season_summary(database, "#2PP", "1788757200")
            assert result["official_history"]["final_placement"] == 208
            assert result["official_history"]["eod_trophies"] == 5418
        finally:
            database.close()


def test_page_fills_only_missing_sweep_fields_when_the_other_number_agrees(
    database_url, archive_server, tmp_path, monkeypatch
):
    monkeypatch.setenv(SWITCH, "true")
    with domain_database(database_url) as info, _reader(info, tmp_path) as (reader, _):
        story = _story(info, archive_server, monkeypatch, "#2PP", "#8PP", "#9PP", "#PPP")
        story.history(
            SEASON + timedelta(minutes=34), SEASON,
            {"#2PP": 5912, "#8PP": None, "#9PP": 5418, "#PPP": None},
            {"#2PP": None, "#8PP": 2, "#9PP": None, "#PPP": 208},
        )
        story.run_worker()
        asyncio.run(season_lists.collect(reader, SEASON))
        database = ApiDatabase(as_api_role(info))
        try:
            for tag, expected in (
                ("#2PP", (5912, 1)), ("#8PP", (5792, 2)),
                ("#9PP", (5418, None)), ("#PPP", (None, 208)),
            ):
                result = get_player_season_summary(database, tag, "1788757200")["official_history"]
                assert (result["eod_trophies"], result["final_placement"]) == expected
        finally:
            database.close()
        with psycopg.connect(info) as connection:
            assert connection.execute(
                "SELECT count(*) FROM player_league_history_entries "
                "WHERE league_trophies IS NULL OR placement IS NULL"
            ).fetchone() == (4,)


def test_enabled_view_without_saved_finishes_keeps_normal_refreshes(database_url, monkeypatch):
    now = SEASON + timedelta(days=1)
    client = ClashKingClient(transport=lambda *_: (404, {}, b""), clock=lambda: now.timestamp())
    with domain_database(database_url) as info:
        with psycopg.connect(info) as connection:
            connection.execute("INSERT INTO players (normalized_tag) VALUES ('#2PP')")
        database = ApiDatabase(as_api_role(info))
        try:
            monkeypatch.delenv(SWITCH, raising=False)
            get_past_seasons(database, client, "#2PP", now=now)
            monkeypatch.setenv(SWITCH, "true")
            for hours in (23, 1):
                now += timedelta(hours=hours)
                view = get_past_seasons(database, client, "#2PP", now=now)
                assert view["seasons"] == []
                with psycopg.connect(info) as connection:
                    assert connection.execute(
                        "SELECT keep_finishes FROM clashking_history_fetches"
                    ).fetchall() == [(False,)]
            assert view["fetched_at"] == now
        finally:
            database.close()


def test_cached_finish_used_without_a_refresh_survives_switch_off(database_url, monkeypatch):
    now = SEASON + timedelta(days=1)
    sample = Path(__file__).parents[1] / "testdata/clashking_legend_history.json"
    responses = iter([sample.read_bytes(), b'{"items":[]}'])
    client = ClashKingClient(
        transport=lambda *_: (200, {}, next(responses)), clock=lambda: now.timestamp()
    )
    with domain_database(database_url) as info:
        with psycopg.connect(info) as connection:
            connection.execute("INSERT INTO players (normalized_tag) VALUES ('#2PP')")
        monkeypatch.setattr(api_db, "API_LOCK_TIMEOUT", "50ms")
        database = ApiDatabase(as_api_role(info))
        app = create_app(
            database, keys={("typescript-website", "current"): TS_CURRENT},
            clock=lambda: NOW_SECONDS, now=lambda: now, clashking_client=client,
        )
        with TestClient(app) as browser:
            monkeypatch.delenv(SWITCH, raising=False)
            original = get_past_seasons(database, client, "#2PP", now=now)
            monkeypatch.setenv(SWITCH, "true")
            now += timedelta(hours=23)
            with psycopg.connect(info) as writer:
                writer.execute("SELECT player_id FROM clashking_history_fetches FOR UPDATE")
                path = "/v1/players/%232PP/past-seasons"
                busy = browser.get(path, headers=signed_headers(path))
                assert busy.status_code == 503 and busy.json()["error"] == "service_unavailable"
            cached = get_past_seasons(database, client, "#2PP", now=now)
            assert cached["fetched_at"] == original["fetched_at"]
            assert cached["seasons"][-1]["source"] == "clashking"
            assert cached["seasons"][-1]["trophies"] == 6232
            monkeypatch.delenv(SWITCH)
            now += timedelta(hours=1)
            refreshed = get_past_seasons(database, client, "#2PP", now=now)
            assert refreshed["fetched_at"] == now
            assert refreshed["seasons"] == original["seasons"]


def test_player_page_uses_game_finishes_and_keeps_missing_clashking_history(
    database_url, tmp_path, monkeypatch
):
    now = SEASON + timedelta(days=1)
    sample = Path(__file__).parents[1] / "testdata/clashking_legend_history.json"
    responses = [(200, {}, sample.read_bytes()), (200, {}, b'{"items":[]}'), (404, {}, b'')]
    client = ClashKingClient(transport=lambda *_: responses.pop(0), clock=lambda: now.timestamp())
    with domain_database(database_url) as info, _reader(info, tmp_path) as (reader, _):
        with psycopg.connect(info) as connection:
            connection.execute(
                """
                WITH player AS (INSERT INTO players (normalized_tag) VALUES ('#2PP') RETURNING id),
                saved AS (INSERT INTO clashking_history_fetches (player_id) SELECT id FROM player
                          RETURNING player_id)
                INSERT INTO clashking_season_finishes
                SELECT player_id, '1783918800', timestamptz '2026-07-13 05:00+00',
                       timestamptz '2026-08-10 05:00+00', '2026-07-13', 5205, 1852 FROM saved
                """
            )
        with asyncio.Runner() as loop:
            for end in (FEBRUARY, AUGUST, SEASON):
                loop.run(season_lists.collect(reader, end))
        database = ApiDatabase(as_api_role(info))
        try:
            app = create_app(
                database, keys={("typescript-website", "current"): TS_CURRENT},
                clock=lambda: NOW_SECONDS, now=lambda: now, clashking_client=client,
            )
            with TestClient(app) as browser:
                def read(path, status=200):
                    target = "/v1/players/%232PP/" + path
                    response = browser.get(target, headers=signed_headers(target))
                    assert response.status_code == status
                    return response.json()

                monkeypatch.delenv(SWITCH, raising=False)
                assert read("seasons")["seasons"] == []
                read("seasons/1788757200", 404)
                monkeypatch.setenv(SWITCH, "true")
                recent = read("seasons/1788757200")
                assert recent["official_history"]["eod_trophies"] == 5912
                assert recent["official_history"]["final_placement"] == 1
                assert recent["daily_entries"] == []
                listed = read("seasons")["seasons"][-1]
                assert listed["official_season_id"] == "1788757200"
                assert listed["show_finish"] is True
                read("seasons/1786338000", 404)
                finishes = read("past-seasons")["seasons"]
                by_end = {row["season_end"]: row for row in finishes}
                assert len(by_end) == len(finishes)
                february = by_end[FEBRUARY.isoformat()]
                assert (february["global_rank"], february["trophies"]) == (4004, 5554)
                assert by_end[AUGUST.isoformat()]["source"] == "game"
                assert by_end[None]["season_id"] == "2025-09"
                assert by_end[None]["source"] == "clashking"
                may = by_end["2026-05-18T05:00:00+00:00"]
                assert (may["source"], may["global_rank"], may["trophies"]) == ("clashking", 78, 5456)
                now += timedelta(days=1)
                refreshed = read("past-seasons")
                assert refreshed["fetched_at"] == now.isoformat()
                assert refreshed["seasons"] == finishes
                monkeypatch.delenv(SWITCH)
                now += timedelta(days=1)
                off = read("past-seasons")
                assert off["fetched_at"] == now.isoformat()
                retained = {row["season_end"]: row for row in off["seasons"]}
                assert retained["2026-07-13T05:00:00+00:00"]["global_rank"] == 1852
                assert retained[AUGUST.isoformat()]["global_rank"] == 1
                assert all("source" not in row for row in off["seasons"])
                assert retained[None] == {key: value for key, value in by_end[None].items() if key != "source"}
        finally:
            database.close()
