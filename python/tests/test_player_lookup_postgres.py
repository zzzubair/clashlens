from __future__ import annotations

import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest
from api_db_public_ops_support import (
    NOW,
    anonymous_binding,
    save_profile_version,
    seed_league_history,
    seed_profile,
)
from api_migration_support import migrated_production_database
from collector_db_postgres_support import _handoff, _hash
from domain_test_support import _processor, decide_leagues, store_observation
from freshness_metrics_postgres_support import seed_check
from psycopg.conninfo import make_conninfo
from test_reset_history_reads_postgres import _history_rows

from clashlens import (
    api_leaderboard,
    api_player_lookup,
    api_player_view,
    api_players,
    live_board,
)
from clashlens.api_db import ApiDatabase
from clashlens.api_player_view import read_player_view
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


@pytest.mark.parametrize(
    ("tier", "state"),
    [(None, "uncertain"), ({"id": 105000036, "name": "Legend I"}, "tracking")],
)
def test_a_profile_processed_while_the_lookup_reads_is_never_a_failed_check(
    database_url, archive_server, tier, state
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

            with database.pool.connection() as connection:
                lookup = api_player_lookup.read_lookup(
                    ProcessedAfterFirstRead(connection), "#2PP"
                )
            # Still checking until the weekly league record decides.
            assert lookup["state"] == "checking"
            decide_leagues(worker, NOW)
            assert api_player_lookup.get_lookup(database, "#2PP")["state"] == state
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
        normalized_tag="#2PP",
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


def _record_check(info, minute, body, observation) -> None:
    """The collector's record of a check at ``minute``: ``observation`` is the
    response it saved, or the one it found unchanged."""
    status, digest = 404 if body is None else 200, _hash(f"reading-{minute}")
    tier = (body or LEGEND_I)["leagueTier"]
    with psycopg.connect(info) as connection:
        player_id = connection.execute("SELECT id FROM players").fetchone()[0]
        CollectorDatabase._upsert_response_state(
            connection,
            _handoff(
                occurrence_key=f"reading-{minute}", player_id=player_id,
                response_hash=digest, completed_at=NOW + timedelta(minutes=minute),
                http_status=status, content_fingerprint=content_fingerprint(
                    "profile", json.dumps(body or {}).encode(), http_status=status,
                    response_hash=digest, tier_names=[(tier["id"], tier["name"])],
                ),
            ),
            observation,
        )


def _read_profile(
    info, archive_server, worker, processor, minute, body, *, process=True
) -> int:
    """One more reading of #2PP, as the collector records it, and its id;
    ``body`` None is a "not found" answer."""
    observation, job = store_observation(
        info, archive_server, occurrence_key=f"reading-{minute}",
        endpoint="profile", body=json.dumps(body or {}).encode(),
        observed_at=NOW + timedelta(minutes=minute), normalized_tag="#2PP",
        http_status=404 if body is None else 200,
        parser_version=PROFILE_PARSER_VERSION,
    )
    _record_check(info, minute, body, observation)
    if process:
        processor.process_job(job, owner="lookup-test")
        decide_leagues(worker, NOW)
    return observation


LEGEND_I = json.loads(
    (Path(__file__).parents[1] / "testdata/legend_i_profile_v1.json").read_bytes()
)


def test_a_lookup_names_the_last_processed_reading_even_of_an_older_profile(
    database_url, archive_server
):
    """A profile seen before is saved once and sighted again, so the newest
    reading can show an older profile than the one saved last. Once a check at
    minute 9 finds the player still "After", a response from minute 7 saved
    late changes neither the lookup nor the worker's current profile."""
    legend_ii = {**LEGEND_I, "leagueTier": {"id": 105000035, "name": "Legend II"}}
    after = {**legend_ii, "name": "After"}
    with migrated_production_database(
        database_url, include_compact_collector=True
    ) as info:
        database = ApiDatabase(info)
        worker, processor = _processor(info, archive_server)

        def named() -> str:
            return api_player_lookup.get_lookup(database, "#2PP")["profile"]["name"]

        def read(minute: int, name: str | None, *, process: bool = True) -> str:
            """The name the lookup gives after one more reading."""
            _read_profile(
                info, archive_server, worker, processor, minute,
                name and {**legend_ii, "name": name}, process=process,
            )
            return named()

        try:
            assert read(0, "Before") == "Before"
            assert read(1, "After") == "After"
            assert read(2, "Before") == "Before"
            assert database.scalar("SELECT count(*) FROM player_profile_versions") == 2
            assert read(3, "Waiting", process=False) == "Before"
            assert read(4, None) == "Before"
            seen = _read_profile(info, archive_server, worker, processor, 6, after)
            _record_check(info, 9, after, seen)
            assert named() == "After"
            assert read(7, "Before") == "After"
            assert database.scalar(
                "SELECT version.name FROM players AS player JOIN player_profile_versions"
                " AS version ON version.id = player.current_profile_version_id"
            ) == "After"
            assert read(10, "Before") == "Before"
        finally:
            worker.close()
            database.close()


def test_a_rejected_reading_yields_to_an_accepted_one_saved_late(
    database_url, archive_server
):
    """The game shows Season 0 at minute 0 and still at minute 3. The worker
    accepts neither, so an accepted reading from minute 2 saved late is the
    newest profile, and the player's page needs no explanation."""
    with migrated_production_database(
        database_url, include_compact_collector=True
    ) as info:
        database = ApiDatabase(info)
        worker, processor = _processor(info, archive_server)
        rejected = {**LEGEND_I, "currentLeagueSeasonId": 0}
        try:
            seen = _read_profile(info, archive_server, worker, processor, 0, rejected)
            _record_check(info, 3, rejected, seen)
            before = api_player_lookup.get_lookup(database, "#2PP")
            _read_profile(info, archive_server, worker, processor, 2, LEGEND_I)
            after = api_player_lookup.get_lookup(database, "#2PP")
        finally:
            worker.close()
            database.close()

    assert (before["state"], before["reason"]) == ("tracking", "no_legend_battles")
    assert after == {"tag": "#2PP", "state": "tracking"}


def test_a_long_list_of_players_reads_one_saved_profile_each(database_url):
    """A public profile names up to 500 players from their newest profiles.
    Joined as one table, 100 of them read all 480,000 saved profiles; each needs
    one profile and its last sighting. Their lookups read the same, and the
    saved days only of a Season 0 player, here every tenth."""
    players, history, plans = 200, 40, []
    with migrated_production_database(
        database_url, include_compact_collector=True
    ) as info, psycopg.connect(info, autocommit=True) as connection:
        for statement in (
            "SET session_replication_role = replica",
            f"""INSERT INTO players (id, normalized_tag, active, eligibility_state,
                                     current_profile_version_id)
                OVERRIDING SYSTEM VALUE
                SELECT id, '#P' || id, true, 'eligible', id * 1000
                FROM generate_series(1, {players}) AS id""",
            f"""INSERT INTO player_profile_versions (
                    id, player_id, observation_id, normalized_tag, endpoint_version,
                    schema_version, parser_version, observed_at, source_http_status, name,
                    trophies, league_tier_id, league_tier_name, eligibility_state,
                    current_league_season_id, profile_json, eligibility_reason,
                    source_contract_state)
                OVERRIDING SYSTEM VALUE
                SELECT player.id * 1000 + age, player.id, player.id * 1000 + age,
                       player.normalized_tag, 'v', 's', 'p', now() - age * interval '1 hour',
                       200, 'Name ' || age, 5000, 1, 'Legend I', 'eligible', '2026-07',
                       jsonb_build_object('pad', repeat(md5(age::text), 12)),
                       'confirmed_legend_i', 'accepted'
                FROM players AS player, generate_series(0, {history - 1}) AS age""",
            """INSERT INTO player_profile_effects (
                   profile_version_id, observation_id, effect_kind, observed_at,
                   source_http_status, endpoint_version, schema_version, parser_version)
               SELECT id, observation_id, 'current_profile', observed_at, 200, 'v', 's', 'p'
               FROM player_profile_versions""",
            """INSERT INTO collector_response_state (
                   scope, identity_key, endpoint, player_id, normalized_tag,
                   last_response_hash, last_content_fingerprint, last_occurrence_key,
                   last_applied_occurrence_key, last_seen_at, last_success_at,
                   last_observation_id)
               SELECT 'player', normalized_tag, 'profile', id, normalized_tag,
                      repeat('a', 64), repeat('a', 64), 'x', 'x', now(), now(), id * 1000
               FROM players""",
            """INSERT INTO verified_player_links (
                   player_id, account_id, verification_request_id)
               SELECT id, 1, gen_random_uuid() FROM players""",
            """UPDATE player_profile_versions
               SET current_league_season_id = '0', source_contract_state = 'conflict'
               WHERE id % 10000 = 0""",
            f"""INSERT INTO api_player_daily_logs (
                    player_id, ranked_day_start, ranked_day_end, version, state,
                    coverage, battles)
                SELECT id, start, start + interval '1 day', 1, 'Partial', 'partial', '[{{}}]'
                FROM players, generate_series(
                    '{ranked_day_for(NOW).season_start}'::timestamptz,
                    '{ranked_day_for(NOW).start}'::timestamptz, interval '1 day') AS start""",
            "ANALYZE",
        ):
            connection.execute(statement)
        explaining = SimpleNamespace(execute=lambda sql, params: (plans.append(
            connection.execute(f"EXPLAIN (ANALYZE, FORMAT JSON) {sql}", params)
            .fetchone()[0][0]["Plan"]), connection.execute(sql, params))[1])
        listed = api_players.linked_players(explaining, 1)
        found = api_player_lookup.read_lookups(explaining, [row[1] for row in listed], NOW)
    assert sorted(name for _id, _tag, name, _clan, _league in listed) == ["Name 0"] * players
    named, standing, newest = plans
    assert _history_rows([named]) == 2 * players
    reasons = Counter(lookup.get("reason") for lookup in found.values())
    assert reasons == {None: players * 9 // 10, "season_unconfirmed": players // 10}
    assert _history_rows([standing]) == players
    assert _history_rows([newest]) == 2 * players
    assert _history_rows([newest], ("api_player_daily_logs",)) == players // 10


def test_players_in_every_state_are_looked_up_together(database_url):
    """Each player keeps their own answer however many are asked for, and the
    players the game has confirmed cost two reads in all."""
    outside = {"active": False, "eligibility_state": "ineligible"}
    confirmed = {
        "#2PP": ({}, {}), "#8PY": ({}, {}),
        "#LQ2": ({}, {"source_contract_state": "conflict", "current_league_season_id": "0",
                      "eligibility_reason": "confirmed_legend_i"}),
        "#9PY": ({}, {"eligibility_state": "uncertain"}),
        "#PQ2": ({}, {"source_contract_state": "conflict"}),
        "#YQ2": (outside, {"eligibility_state": "ineligible", "league_tier_name": "Electro League 33"}),
        "#8YY": (outside, {}),
        "#RQ2": ({**outside, "eligibility_state": "uncertain"}, {}),
        "#GQ2": ({**outside, "next_due_at": NOW}, {}),
        "#CQ2": (outside, {}),
    }
    first_checks = {
        "#JQ2": None, "#UQ2": ("pending", None), "#VQ2": ("cancelled", "player_not_found"),
        "#QC2": ("failed", "provider_failure"),
    }
    with migrated_production_database(database_url, include_compact_collector=True) as info:
        database = ApiDatabase(info)
        try:
            for number, tag in enumerate(confirmed):
                seed_profile(database, tag, 5000 + number)
            for tag in ("#CC2", *first_checks):
                submit(database, tag)
            with psycopg.connect(info) as connection:
                for tag, (player, profile) in confirmed.items():
                    for table, changes in (("players", player), ("player_profile_versions", profile)):
                        for column, value in changes.items():
                            connection.execute(
                                f"UPDATE {table} SET {column} = %s WHERE normalized_tag = %s",
                                (value, tag))
                connection.execute("UPDATE players SET active = true WHERE normalized_tag = '#CC2'")
                connection.execute("DELETE FROM league_week_dirty")
                connection.execute(
                    "INSERT INTO league_week_dirty (player_id, week_start, source, failed_at)"
                    " SELECT id, %s, 'profile', CASE normalized_tag WHEN '#8YY' THEN now() END"
                    " FROM players WHERE normalized_tag IN ('#CQ2', '#8YY')",
                    (ranked_day_for(NOW).start,))
                seed_check(connection, "#GQ2", "profile", NOW - timedelta(days=31), not_found=NOW)
                for tag, check in first_checks.items():
                    connection.execute(
                        "UPDATE collector_work SET status = %s, failure_category = %s"
                        " WHERE normalized_tag = %s", (*check, tag),
                    ) if check else connection.execute(
                        "DELETE FROM collector_work WHERE normalized_tag = %s", (tag,))

            class Counted:
                def __init__(self, connection) -> None:
                    self.connection, self.reads = connection, 0

                def execute(self, *args):
                    self.reads += 1
                    return self.connection.execute(*args)

            tags = ["#QQ2", "#CC2", *first_checks, *reversed(confirmed)]
            with database.pool.connection() as connection:
                together = api_player_lookup.read_lookups(connection, tags, NOW)
                alone = [api_player_lookup.read_lookup(connection, tag, NOW) for tag in tags]
                known, everyone, nobody = (Counted(connection) for _ in range(3))
                api_player_lookup.read_lookups(known, [tag for tag in confirmed if tag != "#LQ2"], NOW)
                api_player_lookup.read_lookups(everyone, tags, NOW)
                assert api_player_lookup.read_lookups(nobody, [], NOW) == {}
        finally:
            database.close()
    assert list(together.values()) == alone
    assert list(together) == tags

    def named(tag, trophies, **league):
        return {"name": f"Player {tag}", "clan": None, "clan_tag": None, "trophies": trophies, **league}

    assert together == {tag: {"tag": tag, **answer} for tag, answer in {
        "#2PP": {"state": "tracking"}, "#8PY": {"state": "tracking"},
        "#LQ2": {"state": "tracking", "reason": "no_legend_battles", "profile": named("#LQ2", 5002)},
        "#9PY": {"state": "tracking", "reason": "unknown_tier"},
        "#PQ2": {"state": "tracking", "reason": "profile_rejected"},
        "#YQ2": {"state": "not_in_legend", "profile": named("#YQ2", 5005, league="Electro League 33")},
        "#8YY": {"state": "not_in_legend", "profile": named("#8YY", 5006)},
        "#RQ2": {"state": "uncertain", "profile": named("#RQ2", 5007)},
        "#GQ2": {"state": "tracking"}, "#CQ2": {"state": "checking"},
        "#JQ2": {"state": "unknown"}, "#UQ2": {"state": "checking"},
        "#VQ2": {"state": "not_found"}, "#QC2": {"state": "failed"}, "#QQ2": {"state": "unknown"},
        "#CC2": {"state": "tracking", "reason": "pending"},
    }.items()}
    assert (known.reads, everyone.reads, nobody.reads) == (2, 2 + 1 + len(first_checks), 0)


def test_the_player_page_explains_a_player_as_their_lookup_does(
    database_url, archive_server
):
    """At the time the page is read for, not today's: the last reading's
    Season is in doubt because of a battle in the Season of ``NOW``."""
    with migrated_production_database(
        database_url, include_compact_collector=True
    ) as info:
        database = ApiDatabase(info)
        worker, processor = _processor(info, archive_server)

        def shown(minute: int, *, process: bool = True, **changes) -> tuple:
            """The trophies and lookup the page gets after one more reading."""
            body = {**LEGEND_I, **changes} if changes else None
            _read_profile(
                info, archive_server, worker, processor, minute, body, process=process
            )
            with database.pool.connection() as connection:
                view = read_player_view(
                    connection, "#2PP", now=NOW, freshness_seconds=900,
                    battle_details=False,
                )
                lookup = api_player_lookup.read_lookup(connection, "#2PP", NOW)
            assert view["lookup"] == lookup
            page = view["player"]
            return page and page["trophies"], lookup["state"], lookup.get("reason")

        unknown = {"leagueTier": {"id": 123, "name": "Unknown tier"}}
        try:
            assert shown(0, currentLeagueSeasonId=0, trophies=6000) == (
                None, "tracking", "no_legend_battles"
            )
            assert shown(1, trophies=6100) == (6100, "tracking", None)
            assert shown(2, trophies=6150, **unknown) == (6100, "tracking", "unknown_tier")
            assert shown(3, trophies=6100) == (6100, "tracking", None)
            assert shown(4, process=False, trophies=6200) == (6100, "tracking", None)
            assert shown(5) == (6100, "tracking", None)
            with database.pool.connection() as connection:
                connection.execute(
                    """
                    INSERT INTO api_player_daily_logs (
                        player_id, ranked_day_start, version, state, coverage, battles
                    ) SELECT id, %s, 1, 'Live', 'partial', '[{}]' FROM players
                    """,
                    (ranked_day_for(NOW).season_start,),
                )
            assert shown(6, currentLeagueSeasonId=0, trophies=6000) == (
                6100, "tracking", "season_unconfirmed"
            )
        finally:
            worker.close()
            database.close()


def test_the_page_of_a_season_that_just_ended_has_all_its_days(
    database_url, monkeypatch
):
    """A Discord alert sent after the Reset asks for the ended Season's page
    as of its last moment, when the player's 28 latest days already hold the
    new Season's Day 1. Past Seasons that cannot be read in time, or that a
    slow page leaves no time for, are left out and the rest still answers."""
    season = ranked_day_for(datetime(2026, 8, 20, tzinfo=UTC))
    starts = [season.season_start + n * timedelta(days=1) for n in range(29)]
    last_moment = season.season_end - timedelta(microseconds=1)
    with migrated_production_database(database_url, include_compact_collector=True) as info:
        database = ApiDatabase(info)
        try:
            seed_profile(database, "#2PP", 5900, observed_at=last_moment)
            with database.pool.connection() as connection:
                connection.cursor().executemany(
                    """
                    INSERT INTO api_player_daily_logs (
                        player_id, ranked_day_start, ranked_day_end, official_season_id,
                        season_day_number, version, state, coverage, attack_count, attack_gain
                    ) VALUES (
                        (SELECT id FROM players), %s, %s, %s, %s, 1, 'Complete', 'complete', 8, %s
                    )
                    """,
                    [
                        (day.start, day.end, day.official_season_id, day.day_number, 200 + n)
                        for n, day in enumerate(map(ranked_day_for, starts))
                    ],
                )

            def read() -> dict:
                with database.pool.connection() as connection:
                    return read_player_view(
                        connection, "#2PP", now=last_moment, freshness_seconds=900,
                        battle_details=False,
                    )

            whole = read()
            with psycopg.connect(info) as other:
                other.execute("LOCK TABLE clashking_season_finishes")
                view = read()
            clock = iter((0.0, api_player_view.VIEW_SECONDS))
            monkeypatch.setattr(api_player_view, "monotonic", lambda: next(clock))
            slow = read()
        finally:
            database.close()

    ready = view["player"]["screen_ready"]
    assert ready["season"]["start"] == starts[0].isoformat()
    assert ready["season_day_starts"] == [start.isoformat() for start in reversed(starts[:28])]
    assert [day["ranked_day_start"] for day in ready["days"]] == [
        start.isoformat() for start in reversed(starts)
    ]
    assert ready["days"][-1]["attack_gain"] == 200
    assert view["lookup"]["state"] == "tracking"
    assert whole["past_seasons"] is not None
    assert view == slow == {**whole, "past_seasons": None}
