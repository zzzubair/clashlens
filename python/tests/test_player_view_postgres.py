"""One player request must keep the four signed answers and the history time limit."""

from __future__ import annotations

from contextlib import closing
from datetime import timedelta

import psycopg
from api_db_public_ops_support import NOW, seed_league_history, seed_profile
from domain_test_support import as_api_role, domain_database
from fastapi.testclient import TestClient
from private_api_support import NOW_SECONDS, TS_CURRENT, signed_headers
from reset_scenarios_postgres_support import (
    SEASON,
    Player,
    Story,
    attacks,
    day,
    defenses,
)

from clashlens import api_player_view
from clashlens.api import create_app
from clashlens.api_db import ApiDatabase
from clashlens.domain import ranked_day_for


def _client(database, now):
    return TestClient(create_app(
        database, keys={("typescript-website", "current"): TS_CURRENT},
        clock=lambda: NOW_SECONDS, now=lambda: now,
    ))


def _read(client, tag, part="/view", *, status=200):
    path = f"/v1/players/%23{tag[1:]}{part}"
    response = client.get(path, headers=signed_headers(path))
    assert response.status_code == status, response.text
    return response.json()


def test_one_signed_request_keeps_the_published_day_and_missing_player_answers(
    database_url, archive_server, monkeypatch
):
    tag = "#2PP"
    with domain_database(database_url) as info:
        story = Story(info, archive_server, monkeypatch, {tag: Player(tag)})
        story.players[tag].battles = attacks(day(1), *[40] * 8) + defenses(day(1), *[30] * 8)
        story.reset(day(1), {tag: (5000, SEASON)})
        story.reads(day(2) - timedelta(minutes=10), {tag: 5080})
        story.reset(day(2), {tag: (5080, SEASON)})
        story.reads(day(2) + timedelta(minutes=20), {tag: 5080})
        story.wait(timedelta(hours=1))
        [entry] = story.served_board(day(2))["entries"]
        assert (entry["tag"], entry["trophies"]) == (tag, 5080)
        with closing(ApiDatabase(as_api_role(info))) as api, _client(
            api, day(2) + timedelta(hours=2)
        ) as client:
            assert client.get("/v1/players/%232PP/view").status_code == 401
            for player in (tag, "#QQQ"):
                view = _read(client, player)
                assert view["kind"] == "player-view" and view["tag"] == player
                assert view["lookup"] == _read(client, player, "/lookup")
                assert view["seasons"] == _read(client, player, "/seasons")
                if player == tag:
                    assert view["player"] == _read(client, player, "")
                    assert view["player"]["trophies"] == 5080
                    assert view["past_seasons"] == _read(client, player, "/past-seasons")
                else:
                    assert view["lookup"]["state"] == "unknown"
                    assert view["player"] is view["past_seasons"] is None


def test_optional_history_can_time_out_without_losing_the_page_or_official_seasons(
    database_url, monkeypatch
):
    tag = "#2PP"
    monkeypatch.setenv("CLASHLENS_SEASON_LISTS_ENABLED", "true")
    with domain_database(database_url) as info, closing(ApiDatabase(info)) as setup:
        seed_profile(setup, tag, 5300)
        seed_league_history(setup, tag, str(int(ranked_day_for(NOW).season_start.timestamp())))
        with psycopg.connect(info) as connection:
            connection.execute(
                """
                WITH saved AS (
                    INSERT INTO clashking_history_fetches (player_id, attempted_at, fetched_at)
                    SELECT id, %s, %s FROM players WHERE normalized_tag = %s
                    RETURNING player_id
                )
                INSERT INTO clashking_season_finishes
                SELECT player_id, '2025-09', NULL, NULL, '2025-09', 6232, 399 FROM saved
                """,
                (NOW, NOW, tag),
            )
        with closing(ApiDatabase(as_api_role(info))) as api, _client(api, NOW) as client:
            whole = _read(client, tag)
            assert whole["player"]["trophies"] == 5300
            assert whole["seasons"] == _read(client, tag, "/seasons")
            assert len(whole["seasons"]["seasons"]) == 1
            assert whole["past_seasons"] == _read(client, tag, "/past-seasons")
            assert whole["past_seasons"]["seasons"][-1]["source"] == "clashking"
            monkeypatch.setattr(api_player_view, "PAST_SEASONS_SECONDS", 0.05)
            with psycopg.connect(info) as blocker:
                blocker.execute("LOCK TABLE clashking_season_finishes IN ACCESS EXCLUSIVE MODE")
                assert _read(client, tag) == {**whole, "past_seasons": None}
            assert _read(client, tag) == whole
            monkeypatch.setattr(api_player_view, "VIEW_SECONDS", 0)
            assert _read(client, tag, status=503)["error"] == "timeout"
