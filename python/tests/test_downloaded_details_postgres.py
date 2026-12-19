"""Keep downloaded details without changing profile history or Daily boards.

These are extracts of saved Legend I and II game responses. The field names,
Season identifiers and list shapes come from the game. Identities, badge
addresses, results, roles, ranks and levels are altered for privacy.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import psycopg
import pytest
import reset_scenarios_postgres_support as scenarios
from collector_db_postgres_support import _player
from collector_support import _collector
from domain_test_support import _as_role, _processor, as_api_role, domain_database
from fastapi.testclient import TestClient
from player_facts_postgres_support import day_at, served_player
from private_api_support import NOW_SECONDS, TS_CURRENT, signed_headers

from clashlens import collector_db
from clashlens.api import create_app
from clashlens.api_db import ApiDatabase
from clashlens.archive import SpoolFirstReader
from clashlens.collector_db import CollectorDatabase, CollectorWork
from clashlens.collector_http import FetchedResponse
from clashlens.source_observation_contract import get_source_observation_contract
from clashlens.spool import Spool

SWITCH = "CLASHLENS_PROFILE_EXTRAS_ENABLED"
PROFILES = json.loads((Path(__file__).parents[1] / "testdata/legend_profile_details.json").read_text())
AT = datetime(2026, 12, 19, 13, 36, 45, tzinfo=UTC)


@contextmanager
def collection(info, root):
    client = SimpleNamespace(fetch_player=AsyncMock())
    with (
        closing(CollectorDatabase(_as_role(info, "clashlens_collector"))) as db,
        closing(Spool(root, max_body_bytes=4 << 20)) as spool,
    ):
        collector = _collector(spool, db, client)

        async def poll(player, tag, profile, seconds=0, *, status=200):
            at = AT + timedelta(seconds=seconds)
            body = json.dumps(profile).encode()
            client.fetch_player.return_value = FetchedResponse(
                "profile", body, status, at, at, "regular-1", {}
            )
            assert await collector.collect_player(
                CollectorWork(player, tag, at), lane="ordinary", endpoints=("profile",)
            ) == ["recorded"]

        yield poll, collector


def test_only_tracked_players_keep_one_current_profile(database_url, tmp_path, monkeypatch):
    """Group tags belong to checked players, not the whole promotion list."""
    monkeypatch.setenv(SWITCH, "true")
    first, second = PROFILES["I"], PROFILES["II"]
    with domain_database(database_url) as info, collection(info, tmp_path / "spool") as (poll, collector):
        player = _player(info, first["tag"], now=AT)
        with psycopg.connect(info, autocommit=True) as conn:
            other = conn.execute("INSERT INTO players (normalized_tag) VALUES (%s) RETURNING id",
                                 (second["tag"],)).fetchone()[0]

            async def readings():
                await poll(other, second["tag"], second)
                await poll(player, first["tag"], first)
                await poll(player, first["tag"], second, 1)
                await poll(player, first["tag"], {"tag": first["tag"]}, 2)
                rows = conn.execute("SELECT player_id, details, pg_column_size(e) FROM player_profile_extras e").fetchall()
                assert len(rows) == 1
                saved_player, saved, size = rows[0]
                assert saved_player == player
                assert size < 4096
                assert saved["clan"] == {k: first["clan"][k] for k in ("badgeUrls", "clanLevel")}
                for key in ("currentLeagueGroupTag", "previousLeagueGroupTag", "townHallLevel",
                            "expLevel", "bestTrophies", "role"):
                    assert saved[key] == first[key]
                stats = first["legendStatistics"]
                assert saved["legendStatistics"] == {k: v for k, v in stats.items() if k != "currentSeason"}
                for key in ("heroes", "heroEquipment"):
                    assert saved[key] == {item["name"]: item["level"] for item in first[key]}
                print("Tracked profiles:", len(rows), "bytes:", size, "fields:", sorted(saved),
                      "levels:", len(saved["heroes"]), len(saved["heroEquipment"]))
                changed = {**stats, "currentSeason": {"trophies": first["trophies"] + 40}}
                await poll(player, first["tag"], {**first, "legendStatistics": changed}, 3)
                assert conn.execute("SELECT observed_at FROM player_profile_extras").fetchall() == [(AT,)]
                print("Retained Legend statistics:", sorted(saved["legendStatistics"]), "change time:", AT)
                await poll(player, first["tag"], {**second, "tag": first["tag"], "clan": None}, 4)
                [(latest,)] = conn.execute("SELECT details FROM player_profile_extras").fetchall()
                assert latest["currentLeagueGroupTag"] == second["currentLeagueGroupTag"]
                assert latest.get("legendStatistics") is None and latest.get("clan") is None
                conn.execute("UPDATE players SET active = false, next_due_at = NULL WHERE id = %s", (player,))
                assert conn.execute("SELECT count(*) FROM player_profile_extras").fetchone() == (0,)

            asyncio.run(readings())
            assert collector.client.fetch_player.await_count == 6


def test_damaged_details_cannot_replace_the_last_valid_reading(database_url, tmp_path, monkeypatch):
    """A supplied but unreadable detail is not the same as leaving a clan or losing a field."""
    monkeypatch.setenv(SWITCH, "true")
    profile, tag = PROFILES["I"], PROFILES["I"]["tag"]
    stats = profile["legendStatistics"]
    with domain_database(database_url) as info, collection(info, tmp_path / "spool") as (poll, collector):
        player = _player(info, tag, now=AT)
        with psycopg.connect(info, autocommit=True) as conn:
            async def readings():
                await poll(player, tag, profile)
                query = "SELECT observed_at, details FROM player_profile_extras"
                [(at, original)] = conn.execute(query).fetchall()
                damaged = (
                    {"legendStatistics": {**stats, "bestSeason": {**stats["bestSeason"], "rank": "unavailable"}}},
                    {"legendStatistics": {**stats, "currentSeason": {"trophies": "unavailable"}}},
                    {"legendStatistics": {**stats, "previousSeason": 5}},
                    {"currentLeagueGroupTag": {}}, {"previousLeagueGroupTag": "bad"},
                    {"heroEquipment": "unavailable"}, {"heroes": [*profile["heroes"], {"level": 1}]},
                    {"clan": {"badgeUrls": []}}, {"townHallLevel": True}, {"legendStatistics": []},
                )
                for seconds, damage in enumerate(damaged, 1):
                    await poll(player, tag, {**profile, **damage}, seconds)
                    assert conn.execute(query).fetchall() == [(at, original)], damage
                status, _, metrics = await collector.health_response("/metrics")
                assert status == 200
                metric = f"clashlens_collector_profile_extras_rejected_total {len(damaged)}"
                assert metric in metrics.decode().splitlines()
                print(metric, "last valid reading:", at)

            asyncio.run(readings())


def test_recovery_restores_details_from_disk_without_another_poll(database_url, tmp_path, monkeypatch):
    """An interruption after durable publication must not lose the current profile."""
    monkeypatch.setenv(SWITCH, "true")
    profile, root = PROFILES["II"], tmp_path / "spool"

    def interrupted(handoff):
        raise RuntimeError("interrupted before database save")

    with domain_database(database_url) as info, psycopg.connect(info, autocommit=True) as conn:
        player = _player(info, profile["tag"], now=AT)
        with collection(info, root) as (poll, collector):
            monkeypatch.setattr(collector.database, "record_response", interrupted)
            with pytest.raises(RuntimeError, match="interrupted before database save"):
                asyncio.run(poll(player, profile["tag"], profile))
            assert len(collector.spool.iter_handoffs()) == 1
            assert conn.execute("SELECT count(*) FROM player_profile_extras").fetchone() == (0,)
        with collection(info, root) as (_, restarted):
            assert asyncio.run(restarted.commits.recover()) == 1
            assert restarted.spool.iter_handoffs() == []
            assert restarted.client.fetch_player.await_count == 0
            assert conn.execute("SELECT count(*) FROM collector_observations").fetchone() == (1,)
            [(owner, details)] = conn.execute("SELECT player_id, details FROM player_profile_extras").fetchall()
            assert owner == player and details["currentLeagueGroupTag"] == profile["currentLeagueGroupTag"]
            assert details["heroEquipment"] == {item["name"]: item["level"] for item in profile["heroEquipment"]}
            print("Restart: current profile restored, equipment:", len(details["heroEquipment"]),
                  "extra calls:", restarted.client.fetch_player.await_count)


def test_delayed_success_cannot_restore_details_during_a_tracking_stop(database_url, tmp_path, monkeypatch):
    """After a newer failure, confirming the older success does not itself lock the player."""
    monkeypatch.setenv(SWITCH, "true")
    monkeypatch.setattr(collector_db, "_WORKER_LOCK_WAIT", "SET LOCAL lock_timeout = '100ms'")
    profile, tag = PROFILES["I"], PROFILES["I"]["tag"]
    with domain_database(database_url) as info, collection(info, tmp_path / "spool") as (poll, collector):
        player = _player(info, tag, now=AT)

        async def readings():
            await poll(player, tag, {"reason": "notFound"}, 60, status=404)
            with psycopg.connect(info) as stopping:
                stopping.execute("UPDATE players SET active = false, next_due_at = NULL WHERE id = %s", (player,))
                await poll(player, tag, profile)
            await asyncio.gather(*collector.commits._later)

        asyncio.run(readings())
        with psycopg.connect(info) as conn:
            assert conn.execute("SELECT last_success_at, last_seen_at FROM collector_response_state").fetchall() == [
                (AT, AT + timedelta(seconds=60))
            ]
            assert conn.execute("SELECT count(*) FROM player_profile_extras").fetchone() == (0,)


def test_equipment_changes_without_moving_the_profile_change_time(
    database_url, archive_server, tmp_path, monkeypatch,
):
    """An upgrade alone is not a new profile for the Daily tie-break (issue 683)."""
    profile, tag = PROFILES["I"], PROFILES["I"]["tag"]
    gear = PROFILES["II"]["heroEquipment"]
    upgrade = {**profile, "heroEquipment": gear}
    root = tmp_path / "spool"
    with domain_database(database_url) as info, collection(info, root) as (poll, collector):
        fetch = collector.client.fetch_player
        player = _player(info, tag, now=AT)
        worker, processor = _processor(info, archive_server)
        reader = SpoolFirstReader(processor.archive, spool_root=str(root))
        processor.archive = reader
        with closing(worker), closing(reader.spool), psycopg.connect(info, autocommit=True) as conn:
            async def readings():
                monkeypatch.setenv(SWITCH, "false")
                await poll(player, tag, profile)
                assert processor.process_once(owner="profile").outcome == "processed"
                assert conn.execute("SELECT count(*) FROM player_profile_extras").fetchone() == (0,)
                monkeypatch.setenv(SWITCH, "true")
                await poll(player, tag, profile, 90)
                await poll(player, tag, upgrade, 180)
                await poll(player, tag, upgrade, 360)
                await poll(player, tag, profile, 270)
                monkeypatch.setenv(SWITCH, "false")
                await poll(player, tag, profile, 450)

            asyncio.run(readings())
            [(saved,)] = conn.execute("SELECT details FROM player_profile_extras").fetchall()
            assert saved["heroEquipment"] == {item["name"]: item["level"] for item in gear}
            observed, confirmed = conn.execute(
                "SELECT current_observed_at, current_profile_confirmed_at FROM players WHERE id = %s", (player,)
            ).fetchone()
            assert (observed, confirmed) == (AT, AT + timedelta(seconds=450))
            history = conn.execute("""
                SELECT (SELECT count(*) FROM collector_observations),
                       (SELECT count(*) FROM player_profile_effects),
                       (SELECT count(*) FROM python_processing_jobs WHERE observation_id IS NOT NULL),
                       (SELECT count(*) FROM collector_response_uploads)
            """).fetchone()
            assert history == (1, 1, 1, 1)
            assert [(args[1], args[2]) for args, _ in fetch.await_args_list] == [(tag, "profile")] * 6
            print("6 profile checks; calls:", fetch.await_count, "observations, effects, jobs, uploads:", history,
                  "changed:", observed, "confirmed:", confirmed, "equipment levels:", len(saved["heroEquipment"]))


def test_battle_details_only_in_private_replies(database_url, archive_server, monkeypatch):
    """Both private player reads use the frozen day's own report, including on old days."""
    profile = PROFILES["I"]
    tag = profile["tag"]
    season = datetime.fromtimestamp(profile["currentLeagueSeasonId"], UTC)
    start = season + timedelta(days=1)
    reset = start + timedelta(days=1)
    now = reset + timedelta(hours=1)
    store = scenarios.store_observation

    def record_with_current_reader(*args, endpoint, **kwargs):
        version = get_source_observation_contract(endpoint).default_parser_version
        return store(*args, endpoint=endpoint, parser_version=version, **kwargs)

    monkeypatch.setattr(scenarios, "store_observation", record_with_current_reader)
    with domain_database(database_url) as info:
        story = scenarios._story(info, archive_server, monkeypatch, tag)
        player = story.players[tag]
        player.battles = scenarios.attacks(start, 26, 40, 29, 40, 40, 40, 40, 40)
        player.battles += scenarios.defenses(start, 30, 31, 0, 30, 30, 30, 30, 40)
        monkeypatch.setattr(player, "profile", lambda trophies, _: json.dumps({**profile, "trophies": trophies}).encode())
        log = player.log

        def reports(at):
            payload = json.loads(log(at))
            for item in payload["items"]:
                if not item["attack"]:
                    item.update(battleTime=120, opponentTownHallLevel=19)
                elif item["stars"] != 3:
                    item.pop("opponentTownHallLevel")
                    item["battleTime"] = item.pop("battleTimestamp")
            return json.dumps(payload).encode()

        monkeypatch.setattr(player, "log", reports)
        monkeypatch.setenv(SWITCH, "false")
        story.reset(start, {tag: (5000, season)})
        story.reset(reset, {tag: (5074, season)})
        story.reads(reset + timedelta(minutes=20), {tag: 5074}, season)
        story.wait(timedelta(hours=1))
        saved = story.saved_day(tag, start)
        assert saved is not None and saved["end"] == 5074, (saved, story.unfinished_jobs())
        board = story.served_board()
        assert board is not None, story.board_members(reset)
        assert [(row["tag"], row["trophies"]) for row in board["entries"]] == [(tag, 5074)]
        before = day_at(served_player(story, tag, now), start)
        assert all("battle_time" not in e and "opponent_town_hall_level" not in e for e in before["offense_events"])
        monkeypatch.setenv(SWITCH, "true")
        after = day_at(served_player(story, tag, now), start)
        light = day_at(served_player(story, tag, now, battles=False), start)
        assert light["offense_events"] == light["defense_events"] == []
        with closing(ApiDatabase(as_api_role(info))) as api:
            app = create_app(api, keys={("typescript-website", "current"): TS_CURRENT},
                             clock=lambda: NOW_SECONDS, now=lambda: now)
            target = f"/v1/players/%23{tag[1:]}/days/{start.date()}"
            with api.pool.connection() as conn:
                assert conn.execute("SELECT has_table_privilege('battle_source_rows', 'SELECT')").fetchone() == (False,)
            with TestClient(app) as client:
                response = client.get(target, headers=signed_headers(target))
            assert response.status_code == 200
            print("Battle replies: saved day", response.status_code, "board trophies:", board["entries"][0]["trophies"],
                  "without battles:", light["offense_events"], light["defense_events"])
        attacks = [(None, None), (150, 18)] * 2 + [(150, 18)] * 4
        for key, expected in (("offense_events", attacks), ("defense_events", [(120, 19)] * 8)):
            assert response.json()[key] == after[key]
            details = [(e["battle_time"], e["opponent_town_hall_level"]) for e in after[key]]
            assert details == expected
            print("Player and saved day:", key, details)
            assert [{k: v for k, v in e.items() if k not in {"battle_time", "opponent_town_hall_level"}}
                    for e in after[key]] == before[key]


def test_release_switch_reaches_collection_and_battle_reads_only(tmp_path):
    """The free data release can turn off independently of the Season list."""
    ops = Path(__file__).resolve().parents[2] / "ops"
    for value in ("true", "false"):
        subprocess.run(["bash", "-c", """
source "$1" help >/dev/null
STATE_DIR="$2"
MODE=fixture
load_fixture_config
CONFIG[CLASHLENS_PROFILE_EXTRAS_ENABLED]=$3
validate_runtime_values
write_environment
""", "test-details", str(ops), str(tmp_path), value], check=True)
        enabled = {path.stem for path in (tmp_path / "env").glob("*.env")
                   if f"{SWITCH}={value}" in path.read_text().splitlines()}
        assert enabled == {"collector", "api"}
        print(SWITCH, value, sorted(enabled))
