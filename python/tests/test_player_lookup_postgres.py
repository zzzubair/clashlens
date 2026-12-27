from __future__ import annotations

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from api_db_organization_support import create_owner
from api_db_public_ops_support import (
    NOW,
    anonymous_binding,
    save_profile_version,
    seed_league_history,
    seed_profile,
)
from api_migration_support import migrated_production_database
from collector_db_postgres_support import _handoff, _hash
from domain_test_support import (
    _processor,
    as_api_role,
    decide_leagues,
    store_observation,
)
from fastapi.testclient import TestClient
from group_comparison_postgres_support import link_player
from private_api_support import NOW_SECONDS, TS_CURRENT, signed_headers
from psycopg.conninfo import make_conninfo

from clashlens import api_leaderboard, api_player_lookup, api_players, live_board
from clashlens.api import create_app
from clashlens.api_db import ApiDatabase
from clashlens.collector_db import CollectorDatabase
from clashlens.domain import ranked_day_for
from clashlens.profile import PROFILE_PARSER_VERSION
from clashlens.response_fields import content_fingerprint
from clashlens.shared_copy import CopyBusy


def submit(database: ApiDatabase, tag: str = "#2PP"):
    return api_player_lookup.submit_lookup(
        database,
        anonymous_binding("refresh.submit", f"/v1/players/{tag}/lookup", tag),
        normalized_tag=tag,
    ).payload


def test_concurrent_anonymous_lookups_schedule_one_immediate_interactive_first_collection(
    database_url,
):
    with migrated_production_database(
        database_url, include_compact_collector=True
    ) as info:
        # Run admission with the deployed API role, not migration-owner powers.
        with psycopg.connect(info) as connection:
            schema = connection.execute("SELECT current_schema()").fetchone()[0]
        database = ApiDatabase(
            make_conninfo(
                info, options=f"-c search_path={schema} -c role=clashlens_python_api"
            )
        )
        try:
            assert api_player_lookup.get_lookup(database, "#2PP")["state"] == "unknown"
            with ThreadPoolExecutor(max_workers=8) as pool:
                results = list(pool.map(lambda _: submit(database), range(8)))
            assert all(
                result == {"tag": "#2PP", "state": "checking"} for result in results
            )
            assert database.scalar("SELECT count(*) FROM players") == 1
            assert database.scalar("SELECT count(*) FROM collector_work") == 1
            with database.pool.connection() as connection:
                row = connection.execute(
                    "SELECT kind, lane, due_at <= clock_timestamp(), league_history_status FROM collector_work"
                ).fetchone()
                assert row == ("initial_collection", "interactive", True, "pending")
            collector = CollectorDatabase(info)
            try:
                assert len(collector.pending_intents(10, interactive=True)) == 1
                assert collector.pending_intents(10, interactive=False) == []
            finally:
                collector.close()
        finally:
            database.close()


@pytest.mark.parametrize(
    ("tier", "state", "active"),
    [
        ({"id": 105000036, "name": "Legend I"}, "tracking", True),
        ({"id": 105000035, "name": "Legend II"}, "not_in_legend", False),
        (None, "uncertain", False),
        ({"id": 123, "name": "Unknown tier"}, "uncertain", False),
    ],
)
def test_first_profile_retains_real_identity_and_uses_existing_eligibility(
    database_url, archive_server, tier, state, active
):
    with migrated_production_database(
        database_url, include_compact_collector=True
    ) as info:
        database = ApiDatabase(info)
        worker, processor = _processor(info, archive_server)
        try:
            assert submit(database)["state"] == "checking"
            body = json.loads(
                (
                    Path(__file__).parents[1] / "testdata/legend_i_profile_v1.json"
                ).read_bytes()
            )
            body["leagueTier"] = tier
            body["townHallLevel"] = 1
            store_observation(
                info,
                archive_server,
                occurrence_key="lookup-profile",
                endpoint="profile",
                body=json.dumps(body).encode(),
                observed_at=NOW,
                normalized_tag="#2PP",
                parser_version=PROFILE_PARSER_VERSION,
            )
            result = processor.process_once(owner="lookup-test")
            assert result is not None and result.outcome == "processed"
            # Until the weekly league record decides, the page keeps checking.
            assert api_player_lookup.get_lookup(database, "#2PP")["state"] == "checking"
            decide_leagues(worker, NOW)
            lookup = api_player_lookup.get_lookup(database, "#2PP")
            assert lookup["state"] == state
            if not active:
                # Off the board, the page still names the player, and its
                # league when Clash of Clans reported a known one.
                assert lookup["profile"]["name"] == "Synthetic Legend I"
                assert lookup["profile"].get("league") == (
                    tier["name"] if state == "not_in_legend" else None
                )
            assert (
                database.scalar(
                    "SELECT active FROM players WHERE normalized_tag = '#2PP'"
                )
                is active
            )
            assert database.scalar("SELECT count(*) FROM players") == 1
            assert submit(database)["state"] == state
            assert (
                database.scalar(
                    "SELECT count(*) FROM collector_work WHERE kind = 'initial_collection'"
                )
                == 1
            )
        finally:
            worker.close()
            database.close()


@pytest.mark.parametrize("batched", [False, True])
@pytest.mark.parametrize(
    ("tier", "state"),
    [(None, "uncertain"), ({"id": 105000036, "name": "Legend I"}, "tracking")],
)
def test_a_profile_processed_while_the_lookup_reads_is_never_a_failed_check(
    database_url, archive_server, tier, state, batched
):
    # Until 11 Oct 2026 the lookup read "no saved profile" first and "its
    # processing is complete" second, so a profile saved in between read as a
    # failed check, and the page stopped checking on that answer.
    with migrated_production_database(
        database_url, include_compact_collector=True
    ) as info:
        database = ApiDatabase(info)
        worker, processor = _processor(info, archive_server)
        try:
            assert submit(database)["state"] == "checking"
            body = json.loads(
                (
                    Path(__file__).parents[1] / "testdata/legend_i_profile_v1.json"
                ).read_bytes()
            )
            body["leagueTier"] = tier
            observation_id, _job_id = store_observation(
                info,
                archive_server,
                occurrence_key="lookup-profile",
                endpoint="profile",
                body=json.dumps(body).encode(),
                observed_at=NOW,
                normalized_tag="#2PP",
                parser_version=PROFILE_PARSER_VERSION,
            )
            with database.pool.connection() as connection:
                # Collection has finished; only the profile's processing is left.
                connection.execute(
                    """
                    UPDATE collector_work SET profile_observation_id = %s,
                        status = 'complete', completed_at = clock_timestamp()
                    """,
                    (observation_id,),
                )

            class ProcessedAfterFirstRead:
                def __init__(self, connection) -> None:
                    self.connection, self.reads = connection, 0

                def execute(self, *args):
                    self.reads += 1
                    if self.reads == 2:
                        result = processor.process_once(owner="lookup-test")
                        assert result is not None and result.outcome == "processed"
                    return self.connection.execute(*args)

            api = ApiDatabase(as_api_role(info))
            try:
                with api.pool.connection() as connection:
                    reader = ProcessedAfterFirstRead(connection)
                    lookup = (
                        api_player_lookup.read_lookups(reader, ["#2PP"])["#2PP"]
                        if batched else api_player_lookup.read_lookup(reader, "#2PP")
                    )
                # Still checking until the weekly league record decides.
                assert lookup["state"] == "checking"
                decide_leagues(worker, NOW)
                assert api_player_lookup.get_lookup(api, "#2PP")["state"] == state
            finally:
                api.close()
        finally:
            worker.close()
            database.close()


def test_official_not_found_is_distinct_from_transport_failure_and_retries_are_bounded(
    database_url,
):
    with migrated_production_database(
        database_url, include_compact_collector=True
    ) as info:
        database = ApiDatabase(info)
        collector = CollectorDatabase(info)
        try:
            assert submit(database)["state"] == "checking"
            with database.pool.connection() as connection:
                work_id, player_id = connection.execute(
                    "SELECT id, player_id FROM collector_work"
                ).fetchone()
            collector.record_response(
                _handoff(
                    occurrence_key="lookup-404",
                    response_hash=_hash("lookup-404"),
                    player_id=player_id,
                    collector_work_id=work_id,
                    http_status=404,
                )
            )
            assert (
                api_player_lookup.get_lookup(database, "#2PP")["state"] == "not_found"
            )
            assert collector.complete_intent(work_id) is False
            assert submit(database)["state"] == "not_found"
            assert database.scalar("SELECT count(*) FROM collector_work") == 1
            with database.pool.connection() as connection:
                connection.execute(
                    "UPDATE collector_work SET updated_at = clock_timestamp() - interval '31 seconds'"
                )
            assert submit(database)["state"] == "checking"
            assert database.scalar("SELECT count(*) FROM collector_work") == 2
            work_id = database.scalar("SELECT max(id) FROM collector_work")
            collector.fail_intent(work_id, category="provider_failure")
            assert api_player_lookup.get_lookup(database, "#2PP")["state"] == "failed"
            assert database.scalar("SELECT active FROM players") is False
            assert database.scalar("SELECT count(*) FROM player_profile_versions") == 0
        finally:
            collector.close()
            database.close()


def test_name_results_only_include_active_or_historical_players(database_url):
    with migrated_production_database(
        database_url, include_compact_collector=True
    ) as info:
        database = ApiDatabase(info)
        try:
            for tag in ("#2PP", "#8PY", "#2PY"):
                seed_profile(database, tag, 6000)
            with database.pool.connection() as connection:
                connection.execute(
                    "UPDATE players SET active = false, eligibility_state = 'ineligible' WHERE normalized_tag IN ('#8PY', '#2PY')"
                )
                # As the weekly league record decided them.
                connection.execute("DELETE FROM league_week_dirty")
                connection.execute(
                    "DELETE FROM api_player_daily_logs WHERE player_id = (SELECT id FROM players WHERE normalized_tag = '#2PP')"
                )
                connection.execute(
                    "UPDATE api_player_daily_logs SET partial_reasons = '[\"player_not_eligible\"]'::jsonb WHERE player_id = (SELECT id FROM players WHERE normalized_tag = '#2PY')"
                )
            results = api_players.search_known_players(
                database, "Player", now=NOW, freshness_seconds=900
            )
            assert {result["tag"] for result in results} == {"#2PP", "#8PY"}
            assert api_players.search_known_players(
                database, "Player", now=NOW, freshness_seconds=900,
                names=api_players.KnownPlayerNames(),
            ) == results
            assert (
                api_player_lookup.get_lookup(database, "#2PY")["state"]
                == "not_in_legend"
            )
            assert submit(database, "#2PY")["state"] == "not_in_legend"
            assert database.scalar("SELECT count(*) FROM collector_work") == 3
        finally:
            database.close()


def test_name_search_preserves_history_membership_order_and_limit(database_url):
    with migrated_production_database(
        database_url, include_compact_collector=True
    ) as info:
        database = ApiDatabase(info)
        try:
            tags = (
                "#2PP",
                "#2PY",
                "#2PQ",
                "#2PR",
                "#2PV",
                "#2P0",
                "#2P2",
                "#2P8",
                "#2P9",
            )
            for tag in tags:
                seed_profile(database, tag, 6000)
            seed_league_history(database, "#2PV", "202608")
            with database.pool.connection() as connection:
                # The first two matching names must be excluded before LIMIT.
                connection.execute("UPDATE players SET active = false")
                connection.execute(
                    "UPDATE players SET active = true WHERE normalized_tag IN ('#2PP', '#2P8', '#2P9')"
                )
                connection.execute(
                    "UPDATE player_profile_versions SET source_contract_state = 'quarantined' WHERE normalized_tag = '#2P8'"
                )
                connection.execute(
                    "UPDATE players SET current_profile_version_id = NULL WHERE normalized_tag = '#2P9'"
                )
                connection.execute(
                    """
                    UPDATE player_profile_versions SET name = CASE
                        WHEN normalized_tag IN ('#2P0', '#2P2') THEN 'aaa Hiroya'
                        WHEN normalized_tag = '#2PY' THEN 'HIROYA'
                        ELSE 'Hiroya' END
                    """
                )
                connection.execute(
                    """
                    DELETE FROM api_player_daily_logs WHERE player_id IN (
                        SELECT id FROM players
                        WHERE normalized_tag NOT IN ('#2PY', '#2PQ', '#2P2')
                    )
                    """
                )
                connection.execute(
                    """
                    UPDATE api_player_daily_logs
                    SET partial_reasons = '["player_not_eligible"]'::jsonb,
                        battles = CASE WHEN player_id = (
                            SELECT id FROM players WHERE normalized_tag = '#2PQ'
                        ) THEN '[{}]'::jsonb ELSE '[]'::jsonb END
                    WHERE player_id IN (
                        SELECT id FROM players WHERE normalized_tag IN ('#2PQ', '#2P2')
                    )
                    """
                )
                connection.execute(
                    """
                    INSERT INTO player_season_summaries (
                        player_id, official_season_id, projection_version, content_digest
                    ) SELECT id, '202608', 'test', repeat('a', 64)
                      FROM players WHERE normalized_tag = '#2PR'
                    """
                )
                schema = connection.execute("SELECT current_schema()").fetchone()[0]
            reader = ApiDatabase(
                make_conninfo(
                    info,
                    options=f"-c search_path={schema} -c role=clashlens_python_api",
                )
            )
            try:
                names = api_players.KnownPlayerNames()
                for limit in (1, 3, 50):
                    results = api_players.search_known_players(
                        reader, "iRoY", now=NOW, freshness_seconds=900, limit=limit
                    )
                    assert [row["tag"] for row in results] == [
                        "#2PP",
                        "#2PQ",
                        "#2PR",
                        "#2PV",
                        "#2PY",
                    ][:limit]
                    # The header search's held copy finds and orders the same.
                    assert api_players.search_known_players(
                        reader, "iRoY", now=NOW, freshness_seconds=900, limit=limit,
                        names=names,
                    ) == results
            finally:
                reader.close()
        finally:
            database.close()


def test_header_search_holds_names_and_refreshes_them_in_the_background(
    database_url, monkeypatch, capsys
):
    with migrated_production_database(
        database_url, include_compact_collector=True
    ) as info:
        database = ApiDatabase(info)
        try:
            seed_profile(database, "#2PP", 6000)
            reads = []
            read = api_players._read_known_players
            monkeypatch.setattr(
                api_players,
                "_read_known_players",
                lambda *args: reads.append(args[1]) or read(*args),
            )
            clock = [0.0]
            refreshes = []
            names = api_players.KnownPlayerNames(
                60, clock=lambda: clock[0], start=refreshes.append, first_wait=0
            )

            def found(query, now=NOW):
                return [
                    (row["tag"], row["trophies"])
                    for row in api_players.search_known_players(
                        database, query, now=now, freshness_seconds=900, names=names
                    )
                ]

            # No search reads the names: the first starts the read behind it.
            with pytest.raises(CopyBusy):
                found("Player")
            assert len(refreshes) == 1 and reads == []
            refreshes.pop()()
            assert found("Player") == [("#2PP", 6000)]
            seed_profile(database, "#8PY", 6100)
            save_profile_version(database, "#2PP", trophies=6200)
            # Every search in the next minute uses the held names.
            clock[0] = 59.9
            assert found("Player") == found("2PP") == [("#2PP", 6000)]
            assert found("8PY") == []
            assert reads == [NOW]
            # After it, searches still answer at once while one read runs behind.
            clock[0] = 60.0
            assert found("Player") == [("#2PP", 6000)]
            assert found("Player") == [("#2PP", 6000)]
            assert len(refreshes) == 1 and reads == [NOW]
            refreshes.pop()()
            assert found("Player") == [("#2PP", 6200), ("#8PY", 6100)]
            assert reads == [NOW, NOW]
            # Past the next Reset every read of the new Legend day fails, as
            # under the load after a Reset, yet searches answer from the last
            # copy at once. After each failure no search reads again until a
            # wait is over: a minute, then two.
            tomorrow = NOW + timedelta(days=1)
            clock[0] = 300.0
            with psycopg.connect(info) as blocker:
                blocker.execute("LOCK TABLE players IN ACCESS EXCLUSIVE MODE")
                for wait in (60, 120):
                    assert found("Player", tomorrow) == [("#2PP", 6200), ("#8PY", 6100)]
                    refreshes.pop()()
                    for _search in range(20):
                        assert found("Player", tomorrow) == [
                            ("#2PP", 6200), ("#8PY", 6100)
                        ]
                    assert refreshes == []
                    out = capsys.readouterr().out
                    assert out.count('"status": "refresh_failed"') == 1
                    # Each says how old the copy still served is.
                    age = round(clock[0] - 60)
                    assert f'"copy_age_seconds": {age}' in out
                    assert f'"retry_in_seconds": {wait}' in out
                    clock[0] += wait - 0.1
                    assert found("Player", tomorrow) == [("#2PP", 6200), ("#8PY", 6100)]
                    assert refreshes == []
                    clock[0] += 0.1
                assert reads == [NOW, NOW, tomorrow, tomorrow]
            seed_profile(database, "#9PY", 6300)
            assert found("Player", tomorrow) == [("#2PP", 6200), ("#8PY", 6100)]
            refreshes.pop()()
            assert found("Player", tomorrow) == [
                ("#9PY", 6300), ("#2PP", 6200), ("#8PY", 6100)
            ]
            # A day after its read the copy is no longer served: the search
            # is refused as busy while the read it started runs behind.
            clock[0] += 24 * 60 * 60
            with pytest.raises(CopyBusy):
                found("Player", tomorrow)
            assert len(refreshes) == 1
            # That read fails too: searches are refused as busy without
            # reading again until its wait is over.
            with psycopg.connect(info) as blocker:
                blocker.execute("LOCK TABLE players IN ACCESS EXCLUSIVE MODE")
                refreshes.pop()()
            for _search in range(5):
                with pytest.raises(CopyBusy):
                    found("Player", tomorrow)
            assert refreshes == []
            clock[0] += 60
            with pytest.raises(CopyBusy):
                found("Player", tomorrow)
            assert len(refreshes) == 1
        finally:
            database.close()


def test_name_search_lower_cases_greek_capitals_as_the_database_does(database_url):
    with migrated_production_database(
        database_url, include_compact_collector=True
    ) as info:
        database = ApiDatabase(info)
        try:
            seed_profile(database, "#2PP", 6000)
            seed_profile(database, "#2PY", 6100)
            with database.pool.connection() as connection:
                connection.execute(
                    "UPDATE player_profile_versions SET name = CASE normalized_tag"
                    " WHEN '#2PP' THEN 'ΝΙΚΟΣ' ELSE 'ΝΙΚΟΣ ΠΑΠΑΣ' END"
                )
            # Its final capital sigma matches the name's, exactly and as the
            # start of a longer name, in the header's held copy and without it.
            for names in (None, api_players.KnownPlayerNames()):
                results = api_players.search_known_players(
                    database, "ΝΙΚΟΣ", now=NOW, freshness_seconds=900, names=names
                )
                assert [(row["tag"], row["name"]) for row in results] == [
                    ("#2PP", "ΝΙΚΟΣ"),
                    ("#2PY", "ΝΙΚΟΣ ΠΑΠΑΣ"),
                ]
        finally:
            database.close()


@pytest.mark.parametrize("query", ["%", "_", "\\", "東京"])
def test_name_search_matches_literal_substrings_and_ignores_old_names(
    database_url, query
):
    with migrated_production_database(
        database_url, include_compact_collector=True
    ) as info:
        database = ApiDatabase(info)
        try:
            seed_profile(database, "#2PP", 6000)
            seed_profile(database, "#2PY", 6100)
            with database.pool.connection() as connection:
                connection.execute(
                    "UPDATE player_profile_versions SET name = %s",
                    (f"Before {query} After",),
                )
                current_id = connection.execute(
                    """
                    INSERT INTO player_profile_versions (
                        player_id, observation_id, normalized_tag, endpoint_version,
                        schema_version, parser_version, observed_at, source_http_status,
                        name, trophies, league_tier_id, league_tier_name,
                        eligibility_state, profile_json
                    ) SELECT player_id, observation_id, normalized_tag, endpoint_version,
                             schema_version, 'search-test-current', observed_at, 200,
                             'Renamed', trophies, league_tier_id, league_tier_name,
                             eligibility_state, profile_json
                      FROM player_profile_versions WHERE normalized_tag = '#2PY'
                    RETURNING id
                    """
                ).fetchone()[0]
                connection.execute(
                    "UPDATE players SET current_profile_version_id = %s WHERE normalized_tag = '#2PY'",
                    (current_id,),
                )
            results = api_players.search_known_players(
                database, query, now=NOW, freshness_seconds=900
            )
            assert [row["tag"] for row in results] == ["#2PP"]
            assert results[0]["name"] == f"Before {query} After"
            assert api_players.search_known_players(
                database, query, now=NOW, freshness_seconds=900,
                names=api_players.KnownPlayerNames(),
            ) == results
        finally:
            database.close()


@pytest.mark.parametrize(
    "processing", ["pending", "leased", "waiting_retry", "waiting_dependency"]
)
@pytest.mark.parametrize("endpoint", ["battle_log", "league_history"])
def test_ancillary_failure_waits_for_profile_processing_without_recollecting(
    database_url, processing, endpoint
):
    with migrated_production_database(
        database_url, include_compact_collector=True
    ) as info:
        database = ApiDatabase(info)
        collector = CollectorDatabase(info)
        try:
            assert submit(database)["state"] == "checking"
            with database.pool.connection() as connection:
                work_id, player_id = connection.execute(
                    "SELECT id, player_id FROM collector_work"
                ).fetchone()
            collector.record_response(
                _handoff(
                    occurrence_key="lookup-profile",
                    response_hash=_hash("lookup-profile"),
                    player_id=player_id,
                    collector_work_id=work_id,
                )
            )
            assert collector.fail_intent(work_id, category=f"{endpoint}_failure")
            with database.pool.connection() as connection:
                connection.execute(
                    """
                    UPDATE python_processing_jobs SET status = %s,
                        lease_owner = CASE WHEN %s = 'leased' THEN 'lookup-test' END,
                        lease_token = CASE WHEN %s = 'leased' THEN gen_random_uuid() END,
                        lease_expires_at = CASE WHEN %s = 'leased'
                            THEN clock_timestamp() + interval '60 seconds' END
                    WHERE observation_id = (
                        SELECT profile_observation_id FROM collector_work WHERE id = %s
                    ) AND work_type = 'process_observation'
                    """,
                    (processing, processing, processing, processing, work_id),
                )
                connection.execute(
                    "UPDATE collector_work SET updated_at = clock_timestamp() - interval '31 seconds' WHERE id = %s",
                    (work_id,),
                )
            assert api_player_lookup.get_lookup(database, "#2PP")["state"] == "checking"
            assert submit(database)["state"] == "checking"
            assert database.scalar("SELECT count(*) FROM collector_work") == 1
            with database.pool.connection() as connection:
                connection.execute(
                    """
                    UPDATE python_processing_jobs SET status = 'failed',
                        lease_owner = NULL, lease_token = NULL, lease_expires_at = NULL
                    WHERE work_type = 'process_observation'
                    """
                )
            assert api_player_lookup.get_lookup(database, "#2PP")["state"] == "failed"
        finally:
            collector.close()
            database.close()


def test_lookup_still_fails_and_retries_after_its_finished_job_is_cleaned_up(
    database_url,
):
    with migrated_production_database(
        database_url, include_compact_collector=True
    ) as info:
        database = ApiDatabase(info)
        collector = CollectorDatabase(info)
        try:
            assert submit(database)["state"] == "checking"
            with database.pool.connection() as connection:
                work_id, player_id = connection.execute(
                    "SELECT id, player_id FROM collector_work"
                ).fetchone()
            collector.record_response(
                _handoff(
                    occurrence_key="lookup-cleaned",
                    response_hash=_hash("lookup-cleaned"),
                    player_id=player_id,
                    collector_work_id=work_id,
                )
            )
            with database.pool.connection() as connection:
                # Collection and processing finished without a profile, three days ago.
                connection.execute(
                    """
                    UPDATE python_processing_jobs SET status = 'complete',
                        completed_at = clock_timestamp() - interval '3 days',
                        updated_at = clock_timestamp() - interval '3 days'
                    """
                )
                connection.execute(
                    """
                    UPDATE collector_work SET status = 'complete',
                        completed_at = clock_timestamp() - interval '3 days',
                        updated_at = clock_timestamp() - interval '3 days'
                    """
                )
            assert api_player_lookup.get_lookup(database, "#2PP")["state"] == "failed"
            with database.pool.connection() as connection:
                assert connection.execute(
                    "SELECT deleted FROM clashlens_prune_finished_jobs(48, 1000, true)"
                ).fetchone()[0] == 1
            assert api_player_lookup.get_lookup(database, "#2PP")["state"] == "failed"
            assert submit(database)["state"] == "checking"
            assert database.scalar("SELECT count(*) FROM collector_work") == 2
        finally:
            collector.close()
            database.close()


def _process_profile(info, archive_server, processor, key, **changes) -> None:
    body = json.loads(
        (Path(__file__).parents[1] / "testdata/legend_i_profile_v1.json").read_bytes()
    )
    body.update(changes)
    # A profile at 5,000 queues earlier days, so process this profile's own job.
    _, job = store_observation(
        info,
        archive_server,
        occurrence_key=key,
        endpoint="profile",
        body=json.dumps(body).encode(),
        observed_at=NOW,
        normalized_tag=body["tag"],
        parser_version=PROFILE_PARSER_VERSION,
    )
    result = processor.process_job(job, owner="lookup-test")
    assert result is not None and result.outcome == "processed"
    decide_leagues(processor.database, NOW)


def _claim(info) -> list:
    claim_at = datetime(2020, 9, 11, 4, tzinfo=UTC)
    with psycopg.connect(info) as connection:
        connection.execute("UPDATE players SET next_due_at = %s", (claim_at,))
    collector = CollectorDatabase(info)
    try:
        return collector.claim_due_players(10, now=claim_at)
    finally:
        collector.close()


def test_season_zero_player_at_5000_has_a_page_and_ranks_until_a_legend_battle(
    database_url, archive_server
):
    with migrated_production_database(
        database_url, include_compact_collector=True
    ) as info:
        database = ApiDatabase(info)
        worker, processor = _processor(info, archive_server)
        try:
            assert submit(database)["state"] == "checking"
            _process_profile(
                info, archive_server, processor, "season-0",
                trophies=5000, currentLeagueSeasonId=0,
            )

            # With no Legend battle yet the player has not played: nothing
            # to explain, so the page shows them at 5,000.
            assert api_player_lookup.get_lookup(database, "#2PP") == {
                "tag": "#2PP", "state": "tracking",
            }
            # Collection continues.
            assert [work.normalized_tag for work in _claim(info)] == ["#2PP"]
            with database.pool.connection() as page_connection:
                page = api_players.read_player_page(
                    page_connection, "#2PP", now=NOW, freshness_seconds=900
                )
            assert (page["trophies"], page["season_reset_pending"]) == (5000, False)
            # Its trophies reach no search, but it ranks at 5,000 on the Live
            # Leaderboard.
            assert api_players.search_known_players(
                database, "Synthetic", now=NOW, freshness_seconds=900
            ) == []

            def on_board() -> bool:
                # After the worker saves who the board ranks at 5,000 unplayed.
                with database.pool.connection() as connection:
                    live_board.save_live_unplayed(connection, NOW)
                board = api_leaderboard.get_live_leaderboard(database, limit=50, now=NOW)
                return '"tag": "#2PP", "name": "Synthetic Legend I", "trophies": 5000' in json.dumps(board)

            assert on_board()
            assert "reason" not in submit(database)

            season_start = ranked_day_for(datetime.now(UTC)).season_start

            def publish_day(version: int, battles: str) -> str:
                with database.pool.connection() as connection:
                    # A public day of this Season names its Legend I week;
                    # the week's own row is left out here.
                    connection.execute("SET LOCAL session_replication_role = replica")
                    connection.execute(
                        """
                        INSERT INTO api_player_daily_logs (
                            player_id, ranked_day_start, version, state, coverage, battles,
                            week_start, league
                        )
                        SELECT id, %s, %s, 'Live', 'partial', %s,
                               clashlens_week_start(%s), 'legend_i' FROM players
                        """,
                        (season_start, version, battles, season_start),
                    )
                return api_player_lookup.get_lookup(database, "#2PP").get("reason")

            # A battle a newer result moved out of this Season does not count.
            assert publish_day(1, "[{}]") == "season_unconfirmed"
            assert publish_day(2, "[]") is None
            # A recorded Legend battle this Season means the Season is the problem.
            assert publish_day(3, "[{}]") == "season_unconfirmed"
            # A Legend battle since they were first seen in Legend I takes it
            # off the board.
            with database.pool.connection() as connection:
                connection.execute(
                    """
                    INSERT INTO api_player_daily_logs (
                        player_id, ranked_day_start, version, state, coverage, battles
                    )
                    SELECT id, %s, 1, 'Live', 'partial', '[{}]' FROM players
                    """,
                    (ranked_day_for(NOW).start,),
                )
            assert not on_board()

            _process_profile(info, archive_server, processor, "valid", trophies=5040)

            assert api_player_lookup.get_lookup(database, "#2PP") == {
                "tag": "#2PP", "state": "tracking",
            }
            with database.pool.connection() as page_connection:
                page = api_players.read_player_page(
                    page_connection, "#2PP", now=NOW, freshness_seconds=900
                )
            assert page is not None and page["trophies"] == 5040

            # A later Season 0 profile is explained, but keeps the accepted
            # history and never becomes current.
            _process_profile(
                info, archive_server, processor, "season-0-again",
                trophies=5000, currentLeagueSeasonId=0,
                previousLeagueSeasonId=1783918800,
            )
            assert api_player_lookup.get_lookup(database, "#2PP") == {
                "tag": "#2PP",
                "state": "tracking",
                "reason": "season_unconfirmed",
                "profile": {
                    "name": "Synthetic Legend I", "clan": "Synthetic Clan",
                    "clan_tag": "#2CLAN", "trophies": 5000,
                },
            }
            with database.pool.connection() as page_connection:
                page = api_players.read_player_page(
                    page_connection, "#2PP", now=NOW, freshness_seconds=900
                )
            assert (page["trophies"], page["clan"], page["clan_tag"]) == (
                5040, "Synthetic Clan", "#2CLAN"
            )
        finally:
            worker.close()
            database.close()


@pytest.mark.parametrize("accepted_before", [False, True])
@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"leagueTier": {"id": 123, "name": "Unknown tier"}}, "unknown_tier"),
        ({"currentLeagueSeasonId": ""}, "profile_rejected"),
        ({"currentLeagueSeasonId": "00"}, "profile_rejected"),
        ({"currentLeagueSeasonId": False}, "profile_rejected"),
    ],
)
def test_other_rejected_profiles_get_their_own_explanation(
    database_url, archive_server, changes, reason, accepted_before
):
    with migrated_production_database(
        database_url, include_compact_collector=True
    ) as info:
        database = ApiDatabase(info)
        worker, processor = _processor(info, archive_server)
        try:
            assert submit(database)["state"] == "checking"
            # A confirmed Legend I player whose newest profile is unusable,
            # with or without an older accepted profile.
            _process_profile(
                info, archive_server, processor, "first",
                **({} if accepted_before else {"currentLeagueSeasonId": 0}),
            )
            _process_profile(info, archive_server, processor, "rejected", **changes)

            lookup = api_player_lookup.get_lookup(database, "#2PP")

            assert lookup == {"tag": "#2PP", "state": "tracking", "reason": reason}
            with database.pool.connection() as page_connection:
                page = api_players.read_player_page(
                    page_connection, "#2PP", now=NOW, freshness_seconds=900
                )
            # The older accepted profile stays saved, never replaced.
            assert (page and page["trophies"]) == (6123 if accepted_before else None)
        finally:
            worker.close()
            database.close()


def test_a_page_of_lookups_answers_as_each_tags_signed_route_in_five_reads(
    database_url, archive_server
):
    """A page of players reads their lookups together, not one by one, and
    each answer is the one that tag's own lookup route gives, both read with
    the website's database account."""
    with migrated_production_database(
        database_url, include_compact_collector=True
    ) as info:
        database = ApiDatabase(info)
        api = ApiDatabase(as_api_role(info))
        worker, processor = _processor(info, archive_server)
        try:
            assert submit(database, "#2PP")["state"] == "checking"
            _process_profile(info, archive_server, processor, "legend")
            for tag, changes in (
                ("#8QQ", {"currentLeagueSeasonId": ""}),
                ("#9RR", {"leagueTier": {"id": 123, "name": "Unknown tier"}}),
            ):
                assert submit(database, tag)["state"] == "checking"
                _process_profile(info, archive_server, processor, f"{tag}-before", tag=tag)
                _process_profile(info, archive_server, processor, f"{tag}-after",
                                 tag=tag, **changes)
            for tag in ("#2LL", "#2GG"):
                assert submit(database, tag)["state"] == "checking"
                _process_profile(info, archive_server, processor, f"{tag}-season-0",
                                 tag=tag, trophies=5000, currentLeagueSeasonId=0)
            with database.pool.connection() as connection:
                connection.execute("SET LOCAL session_replication_role = replica")
                connection.execute(
                    """
                    INSERT INTO api_player_daily_logs (
                        player_id, ranked_day_start, version, state, coverage, battles,
                        week_start, league
                    )
                    SELECT id, %(start)s, 1, 'Live', 'partial', '[{}]',
                           clashlens_week_start(%(start)s), 'legend_i'
                    FROM players WHERE normalized_tag = '#2GG'
                    """,
                    {"start": ranked_day_for(datetime.now(UTC)).season_start},
                )
            assert submit(database, "#8PY")["state"] == "checking"
            titan_body = json.loads(
                (Path(__file__).parents[1] / "testdata/legend_i_profile_v1.json").read_bytes()
            )
            titan_body.update(
                tag="#8PY",
                leagueTier={"id": 105000035, "name": "Legend II"},
                trophies=4890,
            )
            _, titan_job = store_observation(
                info,
                archive_server,
                occurrence_key="titan",
                endpoint="profile",
                body=json.dumps(titan_body).encode(),
                observed_at=NOW,
                normalized_tag="#8PY",
                parser_version=PROFILE_PARSER_VERSION,
            )
            titan_result = processor.process_job(titan_job, owner="lookup-test")
            assert titan_result is not None and titan_result.outcome == "processed"
            decide_leagues(processor.database, NOW)
            assert submit(database, "#9PQ")["state"] == "checking"

            tags = ["#2PP", "#8QQ", "#9RR", "#2LL", "#2GG", "#8PY", "#9PQ", "#QQQ"]
            with api.pool.connection() as connection:
                queries = 0
                original_execute = connection.execute

                def counting_execute(*args, **kwargs):
                    nonlocal queries
                    queries += 1
                    return original_execute(*args, **kwargs)

                connection.execute = counting_execute
                try:
                    batched = api_player_lookup.read_lookups(connection, tags)
                finally:
                    connection.execute = original_execute
            app = create_app(api, keys={("typescript-website", "current"): TS_CURRENT},
                             clock=lambda: NOW_SECONDS, now=lambda: NOW)
            routed = {}
            with TestClient(app) as client:
                for tag in tags:
                    target = f"/v1/players/%23{tag[1:]}/lookup"
                    response = client.get(target, headers=signed_headers(target))
                    assert response.status_code == 200, response.text
                    routed[tag] = response.json()

            assert routed == batched == {
                "#2PP": {"tag": "#2PP", "state": "tracking"},
                "#8QQ": {"tag": "#8QQ", "state": "tracking", "reason": "profile_rejected"},
                "#9RR": {"tag": "#9RR", "state": "tracking", "reason": "unknown_tier"},
                "#2LL": {"tag": "#2LL", "state": "tracking"},
                "#2GG": {
                    "tag": "#2GG",
                    "state": "tracking",
                    "reason": "season_unconfirmed",
                    "profile": {
                        "name": "Synthetic Legend I", "clan": "Synthetic Clan",
                        "clan_tag": "#2CLAN", "trophies": 5000,
                    },
                },
                "#8PY": {
                    "tag": "#8PY",
                    "state": "not_in_legend",
                    "profile": {
                        "name": "Synthetic Legend I", "clan": "Synthetic Clan",
                        "clan_tag": "#2CLAN", "trophies": 4890, "league": "Legend II",
                    },
                },
                "#9PQ": {"tag": "#9PQ", "state": "checking"},
                "#QQQ": {"tag": "#QQQ", "state": "unknown"},
            }
            assert queries == 5
        finally:
            worker.close()
            api.close()
            database.close()


def test_lookups_of_unplayed_season_zero_players_check_them_together(
    database_url, archive_server
):
    """A page of Legend I players whose newest profile names Season 0 at
    5,000, none of whom has played, such as a Crew's, asks whether they have
    played in one read for all of them: three cards take as many reads as
    one, and a page with no cards takes none."""
    tags = ["#2PP", "#8PY", "#9PQ"]
    with migrated_production_database(
        database_url, include_compact_collector=True
    ) as info:
        database = ApiDatabase(info)
        worker, processor = _processor(info, archive_server)
        try:
            for tag in tags:
                assert submit(database, tag)["state"] == "checking"
                _process_profile(
                    info, archive_server, processor, f"season-0-{tag}",
                    tag=tag, trophies=5000, currentLeagueSeasonId=0,
                )
            api = ApiDatabase(as_api_role(info))
            with api.pool.connection() as connection:
                reads = 0
                original_execute = connection.execute

                def counting_execute(*args, **kwargs):
                    nonlocal reads
                    reads += 1
                    return original_execute(*args, **kwargs)

                connection.execute = counting_execute
                try:
                    one = api_player_lookup.read_lookups(connection, tags[:1])
                    one_reads, reads = reads, 0
                    many = api_player_lookup.read_lookups(connection, tags)
                    many_reads, reads = reads, 0
                    none = api_player_lookup.read_lookups(connection, [])
                    none_reads = reads
                finally:
                    connection.execute = original_execute
            api.close()
        finally:
            worker.close()
            database.close()

    assert one == {"#2PP": {"tag": "#2PP", "state": "tracking"}}
    assert many == {tag: {"tag": tag, "state": "tracking"} for tag in tags}
    assert none == {}
    assert (many_reads, none_reads) == (one_reads, 0)


def test_a_reading_processed_late_stays_newest_after_a_check_confirms_the_older_one(
    database_url, archive_server
):
    """The newest profile is the one sighted last, then the highest profile
    number. A Legend II player is read at 4,890 trophies, then at 4,922, then
    at 4,890 again. That last check confirms the 4,890 profile before the
    4,922 reading is processed, so 4,922 never becomes current, yet one
    player's lookup and a page of lookups both show it as the newest."""
    first, raised, back = (NOW - timedelta(minutes=minutes) for minutes in (20, 10, 5))
    body = json.loads(
        (Path(__file__).parents[1] / "testdata/legend_i_profile_v1.json").read_bytes()
    )
    body.update(tag="#8PY", leagueTier={"id": 105000035, "name": "Legend II"})
    with migrated_production_database(
        database_url, include_compact_collector=True
    ) as info:
        database = ApiDatabase(info)
        worker, processor = _processor(info, archive_server)
        collector = CollectorDatabase(info)

        def reading(key: str, at: datetime, trophies: int) -> int:
            _, job = store_observation(
                info, archive_server, occurrence_key=key, endpoint="profile",
                body=json.dumps({**body, "trophies": trophies,
                                 "name": "Raised" if key == "raised" else body["name"]}).encode(),
                observed_at=at, normalized_tag="#8PY", parser_version=PROFILE_PARSER_VERSION,
            )
            return job

        def process(job: int) -> None:
            result = processor.process_job(job, owner="lookup-test")
            assert result is not None and result.outcome == "processed"
            decide_leagues(processor.database, NOW)

        try:
            process(reading("first", first, 4890))
            late = reading("raised", raised, 4922)
            unchanged = json.dumps({**body, "trophies": 4890}).encode()
            digest = hashlib.sha256(unchanged).hexdigest()
            with psycopg.connect(info) as connection:
                player_id = connection.execute(
                    "SELECT id FROM players WHERE normalized_tag = '#8PY'"
                ).fetchone()[0]
            collector.record_response(_handoff(
                occurrence_key="back", response_hash=digest, player_id=player_id,
                tag="#8PY", completed_at=back,
                content_fingerprint=content_fingerprint(
                    "profile", unchanged, http_status=200, response_hash=digest
                ),
            ))
            process(late)
            with psycopg.connect(info) as connection:
                current = connection.execute(
                    """
                    SELECT profile.trophies, player.current_profile_confirmed_at
                    FROM players AS player JOIN player_profile_versions AS profile
                      ON profile.id = player.current_profile_version_id
                    WHERE player.id = %s
                    """,
                    (player_id,),
                ).fetchone()
            account = create_owner(database)
            link_player(database, account, "#8PY")
            api = ApiDatabase(as_api_role(info))
            with api.pool.connection() as connection:
                [linked] = api_players.linked_players(connection, account)
                one = api_player_lookup.read_lookup(connection, "#8PY", NOW)
                many = api_player_lookup.read_lookups(connection, ["#8PY"], NOW)
            api.close()
        finally:
            collector.close()
            worker.close()
            database.close()

    assert current == (4890, back)
    assert linked[1:] == ("#8PY", "Raised", "Synthetic Clan", "Legend II")
    assert one == many["#8PY"] == {
        "tag": "#8PY",
        "state": "not_in_legend",
        "profile": {
            "name": "Raised", "clan": "Synthetic Clan",
            "clan_tag": "#2CLAN", "trophies": 4922, "league": "Legend II",
        },
    }


def _searched(connection) -> tuple[int, int, int]:
    """How often this transaction so far searched saved sightings and saved
    Legend day logs, and how many saved profile rows it examined."""
    counts = dict(connection.execute(
        """
        SELECT relname, CASE WHEN relname = 'player_profile_versions'
                             THEN seq_tup_read + COALESCE(idx_tup_fetch, 0)
                             ELSE seq_scan + COALESCE(idx_scan, 0) END
        FROM pg_stat_xact_user_tables
        WHERE relname IN ('player_profile_effects', 'api_player_daily_logs',
                          'player_profile_versions')
        """
    ).fetchall())
    return tuple(
        counts.get(table, 0)
        for table in ("player_profile_effects", "api_player_daily_logs",
                      "player_profile_versions")
    )


def test_a_long_tracked_history_searches_the_sightings_of_two_profiles(
    database_url, archive_server
):
    """Production's lookups searched the sightings of every profile a player
    ever had, up to 1,080 for one player, to find the newest. A tracked
    player whose current profile was sighted after every rejected one is
    tracked as usual whichever accepted profile is newest. Of this player's
    60 readings, one rejected, the one-player lookup and a page of lookups
    each still examine every profile row, the current one again and one to
    see that any is saved, but search the sightings of only the current and
    the rejected profile, and no saved Legend day log. Read by index, as
    production reads."""
    readings = 60
    body = json.loads(
        (Path(__file__).parents[1] / "testdata/legend_i_profile_v1.json").read_bytes()
    )
    with migrated_production_database(
        database_url, include_compact_collector=True
    ) as info:
        database = ApiDatabase(info)
        api = ApiDatabase(as_api_role(info))
        worker, processor = _processor(info, archive_server)
        try:
            assert submit(database)["state"] == "checking"
            for reading in range(readings):
                rejected = {"currentLeagueSeasonId": ""} if reading == readings // 2 else {}
                _, job = store_observation(
                    info, archive_server, occurrence_key=f"reading-{reading}",
                    endpoint="profile",
                    body=json.dumps({**body, "trophies": 5000 + 10 * reading, **rejected}).encode(),
                    observed_at=NOW - timedelta(minutes=readings - reading),
                    normalized_tag="#2PP", parser_version=PROFILE_PARSER_VERSION,
                )
                result = processor.process_job(job, owner="lookup-test")
                assert result is not None and result.outcome == "processed"
            decide_leagues(processor.database, NOW)
            with psycopg.connect(info, autocommit=True) as connection:
                connection.execute("ANALYZE")
            with api.pool.connection() as connection:
                connection.execute("SET LOCAL enable_seqscan = off")
                before = _searched(connection)
                one = api_player_lookup.read_lookup(connection, "#2PP", NOW)
                between = _searched(connection)
                many = api_player_lookup.read_lookups(connection, ["#2PP"], NOW)
                after = _searched(connection)
        finally:
            worker.close()
            api.close()
            database.close()

    assert one == many["#2PP"] == {"tag": "#2PP", "state": "tracking"}
    for start, end in ((before, between), (between, after)):
        sightings, logs, profile_rows = (b - a for a, b in zip(start, end, strict=True))
        assert (sightings, logs) == (2, 0)
        assert profile_rows <= readings + 2


def test_a_tracked_players_rejected_reading_is_newest_until_an_accepted_one_is_processed(
    database_url, archive_server
):
    """A tracked player is read at 5,000, rejected at 5,010, then read at
    5,020. A check repeating the 5,000 answer confirms that profile before the
    5,020 reading is processed, so 5,020 never becomes current. The
    confirmation is not a sighting: the rejected reading is newest until the
    5,020 one is processed, then the player is tracked as usual, for one
    player's lookup and a page of lookups alike, read with the website's
    database account."""
    first, rejected, raised, back = (NOW - timedelta(minutes=minutes) for minutes in (20, 15, 10, 5))
    body = json.loads(
        (Path(__file__).parents[1] / "testdata/legend_i_profile_v1.json").read_bytes()
    )
    with migrated_production_database(
        database_url, include_compact_collector=True
    ) as info:
        database = ApiDatabase(info)
        api = ApiDatabase(as_api_role(info))
        worker, processor = _processor(info, archive_server)
        collector = CollectorDatabase(info)

        def reading(key: str, at: datetime, **changes) -> int:
            _, job = store_observation(
                info, archive_server, occurrence_key=key, endpoint="profile",
                body=json.dumps({**body, **changes}).encode(), observed_at=at,
                normalized_tag="#2PP", parser_version=PROFILE_PARSER_VERSION,
            )
            return job

        def process(job: int) -> None:
            result = processor.process_job(job, owner="lookup-test")
            assert result is not None and result.outcome == "processed"
            decide_leagues(processor.database, NOW)

        def lookups() -> tuple[dict, dict]:
            with api.pool.connection() as connection:
                return (
                    api_player_lookup.read_lookup(connection, "#2PP", NOW),
                    api_player_lookup.read_lookups(connection, ["#2PP"], NOW)["#2PP"],
                )

        try:
            assert submit(database)["state"] == "checking"
            process(reading("first", first, trophies=5000))
            process(reading("rejected", rejected, trophies=5010, currentLeagueSeasonId=""))
            late = reading("raised", raised, trophies=5020)
            unchanged = json.dumps({**body, "trophies": 5000}).encode()
            digest = hashlib.sha256(unchanged).hexdigest()
            with psycopg.connect(info) as connection:
                player_id = connection.execute(
                    "SELECT id FROM players WHERE normalized_tag = '#2PP'"
                ).fetchone()[0]
            collector.record_response(_handoff(
                occurrence_key="back", response_hash=digest, player_id=player_id,
                tag="#2PP", completed_at=back,
                content_fingerprint=content_fingerprint(
                    "profile", unchanged, http_status=200, response_hash=digest
                ),
            ))
            confirmed = lookups()
            process(late)
            with psycopg.connect(info) as connection:
                current = connection.execute(
                    """
                    SELECT profile.trophies, player.current_profile_confirmed_at
                    FROM players AS player JOIN player_profile_versions AS profile
                      ON profile.id = player.current_profile_version_id
                    WHERE player.id = %s
                    """,
                    (player_id,),
                ).fetchone()
            processed = lookups()
        finally:
            api.close()
            collector.close()
            worker.close()
            database.close()

    assert current == (5000, back)
    assert confirmed == (
        {"tag": "#2PP", "state": "tracking", "reason": "profile_rejected"},
    ) * 2
    assert processed == ({"tag": "#2PP", "state": "tracking"},) * 2
