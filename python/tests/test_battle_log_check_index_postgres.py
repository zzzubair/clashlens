"""Whether newer battle logs already cover an older one is answered through the
saved lists' own index, however many lists are saved.

On 24 December 2026, with 14.9 million saved lists, PostgreSQL began walking
their whole primary key for each battle of each log checked: one check took up
to 68 seconds, and the first Daily board came 30 minutes late. PostgreSQL
guesses that 0.5% of all lists hold a battle, and that guess had outgrown its
4 MB of working memory, so the walk looked cheaper. Here the lists are twice
production's and the working memory production's, both divided by 64, so
PostgreSQL weighs the same choice.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import psycopg
from domain_test_support import close_kept_databases, domain_database, text
from psycopg import sql
from reset_scenarios_postgres_support import SEASON, _even, _ranked, _story, day

from clashlens import claimed_jobs

SAVED_LISTS = 2 * 14_900_000 // 64
LISTS_PER_PLAYER = 677
WORK_MEM = "64kB"
PAGES_PER_BATTLE = 10
"""Finding one battle's list reads the index from its root and then the list
itself, a page or two each. Walking the primary key reads over 1,000."""


def test_older_battle_logs_are_checked_through_the_saved_lists_index(
    database_url: str, archive_server, monkeypatch
) -> None:
    """Saved newest first: two late logs, and one repeating the newest."""
    tag, today = "#2PP", day(5)
    with domain_database(database_url) as connection_info:
        story = _story(connection_info, archive_server, monkeypatch, tag)
        story.players[tag].battles = _even(day(4)) + _even(today)
        story.reset(day(4), {tag: (5300, SEASON)})
        story.reset(today, {tag: (5300, SEASON)})
        _save_older_lists(connection_info)
        newest, *older = (
            story.read(tag, today + timedelta(hours=hours)) for hours in (9, 5, 8, 6)
        )
        pages = _count_list_pages(monkeypatch)
        story.run_worker()
        outcomes = _outcomes(connection_info, [newest, *older])
        story.reset(day(6), {tag: (5300, SEASON)})
        unfinished = story.unfinished_jobs()
        saved = story.saved_day(tag, today)
        board = story.served_board(day(6))

    assert outcomes == ["processed", "superseded", "superseded", "superseded"]
    assert unfinished == []
    assert saved is not None
    assert (saved["state"], saved["start"], saved["end"], saved["attacks"],
            saved["defenses"]) == ("Complete", 5300, 5300, 6, 8)
    assert _ranked(board) == {tag: 5300}
    battles = len(story.players[tag].battles)
    skipped = [read for read, covered in pages if covered]
    assert len(skipped) == len(older)
    assert 0 < min(skipped) and max(skipped) <= PAGES_PER_BATTLE * battles, pages


def _save_older_lists(connection_info: str) -> None:
    """Save SAVED_LISTS lists of 50 battles that no log here shows, by other
    responses, and give new connections production's share of working memory."""
    with psycopg.connect(connection_info, autocommit=True) as connection:
        connection.execute(sql.SQL("ALTER DATABASE {} SET work_mem = {}").format(
            sql.Identifier(connection.info.dbname), sql.Literal(WORK_MEM)))
        close_kept_databases(connection_info)
        connection.execute("SET session_replication_role = replica")
        connection.execute(
            """
            INSERT INTO battle_payload_row_lists (
                parsed_payload_id, reporting_player_id, source_row_ids)
            SELECT n - 1 - %(lists)s, 1 + n %% (%(lists)s / %(each)s),
                   array_fill(n - 1 - %(lists)s, ARRAY[50])
            FROM generate_series(1, %(lists)s) AS n
            """,
            {"lists": SAVED_LISTS, "each": LISTS_PER_PLAYER},
        )
        connection.execute("ANALYZE battle_payload_row_lists")


def _count_list_pages(monkeypatch) -> list[tuple[int, bool]]:
    """From now on, for each battle log checked, the pages of the saved lists
    and their indexes that PostgreSQL read for the answer, and the answer."""
    pages: list[tuple[int, bool]] = []
    check = claimed_jobs.complete_superseded

    def read(connection: Any) -> int:
        return connection.execute(
            """
            SELECT sum(pg_stat_get_xact_blocks_fetched(relation))::bigint
            FROM (SELECT 'battle_payload_row_lists'::regclass::oid
                  UNION ALL SELECT indexrelid FROM pg_index
                  WHERE indrelid = 'battle_payload_row_lists'::regclass) AS lists (relation)
            """
        ).fetchone()[0]

    def counted(database: Any, claim: Any, covered: Any) -> bool:
        def answer(connection: Any) -> bool:
            assert text(connection.execute("SHOW work_mem").fetchone()[0]) == WORK_MEM
            before = read(connection)
            result = covered(connection)
            pages.append((read(connection) - before, result))
            return result

        return check(database, claim, answer)

    monkeypatch.setattr(claimed_jobs, "complete_superseded", counted)
    return pages


def _outcomes(connection_info: str, job_ids: list[int]) -> list[str]:
    with psycopg.connect(connection_info) as connection:
        outcomes = dict(connection.execute(
            "SELECT id, outcome FROM python_processing_jobs WHERE id = ANY(%s)",
            (job_ids,)).fetchall())
    return [text(outcomes[job_id]) for job_id in job_ids]
