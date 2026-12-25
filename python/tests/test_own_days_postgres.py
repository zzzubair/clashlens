"""Each reading looks up its own player's saved days, not the League's."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import psycopg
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

OTHERS, OTHER_PLAYERS = 10**12, 1500
TAGS = ("#2PP", "#8PP", "#9PP")


def test_a_reset_reads_only_its_players_own_saved_days(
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
        lookups = _watch(monkeypatch)
        story.reset(day(4), dict.fromkeys(TAGS, (5330, SEASON)))
        monkeypatch.undo()
        unfinished, board = story.unfinished_jobs(), story.served_board(day(4))
        saved = [story.saved_day(tag, day(3)) for tag in TAGS]

    assert unfinished == []
    assert _ranked(board) == dict.fromkeys(TAGS, 5330)
    assert [(one["state"], one["attacks"], one["defenses"]) for one in saved] == [
        ("Complete", 1, 1)] * len(TAGS)
    assert len(lookups) == 2 * len(TAGS)
    assert max(lookups) <= 10, lookups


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


def _watch(monkeypatch) -> list[int]:
    """From now on, the saved days each lookup of a reading's days reads."""
    lookups: list[int] = []
    execute = psycopg.Connection.execute

    def watched(connection, query, params=None, **options):
        if "SELECT day.ranked_day_start FROM (" in str(query):
            plan = execute(connection, f"EXPLAIN (ANALYZE, FORMAT JSON) {query}",
                           params).fetchone()[0][0]["Plan"]
            lookups.append(_rows_read(plan, "ranked_day_versions"))
        return execute(connection, query, params, **options)

    monkeypatch.setattr(psycopg.Connection, "execute", watched)
    return lookups
