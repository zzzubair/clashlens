from __future__ import annotations

import json
import socket
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from domain_test_support import as_api_role, domain_database, store_observation
from fastapi.testclient import TestClient
from private_api_support import NOW_SECONDS, TS_CURRENT, signed_headers

from clashlens.api import create_app
from clashlens.api_db import ApiDatabase
from clashlens.clashking import parse_season_finishes
from clashlens.db import Database
from clashlens.league_history import (
    LEAGUE_HISTORY_PARSER_VERSION,
    complete_league_history,
    parse_league_history,
)

FIXTURE = Path(__file__).parents[1] / "testdata" / "clashking_legend_history.json"
NOW = datetime(2026, 10, 4, 12, tzinfo=UTC)


def _start(day: str) -> datetime:
    return datetime.fromisoformat(f"{day}T05:00:00+00:00")


def test_rows_map_to_our_seasons_without_duplicates() -> None:
    finishes = parse_season_finishes(json.loads(FIXTURE.read_bytes())["items"], now=NOW)

    assert [
        (f.season_id, f.season_start, f.season_end, f.trophies, f.global_rank)
        for f in finishes
    ] == [
        # A v2 label is one week before its Season ends.
        ("1786338000", _start("2026-08-10"), _start("2026-09-07"), 5600, 4),
        ("1783918800", _start("2026-07-13"), _start("2026-08-10"), 5856, 1),
        ("1781499600", _start("2026-06-15"), _start("2026-07-13"), 5909, 3),
        # The v2 row wins over the dated row for the same Season.
        ("1776661200", _start("2026-04-20"), _start("2026-05-18"), 5456, 78),
        ("1774242000", _start("2026-03-23"), _start("2026-04-20"), 5791, 100),
        ("1764565200", _start("2025-12-01"), _start("2025-12-29"), 6562, 8),
        ("1759726800", _start("2025-10-06"), _start("2025-11-03"), 5935, 10),
        # The 2025-10-06 rows only repeat September's calendar-month result.
        ("2025-09", None, None, 6232, 399),
        ("2024-07", None, None, 5011, 934651),
        ("2021-12", None, None, 4965, None),
    ]


def test_distinct_seasons_with_the_same_trophies_and_rank_are_all_kept() -> None:
    rows = [
        {"season": season, "trophies": 6562, "rank": 8}
        for season in ("2024-07", "2025-12-29", "v2-2026-04-13T05:00:00Z", "2025-10-06")
    ]

    assert [f.season_id for f in parse_season_finishes(rows, now=NOW)] == [
        str(int(_start(day).timestamp()))
        for day in ("2026-03-23", "2025-12-01", "2025-09-08")
    ] + ["2024-07"]


def test_legend_rows_are_recognized_by_tier_id_or_name() -> None:
    rows = [
        {"season": "v2-2026-08-03T05:00:00Z", "leagueTier": {"id": 105000036}},
        {"season": "2026-07-13", "leagueTier": {"name": "Legend League II"}},
        {"season": "2026-06-15"},
        {"season": "2026-05-18", "leagueTier": {"id": 105000000}},
        {"season": "2026-04-20", "leagueTier": {"id": 105000000, "name": "Unranked"}},
    ]
    rows = [{**row, "trophies": 5500, "rank": 2} for row in rows]

    assert [f.season_start for f in parse_season_finishes(rows, now=NOW)] == [
        _start("2026-07-13"),
        _start("2026-06-15"),
        _start("2026-05-18"),
    ]


def test_unfinished_off_phase_and_unreadable_rows_are_left_out() -> None:
    finishes = parse_season_finishes(json.loads(FIXTURE.read_bytes())["items"], now=NOW)
    ids = {finish.season_id for finish in finishes}

    assert any(
        finish.source_season == "v2-2026-08-31T05:00:00Z"
        and finish.season_end == _start("2026-09-07")
        for finish in finishes
    )
    future = [{"season": "v2-2026-09-28T05:00:00Z", "trophies": 5400}]
    assert parse_season_finishes(future, now=NOW) == []
    assert str(int(_start("2026-04-21").timestamp())) not in ids  # off our phase
    assert {"2026-13", "2023-05"}.isdisjoint(ids)
    assert parse_season_finishes([], now=NOW) == []
    assert parse_season_finishes([None, {}, "not a row"], now=NOW) == []


@pytest.mark.parametrize("enabled", [False, True], ids=["off", "on"])
@pytest.mark.parametrize("saved", [False, True], ids=["never-downloaded", "stale"])
def test_views_never_contact_clashking_or_refresh_saved_history(
    database_url, monkeypatch, enabled, saved
):
    """Retiring ClashKing requests includes views beyond the former daily refresh age."""
    monkeypatch.setenv("CLASHLENS_SEASON_LISTS_ENABLED", str(enabled).lower())
    attempts = []

    def reject_network(*args, **kwargs):
        attempts.append("outbound connection")
        raise OSError("external history lookup")

    with domain_database(database_url) as info:
        with psycopg.connect(info) as connection:
            player_id = connection.execute(
                "INSERT INTO players (normalized_tag) VALUES ('#2PP') RETURNING id"
            ).fetchone()[0]
            if saved:
                connection.execute(
                    "INSERT INTO clashking_history_fetches (player_id, attempted_at, fetched_at)"
                    " VALUES (%s, %s, %s)", (player_id, NOW, NOW),
                )
                connection.execute(
                    "INSERT INTO clashking_season_finishes VALUES"
                    " (%s, '2025-09', NULL, NULL, '2025-09', 6232, 399),"
                    " (%s, '2024-07', NULL, NULL, '2024-07', 5011, 934651)",
                    (player_id, player_id),
                )
        database = ApiDatabase(as_api_role(info))
        app = create_app(
            database, keys={("typescript-website", "current"): TS_CURRENT},
            clock=lambda: NOW_SECONDS, now=lambda: NOW + timedelta(days=2),
        )
        with TestClient(app) as browser:
            monkeypatch.setattr(socket, "getaddrinfo", reject_network)
            monkeypatch.setattr(socket.socket, "connect", reject_network)
            path = "/v1/players/%232PP/past-seasons"
            response = browser.get(path, headers=signed_headers(path))
            unknown = "/v1/players/%23QQQ/past-seasons"
            assert browser.get(unknown, headers=signed_headers(unknown)).status_code == 404
            assert attempts == []
            assert response.status_code == 200
            body = response.json()
            assert body["fetched_at"] == (NOW.isoformat() if saved else None)
            if saved:
                assert body["seasons"] == [{
                    "season_id": "2025-09", "season_start": None, "season_end": None,
                    "trophies": 6232, "global_rank": 399,
                    **({"source": "clashking"} if enabled else {}),
                }]
            else:
                assert body["seasons"] == []
        with psycopg.connect(info) as connection:
            assert connection.execute(
                "SELECT player_id, attempted_at, fetched_at FROM clashking_history_fetches"
            ).fetchall() == ([(player_id, NOW, NOW)] if saved else [])
            stored = connection.execute(
                "SELECT player_id, source_season, trophies, global_rank"
                " FROM clashking_season_finishes ORDER BY source_season"
            ).fetchall()
            if saved:
                assert stored == [
                    (player_id, "2024-07", 5011, 934651),
                    (player_id, "2025-09", 6232, 399),
                ]
            else:
                assert stored == []


@pytest.mark.parametrize(
    ("tag", "results"),
    [
        ("#RPYP0QUC", [(5437, 180), (5430, 194), (5164, 2703)]),
        ("#L2LJ9QLU", [(5049, 6542), (5222, 1771), (4980, 8485)]),
        ("#PC2QRC9QY", [(5200, 2359), (5325, 674), (5394, 290)]),
    ],
)
def test_past_seasons_use_official_results_and_remap_old_cached_finishes(
    database_url: str, archive_server, tag: str, results: list[tuple[int, int]]
) -> None:
    current = _start("2026-10-05") + timedelta(hours=7)
    ends = ["2026-10-05", "2026-09-07", "2026-08-10"]
    with domain_database(database_url) as connection_info:
        database = ApiDatabase(connection_info)
        try:
            with database.pool.connection() as connection:
                player_id = connection.execute(
                    "INSERT INTO players (normalized_tag) VALUES (%s) RETURNING id",
                    (tag,),
                ).fetchone()[0]
                connection.execute(
                    "INSERT INTO clashking_history_fetches VALUES (%s, %s, %s)",
                    (player_id, current, current),
                )
                # Cache the pre-fix IDs. Both source label styles must re-map,
                # including older rows with no official replacement.
                for source, wrong_start, trophies, rank in [
                    ("v2-2026-08-03T05:00:00Z", "2026-08-10", *results[2]),
                    ("2026-07-13", "2026-07-13", 5205, 1852),
                ]:
                    start = _start(wrong_start)
                    connection.execute(
                        "INSERT INTO clashking_season_finishes VALUES"
                        " (%s, %s, %s, %s, %s, %s, %s)",
                        (
                            player_id,
                            str(int(start.timestamp())),
                            start,
                            start + timedelta(days=28),
                            source,
                            trophies,
                            rank,
                        ),
                    )
            app = create_app(
                database,
                keys={("typescript-website", "current"): TS_CURRENT},
                clock=lambda: NOW_SECONDS,
                now=lambda: current,
            )
            with TestClient(app) as client:
                target = f"/v1/players/{tag.replace('#', '%23')}/past-seasons"

                def view():
                    response = client.get(target, headers=signed_headers(target))
                    assert response.status_code == 200
                    return response.json()

                cached = view()["seasons"]
                assert cached[0]["season_end"] == _start("2026-08-10").isoformat()
                assert cached[0]["season_id"] == "1783918800"
                assert cached[0]["trophies"] == results[2][0]
                assert cached[1]["season_end"] == _start("2026-07-13").isoformat()
                # Deliberately disagree, proving that the official row wins.
                with database.pool.connection() as connection:
                    connection.execute(
                        "UPDATE clashking_season_finishes SET trophies=1, global_rank=999"
                        " WHERE player_id=%s AND source_season LIKE 'v2-%%'",
                        (player_id,),
                    )
                items = [
                    {
                        "leagueSeasonId": str(int(_start(end).timestamp())),
                        "leagueTrophies": trophies,
                        "placement": rank,
                        "leagueTierId": 105000036,
                    }
                    for end, (trophies, rank) in zip(ends, results, strict=True)
                ]
                items += [
                    {
                        **items[0],
                        "leagueSeasonId": str(int(_start(end).timestamp())),
                        "leagueTierId": tier,
                    }
                    for end, tier in [
                        ("2026-07-06", 105000036),
                        ("2026-06-15", 105000035),
                        ("2026-11-02", 105000036),
                    ]
                ]
                body = json.dumps({"items": items}).encode()
                _, job_id = store_observation(
                    connection_info,
                    archive_server,
                    occurrence_key="official-finishes",
                    endpoint="league_history",
                    body=body,
                    observed_at=current,
                    normalized_tag=tag,
                    parser_version=LEAGUE_HISTORY_PARSER_VERSION,
                    processing_version="clashlens-domain-processing-v1",
                    domain_rule_version="clashlens-domain-rules-v1",
                )
                worker = Database(connection_info)
                try:
                    claim = worker.claim_job(owner="past-seasons-test", job_id=job_id)
                    assert claim is not None
                    complete_league_history(
                        worker,
                        claim,
                        parse_league_history(
                            body, expected_tag=tag, observed_at=current
                        ),
                    )
                finally:
                    worker.close()
                merged = view()
                assert [
                    (
                        row["season_end"],
                        row["trophies"],
                        row["global_rank"],
                    )
                    for row in merged["seasons"]
                ] == [
                    (_start(end).isoformat(), *result)
                    for end, result in zip(ends, results, strict=True)
                ] + [(_start("2026-07-13").isoformat(), 5205, 1852)]

                current += timedelta(days=1)
                assert view() == merged
                # Missing official fields stay unknown, never borrowed from CK.
                with database.pool.connection() as connection:
                    connection.execute(
                        "UPDATE player_league_history_entries"
                        " SET league_trophies=NULL, placement=NULL WHERE player_id=%s",
                        (player_id,),
                    )
                current += timedelta(days=1)
                unknown = next(
                    row for row in view()["seasons"] if row["season_id"] == "1783918800"
                )
                assert unknown["trophies"] is None and unknown["global_rank"] is None
                with database.pool.connection() as connection:
                    stored = connection.execute(
                        "SELECT season_id, season_end FROM clashking_season_finishes"
                        " WHERE player_id=%s AND source_season='v2-2026-08-03T05:00:00Z'",
                        (player_id,),
                    ).fetchone()
                assert stored == ("1786338000", _start("2026-09-07"))
        finally:
            database.close()
