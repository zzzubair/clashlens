from __future__ import annotations

import dataclasses
import json
from datetime import timedelta

import psycopg
import pytest
from bookkeeping_storage_postgres_support import (
    _visible,
)
from collector_uploads_postgres_support import NOW, _archive_instance, _handoff
from domain_test_support import as_api_role, domain_database, store_observation, text
from reconciliation_postgres_support import (
    BATTLE_FIXTURE,
    DAY_END,
    DAY_START,
    _processor,
    _store_baseline_pair,
)

from clashlens import reconciliation_db, season_retirement
from clashlens.api_db import ApiDatabase
from clashlens.collector_db import CollectorDatabase
from clashlens.collector_uploads import claim_upload, complete_upload


def _log_rows(connection: psycopg.Connection) -> list[tuple]:
    return connection.execute(
        """
        SELECT log.observation_id, source.*
        FROM battle_log_observation_source_rows AS source
        JOIN battle_log_observations AS log ON log.id = source.battle_log_observation_id
        ORDER BY log.observation_id, source.source_row_index
        """
    ).fetchall()


def _ranked_day(connection: psycopg.Connection) -> tuple:
    return connection.execute(
        """
        SELECT version.id, result_hash, state, final_trophies_before_reset,
               attack_count, input_evidence
        FROM ranked_day_versions AS version
        JOIN players AS player ON player.id = version.player_id
        WHERE player.normalized_tag = '#2PP' AND ranked_day_start = %s
        ORDER BY version.version DESC LIMIT 1
        """,
        (DAY_START,),
    ).fetchone()


def test_compact_bookkeeping_keeps_results_pages_and_leaderboard_unchanged(
    database_url: str, archive_server
) -> None:
    """One row per fetch reads, reconciles and publishes like one row per battle."""
    items = json.loads(BATTLE_FIXTURE.read_bytes())["items"]
    first = items[0]
    second = dict(first, opponentPlayerTag="#9PP", stars=2,
                  destructionPercentage=80, battleTimestamp="20260804T130000.000Z")
    fetches = [[first, items[1]], [second, first, items[1]]]
    with domain_database(database_url) as connection_info:
        jobs = list(_store_baseline_pair(
            connection_info, archive_server, key="cut-start", boundary=DAY_START,
            trophies=6000, empty_battle_log=True,
        )[2:])
        bodies = []
        for index, fetch in enumerate(fetches):
            bodies.append(json.dumps({"items": fetch}).encode())
            jobs.append(store_observation(
                connection_info, archive_server,
                occurrence_key=f"cut-fetch-{index}", endpoint="battle_log",
                body=bodies[-1], normalized_tag="#2PP",
                observed_at=DAY_START + timedelta(hours=8 + index * 2),
            )[1])
        jobs.extend(_store_baseline_pair(
            connection_info, archive_server, key="cut-end", boundary=DAY_END,
            trophies=6066, empty_battle_log=True,
        )[2:])
        database, processor = _processor(connection_info, archive_server)
        api = ApiDatabase(as_api_role(connection_info))
        try:
            for job in jobs:
                assert processor.process_job(job, owner="cut").outcome == "processed"
            while processor.process_once(owner="cut-follow-up") is not None:
                pass

            with database.pool.connection() as connection:
                assert connection.execute(
                    """
                    SELECT count(*), sum(cardinality(source_row_ids))
                    FROM battle_payload_row_lists
                    """
                ).fetchone() == (2, 5)
                assert connection.execute(
                    "SELECT count(*) FROM battle_payload_rows"
                ).fetchone()[0] == 0
                # Opponent #8PP is in both fetches but recorded once.
                assert connection.execute(
                    """
                    SELECT count(*), count(DISTINCT (player_id, source_kind))
                    FROM known_player_discoveries
                    """
                ).fetchone() == (2, 2)
                version = connection.execute(
                    """
                    SELECT coverage_evidence, contribution_evidence,
                           input_evidence -> 'contributions'
                    FROM ranked_day_versions WHERE id = %s
                    """,
                    (_ranked_day(connection)[0],),
                ).fetchone()
                assert version[:2] == ([], []) and len(version[2]) == 2
                rows = _log_rows(connection)
                ranked = _ranked_day(connection)
            assert ranked[2:5] == ("Complete", 6066, 2)
            visible = _visible(api)

            # Rows saved before migration 0051 listed one battle per row.
            # Both shapes must read, reconcile and publish identically.
            with database.pool.connection() as connection:
                connection.execute(
                    """
                    INSERT INTO battle_payload_rows (
                        parsed_payload_id, reporting_player_id,
                        source_row_index, source_row_id
                    )
                    SELECT list.parsed_payload_id, list.reporting_player_id,
                           member.position - 1, member.id
                    FROM battle_payload_row_lists AS list
                    CROSS JOIN LATERAL unnest(list.source_row_ids)
                        WITH ORDINALITY AS member (id, position)
                    """
                )
                connection.execute("DELETE FROM battle_payload_row_lists")
                assert _log_rows(connection) == rows
                versions = connection.execute(
                    """
                    SELECT parser_version, processing_version,
                           domain_rule_version, analytics_rule_version
                    FROM ranked_day_versions WHERE id = %s
                    """,
                    (ranked[0],),
                ).fetchone()
                reconciliation_db.recalculate_ranked_day(
                    database, connection,
                    player_id=connection.execute(
                        "SELECT id FROM players WHERE normalized_tag = '#2PP'"
                    ).fetchone()[0],
                    day_start=DAY_START,
                    parser_version=versions[0],
                    processing_version=versions[1],
                    domain_rule_version=versions[2],
                    analytics_rule_version=versions[3],
                )
                assert _ranked_day(connection) == ranked
            assert _visible(api) == visible

            # A repeat of an old-shape payload is not listed a second time.
            _observation, repeat = store_observation(
                connection_info, archive_server,
                occurrence_key="cut-repeat", endpoint="battle_log",
                body=bodies[-1], normalized_tag="#2PP",
                observed_at=DAY_START + timedelta(hours=11),
            )
            assert processor.process_job(repeat, owner="cut").outcome == "processed"
            while processor.process_once(owner="cut-follow-up") is not None:
                pass
            with database.pool.connection() as connection:
                assert connection.execute(
                    "SELECT count(*) FROM battle_payload_row_lists"
                ).fetchone()[0] == 0
                after = _log_rows(connection)
                assert after[: len(rows)] == rows
                assert [row[3] for row in after[len(rows):]] == [0, 1, 2]
        finally:
            api.close()
            database.close()


def test_retiring_a_battle_keeps_the_rest_of_each_listed_fetch(
    database_url: str, archive_server
) -> None:
    items = json.loads(BATTLE_FIXTURE.read_bytes())["items"]
    retired, ignored = items
    live = dict(retired, opponentPlayerTag="#9PP", battleTimestamp="20260804T130000.000Z")
    fetches = [[retired], [retired, ignored], [live, retired, ignored]]
    with domain_database(database_url) as connection_info:
        database, processor = _processor(connection_info, archive_server)
        try:
            for index, fetch in enumerate(fetches):
                _observation, job = store_observation(
                    connection_info, archive_server,
                    occurrence_key=f"retire-fetch-{index}", endpoint="battle_log",
                    body=json.dumps({"items": fetch}).encode(), normalized_tag="#2PP",
                    observed_at=DAY_START + timedelta(hours=8, minutes=index),
                )
                assert processor.process_job(job, owner="retire").outcome == "processed"
            with database.pool.connection() as connection:
                battle_id, source_id = connection.execute(
                    """
                    SELECT evidence.battle_id, evidence.source_row_id
                    FROM battle_evidence AS evidence
                    JOIN legend_battles AS battle ON battle.id = evidence.battle_id
                    JOIN players AS defender ON defender.id = battle.defender_player_id
                    WHERE defender.normalized_tag = '#8PP'
                    """
                ).fetchone()
                assert season_retirement._delete_battles(connection, [battle_id]) == 1
                positions = connection.execute(
                    """
                    SELECT log.observation_id, source.source_row_index, source.outcome
                    FROM battle_log_observation_source_rows AS source
                    JOIN battle_log_observations AS log
                      ON log.id = source.battle_log_observation_id
                    ORDER BY 1, 2
                    """
                ).fetchall()
                assert [(text(row[2]), row[1]) for row in positions] == [
                    ("ignored_non_legend", 1),
                    ("valid_legend", 0),
                    ("ignored_non_legend", 2),
                ]
                # The fetch that held only the retired battle no longer lists it.
                assert connection.execute(
                    "SELECT count(*) FROM battle_payload_row_lists"
                ).fetchone()[0] == 2
                assert connection.execute(
                    "SELECT count(*) FROM battle_source_rows WHERE id = %s", (source_id,)
                ).fetchone()[0] == 0
                connection.rollback()
                listed = connection.execute(
                    "SELECT id FROM battle_source_rows WHERE outcome = 'ignored_non_legend'"
                ).fetchone()[0]
                with pytest.raises(psycopg.errors.ForeignKeyViolation):
                    connection.execute(
                        "DELETE FROM battle_source_rows WHERE id = %s", (listed,)
                    )
        finally:
            database.close()


RESPONSE_COPIES = (
    "request_method", "request_path", "request_query", "paging_envelope_state",
    "source_adapter_version", "archive_catalogue_hash", "collector_version",
)


def test_a_saved_response_reads_back_whole_without_its_repeated_text(database_url: str) -> None:
    with domain_database(database_url) as connection_info:
        _archive_instance(connection_info)
        database = CollectorDatabase(connection_info)
        with psycopg.connect(connection_info) as connection:
            player_id = connection.execute(
                "INSERT INTO players (normalized_tag) VALUES ('#2PP') RETURNING id"
            ).fetchone()[0]
        standard = "clashlens-python-collector-v1"
        headers = {"content-type": "application/json; charset=utf-8",
                   "cache-control": "public max-age=89", "date": "Wed, 02 Dec 2026 05:05:23 GMT"}
        answers = (headers, headers | {"etag": "1"}, headers | {"date": "Tue, 02 Dec 2026 05:05:23 GMT"})
        for number, (endpoint, version) in enumerate(
            (("profile", standard), ("battle_log", standard), ("profile", "other-collector"))
        ):
            database.record_response(dataclasses.replace(
                _handoff(occurrence_key=f"whole-{number}", response_hash=str(number) * 64,
                         player_id=player_id, endpoint=endpoint,
                         completed_at=NOW + timedelta(minutes=number)),
                collector_version=version, evidence_headers=answers[number],
            ))
        with psycopg.connect(connection_info) as connection:
            connection.execute("UPDATE collector_response_uploads SET next_attempt_at = %s"
                               " WHERE response_hash = repeat('0', 64)", (NOW,))
        claim = claim_upload(database, owner="uploader", now=NOW)
        assert claim is not None
        complete_upload(database, claim, archive_reference="s3://evidence/zero",
                        archive_instance_id="fixture-instance", now=NOW)

        def saved(connection: psycopg.Connection, table: str) -> list[tuple]:
            return connection.execute(f"SELECT * FROM {table} ORDER BY id").fetchall()

        def copies(connection: psycopg.Connection) -> list[tuple]:
            return connection.execute(
                f"SELECT {', '.join(RESPONSE_COPIES)} FROM collector_observations ORDER BY id"
            ).fetchall()

        with psycopg.connect(connection_info) as connection:
            assert copies(connection) == [
                (None,) * 7, (None,) * 7, (None,) * 6 + ("other-collector",)]
            for table, expected in (
                ("collector_observations", ([1796187923, 89], *answers[1:])),
                ("collector_observations_in_full", answers),
            ):
                assert tuple(row[0] for row in connection.execute(
                    f"SELECT evidence_headers FROM {table} ORDER BY id").fetchall()) == expected
            whole = connection.execute(
                f"SELECT {', '.join(RESPONSE_COPIES)}, response_observed_at, endpoint_version,"
                " schema_version FROM collector_observations_in_full ORDER BY id"
            ).fetchall()
            assert whole == [
                ("GET", "/v1/players/%232PP", "", "not_applicable", "player-profile-v1",
                 "0" * 64, standard, NOW, "profile-v1", "profile-schema-v1"),
                ("GET", "/v1/players/%232PP/battlelog", "", "not_applicable", "battle-log-v1",
                 None, standard, NOW + timedelta(minutes=1), "battle-log-v1",
                 "battle-log-schema-v1"),
                ("GET", "/v1/players/%232PP", "", "not_applicable", "player-profile-v1",
                 None, "other-collector", NOW + timedelta(minutes=2), "profile-v1",
                 "profile-schema-v1"),
            ]
            connection.execute(
                """
                INSERT INTO observation_processing_outcomes (
                    observation_id, parser_version, processing_version, endpoint,
                    response_hash, source_http_status, source_observed_at, outcome)
                SELECT id, 'parser', 'processing', endpoint, response_hash,
                       CASE WHEN collector_version IS NULL THEN 200 ELSE 503 END,
                       response_completed_at, 'non_success'
                FROM collector_observations ORDER BY id
                """
            )
            short = connection.execute(
                "SELECT endpoint, response_hash, source_http_status, source_observed_at"
                " FROM observation_processing_outcomes ORDER BY id"
            ).fetchall()
            assert short == [(None,) * 4, (None,) * 4, (None, None, 503, None)]

            before = [saved(connection, "collector_observations_in_full"),
                      saved(connection, "observation_processing_outcomes_in_full")]
            rows = [saved(connection, "collector_observations"),
                    saved(connection, "observation_processing_outcomes")]
            connection.execute("SET session_replication_role = replica")
            connection.execute(
                f"UPDATE collector_observations AS o SET (evidence_headers, {', '.join(RESPONSE_COPIES)})"
                f" = (SELECT evidence_headers, {', '.join(RESPONSE_COPIES)}"
                " FROM collector_observations_in_full AS f"
                " WHERE f.id = o.id)"
            )
            connection.execute(
                """
                UPDATE observation_processing_outcomes AS o
                SET (endpoint, response_hash, source_http_status, source_observed_at) = (
                    SELECT endpoint, response_hash, source_http_status, source_observed_at
                    FROM observation_processing_outcomes_in_full AS f WHERE f.id = o.id)
                """
            )
            connection.execute("SET session_replication_role = origin")
            assert all(None not in row[:5] for row in copies(connection))
            last = connection.execute("SELECT clashlens_shorten_saved_responses(0, 2)").fetchone()
            last = connection.execute("SELECT clashlens_shorten_saved_responses(%s, 2)", last).fetchone()
            assert connection.execute(
                "SELECT clashlens_shorten_saved_responses(%s, 2)", last
            ).fetchone() == (None,)
            assert before == [saved(connection, "collector_observations_in_full"),
                              saved(connection, "observation_processing_outcomes_in_full")]
            assert rows == [saved(connection, "collector_observations"),
                            saved(connection, "observation_processing_outcomes")]
            with pytest.raises(psycopg.errors.UniqueViolation):
                connection.execute(
                    """
                    INSERT INTO observation_processing_outcomes (
                        observation_id, parser_version, processing_version, outcome)
                    SELECT min(id), 'parser', 'processing', 'non_success' FROM collector_observations
                    """
                )


def test_an_archived_response_saves_its_hash_only_inside_its_address(database_url: str) -> None:
    usual, odd, waiting = "a" * 64, "b" * 64, "c" * 64
    address = f"s3://evidence/sha256/aa/{usual}"
    tables = ("collector_observations", "archive_catalogue")
    with domain_database(database_url) as connection_info:
        _archive_instance(connection_info)
        database = CollectorDatabase(connection_info)
        with psycopg.connect(connection_info) as connection:
            player_id = connection.execute(
                "INSERT INTO players (normalized_tag) VALUES ('#2PP') RETURNING id"
            ).fetchone()[0]

        def see(response_hash: str, minute: int) -> None:
            database.record_response(dataclasses.replace(_handoff(
                occurrence_key=f"once-{minute}", response_hash=response_hash,
                player_id=player_id, completed_at=NOW + timedelta(minutes=minute)),
                collector_version="clashlens-python-collector-v1"))

        def hashes(column: str) -> list[list[str | None]]:
            with psycopg.connect(connection_info) as connection:
                return [[row[0] for row in connection.execute(
                    f"SELECT {column} FROM {table} ORDER BY response_hash, archive_reference"
                ).fetchall()] for table in tables]

        for minute, response_hash in enumerate((usual, odd, waiting)):
            see(response_hash, minute)
        assert hashes("saved_response_hash") == [[usual, odd, waiting], []]
        with psycopg.connect(connection_info) as connection:
            connection.execute("UPDATE collector_response_uploads SET next_attempt_at = %s"
                               " WHERE response_hash <> %s", (NOW, waiting))
        for _ in range(2):
            claim = claim_upload(database, owner="uploader", now=NOW + timedelta(minutes=9))
            assert claim is not None
            complete_upload(
                database, claim, archive_instance_id="fixture-instance",
                archive_reference=address if claim.response_hash == usual else "s3://evidence/odd",
                now=NOW + timedelta(minutes=9))
        see(usual, 3)
        short = [[None, None, odd, waiting], [None, odd]]
        whole = [[usual, usual, odd, waiting], [usual, odd]]
        assert (hashes("saved_response_hash"), hashes("response_hash")) == (short, whole)

        with psycopg.connect(connection_info) as connection:
            connection.execute("SET enable_seqscan = off")
            for table in tables:
                plan = connection.execute(
                    f"EXPLAIN SELECT 1 FROM {table} WHERE response_hash = '{usual}'").fetchall()
                assert f"{table}_hash_lookup" in str(plan)
            assert connection.execute(
                "SELECT DISTINCT response_hash, archive_catalogue_hash"
                " FROM collector_observations_in_full WHERE archive_reference = %s", (address,)
            ).fetchall() == [(usual, usual)]
            connection.execute(
                "UPDATE archive_catalogue SET availability = 'expired' WHERE response_hash = %s",
                (usual,))
            connection.execute("SET session_replication_role = replica")
            for table in tables:
                connection.execute(f"UPDATE {table} SET saved_response_hash = response_hash")
            connection.execute(
                "UPDATE collector_observations SET archive_catalogue_hash = response_hash"
                " WHERE archive_reference IS NOT NULL AND occurrence_key <> 'once-3'")
        assert hashes("saved_response_hash") == whole
        with psycopg.connect(connection_info) as connection:
            connection.execute("SELECT clashlens_shorten_saved_responses(0, 9)")
            assert connection.execute(
                "SELECT clashlens_shorten_archive_rows('', 1)").fetchone() == ("s3://evidence/odd",)
            assert connection.execute(
                "SELECT clashlens_shorten_archive_rows('s3://evidence/odd', 9)").fetchone() == (address,)
            assert connection.execute(
                "SELECT clashlens_shorten_archive_rows(%s, 9)", (address,)).fetchone() == (None,)
        assert (hashes("saved_response_hash"), hashes("response_hash")) == (short, whole)

        for table, change, refusal in (
            ("archive_catalogue", f"archive_reference = 's3://evidence/sha256/bb/{odd}'",
             psycopg.errors.RaiseException),
            ("collector_observations", f"archive_catalogue_hash = '{odd}'",
             psycopg.errors.CheckViolation),
        ):
            with (psycopg.connect(connection_info) as connection, pytest.raises(refusal)):
                connection.execute(f"UPDATE {table} SET {change} WHERE archive_reference = '{address}'")
        with psycopg.connect(connection_info) as connection:
            connection.execute("UPDATE collector_observations SET archive_reference = NULL")
        assert hashes("response_hash")[0] == hashes("saved_response_hash")[0] == whole[0]
