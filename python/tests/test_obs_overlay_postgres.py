"""OBS overlay against the real schema: the website's saves through the
private API, the overlay's reads by its private link, a new link retiring the
old one for good, and the collector checking an open overlay's player first,
30 seconds apart, as its own database role."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import psycopg
import pytest
from api_db_public_ops_support import NOW as API_NOW
from api_db_public_ops_support import seed_profile
from discord_bot_postgres_support import DISCORD_ID, _account, _verify
from domain_test_support import as_api_role, domain_database
from fastapi.testclient import TestClient
from private_api_support import NOW_SECONDS, TS_CURRENT, signed_headers
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.types.json import Jsonb

from clashlens import api_overlays, collector_overlays
from clashlens.api import create_app
from clashlens.api_db import ApiDatabase
from clashlens.api_http import ApiError
from clashlens.api_requests import OperationResult, RequestBinding
from clashlens.collector_db import REVISIT_INTERVAL, CollectorDatabase
from clashlens.domain import ranked_day_for

# Before 04:55 UTC, so regular checks are open.
NOW = datetime(2020, 9, 11, 4, 0, tzinfo=UTC)


def _players(connection_info: str, *tags: str) -> dict[str, int]:
    with psycopg.connect(connection_info, autocommit=True) as connection:
        return {
            tag: int(
                connection.execute(
                    "INSERT INTO players (normalized_tag, active, next_due_at)"
                    " VALUES (%s, true, %s) RETURNING id",
                    (tag, NOW - timedelta(minutes=5)),
                ).fetchone()[0]
            )
            for tag in tags
        }


def _save(api: ApiDatabase, account_id: int, *, tag: str | None,
          settings: dict[str, str]) -> OperationResult:
    """One save from the website, as a new request."""
    binding = RequestBinding(
        request_id=str(uuid4()), caller="typescript-website", provider="discord",
        provider_subject=DISCORD_ID, account_id=account_id, operation="account.update",
        method="POST", request_target="/v1/account/obs-overlay",
        identity={"obs_overlay": tag, "settings": settings},
    )
    return api_overlays.save_overlay(api, binding, tag=tag, settings=settings)


def _as_collector(connection_info: str) -> CollectorDatabase:
    options = conninfo_to_dict(connection_info).get("options", "")
    return CollectorDatabase(
        make_conninfo(connection_info, options=f"{options} -c role=clashlens_collector")
    )


def test_overlay_saves_reads_by_link_and_a_new_link_retires_the_old(database_url: str) -> None:
    with domain_database(database_url) as connection_info:
        owner = ApiDatabase(connection_info)
        api = ApiDatabase(as_api_role(connection_info))
        try:
            _players(connection_info, "#2PP", "#8PY")
            mine = _account(owner, "discord", DISCORD_ID, "drift")
            theirs = _account(owner, "google", "someone-else", "other")
            _verify(owner, mine, "#2PP")
            _verify(owner, theirs, "#8PY")

            first = api_overlays.get_overlay(api, mine)
            assert first["players"] == [{"tag": "#2PP", "name": None, "league": None}]
            assert first["tag"] is None and first["version"] == 1
            assert first["settings"] == api_overlays.DEFAULTS
            contract = first["settings_contract"]
            assert contract["defaults"] == first["settings"]
            assert contract["numeric_max"] == 4000
            for key, values in contract["choices"].items():
                for value in values:
                    assert api_overlays.clean_settings({key: value}) == {key: value}
            for key in contract["numeric_keys"]:
                assert api_overlays.clean_settings({key: "4000"}) == {key: "4000"}
                assert api_overlays.clean_settings({key: "4001"}) == {}
            assert api_overlays.clean_settings({"show": ",".join(contract["parts"])}) == {
                "show": ",".join(contract["parts"])}
            # Asking again keeps the same link: one row per account.
            assert api_overlays.get_overlay(api, mine)["link"] == first["link"]

            # Another account's player is never shown.
            refused = _save(api, mine, tag="#8PY", settings={})
            assert (refused.status_code, refused.payload) == (
                404, {"error": "player_not_verified"})

            saved = _save(
                api, mine, tag="#2PP",
                settings={"w": "1110", "h": "66", "font": "esports", "bg": "glitter",
                          "show": "trophies,rank", "script": "<b>", "x": "-4"},
            )
            assert saved.payload["version"] == 2
            shown = api_overlays.read_link(api, first["link"])
            assert shown == {
                "kind": "obs-overlay-link",
                "settings_contract": contract,
                "tag": "#2PP",
                "version": 2,
                # Unknown settings and values are dropped.
                "settings": {"w": "1110", "h": "66", "font": "esports", "show": "trophies,rank"},
            }

            # The first read marks the overlay open; later reads within a
            # minute write nothing.
            with psycopg.connect(connection_info, autocommit=True) as connection:
                seen = connection.execute(
                    "SELECT last_seen_at FROM obs_overlays WHERE account_id = %s", (mine,)
                ).fetchone()[0]
                assert seen is not None
                api_overlays.read_link(api, first["link"])
                assert connection.execute(
                    "SELECT last_seen_at FROM obs_overlays WHERE account_id = %s", (mine,)
                ).fetchone()[0] == seen

            replaced = api_overlays.new_link(api, mine, replaces=first["link"])
            assert replaced["link"] != first["link"]
            assert replaced["settings"] == shown["settings"]
            # The old link shows nothing from now on, and asking twice with
            # it makes no second new link.
            assert api_overlays.read_link(api, first["link"]) is None
            again = api_overlays.new_link(api, mine, replaces=first["link"])
            assert again["link"] == replaced["link"]
            assert api_overlays.read_link(api, replaced["link"])["tag"] == "#2PP"

            # A player that leaves the account stops being shown.
            _verify(owner, theirs, "#2PP")
            assert api_overlays.read_link(api, replaced["link"])["tag"] is None
        finally:
            owner.close()
            api.close()


def test_an_open_overlays_player_is_checked_first_30_seconds_apart(database_url: str) -> None:
    with domain_database(database_url) as connection_info:
        owner = ApiDatabase(connection_info)
        api = ApiDatabase(as_api_role(connection_info))
        collector = _as_collector(connection_info)
        try:
            ids = _players(connection_info, "#2PP", "#8PY", "#9QQ")
            mine = _account(owner, "discord", DISCORD_ID, "drift")
            _verify(owner, mine, "#2PP")
            link = api_overlays.get_overlay(api, mine)["link"]
            _save(api, mine, tag="#2PP", settings={})
            # Saving alone does not mark it open: only OBS reading the link does.
            assert collector_overlays.players_in_use(collector) == []
            api_overlays.read_link(api, link)
            assert collector_overlays.players_in_use(collector) == [(ids["#2PP"], "#2PP")]

            # Checked 30 seconds ago: the regular check is a minute away, but
            # an open overlay's player is due now, ahead of overdue players.
            with psycopg.connect(connection_info, autocommit=True) as connection:
                connection.execute(
                    "UPDATE players SET next_due_at = %s WHERE id = %s",
                    (NOW - timedelta(seconds=30) + REVISIT_INTERVAL, ids["#2PP"]),
                )
            due_by = NOW + REVISIT_INTERVAL - collector_overlays.OVERLAY_GAP
            regular = collector.claim_due_players(limit=10, now=NOW - timedelta(seconds=1))
            assert sorted(work.normalized_tag for work in regular) == ["#8PY", "#9QQ"]
            claimed = collector.claim_due_players(
                limit=10, now=NOW, only=[ids["#2PP"]], due_by=due_by
            )
            assert [work.normalized_tag for work in claimed] == ["#2PP"]
            # Just checked: the next one is 30 seconds away, not sooner.
            assert collector.claim_due_players(
                limit=10, now=NOW, only=[ids["#2PP"]], due_by=due_by
            ) == []
            later = NOW + collector_overlays.OVERLAY_GAP
            assert [
                work.normalized_tag
                for work in collector.claim_due_players(
                    limit=10, now=later, only=[ids["#2PP"]],
                    due_by=later + REVISIT_INTERVAL - collector_overlays.OVERLAY_GAP,
                )
            ] == ["#2PP"]

            # Five minutes after OBS last read the link, it no longer counts.
            with psycopg.connect(connection_info, autocommit=True) as connection:
                connection.execute(
                    "UPDATE obs_overlays SET last_seen_at = clock_timestamp() - interval '301 seconds'"
                )
            assert collector_overlays.players_in_use(collector) == []
        finally:
            owner.close()
            api.close()
            collector.close()


def test_viewer_presence_moves_with_reads_the_clock_and_new_links(database_url: str) -> None:
    """Each ViewerPresence state and event: reads mark it seen, at most once
    a minute and only with a player chosen; the clock alone ages it; a new
    link closes it."""
    with domain_database(database_url) as connection_info:
        owner = ApiDatabase(connection_info)
        api = ApiDatabase(as_api_role(connection_info))
        collector = _as_collector(connection_info)
        try:
            ids = _players(connection_info, "#2PP")
            mine = _account(owner, "discord", DISCORD_ID, "drift")
            _verify(owner, mine, "#2PP")
            link = api_overlays.get_overlay(api, mine)["link"]
            with psycopg.connect(connection_info, autocommit=True) as connection:

                def state() -> tuple[str, Any]:
                    return connection.execute(
                        f"SELECT {collector_overlays.PRESENCE_SQL}, overlay.last_seen_at"
                        " FROM obs_overlays AS overlay WHERE overlay.account_id = %s",
                        (mine,),
                    ).fetchone()

                def seen(seconds_ago: int) -> None:
                    connection.execute(
                        "UPDATE obs_overlays SET last_seen_at ="
                        " clock_timestamp() - make_interval(secs => %s)",
                        (seconds_ago,),
                    )

                in_use = [(ids["#2PP"], "#2PP")]
                # No player chosen: OBS reading the link writes nothing.
                api_overlays.read_link(api, link)
                assert state() == ("closed", None)
                _save(api, mine, tag="#2PP", settings={})
                assert state() == ("closed", None)
                # CLOSED -> JUST_SEEN on a read.
                api_overlays.read_link(api, link)
                presence, first = state()
                assert presence == "just_seen" and first is not None
                assert collector_overlays.players_in_use(collector) == in_use
                # JUST_SEEN: a read under a minute later writes nothing.
                seen(50)
                held = state()
                api_overlays.read_link(api, link)
                assert state() == held and held[0] == "just_seen"
                # The clock alone: JUST_SEEN -> OPEN, still in use; a read
                # then writes again.
                seen(61)
                assert state()[0] == "open"
                assert collector_overlays.players_in_use(collector) == in_use
                api_overlays.read_link(api, link)
                presence, again = state()
                assert presence == "just_seen" and again > held[1]
                # The clock alone: OPEN -> CLOSED; a read opens it again.
                seen(301)
                assert state()[0] == "closed"
                assert collector_overlays.players_in_use(collector) == []
                api_overlays.read_link(api, link)
                assert state()[0] == "just_seen"
                # A new link: CLOSED at once, and the old link opens nothing.
                new = api_overlays.new_link(api, mine, replaces=link)["link"]
                assert state() == ("closed", None)
                assert api_overlays.read_link(api, link) is None
                assert state() == ("closed", None)
                assert collector_overlays.players_in_use(collector) == []
                api_overlays.read_link(api, new)
                assert state()[0] == "just_seen"
                # Choosing no player closes it at once.
                _save(api, mine, tag=None, settings={})
                assert state()[0] == "closed"
                assert collector_overlays.players_in_use(collector) == []
        finally:
            owner.close()
            api.close()
            collector.close()


def test_a_link_is_absent_then_current_then_retired_for_good(database_url: str) -> None:
    """With no overlay there is no link to replace; replacing the current one
    bumps the version once, and a retired one changes nothing."""
    with domain_database(database_url) as connection_info:
        owner = ApiDatabase(connection_info)
        api = ApiDatabase(as_api_role(connection_info))
        try:
            mine = _account(owner, "discord", DISCORD_ID, "drift")
            with pytest.raises(ApiError) as absent:
                api_overlays.new_link(api, mine, replaces="A" * 22)
            assert absent.value.status_code == 404
            current = api_overlays.get_overlay(api, mine)
            replaced = api_overlays.new_link(api, mine, replaces=current["link"])
            assert replaced["version"] == current["version"] + 1
            for retired in (current["link"], "B" * 22):
                assert api_overlays.new_link(api, mine, replaces=retired) == replaced
                assert api_overlays.read_link(api, retired) is None
        finally:
            owner.close()
            api.close()


def _sample_battles(day_start: datetime) -> list[dict[str, Any]]:
    army = "h0m1-1x3-2x4-3x2-4x5-5x2-6x1-7x1-8x2-9x3-10x4-11x2-12x1-13x2-14x1"
    tag_chars = "0289PYLQ"
    battles: list[dict[str, Any]] = []
    for idx in range(8):
        ch = tag_chars[idx]
        battles.append(
            {
                "battle_id": f"atk-{day_start.date()}-{idx}",
                "lens": "offense",
                "battle_timestamp": (day_start + timedelta(minutes=15 + idx * 10))
                .isoformat()
                .replace("+00:00", "Z"),
                "opponent": {"tag": f"#92P{ch}P", "name": f"Target {idx}"},
                "stars": 3 if idx < 6 else 2,
                "destruction_percentage": 100 if idx < 6 else 84,
                "trophy_change": 40 if idx < 6 else 26,
                "army_share_code": army,
                "included": True,
                "valid": True,
            }
        )
        battles.append(
            {
                "battle_id": f"def-{day_start.date()}-{idx}",
                "lens": "defense",
                "battle_timestamp": (day_start + timedelta(minutes=20 + idx * 10))
                .isoformat()
                .replace("+00:00", "Z"),
                "opponent": {"tag": f"#82Q{ch}P", "name": f"Attacker {idx}"},
                "stars": 2 if idx < 5 else 3,
                "destruction_percentage": 78 if idx < 5 else 100,
                "trophy_change": -24 if idx < 5 else -40,
                "army_share_code": army,
                "included": True,
                "valid": True,
            }
        )
    return battles


def test_private_api_gzip_and_uncompressed_response_cap(database_url: str) -> None:
    """Large responses compress with gzip when accepted, small or identity
    responses stay uncompressed, and proof_middleware still caps uncompressed
    body size."""
    with domain_database(database_url) as connection_info:
        owner = ApiDatabase(connection_info)
        api = ApiDatabase(as_api_role(connection_info))
        try:
            for index in range(25):
                tag = f"#2P{index:02d}"
                seed_profile(owner, tag, 5500 + index * 10)
            app = create_app(
                api,
                keys={("typescript-website", "current"): TS_CURRENT},
                clock=lambda: NOW_SECONDS,
                now=lambda: API_NOW,
            )
            target = "/v1/leaderboards/live?limit=25"
            with TestClient(app) as client:
                gz = client.get(
                    target,
                    headers={**signed_headers(target), "Accept-Encoding": "gzip"},
                )
                assert gz.status_code == 200
                assert gz.headers.get("content-encoding") == "gzip"
                assert "accept-encoding" in gz.headers.get("vary", "").lower()
                raw_len = len(gz.content)
                wire_len = int(gz.headers["content-length"])
                assert raw_len > 2048
                assert wire_len < raw_len * 0.30

                plain = client.get(
                    target,
                    headers={**signed_headers(target), "Accept-Encoding": "identity"},
                )
                assert plain.status_code == 200
                assert plain.headers.get("content-encoding") is None
                assert plain.json() == gz.json()

                small = client.get("/livez", headers={"Accept-Encoding": "gzip"})
                assert small.status_code == 200
                assert small.headers.get("content-encoding") is None

            # Uncompressed cap sits inside GZipMiddleware: even when gzip would
            # shrink the payload below the cap, an oversized uncompressed body
            # is still rejected with 503 response_too_large.
            capped_api = ApiDatabase(as_api_role(connection_info))
            capped_app = create_app(
                capped_api,
                keys={("typescript-website", "current"): TS_CURRENT},
                clock=lambda: NOW_SECONDS,
                now=lambda: API_NOW,
                max_response_bytes=wire_len + 100,
            )
            with TestClient(capped_app) as client:
                capped = client.get(
                    target,
                    headers={**signed_headers(target), "Accept-Encoding": "gzip"},
                )
                assert capped.status_code == 503
                assert capped.json() == {"error": "response_too_large"}
        finally:
            owner.close()
            api.close()


def test_overlay_link_etag_304_contract_trim_and_unlink_invalidation(
    database_url: str,
) -> None:
    """GET /v1/overlays/{link_id} emits ETag, answers 304 on unchanged polls
    while still recording ViewerPresence, trims settings_contract when
    include_contract=0, and invalidates ETag when settings change or the player
    leaves the account."""
    with domain_database(database_url) as connection_info:
        owner = ApiDatabase(connection_info)
        api = ApiDatabase(as_api_role(connection_info))
        try:
            _players(connection_info, "#2PP")
            mine = _account(owner, "discord", DISCORD_ID, "drift")
            theirs = _account(owner, "google", "other-subject", "other")
            _verify(owner, mine, "#2PP")
            link = api_overlays.get_overlay(api, mine)["link"]
            _save(api, mine, tag="#2PP", settings={"w": "366", "h": "222"})

            app = create_app(
                api,
                keys={("typescript-website", "current"): TS_CURRENT},
                clock=lambda: NOW_SECONDS,
                now=lambda: API_NOW,
            )
            full_target = f"/v1/overlays/{link}"
            compact_target = f"/v1/overlays/{link}?include_contract=0"
            with TestClient(app) as client:
                first = client.get(full_target, headers=signed_headers(full_target))
                assert first.status_code == 200
                etag_v2 = first.headers["etag"]
                assert etag_v2.startswith('W/"v2')
                assert "settings_contract" in first.json()
                full_bytes = len(first.content)

                # Reset last_seen_at to prove a 304 poll still marks the overlay open.
                with psycopg.connect(connection_info, autocommit=True) as connection:
                    connection.execute(
                        "UPDATE obs_overlays SET last_seen_at = NULL WHERE account_id = %s",
                        (mine,),
                    )
                unchanged = client.get(
                    compact_target,
                    headers={**signed_headers(compact_target), "If-None-Match": etag_v2},
                )
                assert unchanged.status_code == 304
                assert unchanged.content == b""
                assert unchanged.headers["etag"] == etag_v2
                with psycopg.connect(connection_info, autocommit=True) as connection:
                    seen = connection.execute(
                        "SELECT last_seen_at FROM obs_overlays WHERE account_id = %s",
                        (mine,),
                    ).fetchone()[0]
                    assert seen is not None

                # Saving bumps version -> 200 with compact body (no settings_contract).
                _save(api, mine, tag="#2PP", settings={"w": "583", "h": "146"})
                updated = client.get(
                    compact_target,
                    headers={**signed_headers(compact_target), "If-None-Match": etag_v2},
                )
                assert updated.status_code == 200
                etag_v3 = updated.headers["etag"]
                assert etag_v3 != etag_v2
                body = updated.json()
                assert "settings_contract" not in body
                assert body["version"] == 3
                assert body["settings"] == {"w": "583", "h": "146"}
                assert len(updated.content) < full_bytes * 0.40

                # Player moves to another account without bumping version -> ETag changes.
                _verify(owner, theirs, "#2PP")
                unlinked = client.get(
                    compact_target,
                    headers={**signed_headers(compact_target), "If-None-Match": etag_v3},
                )
                assert unlinked.status_code == 200
                assert unlinked.headers["etag"] != etag_v3
                assert unlinked.json()["tag"] is None

                # Retired link still returns 404 even with matching If-None-Match.
                api_overlays.new_link(api, mine, replaces=link)
                retired = client.get(
                    compact_target,
                    headers={
                        **signed_headers(compact_target),
                        "If-None-Match": unlinked.headers["etag"],
                    },
                )
                assert retired.status_code == 404
        finally:
            owner.close()
            api.close()


def test_player_overlay_endpoint_matches_full_player_page_and_rank(
    database_url: str,
) -> None:
    """GET /v1/players/{tag}/overlay returns the exact current-day overlay view
    and live rank while cutting wire bytes by >90% compared to /v1/players/{tag}."""
    with domain_database(database_url) as connection_info:
        owner = ApiDatabase(connection_info)
        api = ApiDatabase(as_api_role(connection_info))
        try:
            seed_profile(owner, "#2GG", 6100)
            seed_profile(owner, "#2PP", 5900)
            seed_profile(owner, "#2QQ", 5700)
            # Mark #2QQ as not in Legend League.
            with psycopg.connect(connection_info, autocommit=True) as connection:
                connection.execute(
                    "UPDATE players SET active = false, eligibility_state = 'ineligible'"
                    " WHERE normalized_tag = '#2QQ'"
                )
                player_id = connection.execute(
                    "SELECT id FROM players WHERE normalized_tag = '#2PP'"
                ).fetchone()[0]
                today = ranked_day_for(API_NOW)
                connection.execute(
                    "DELETE FROM api_player_daily_logs WHERE player_id = %s",
                    (player_id,),
                )
                # Populate 20 days of full 16-battle history + today's complete battles.
                for offset in range(20):
                    day_start = today.start - timedelta(days=offset)
                    day_end = day_start + timedelta(days=1)
                    battles = _sample_battles(day_start)
                    gain = sum(b["trophy_change"] for b in battles if b["lens"] == "offense")
                    loss = -sum(b["trophy_change"] for b in battles if b["lens"] == "defense")
                    connection.execute(
                        """
                        INSERT INTO api_player_daily_logs (
                            player_id, ranked_day_start, ranked_day_end,
                            official_season_id, season_day_number, version,
                            state, coverage, confidence,
                            attack_count, attack_three_star_count, attack_gain,
                            defense_count, defense_three_star_count, defense_loss,
                            net_trophy_change, adjustments, battles, partial_reasons
                        ) VALUES (
                            %s, %s, %s, %s, %s, 1,
                            %s, %s, 'exact',
                            8, 6, %s,
                            8, 3, %s,
                            %s, '[]'::jsonb, %s, %s
                        )
                        """,
                        (
                            player_id,
                            day_start,
                            day_end,
                            today.official_season_id,
                            max(1, today.day_number - offset),
                            "Live" if offset == 0 else "Complete",
                            "partial" if offset == 0 else "complete",
                            gain,
                            loss,
                            None if offset == 0 else gain - loss,
                            Jsonb(battles),
                            Jsonb(["missing_end_baseline"] if offset == 0 else []),
                        ),
                    )

            app = create_app(
                api,
                keys={("typescript-website", "current"): TS_CURRENT},
                clock=lambda: NOW_SECONDS,
                now=lambda: API_NOW,
            )
            full_target = "/v1/players/%232PP"
            overlay_target = "/v1/players/%232PP/overlay"
            rank_target = "/v1/leaderboards/live/search?q=%232PP"
            out_target = "/v1/players/%232QQ/overlay"
            missing_target = "/v1/players/%23999/overlay"
            with TestClient(app) as client:
                full = client.get(
                    full_target,
                    headers={**signed_headers(full_target), "Accept-Encoding": "identity"},
                )
                search = client.get(
                    rank_target,
                    headers={**signed_headers(rank_target), "Accept-Encoding": "identity"},
                )
                overlay = client.get(
                    overlay_target,
                    headers={**signed_headers(overlay_target), "Accept-Encoding": "identity"},
                )
                assert full.status_code == 200
                assert search.status_code == 200
                assert overlay.status_code == 200

                full_body = full.json()
                overlay_body = overlay.json()
                assert overlay_body["kind"] == "obs-overlay-player"
                assert overlay_body["tag"] == "#2PP"
                assert overlay_body["state"] == "legend"
                assert overlay_body["name"] == full_body["name"]
                assert overlay_body["trophies"] == full_body["trophies"]
                assert overlay_body["profile_read_at"] == full_body["observed_at"]
                assert overlay_body["rank"] == search.json()["results"][0]["rank"] == 2
                assert overlay_body["day"]["number"] == today.day_number
                assert overlay_body["day"]["of"] == 28
                assert overlay_body["day"]["gained"] == 292
                assert overlay_body["day"]["lost"] == 240
                assert overlay_body["day"]["net"] == 52
                assert len(overlay_body["day"]["battles"]) == 16
                # Overlay payload omits army codes and historical days -> >90% smaller.
                assert len(overlay.content) < len(full.content) * 0.10

                # Incomplete battles (<8 of each with a row gap) leave totals
                # unknown while keeping the recorded battles.
                partial_battles = _sample_battles(today.start)[:5]
                partial_gain = sum(
                    b["trophy_change"] for b in partial_battles if b["lens"] == "offense"
                )
                partial_loss = -sum(
                    b["trophy_change"] for b in partial_battles if b["lens"] == "defense"
                )
                with psycopg.connect(connection_info, autocommit=True) as connection:
                    connection.execute(
                        """
                        UPDATE api_player_daily_logs
                        SET attack_count = 3, attack_three_star_count = 3,
                            defense_count = 2, defense_three_star_count = 0,
                            attack_gain = %s, defense_loss = %s,
                            battles = %s,
                            partial_reasons = '["battle_log_row_gap"]'::jsonb
                        WHERE player_id = %s AND ranked_day_start = %s
                        """,
                        (
                            partial_gain,
                            partial_loss,
                            Jsonb(partial_battles),
                            player_id,
                            today.start,
                        ),
                    )
                incomplete = client.get(
                    overlay_target, headers=signed_headers(overlay_target)
                )
                assert incomplete.status_code == 200
                assert incomplete.json()["day"]["gained"] is None
                assert incomplete.json()["day"]["lost"] is None
                assert incomplete.json()["day"]["net"] is None
                assert len(incomplete.json()["day"]["battles"]) == 5

                # Player outside Legend League has no live rank.
                out = client.get(out_target, headers=signed_headers(out_target))
                assert out.status_code == 200
                assert out.json()["state"] == "not_in_legend"
                assert out.json()["rank"] is None

                # Unknown player returns 404.
                missing = client.get(missing_target, headers=signed_headers(missing_target))
                assert missing.status_code == 404
        finally:
            owner.close()
            api.close()


