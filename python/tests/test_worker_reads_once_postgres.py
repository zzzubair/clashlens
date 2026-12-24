"""A new battle costs the worker one battle's work, not the whole log's.

A battle log repeats up to 50 battles over 4 to 7 Legend days, nearly all of
them saved already. The worker read every one's army again, asked about each
day's Season on its own, and asked whether the Season's detail was retired
twice per day it calculated.
"""

from __future__ import annotations

import json
from datetime import timedelta

import psycopg
import pytest
from army_ingestion_postgres_support import _live_row
from domain_test_support import _processor, domain_database, store_observation, text
from reset_scenarios_postgres_support import (
    SEASON,
    _even,
    _ranked,
    _story,
    attacks,
    day,
)

from clashlens import army_ingestion, reconciliation_db

SWEPT, LATE = "#Q8PP", "#Q9PP"


def test_one_new_battle_reads_one_army_and_each_season_once(
    database_url: str, archive_server, monkeypatch: pytest.MonkeyPatch
) -> None:
    """LATE is first tracked after Sunday's Reset, with a full log and no
    Reset reading. Each player then has one more defense, at 05:30 after it."""
    sunday, monday = day(7), day(8)
    statements: list[str] = []
    armies: list[str | None] = []
    calculations: list[list[str]] = []
    execute, decode = psycopg.Connection.execute, army_ingestion.decode_army_share_code
    recalculate = reconciliation_db.recalculate_ranked_day

    def record(connection, query, params=None, **options):
        statements.append(str(query))
        return execute(connection, query, params, **options)

    def record_army(code):
        armies.append(code)
        return decode(code)

    def record_calculation(*args, **options):
        before = len(statements)
        try:
            return recalculate(*args, **options)
        finally:
            calculations.append(statements[before:])

    with domain_database(database_url) as connection_info:
        story = _story(connection_info, archive_server, monkeypatch, SWEPT, LATE)
        for player in story.players.values():
            player.battles = [
                battle for number in range(3, 8) for battle in _even(day(number))
            ] + attacks(sunday + timedelta(hours=8), 40, 40)
        story.reset(sunday, {SWEPT: (5300, SEASON)})
        checked = sunday + timedelta(hours=5, minutes=10)
        story.reads(checked, dict.fromkeys((SWEPT, LATE), 5350))
        story.run_worker()

        log = story.read(SWEPT, checked + timedelta(minutes=25))
        monkeypatch.setattr(psycopg.Connection, "execute", record)
        monkeypatch.setattr(army_ingestion, "decode_army_share_code", record_army)
        monkeypatch.setattr(reconciliation_db, "recalculate_ranked_day", record_calculation)
        assert story.run_jobs(log) == [("processed", None)]
        logged = list(statements)
        story.read(LATE, checked + timedelta(minutes=25))
        story.run_worker()
        monkeypatch.setattr(psycopg.Connection, "execute", execute)
        monkeypatch.setattr(army_ingestion, "decode_army_share_code", decode)

        story.reset(monday, dict.fromkeys((SWEPT, LATE), (5380, SEASON)))
        unfinished = story.unfinished_jobs()
        board = story.served_board(monday)
        with psycopg.connect(connection_info) as connection:
            saved_armies, battles = connection.execute(
                "SELECT (SELECT count(*) FROM battle_army_decodes WHERE is_active),"
                " (SELECT count(*) FROM legend_battles)"
            ).fetchone()

    one_new_battle_each = 2
    assert len(armies) == one_new_battle_each, armies
    assert sum("ranked_day_versions" in sql and "season_detail_retirements" in sql
               for sql in logged) == 1
    assert sum("season_detail_retirements" in sql for sql in logged) <= 3
    assert calculations
    for asked in calculations:
        assert sum("season_detail_retirements" in sql for sql in asked) <= 1
        assert not [sql for sql in asked if "SELECT source_json FROM" in sql]
    assert unfinished == []
    assert saved_armies == battles > 0
    assert _ranked(board) == dict.fromkeys((SWEPT, LATE), 5380)


def test_only_a_repair_reads_an_army_already_saved_again(
    database_url: str, archive_server
) -> None:
    """As when how armies are read changes but keeps its version number."""
    fought = day(3) + timedelta(hours=2)
    with domain_database(database_url) as connection_info:
        _, job_id = store_observation(
            connection_info, archive_server, occurrence_key="log", endpoint="battle_log",
            body=json.dumps({"items": [_live_row(True, "#8PP", "u1x58", fought)]}).encode(),
            observed_at=fought + timedelta(minutes=5), normalized_tag="#2PP",
        )
        database, processor = _processor(connection_info, archive_server)

        def saved() -> list[str]:
            with database.pool.connection() as connection:
                return [text(row[0]) for row in connection.execute(
                    "SELECT identity_hash FROM battle_army_decodes WHERE is_active")]

        def save_again(**repair: bool) -> list[str]:
            with database.pool.connection() as connection, connection.transaction():
                battles = [row[0] for row in connection.execute("SELECT id FROM legend_battles")]
                army_ingestion._upsert_army_decodes(database, connection, battles, **repair)
            return saved()

        try:
            assert processor.process_job(job_id, owner="log").outcome == "processed"
            right, wrong = saved(), ["0" * 64]
            with database.pool.connection() as connection:
                connection.execute("UPDATE battle_army_decodes SET identity_hash = %s", wrong)
            assert save_again() == wrong
            assert save_again(decode_again=True) == right != wrong
        finally:
            database.close()
