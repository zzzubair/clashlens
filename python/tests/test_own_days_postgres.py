"""A Reset reads each player's own saved days, not the League's, and a battle
log with none after it is not read again row by row to see what follows it."""

from __future__ import annotations

from datetime import datetime, timedelta
from itertools import product
from typing import Any

import psycopg
import pytest
from domain_test_support import domain_database
from frozen_board_locator_postgres_support import _rows_read
from reset_scenarios_postgres_support import (
    SEASON,
    _ranked,
    _story,
    attacks,
    day,
    defenses,
)

from clashlens.domain import ranked_day_for
from clashlens.queue_refresh import queue_for_reading
from clashlens.ranked_day_inputs import _load_reset_log_alone
from clashlens.reconciliation import RECONCILIATION_RULE_VERSION

OTHERS, OTHER_PLAYERS = 10**12, 1500
TAGS = ("#2PP", "#8PP", "#9PP")


def test_a_reset_reads_its_players_own_days_and_no_log_only_to_see_what_follows(
    database_url: str, archive_server, monkeypatch
) -> None:
    """The database's statistics know every player's days up to the one that
    ends, as production's do at a Reset, and 1,500 other players' new day is
    saved already, as when a late reading is processed. Looking a player's
    days up by their end, PostgreSQL then expects none in the new day and
    reads all 1,500."""
    with domain_database(database_url) as connection_info:
        story = _story(connection_info, archive_server, monkeypatch, *TAGS)
        for tag in TAGS:
            story.players[tag].battles = (
                attacks(day(2), 40, 40) + defenses(day(2), 30, 30)
                + attacks(day(3), 40) + defenses(day(3), 30))
        story.reset(day(2), dict.fromkeys(TAGS, (5300, SEASON)))
        story.reset(day(3), dict.fromkeys(TAGS, (5320, SEASON)))
        _save_other_players(connection_info, *(day(3) - timedelta(days=n) for n in range(1, 30)))
        with psycopg.connect(connection_info, autocommit=True) as connection:
            connection.execute("ALTER TABLE ranked_day_versions SET (autovacuum_enabled = off)")
            connection.execute("ANALYZE ranked_day_versions")
        _save_other_players(connection_info, day(4))
        lookups, log_reads = _watch(monkeypatch)
        story.reset(day(4), dict.fromkeys(TAGS, (5330, SEASON)))
        monkeypatch.undo()
        unfinished, board = story.unfinished_jobs(), story.served_board(day(4))
        saved = [story.saved_day(tag, day(3)) for tag in TAGS]
        unread = {change: _rows_left_unread(connection_info, change) for change in (
            "", "UPDATE battle_log_observations SET has_row_gap = true",
            "UPDATE observation_processing_outcomes SET outcome = 'processed_with_gaps'")}

    assert unfinished == []
    assert _ranked(board) == dict.fromkeys(TAGS, 5330)
    assert [(one["state"], one["attacks"], one["defenses"]) for one in saved] == [
        ("Complete", 1, 1)] * len(TAGS)
    assert len(lookups) == 2 * len(TAGS)
    assert max(lookups) <= 10, lookups
    assert log_reads
    logs_after_a_reset_log = [read for read in log_reads if read[1] and read[3] is None]
    assert logs_after_a_reset_log == []
    assert list(unread.values()) == [True, False, False]


def _rows_left_unread(connection_info: str, change: str) -> bool:
    """Whether the newest battle log, after ``change``, needs none of its rows
    read as a day's end Reset log. The change is undone."""
    with psycopg.connect(connection_info) as connection:
        connection.execute("SET session_replication_role = replica")
        if change:
            connection.execute(change)
        [(player, log)] = connection.execute(
            "SELECT player_id, observation_id FROM battle_log_observations"
            " ORDER BY observed_at DESC, id DESC LIMIT 1").fetchall()
        alone = _load_reset_log_alone(connection, player, log, day(5))
        connection.rollback()
        return alone is not None


@pytest.mark.parametrize(("read_at", "judged"), [
    (day(12), [11]),
    (day(12) - timedelta(microseconds=1), [10, 11]),
    (day(11) + timedelta(hours=3), [10, 11]),
    (day(13) + timedelta(hours=3), [11]),
    (day(19) - timedelta(microseconds=1), [11]),
    (day(19), []),
    (day(2) + timedelta(hours=3), [1, 2]),
    (day(1) + timedelta(hours=3), [0, 1]),
    (day(1) - timedelta(days=20), []),
])
def test_a_reading_queues_the_day_it_was_taken_in_and_the_newest_one_ended(
    database_url: str, read_at: datetime, judged: list[int]
) -> None:
    """The player's Season days 1 to 11 are saved twice each, Day 2 under an
    unknown Season, and so are the last 2 days of the Season before. A reading
    judges the day it was taken in, and the newest that ended in the 7 days
    before it."""
    days = [day(number) for number in range(-1, 12)]
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info, autocommit=True) as connection:
            connection.execute("SET session_replication_role = replica")
            player = connection.execute(
                "INSERT INTO players (normalized_tag) VALUES ('#2PP') RETURNING id").fetchone()[0]
            for start, version, reader in product(days, (1, 2), (player, OTHERS)):
                season = "unknown" if start == day(2) else ranked_day_for(start).official_season_id
                connection.execute(
                    """
                    INSERT INTO ranked_day_versions (
                        player_id, ranked_day_start, ranked_day_end, official_season_id,
                        season_day_number, season_anchor_rule_version, reconciliation_rule_version,
                        result_hash, version, state, confidence)
                    VALUES (%s, %s, %s, %s, 1, 'test', %s, %s, %s, 'Partial', 'partial')
                    """,
                    (reader, start, start + timedelta(days=1), season,
                     RECONCILIATION_RULE_VERSION, f"{version}" * 64, version))
            queue_for_reading(connection, player, "test", read_at)
            queued = [row[0] for row in connection.execute(
                "SELECT input_json ->> 'ranked_day_start' FROM python_processing_jobs"
                " ORDER BY 1").fetchall()]

    assert queued == [f"{day(number):%Y-%m-%dT%H:%M:%SZ}" for number in judged]


def _save_other_players(connection_info: str, *days: Any) -> None:
    """A saved result on each of ``days`` for players no lookup asks for."""
    with psycopg.connect(connection_info, autocommit=True) as connection:
        connection.execute("SET session_replication_role = replica")
        connection.execute(
            """
            INSERT INTO ranked_day_versions (
                player_id, ranked_day_start, ranked_day_end, official_season_id,
                season_day_number, season_anchor_rule_version, reconciliation_rule_version,
                result_hash, version, state, confidence)
            SELECT %(others)s + n, day, day + interval '1 day', saved.official_season_id, 1,
                   saved.season_anchor_rule_version, saved.reconciliation_rule_version,
                   saved.result_hash, 1, 'Partial', saved.confidence
            FROM (SELECT * FROM ranked_day_versions LIMIT 1) AS saved,
                 unnest(%(days)s::timestamptz[]) AS day, generate_series(1, %(count)s) AS n
            """,
            {"others": OTHERS, "days": list(days), "count": OTHER_PLAYERS},
        )


def _watch(monkeypatch) -> tuple[list[int], list[Any]]:
    """From now on, the saved days each lookup of a reading's days reads, and
    each read of a player's battle logs with their rows."""
    lookups: list[int] = []
    log_reads: list[Any] = []
    execute = psycopg.Connection.execute

    def watched(connection, query, params=None, **options):
        if "SELECT day.ranked_day_start FROM (" in str(query):
            plan = execute(connection, f"EXPLAIN (ANALYZE, FORMAT JSON) {query}",
                           params).fetchone()[0][0]["Plan"]
            lookups.append(_rows_read(plan, "ranked_day_versions"))
        if "listed AS MATERIALIZED" in str(query):
            log_reads.append(params)
        return execute(connection, query, params, **options)

    monkeypatch.setattr(psycopg.Connection, "execute", watched)
    return lookups, log_reads
