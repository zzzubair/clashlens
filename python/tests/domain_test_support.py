from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.types.json import Jsonb

from clashlens import army_ingestion, boundary_publication, league_decider, league_week
from clashlens.archive import S3ArchiveReader
from clashlens.db import DEFAULT_POOL_SIZE, Database
from clashlens.domain import is_season_boundary, ranked_day_for
from clashlens.worker import ObservationProcessor


def text(value: Any) -> Any:
    return value.decode("utf-8") if isinstance(value, bytes) else value


def keep_own_army_contents(connection: Any) -> None:
    """Give each saved army reading its own copy of its contents, the way rows
    were saved before migration 0170, for tests that change one row's army."""
    connection.execute(
        """
        UPDATE battle_army_decodes AS decode
        SET (raw_code, catalog_hash, identity_hash, home_troops, spells, home_spells,
             cc_spells, siege, cc_troops, heroes, raw_m, contents_id)
          = (SELECT raw_code, catalog_hash, identity_hash, home_troops, spells,
                    home_spells, cc_spells, siege, cc_troops, heroes, raw_m, NULL::bigint
             FROM battle_army_decodes_with_contents AS whole WHERE whole.id = decode.id)
        WHERE contents_id IS NOT NULL
        """
    )


def enable_direct_army_fixture(database: Any, monkeypatch: Any) -> None:
    """Exercise historical army calculation without a collected Reset board.

    Production queues an army build only for a Reset board's frozen inputs,
    and job_contracts.supported_job_filter requires generation and manifest
    fields, so these isolated analytics tests queue a stand-in job and run
    the day build without a board. Real Reset publication is covered by
    test_id_history_postgres and the Reset stories, without this substitution.
    """
    original_complete = army_ingestion.complete_army_analytics
    original_enqueue = boundary_publication._enqueue_army_analytics

    def enqueue(
        target: Any,
        connection: Any,
        *,
        ranked_day_start: datetime,
        player_ids: list[int] | None = None,
        swept: bool | None = None,
    ) -> None:
        if target is not database:
            return original_enqueue(
                target,
                connection,
                ranked_day_start=ranked_day_start,
                player_ids=player_ids,
                swept=swept,
            )
        ranked_day_start = ranked_day_start.astimezone(UTC)
        completed = connection.execute(
            """
            SELECT id, official_season_id
            FROM ranked_day_versions
            WHERE ranked_day_start = %s AND state = 'Complete' AND coverage_complete
            ORDER BY id DESC LIMIT 1
            """,
            (ranked_day_start,),
        ).fetchone()
        if completed is None:
            return
        decode_generation = connection.execute(
            """
            SELECT COALESCE(max(decode.id), 0)
            FROM legend_battles AS battle
            LEFT JOIN battle_army_decodes AS decode
              ON decode.battle_id = battle.id AND decode.is_active
             AND decode.decoder_version = 'army-decoder-v2'
            WHERE battle.ranked_day_start = %s
            """,
            (ranked_day_start,),
        ).fetchone()[0]
        day_text = ranked_day_start.strftime("%Y-%m-%dT%H:%M:%SZ")
        connection.execute(
            """
            INSERT INTO python_processing_jobs_worker (
                work_type, deduplication_key, input_json,
                processing_version, domain_rule_version,
                analytics_rule_version, due_at
            ) VALUES ('build_army_analytics', %s, %s, %s, %s, %s, clock_timestamp())
            ON CONFLICT (deduplication_key) DO NOTHING
            """,
            (
                f"build_army_analytics:{day_text}:{completed[0]}:{decode_generation}",
                Jsonb(
                    {
                        "ranked_day_start": day_text,
                        "official_season_id": str(completed[1]),
                        "generation": 1,
                        "manifest_id": 1,
                        "manifest_digest": "a" * 64,
                    }
                ),
                "clashlens-domain-processing-v1",
                "clashlens-domain-rules-v1",
                "army-analytics-v2",
            ),
        )

    def complete(target: Any, claim: Any) -> None:
        if target is not database:
            return original_complete(target, claim)
        direct_input = {
            key: value
            for key, value in claim.input_json.items()
            if key not in {"generation", "manifest_id", "manifest_digest"}
        }
        original_complete(target, replace(claim, input_json=direct_input))

    monkeypatch.setattr(boundary_publication, "_enqueue_army_analytics", enqueue)
    monkeypatch.setattr(army_ingestion, "complete_army_analytics", complete)


def apply_migration(connection: psycopg.Connection[Any], sql: str) -> None:
    """Run a migration as ./ops does: psql sends one statement at a time."""
    if "CONCURRENTLY" not in sql:
        connection.execute(sql)
        return
    # One multi-statement string is one transaction, which a non-blocking
    # index build refuses, so these files run statement by statement.
    autocommit, connection.autocommit = connection.autocommit, True
    try:
        for statement in sql.split(";\n"):
            if statement.strip():
                connection.execute(statement)
    finally:
        connection.autocommit = autocommit


def production_worker_grants() -> list[str]:
    """The worker table restrictions `./ops` applies after every migration."""
    ops = (Path(__file__).parents[2] / "ops").read_text(encoding="utf-8")
    body = ops.split("\nconfigure_database() {\n", 1)[1].split("\n}\n", 1)[0]
    statements = re.findall(r"((?:REVOKE|GRANT) [^;']+);", body)
    assert statements, "ops configure_database no longer restricts the worker"
    return statements


def as_api_role(connection_info: str) -> str:
    """Connect as the production data-service role, not the test owner."""
    return _as_role(connection_info, "clashlens_python_api")


def as_bot_role(connection_info: str) -> str:
    """Connect as the production Discord bot's role, not the test owner."""
    return _as_role(connection_info, "clashlens_discord_bot")


def _as_role(connection_info: str, role: str) -> str:
    options = conninfo_to_dict(connection_info).get("options", "")
    return make_conninfo(connection_info, options=f"{options} -c role={role}".strip())


DOMAIN_SCHEMA = "python_domain"
MIGRATIONS = Path(__file__).parents[2] / "deploy" / "migrations"
_templates: dict[tuple[str, int | None], str] = {}


@contextmanager
def migrations_lock(database_url: str) -> Iterator[psycopg.Connection[Any]]:
    """Let one test process at a time run migrations on this server: they
    also change roles, which every database on it shares."""
    with psycopg.connect(
        make_conninfo(database_url, dbname="postgres"), autocommit=True
    ) as admin:
        admin.execute("SELECT pg_advisory_lock(hashtext('clashlens domain template'))")
        yield admin


def wait_for_older_writes(connection: psycopg.Connection[Any]) -> None:
    """Return once every transaction already open on the server has ended.

    PostgreSQL reads past replaced rows until then, whichever database the
    transaction writes to, and other tests' databases share the server. For
    tests that count the rows a query reads; ``connection`` is in autocommit.
    """
    (now,) = connection.execute("SELECT pg_current_xact_id()::text").fetchone()
    deadline = time.monotonic() + 60
    while not connection.execute(
        "SELECT pg_snapshot_xmin(pg_current_snapshot()) > %s::text::xid8", (now,)
    ).fetchone()[0]:
        assert time.monotonic() < deadline, "an older transaction never ended"
        time.sleep(0.01)


def _domain_template(database_url: str, through: int | None) -> str:
    """Migrate one template database per migration set and server, with the
    worker restrictions ./ops adds once every migration has run.

    Copying it takes a fraction of the time that applying every migration
    again for each test takes.
    """
    if (database_url, through) in _templates:
        return _templates[database_url, through]
    sources = [
        path.read_text(encoding="utf-8")
        for path in sorted(MIGRATIONS.glob("*.sql"))
        if through is None or int(path.name.split("_", 1)[0]) <= through
    ]
    grants = production_worker_grants() if through is None else []
    digest = hashlib.sha256("\0".join([*sources, *grants]).encode()).hexdigest()
    template = f"python_domain_template_{digest[:16]}"
    # Another pytest process on this server may be building it too.
    with migrations_lock(database_url) as admin:
        if not admin.execute(
            "SELECT 1 FROM pg_database WHERE datname = %s", (template,)
        ).fetchone():
            building = f"{template}_building"
            admin.execute(f'DROP DATABASE IF EXISTS "{building}" WITH (FORCE)')
            admin.execute(f'CREATE DATABASE "{building}"')
            with psycopg.connect(
                make_conninfo(database_url, dbname=building), autocommit=True
            ) as connection:
                connection.execute(f'CREATE SCHEMA "{DOMAIN_SCHEMA}"')
                connection.execute(f'SET search_path = "{DOMAIN_SCHEMA}"')
                for sql in sources:
                    apply_migration(connection, sql)
                for statement in grants:
                    connection.execute(statement)
            admin.execute(f'ALTER DATABASE "{building}" RENAME TO "{template}"')
    _templates[database_url, through] = template
    return template


@contextmanager
def domain_database(
    database_url: str,
    *,
    clock: Any | None = None,
    through: int | None = None,
    template: str | None = None,
) -> Iterator[str]:
    """A database of the test's own with every migration applied, or only
    those numbered up to ``through``, or a copy of the database named
    ``template``, which nothing may be connected to."""
    template = template or _domain_template(database_url, through)
    database = f"python_domain_{uuid4().hex}"
    with psycopg.connect(database_url, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{database}" TEMPLATE "{template}"')
        # A copy takes default database rights, not the template's, where
        # migration 0145 takes temporary tables from PUBLIC.
        if not admin.execute(
            "SELECT has_database_privilege('public', %s, 'TEMPORARY')", (template,)
        ).fetchone()[0]:
            admin.execute(f'REVOKE TEMPORARY ON DATABASE "{database}" FROM PUBLIC')
    connection_info = make_conninfo(
        database_url, dbname=database, options=f"-c search_path={DOMAIN_SCHEMA}"
    )
    try:
        if clock is not None:
            connection_info = clock.bind(connection_info)
        yield connection_info
    finally:
        close_kept_databases(connection_info)
        with psycopg.connect(database_url, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{database}" WITH (FORCE)')


def count_insert_statements(connection_info: str, table: str) -> None:
    """Count every INSERT statement on ``table`` from now on, in this test's
    own database, for insert_statements to read. PostgreSQL's own statement
    history cannot give an exact count: it is optional, shared by every
    database on the server and drops old entries when full."""
    with psycopg.connect(connection_info) as connection:
        connection.execute(
            f"""
            CREATE SEQUENCE insert_statements;
            CREATE FUNCTION count_insert_statement() RETURNS trigger
            LANGUAGE plpgsql AS $$
            BEGIN
                PERFORM nextval('insert_statements');
                RETURN NULL;
            END
            $$;
            CREATE TRIGGER count_insert_statement BEFORE INSERT ON {table}
            FOR EACH STATEMENT EXECUTE FUNCTION count_insert_statement();
            """
        )


def insert_statements(connection_info: str) -> int:
    with psycopg.connect(connection_info) as connection:
        return connection.execute(
            "SELECT CASE WHEN is_called THEN last_value ELSE 0 END "
            "FROM insert_statements"
        ).fetchone()[0]


_KEPT: dict[str, Database] = {}


def kept_database(connection_info: str) -> Database:
    """The worker's connections to a test's database. They stay open between
    its runs, as production's do, until ``domain_database`` drops it: a new
    connection plans every query again."""
    if connection_info not in _KEPT:
        _KEPT[connection_info] = Database(connection_info)
    return _KEPT[connection_info]


def close_kept_databases(connection_info: str) -> None:
    """Close every kept connection to the same database. An open one reports
    what it read to PostgreSQL's counters only about once a second."""
    database = conninfo_to_dict(connection_info)["dbname"]
    for kept in [info for info in _KEPT if database in info]:
        _KEPT.pop(kept).close()


def legend_i_week(connection: psycopg.Connection[Any], player_ids: list[int],
                  week_start: datetime) -> None:
    """Record the players' week from ``week_start`` as Legend I, proven by an
    accepted answer at its Monday Reset, as the weekly league record's
    decider would: from 5 October 2026 a Legend day and a Daily board member
    need it (league_days, boundary_members)."""
    connection.execute(
        """
        INSERT INTO player_league_weeks (
            player_id, week_start, league, entry, strength, proof_kind, proof_at,
            proof_source_id, rule_version)
        SELECT player_id, %s, 'legend_i', %s, 3, 'accepted_answer', %s, 0, %s
        FROM unnest(%s::bigint[]) AS player (player_id)
        """,
        (week_start, "season_start" if is_season_boundary(week_start) else "stayed",
         week_start, league_week.RULE_VERSION, player_ids),
    )


def record_seasons_to(monkeypatch: Any, season_end: datetime) -> None:
    """Let the weekly league record decide the two Seasons ending at
    ``season_end`` from their starts, as it decides every Season from 5
    October 2026, with its clock on the later one's last day: their Legend
    days, Season starts and ends then follow its decisions."""
    monkeypatch.setattr(league_week, "RECORDED_FROM", season_end - timedelta(days=56))
    monkeypatch.setattr(league_decider, "_now", lambda: season_end - timedelta(hours=1))
    monkeypatch.setattr(league_decider, "_retry_at", float("-inf"))


def decide_leagues(database: Any, at: datetime) -> None:
    """Decide every marked week, as the worker's league week thread does
    within seconds of the evidence, with its clock at ``at``: whether a
    player is tracked follows the decision."""
    with patch.object(league_decider, "_now", lambda: at), \
            patch.object(league_decider, "_retry_at", float("-inf")):
        while league_decider.decide_due(database):
            pass


def repair_season(
    connection_info: str, season: str, *, max_jobs: int = 100
) -> tuple[dict[str, Any], dict[str, Any]]:
    """The Season repair's preview, then its queue run past the league
    record's step and the evidence repairs it does first: (preview, the
    first report queueing days). The worker's league week thread decides
    the marked weeks meanwhile."""
    from clashlens.db import Database
    from clashlens.domain_repair import season_repair

    database = Database(connection_info)
    try:
        preview = season_repair(database, season, "preview", max_jobs=max_jobs)
        for _ in range(10):
            queued = season_repair(database, season, "queue", max_jobs=max_jobs)
            while queued.get("phase") == "league" and league_decider.decide_due(database):
                pass
            if queued.get("phase") not in {"inputs", "league"}:
                return preview, queued
        raise AssertionError("the evidence repairs did not finish")
    finally:
        database.close()


def seed_attacks(
    connection: psycopg.Connection[Any],
    attacker_id: int,
    attacks: list[tuple[datetime, int]],
) -> None:
    """Record each (Legend day start, destruction) as one attack the player's
    own battle log reported, on a new untracked opponent, an hour into that
    day. Saved without source rows or responses."""
    with connection.transaction():
        connection.execute("SET LOCAL session_replication_role = replica")
        for day, destruction in attacks:
            connection.execute(
                """
                WITH defender AS (
                    INSERT INTO players (normalized_tag, active)
                    VALUES (%(defender)s, false) RETURNING id
                ), battle AS (
                    INSERT INTO legend_battles
                        (ranked_day_start, attacker_player_id, defender_player_id)
                    SELECT %(day)s, %(attacker)s, id FROM defender RETURNING id
                ), evidence AS (
                    INSERT INTO battle_evidence (
                        battle_id, source_row_id, observation_id,
                        reporting_player_id, perspective, battle_timestamp,
                        stars, destruction_percentage, army_share_code,
                        attacker_gain, defender_loss, trophy_rule_version,
                        source_observed_at, parser_version
                    )
                    SELECT id, -id, -id, %(attacker)s, 'attacker',
                           %(day)s + interval '1 hour',
                           CASE WHEN %(destruction)s = 100 THEN 3
                                WHEN %(destruction)s >= 50 THEN 1 ELSE 0 END,
                           %(destruction)s, '', 0, 0, 'test',
                           %(day)s + interval '1 hour', 'test'
                    FROM battle RETURNING id, battle_id
                )
                INSERT INTO battle_perspectives
                    (battle_id, perspective, evidence_id, source_observed_at)
                SELECT battle_id, 'attacker', id, %(day)s + interval '1 hour'
                FROM evidence
                """,
                {
                    "defender": f"#Q{uuid4().hex[:12].upper()}",
                    "day": day,
                    "attacker": attacker_id,
                    "destruction": destruction,
                },
            )


def seed_battles(
    connection: psycopg.Connection[Any],
    player_id: int,
    battles: list[tuple[datetime, int]],
) -> None:
    """Record each (end time, trophy change) as one battle on the player's
    own battle log against a new untracked opponent: an attack for a gain or
    no change, a defense for a loss. It belongs to the Legend day of its end
    time less 5 minutes. Saved without source rows or responses."""
    with connection.transaction():
        connection.execute("SET LOCAL session_replication_role = replica")
        for ended_at, change in battles:
            attack = change >= 0
            connection.execute(
                """
                WITH opponent AS (
                    INSERT INTO players (normalized_tag, active)
                    VALUES (%(opponent)s, false) RETURNING id
                ), battle AS (
                    INSERT INTO legend_battles
                        (ranked_day_start, attacker_player_id, defender_player_id)
                    SELECT %(day)s,
                           CASE WHEN %(attack)s THEN %(player)s ELSE id END,
                           CASE WHEN %(attack)s THEN id ELSE %(player)s END
                    FROM opponent RETURNING id
                ), evidence AS (
                    INSERT INTO battle_evidence (
                        battle_id, source_row_id, observation_id,
                        reporting_player_id, perspective, battle_timestamp,
                        stars, destruction_percentage, army_share_code,
                        attacker_gain, defender_loss, trophy_rule_version,
                        source_observed_at, parser_version
                    )
                    SELECT id, -id, -id, %(player)s, %(perspective)s, %(ended)s,
                           %(stars)s, %(stars)s * 33, '', %(gain)s, %(loss)s,
                           'test', %(ended)s, 'test'
                    FROM battle RETURNING id, battle_id
                )
                INSERT INTO battle_perspectives
                    (battle_id, perspective, evidence_id, source_observed_at)
                SELECT battle_id, %(perspective)s, id, %(ended)s FROM evidence
                """,
                {
                    "opponent": f"#Q{uuid4().hex[:12].upper()}",
                    "day": ranked_day_for(ended_at - timedelta(minutes=5)).start,
                    "attack": attack,
                    "player": player_id,
                    "perspective": "attacker" if attack else "defender",
                    "ended": ended_at,
                    "stars": min(3, abs(change) // 10),
                    "gain": max(change, 0),
                    "loss": max(-change, 0),
                },
            )


@contextmanager
def _connection_scope(connection_info: str, existing: Any | None):
    if existing is not None:
        yield existing
    else:
        with psycopg.connect(connection_info) as connection:
            yield connection


def store_observation(
    connection_info: str,
    archive_server: tuple[str, str, str, Any],
    *,
    occurrence_key: str,
    endpoint: str,
    body: bytes,
    observed_at: datetime,
    normalized_tag: str | None,
    http_status: int = 200,
    parser_version: str | None = None,
    processing_version: str | None = None,
    domain_rule_version: str | None = None,
    work_type: str = "process_observation",
    deduplication_key: str | None = None,
    input_json: str = "{}",
    max_attempts: int = 3,
    existing_connection: Any | None = None,
    commit: bool = True,
) -> tuple[int, int]:
    digest = hashlib.sha256(body).hexdigest()
    key = f"sha256/{digest[:2]}/{digest}"
    archive_server[3].objects[key] = body
    reference = f"s3://evidence/{key}"
    global_scope = endpoint == "global_player_rankings"
    scope = "global" if global_scope else "player"
    with _connection_scope(connection_info, existing_connection) as connection:
        player_id = None
        if normalized_tag is not None:
            player_id = connection.execute(
                """
                INSERT INTO players (normalized_tag, active, next_due_at)
                VALUES (%s, false, NULL)
                ON CONFLICT (normalized_tag) DO UPDATE
                    SET normalized_tag = EXCLUDED.normalized_tag
                RETURNING id
                """,
                (normalized_tag,),
            ).fetchone()[0]
        connection.execute(
            """
            INSERT INTO archive_instances (
                instance_id, endpoint, region, bucket, marker_key,
                marker_hash, marker_payload_version
            ) VALUES ('fixture-instance', 'archive.test:443', 'us-east-1',
                      'evidence', 'clashlens/archive-instance.json',
                      repeat('f', 64), 'v1')
            ON CONFLICT (instance_id) DO NOTHING
            """
        )
        connection.execute(
            """
            INSERT INTO archive_catalogue (
                response_hash, archive_reference, byte_size, archive_instance_id
            ) VALUES (%s, %s, %s, 'fixture-instance')
            ON CONFLICT (response_hash, archive_reference) DO NOTHING
            """,
            (digest, reference, len(body)),
        )
        observation_id = connection.execute(
            """
            INSERT INTO collector_observations (
                occurrence_key, player_id, scope, normalized_tag,
                endpoint, request_started_at, response_completed_at, http_status,
                response_hash, archive_reference, archive_catalogue_hash,
                collector_version, key_label, evidence_headers
            ) VALUES (
                %s, %s, %s, %s, %s,
                %s - interval '1 second', %s, %s, %s, %s, %s,
                'collector-v2', 'normal-a', '{}'::jsonb
            )
            RETURNING id
            """,
            (
                occurrence_key,
                player_id,
                scope,
                normalized_tag,
                endpoint,
                observed_at,
                observed_at,
                http_status,
                digest,
                reference,
                digest,
            ),
        ).fetchone()[0]
        columns = [
            "observation_id",
            "work_type",
            "input_json",
            "max_attempts",
        ]
        values: list[Any] = [observation_id, work_type, input_json, max_attempts]
        if deduplication_key is not None:
            columns.append("deduplication_key")
            values.append(deduplication_key)
        if parser_version is not None:
            columns.append("parser_version")
            values.append(parser_version)
        if processing_version is not None:
            columns.append("processing_version")
            values.append(processing_version)
        if domain_rule_version is not None:
            columns.append("domain_rule_version")
            values.append(domain_rule_version)
        placeholders = ", ".join(["%s"] * len(values))
        job_id = connection.execute(
            f"""
            INSERT INTO python_processing_jobs ({", ".join(columns)})
            VALUES ({placeholders})
            RETURNING id
            """,
            tuple(values),
        ).fetchone()[0]
        if commit:
            connection.commit()
    return int(observation_id), int(job_id)


PROFILE_FIXTURE = Path(__file__).parents[1] / "testdata" / "legend_i_profile_v1.json"
BATTLE_FIXTURE = Path(__file__).parents[1] / "testdata" / "legend_i_battle_log_v1.json"
RANKING_FIXTURE = Path(__file__).parents[1] / "testdata" / "global_top_200_v1.json"
LIVE_BATTLE_PARSER_VERSION = "supercell-source-parser-v2"


def _live_battle_row(
    *,
    attack: bool,
    battle_timestamp: datetime,
    opponent_tag: str,
    opponent_name: str,
    opponent_town_hall_level: int = 17,
    battle_type: str = "legend",
    stars: int = 3,
    destruction_percentage: int = 100,
    army_share_code: str = "u1x0-2x1",
) -> dict[str, Any]:
    """Build the flat fields returned by the live Legend I endpoint."""

    return {
        "attack": attack,
        "battleTime": battle_timestamp.strftime("%Y%m%dT%H%M%S.000Z"),
        "stars": stars,
        "destructionPercentage": destruction_percentage,
        "armyShareCode": army_share_code,
        "opponentPlayerTag": opponent_tag,
        "opponentName": opponent_name,
        "opponentTownHallLevel": opponent_town_hall_level,
        "battleType": battle_type,
    }


class _WorkerRoleDatabase(Database):
    """Test database whose complete pool runs as the production worker role."""

    def __init__(self, database_url: str, *, max_size: int = DEFAULT_POOL_SIZE) -> None:
        options = conninfo_to_dict(database_url).get("options", "")
        super().__init__(make_conninfo(
            database_url, options=f"{options} -c role=clashlens_python_worker".strip()
        ), max_size=max_size)


def _role_connection(connection_info: str, role: str) -> psycopg.Connection:
    connection = psycopg.connect(connection_info)
    connection.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(role)))
    connection.commit()
    return connection


def _processor(
    connection_info: str,
    archive_server,
    *,
    database_factory=Database,
) -> tuple[Database, ObservationProcessor]:
    database = database_factory(connection_info)
    processor = ObservationProcessor(
        database,
        S3ArchiveReader(
            endpoint=archive_server[0],
            bucket="evidence",
            access_key="test",
            secret_key="test",
            secure=False,
            allow_insecure_test_origin=True,
        ),
    )
    return database, processor


def _seed_battle_anchor(connection_info: str, current_start: datetime) -> None:
    with psycopg.connect(connection_info) as connection:
        connection.execute("SET LOCAL session_replication_role = replica")
        connection.execute(
            """
            INSERT INTO legend_season_anchors (
                current_league_season_id, previous_league_season_id,
                current_start, previous_start, anchor_rule_version,
                source_profile_version_id, state
            ) VALUES ('test-current-season', 'test-previous-season', %s, %s,
                      'legend-season-anchor-v1', 1, 'confirmed')
            """,
            (current_start, current_start - timedelta(days=28)),
        )
        connection.commit()


def _prepare_reset_baseline_pair(
    connection_info: str,
    archive_server,
    *,
    boundary: datetime,
    battle_body: bytes | None = None,
) -> tuple[int, int, int, int]:
    profile_observation_id, profile_job_id = store_observation(
        connection_info,
        archive_server,
        occurrence_key="reset-pair-profile",
        endpoint="profile",
        body=PROFILE_FIXTURE.read_bytes(),
        observed_at=boundary,
        normalized_tag="#2PP",
    )
    battle_observation_id, battle_job_id = store_observation(
        connection_info,
        archive_server,
        occurrence_key="reset-pair-battle",
        endpoint="battle_log",
        body=battle_body
        if battle_body is not None
        else json.dumps({"items": []}).encode(),
        observed_at=boundary,
        normalized_tag="#2PP",
    )
    with psycopg.connect(connection_info) as connection:
        player_id = connection.execute(
            "SELECT id FROM players WHERE normalized_tag = '#2PP'"
        ).fetchone()[0]
        sweep_id = connection.execute(
            """
            INSERT INTO collector_reset_sweeps (
                boundary_at, member_ids, membership_captured_at
            ) VALUES (%s, %s, %s)
            RETURNING id
            """,
            (boundary, [player_id], boundary),
        ).fetchone()[0]
        connection.execute(
            """
            INSERT INTO collector_work (
                kind, lane, scope, player_id, normalized_tag, sweep_id,
                due_at, coalescing_key, status, profile_status,
                battle_log_status, profile_observation_id,
                battle_log_observation_id, completed_at
            ) VALUES (
                'reset_baseline', 'reset', 'player', %s, '#2PP', %s,
                %s, 'reset-baseline-test', 'complete', 'observed',
                'observed', %s, %s, %s
            )
            RETURNING id
            """,
            (
                player_id,
                sweep_id,
                boundary,
                profile_observation_id,
                battle_observation_id,
                boundary,
            ),
        ).fetchone()
        connection.commit()
    return profile_observation_id, battle_observation_id, profile_job_id, battle_job_id
