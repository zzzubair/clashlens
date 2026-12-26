"""Each reading looks up its own player's saved days, not the League's."""

from __future__ import annotations

from datetime import datetime, timedelta
from itertools import product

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
from clashlens.reconciliation import RECONCILIATION_RULE_VERSION

OTHERS, OTHER_PLAYERS = 10**12, 1500
TAGS = ("#2PP", "#8PP", "#9PP")


def test_a_reset_reads_only_its_players_own_saved_days(
    database_url: str, archive_server, monkeypatch
) -> None:
    """Statistics taken before the new day can make PostgreSQL expect one
    result by day end and read every player's instead. Each swept player
    also has older days and a day recalculated 20 times in the window."""
    with domain_database(database_url) as connection_info:
        story = _story(connection_info, archive_server, monkeypatch, *TAGS)
        for tag in TAGS:
            story.players[tag].battles = (
                attacks(day(2), 40, 40) + defenses(day(2), 30, 30)
                + attacks(day(3), 40) + defenses(day(3), 30))
        story.reset(day(2), dict.fromkeys(TAGS, (5300, SEASON)))
        story.reset(day(3), dict.fromkeys(TAGS, (5320, SEASON)))
        _stale_statistics(connection_info)
        with monkeypatch.context() as watching:
            plans = _watch(watching)
            story.reset(day(4), dict.fromkeys(TAGS, (5330, SEASON)))
        unfinished, board = story.unfinished_jobs(), story.served_board(day(4))
        saved = [story.saved_day(tag, day(3)) for tag in TAGS]

    assert unfinished == []
    assert _ranked(board) == dict.fromkeys(TAGS, 5330)
    assert [(one["state"], one["attacks"], one["defenses"]) for one in saved] == [
        ("Complete", 1, 1)] * len(TAGS)
    rows = {kind: [_rows_read(plan["Plan"], "ranked_day_versions") for plan in lookups]
            for kind, lookups in plans.items()}
    assert all(len(counts) == len(TAGS) and max(counts) <= 10 for counts in rows.values()), rows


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
    unknown Season, and so are the last 2 days of the Season before. Only
    another player has Day 12."""
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info, autocommit=True) as connection:
            connection.execute("SET session_replication_role = replica")
            player = connection.execute(
                "INSERT INTO players (normalized_tag) VALUES ('#2PP') RETURNING id").fetchone()[0]
            for number, version, reader in product(range(-1, 13), (1, 2), (player, OTHERS)):
                if reader == player and number == 12:
                    continue
                start = day(number)
                season = "unknown" if number == 2 else ranked_day_for(start).official_season_id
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


def _stale_statistics(connection_info: str) -> None:
    with psycopg.connect(connection_info) as connection:
        connection.execute("ALTER TABLE ranked_day_versions SET (autovacuum_enabled = off)")
        connection.execute("SET LOCAL session_replication_role = replica")
        players = [row[0] for row in connection.execute(
            "SELECT id FROM players WHERE normalized_tag = ANY(%s)", (list(TAGS),))]
        others = list(range(OTHERS, OTHERS + OTHER_PLAYERS))

        def save(ids: list[int], starts: list[datetime], copies: int = 1) -> None:
            connection.execute(
                """
                INSERT INTO ranked_day_versions (
                    player_id, ranked_day_start, ranked_day_end, official_season_id,
                    season_day_number, season_anchor_rule_version, reconciliation_rule_version,
                    result_hash, version, state, confidence)
                SELECT player, day, day + interval '24 hours', 'unknown', 1,
                       saved.season_anchor_rule_version, saved.reconciliation_rule_version,
                       lpad(n::text, 64, '0'), n, 'Partial', saved.confidence
                FROM (SELECT * FROM ranked_day_versions LIMIT 1) AS saved,
                     unnest(%s::timestamptz[]) AS day, unnest(%s::bigint[]) AS player,
                     generate_series(1, %s) AS n
                """,
                (starts, ids, copies),
            )

        save(players + others, [day(n) for n in range(-29, 0)])
        save(players, [day(0)], copies=20)
        connection.execute("ANALYZE ranked_day_versions")
        save(others, [day(4)])


def _watch(monkeypatch) -> dict[str, list[dict]]:
    plans: dict[str, list[dict]] = {"profile": [], "battle_log": []}
    execute = psycopg.Connection.execute

    def watched(connection, query, params=None, **options):
        if isinstance(params, dict) and "log_parser" in params:
            kind = "profile" if params["log_parser"] is None else "battle_log"
            plans[kind].append(execute(
                connection, f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {query}", params
            ).fetchone()[0][0])
        return execute(connection, query, params, **options)

    monkeypatch.setattr(psycopg.Connection, "execute", watched)
    return plans
