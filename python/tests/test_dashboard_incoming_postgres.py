"""End-to-end PostgreSQL and window tests for Tomorrow's incoming armies."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from api_security_support import KEY, _signed_headers
from api_security_support import NOW as SIGNED_AT
from domain_test_support import as_api_role, domain_database
from fastapi.testclient import TestClient
from reset_scenarios_postgres_support import (
    SEASON,
    THROWER,
    _story,
    attacks,
    day,
    defenses,
)

from clashlens import api_dashboard_incoming, army_types
from clashlens.api import create_app
from clashlens.api_db import ApiDatabase

HYDRA = "u8x8-6x65"
DAY1 = day(1)
DAY2 = day(2)
NOW = DAY2 + timedelta(hours=4)


def test_forecast_window_switches_at_200_and_separates_rank_bands() -> None:
    """Players in Top 200 use +-100 places; rank 201+ uses +-200 places;
    different rank bands get distinct smoothed army shares."""
    positions = list(range(1, 1001))
    counts_by_pos = [
        {army_types.THROWER: 7, army_types.HYDRA: 1}
        if pos <= 250
        else {army_types.HYDRA: 7, army_types.THROWER: 1}
        for pos in positions
    ]
    league_counts = {
        army_types.THROWER: 250 * 7 + 750 * 1,
        army_types.HYDRA: 250 * 1 + 750 * 7,
    }
    snap = api_dashboard_incoming._IncomingSnapshot(
        day_start=datetime(2026, 10, 5, 5, 0, tzinfo=UTC),
        day_number=1,
        total_players=1000,
        positions=positions,
        counts_by_pos=counts_by_pos,
        league_counts=league_counts,
        league_total=sum(league_counts.values()),
        player_ranks={pos: pos for pos in positions},
    )

    win_top, defs_top, rows_top = api_dashboard_incoming._forecast_for_rank(snap, 50)
    assert win_top == {"min": 1, "max": 150}
    assert defs_top == 150 * 8
    assert rows_top[0]["name"] == "Thrower"
    assert rows_top[0]["share_percent"] > 80
    assert rows_top[0]["league_percent"] == 31

    win_edge, _, _ = api_dashboard_incoming._forecast_for_rank(snap, 201)
    assert win_edge == {"min": 1, "max": 401}

    win_mid, defs_mid, rows_mid = api_dashboard_incoming._forecast_for_rank(snap, 600)
    assert win_mid == {"min": 400, "max": 800}
    assert defs_mid == 401 * 8
    assert rows_mid[0]["name"] == "Hydra"
    assert rows_mid[0]["share_percent"] > 80
    assert rows_mid[0]["league_percent"] == 69


def test_incoming_armies_end_to_end_from_battles_to_api(
    database_url: str, archive_server, monkeypatch
) -> None:
    """Real battles with army codes -> worker Daily board + army defense
    counts -> GET /v1/players/{tag}/incoming-armies returns smoothed local
    defense army mix for the player's rank window."""
    monkeypatch.setattr(army_types, "DEFENSE_PACE_SECONDS", 0)
    monkeypatch.setattr(army_types, "_defense_at", float("-inf"))
    top_tags = ("#2PP", "#8PP", "#9PP")
    low_tags = ("#QPP", "#CPP", "#UPP")
    all_tags = (*top_tags, *low_tags)

    with domain_database(database_url) as ci:
        story = _story(ci, archive_server, monkeypatch, *all_tags)
        for tag in top_tags:
            story.players[tag].battles += (
                attacks(DAY1, *[40] * 8, army=THROWER)
                + defenses(DAY1, *[20] * 8, army=THROWER)
            )
        for tag in low_tags:
            story.players[tag].battles += (
                attacks(DAY1, *[20] * 8, army=HYDRA)
                + defenses(DAY1, *[30] * 8, army=HYDRA)
            )
        story.reset(DAY1, {tag: (5000, SEASON) for tag in all_tags})
        totals = {
            **{tag: (5160, SEASON) for tag in top_tags},
            **{tag: (4920, SEASON) for tag in low_tags},
        }
        story.reads(DAY1 + timedelta(hours=23, minutes=45), {t: v[0] for t, v in totals.items()})
        story.reset(DAY2, totals)
        story.wait(timedelta(hours=1))
        story.count_armies(NOW)

        api = ApiDatabase(as_api_role(ci))
        try:
            app = create_app(
                api,
                keys={("typescript-website", "current"): KEY},
                clock=lambda: SIGNED_AT,
                now=lambda: NOW,
                dashboard_enabled=True,
            )
            with TestClient(app) as client:
                target = "/v1/players/%232PP/incoming-armies"
                response = client.get(target, headers=_signed_headers(target))
                assert response.status_code == 200, response.text
                payload = response.json()
                unknown = "/v1/players/%232PY/incoming-armies"
                assert client.get(unknown, headers=_signed_headers(unknown)).status_code == 404
        finally:
            api.close()

    assert payload["tag"] == "#2PP"
    assert payload["day_number"] == 1
    assert payload["target_rank"] is not None
    assert payload["rank_source"] in {"projected", "live", "reset"}
    assert payload["window"] == {"min": 1, "max": len(all_tags)}
    assert payload["window_defenses"] == len(all_tags) * 8
    names = {row["name"]: row for row in payload["rows"]}
    assert "Thrower" in names and "Hydra" in names
    assert names["Thrower"]["defenses"] == len(top_tags) * 8
    assert names["Hydra"]["defenses"] == len(low_tags) * 8
    assert names["Thrower"]["share_percent"] == 50
    assert names["Hydra"]["share_percent"] == 50
