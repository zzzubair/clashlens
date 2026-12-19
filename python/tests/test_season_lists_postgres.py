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
from http.server import ThreadingHTTPServer
from pathlib import Path

import psycopg
import pytest
from domain_test_support import _as_role, domain_database
from reset_scenarios_postgres_support import PREVIOUS_SEASON, SEASON, _ranked, _story, day
from reset_settlement_collection_postgres_support import _collector

from clashlens import season_lists
from clashlens.collector_db import CollectorDatabase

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


def test_repeated_cursor_player_or_bad_modern_rank_never_publishes(database_url, tmp_path):
    with domain_database(database_url) as info, _reader(info, tmp_path) as (reader, answers):
        first = answers[OCTOBER][""]
        second = answers[OCTOBER][first["paging"]["cursors"]["after"]]
        for broken in (
            {"paging": first["paging"]},
            {"items": [dict(second["items"][0], tag=first["items"][0]["tag"])]},
            {"items": second["items"][1:]},
            {"items": []},
            {"paging": {}},
        ):
            answers[OCTOBER][first["paging"]["cursors"]["after"]] = {**second, **broken}
            with pytest.raises((ValueError, KeyError)):
                asyncio.run(season_lists.collect(reader, SEASON))
        with psycopg.connect(info) as connection:
            assert connection.execute("SELECT count(*) FROM season_list_pages").fetchone() == (0,)


def test_list_after_settlement_does_not_replace_the_sweep_or_reopen_a_day(
    database_url, archive_server, tmp_path, monkeypatch
):
    monkeypatch.setenv(SWITCH, "true")
    with domain_database(database_url) as info, _reader(info, tmp_path) as (reader, _):
        story = _story(info, archive_server, monkeypatch, "#2PP")
        for number in (27, 28):
            story.reset(day(number, PREVIOUS_SEASON), {"#2PP": (5418, PREVIOUS_SEASON)})
        story.reads(SEASON - timedelta(minutes=10), {"#2PP": 5418}, PREVIOUS_SEASON)
        story.reset(SEASON, {"#2PP": (5000, SEASON)}, run=False)
        story.history(SEASON + timedelta(minutes=34), SEASON, {"#2PP": 5418}, {"#2PP": 208})
        story.run_worker()
        story.reads(SEASON + timedelta(minutes=20), {"#2PP": 5000})
        story.wait(timedelta(hours=1))
        before = story.saved_day("#2PP", day(28, PREVIOUS_SEASON))
        board = story.served_board(SEASON)
        assert before["state"] == "Complete" and _ranked(board) == {"#2PP": 5418}
        with psycopg.connect(info) as connection:
            versions = connection.execute("SELECT count(*) FROM ranked_day_versions").fetchone()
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
