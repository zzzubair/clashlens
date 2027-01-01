"""Whether a later unchanged check covers a day's readings is answered by
reading one player's saved check, however many players have one.

On 1 January 2027 production read all 126,543 saved checks, about 15,000
pages, for each Legend day calculated: the lookup named the player by ID,
which no index holds. The collector keys each check by the player's tag.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from collector_db_postgres_support import _handoff
from domain_test_support import domain_database
from reset_scenarios_postgres_support import (
    READ_AFTER,
    SEASON,
    _even,
    _ranked,
    _story,
    attacks,
    day,
    defenses,
    multiplayer,
)

from clashlens import queue_refresh
from clashlens.collector_db import CollectorDatabase

REPEATED, FULL, CHANGED = "#2PP", "#8PP", "#9PP"
MISSING, IN_FLIGHT, DROPPED, DISAGREED = "#2QQ", "#8QQ", "#9QQ", "#2GG"
UNANSWERED = (REPEATED, FULL, CHANGED, MISSING, IN_FLIGHT, DROPPED)
TAGS = (*UNANSWERED, DISAGREED)
OTHER_PLAYERS = 10_000
PAGES_PER_CHECK = 10
"""The index from its root, then the check itself: 3 or 4 pages. Reading
every check here takes over 300."""
CHECKED = datetime(2026, 10, 7, 5, 50, tzinfo=UTC)


def test_one_players_saved_check_covers_their_reading(
    database_url: str, archive_server, monkeypatch
) -> None:
    """Each day starts at 5,300 and gains 30 over 6 attacks and 7 defenses,
    less 30 for the defense it lacked; its Reset profile never answered. At
    05:40 each profile reads 5,300, after the last saved battle log: a battle
    the log lacks could explain it, so it proves no loss, and the board keeps
    the last reading before the Reset, 5,300, uncertain. At 05:50 the
    collector checks each log and finds nothing new:

    - REPEATED's 13 rows came back byte for byte, so the log covers the
      reading, which proves the day: the board shows 5,330, confirmed.
    - FULL's log has all 50 rows, CHANGED's came back in other bytes, and
      MISSING's check names no saved log: none covers the reading.
    - IN_FLIGHT's check is saved while the worker calculates the day, which
      reads the one before it without waiting; the next calculation covers.
    - DROPPED's connection ends during the lookup: the job runs again
      once its lease runs out and answers as REPEATED's.
    - DISAGREED ended at 5,300 as its Reset reading shows, then reads 5,340:
      once its check covers that, the day is Uncertain. The board keeps the
      total its Reset reading proved."""
    start, end = day(2), day(3)
    with domain_database(database_url) as connection_info:
        story = _story(connection_info, archive_server, monkeypatch, *TAGS)
        for tag in UNANSWERED:
            story.players[tag].battles = [
                *attacks(start, *[40] * 6), *defenses(start, *[30] * 7)]
        story.players[DISAGREED].battles = _even(start)
        story.players[FULL].battles += multiplayer(start + timedelta(hours=10), 40)
        story.reset(start, dict.fromkeys(TAGS, (5300, SEASON)))
        story.read(FULL, start + timedelta(hours=9))
        story.reset(end, {**dict.fromkeys(UNANSWERED, (None, SEASON)), DISAGREED: (5300, SEASON)})
        checks = _save_checks(connection_info, end + READ_AFTER)
        pages = _count_pages(monkeypatch)
        for tag in TAGS:
            story.read(tag, CHECKED - timedelta(minutes=10), 5340 if tag == DISAGREED else 5300)

        def days() -> dict[str, str]:
            return {tag: story.saved_day(tag, start)["state"] for tag in TAGS}

        with psycopg.connect(connection_info) as saving:
            check = checks[IN_FLIGHT]
            queue_refresh.queue_for_check(saving, check)
            CollectorDatabase._upsert_response_state(
                saving, check, _saved_log(saving, IN_FLIGHT), False)
            story.run_worker()
            unchecked = days()
        story.run_worker()
        committed = days()

        collector = CollectorDatabase(connection_info)
        try:
            for tag in (REPEATED, FULL, CHANGED, MISSING, DROPPED, DISAGREED):
                assert collector.record_response(checks[tag]).observation_id is None
        finally:
            collector.close()
        with psycopg.connect(connection_info) as connection:
            connection.execute(
                "UPDATE collector_response_state SET last_observation_id = NULL"
                " WHERE normalized_tag = %s", (MISSING,))
            dropped = connection.execute(
                "SELECT id FROM players WHERE normalized_tag = %s", (DROPPED,)).fetchone()[0]
        pages.drop = dropped
        with pytest.raises(psycopg.OperationalError):
            story.run_worker()
        with psycopg.connect(connection_info) as connection:
            assert connection.execute(
                "UPDATE python_processing_jobs SET lease_expires_at ="
                " clock_timestamp() - interval '1 second' WHERE status = 'leased'").rowcount == 1
        story.run_worker()
        checked = days()
        story.wait(timedelta(hours=1))
        board = story.served_board(end)
        unfinished = story.unfinished_jobs()

    unproven = dict.fromkeys(UNANSWERED, "Partial")
    assert unfinished == []
    assert unchecked == {**unproven, DISAGREED: "Complete"}
    assert committed == {**unchecked, IN_FLIGHT: "Complete"}
    assert checked == {**committed, REPEATED: "Complete", DROPPED: "Complete",
                       DISAGREED: "Inconsistent"}
    _ranked(board)
    assert {entry["tag"]: (entry["trophies"], entry["confidence"]) for entry in board["entries"]} == {
        **dict.fromkeys((REPEATED, IN_FLIGHT, DROPPED), (5330, "confirmed")),
        **dict.fromkeys((FULL, CHANGED, MISSING), (5300, "uncertain")),
        DISAGREED: (5300, "confirmed")}
    assert pages.drop is None
    assert len(pages.read) >= len(TAGS)
    assert 0 < max(pages.read) <= PAGES_PER_CHECK, pages.read


def _saved_log(connection: psycopg.Connection, tag: str) -> int:
    """The player's newest saved battle log."""
    return connection.execute(
        "SELECT id FROM collector_observations WHERE normalized_tag = %s"
        " AND endpoint = 'battle_log' ORDER BY response_completed_at DESC LIMIT 1",
        (tag,)).fetchone()[0]


def _save_checks(connection_info: str, at: datetime) -> dict[str, object]:
    """Save every player's check of the battle log read at ``at``, and
    OTHER_PLAYERS more players' checks. Return each player's next check."""
    checks = {}
    with psycopg.connect(connection_info, autocommit=True) as connection:
        connection.execute("SET session_replication_role = replica")
        connection.execute(
            """
            WITH other AS (
                INSERT INTO players (normalized_tag)
                SELECT '#Y' || n FROM generate_series(1, %s) AS n RETURNING id, normalized_tag)
            INSERT INTO collector_response_state (
                scope, identity_key, endpoint, player_id, normalized_tag, last_response_hash,
                last_content_fingerprint, last_occurrence_key, last_applied_occurrence_key,
                last_seen_at, last_success_at)
            SELECT 'player', normalized_tag, 'battle_log', id, normalized_tag, repeat('a', 64),
                   repeat('a', 64), 'other', 'other', %s, %s FROM other
            """,
            (OTHER_PLAYERS, at, at))
        for tag in TAGS:
            player_id, digest = connection.execute(
                "SELECT player_id, response_hash FROM collector_observations WHERE id = %s",
                (_saved_log(connection, tag),)).fetchone()
            CollectorDatabase._upsert_response_state(
                connection,
                _handoff(occurrence_key=f"log-{tag}", response_hash=digest, player_id=player_id,
                         tag=tag, endpoint="battle_log", completed_at=at),
                _saved_log(connection, tag))
            checks[tag] = _handoff(
                occurrence_key=f"check-{tag}", player_id=player_id, tag=tag,
                endpoint="battle_log", completed_at=CHECKED, content_fingerprint=digest,
                response_hash="f" * 64 if tag == CHANGED else digest)
        connection.execute("ANALYZE collector_response_state")
    return checks


class _Pages:
    """The pages of the saved checks and their index PostgreSQL read for each
    lookup, and the player whose next lookup loses its connection."""

    def __init__(self) -> None:
        self.read: list[int] = []
        self.drop: int | None = None


def _count_pages(monkeypatch) -> _Pages:
    pages = _Pages()
    execute = psycopg.Connection.execute

    def fetched(connection: psycopg.Connection) -> int:
        return execute(
            connection,
            """
            SELECT sum(pg_stat_get_xact_blocks_fetched(relation))::bigint
            FROM (SELECT 'collector_response_state'::regclass::oid
                  UNION ALL SELECT indexrelid FROM pg_index
                  WHERE indrelid = 'collector_response_state'::regclass) AS checks (relation)
            """).fetchone()[0]

    def counted(connection, query, params=None, **kwargs):
        if "max(state.last_success_at)" not in str(query):
            return execute(connection, query, params, **kwargs)
        if pages.drop is not None and params[0] == pages.drop:
            pages.drop = None
            with psycopg.connect(connection.info.dsn, password=connection.info.password,
                                 autocommit=True) as admin:
                execute(admin, "SELECT pg_terminate_backend(%s, 5000)",
                        (connection.info.backend_pid,))
        before = fetched(connection)
        cursor = execute(connection, query, params, **kwargs)
        pages.read.append(fetched(connection) - before)
        return cursor

    monkeypatch.setattr(psycopg.Connection, "execute", counted)
    return pages
