"""The collector's poll for due Refreshes reads only Refresh work.

Every change to a waiting collector_work row leaves a dead entry in the index
of waiting work until PostgreSQL cleans the table. On 1 January 2027 production
held 313,204 dead rows, and each poll read about 290,000 index entries of every
lane twice, 76,183 pages, usually to return nothing. Both polls were one
statement, and PostgreSQL keeps one plan for a repeated statement, so the plan
it kept could not use the lane. Here WAITED checks leave the dead entries.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import psycopg
import pytest
from domain_test_support import domain_database, store_observation
from reset_scenarios_postgres_support import (
    READ_AFTER,
    SEASON,
    Story,
    _ranked,
    _story,
    attacks,
    day,
    defenses,
)

from clashlens.collector_db import CollectorDatabase

WAITED = 10_000
POLLS = 20
"""Past the fifth, when PostgreSQL may keep one plan for the statement."""
POLL_PAGES = 20
ONE_READ_PAGES = 900
NOW = day(4) - timedelta(hours=2)


def _finish_waited_checks(connection_info: str) -> None:
    """WAITED checks that each changed once while waiting and then ended, with
    statistics from when they waited, as production's are from each Reset."""
    with psycopg.connect(connection_info, autocommit=True) as connection:
        connection.execute("ALTER TABLE collector_work SET (autovacuum_enabled = false)")
        connection.execute(
            """
            WITH waited AS (
                INSERT INTO players (normalized_tag, active) VALUES ('#9999999', false)
                RETURNING id, normalized_tag
            )
            INSERT INTO collector_work (kind, lane, scope, player_id, normalized_tag,
                due_at, coalescing_key, battle_log_status)
            SELECT 'discovery_profile', 'ordinary', 'player', id, normalized_tag,
                   %s, 'waited:' || n, 'not_applicable'
            FROM waited, generate_series(1, %s) AS n
            """,
            (day(1), WAITED),
        )
        connection.execute("UPDATE collector_work SET profile_status = 'observed'")
        connection.execute("ANALYZE collector_work")
        connection.execute("UPDATE collector_work SET status = 'cancelled'")


def _refreshes(connection_info: str, *waiting: tuple[str, str, str, datetime]) -> dict[str, int]:
    """Interactive work for new players, as (tag, kind, status, due time)."""
    with psycopg.connect(connection_info) as connection:
        return {
            tag: connection.execute(
                """
                WITH asked AS (
                    INSERT INTO players (normalized_tag, active) VALUES (%(tag)s, false)
                    ON CONFLICT (normalized_tag) DO UPDATE SET normalized_tag = %(tag)s
                    RETURNING id
                )
                INSERT INTO collector_work (kind, lane, scope, player_id, normalized_tag,
                    due_at, coalescing_key, status, league_history_status)
                SELECT %(kind)s, 'interactive', 'player', id, %(tag)s, %(due)s,
                       'interactive:' || %(tag)s, %(status)s,
                       CASE WHEN %(kind)s = 'live_refresh' THEN 'not_applicable' ELSE 'pending' END
                FROM asked RETURNING id
                """,
                {"tag": tag, "kind": kind, "status": status, "due": due},
            ).fetchone()[0]
            for tag, kind, status, due in waiting
        }


def _polled(database: CollectorDatabase, now: datetime, **poll) -> list[int | None]:
    return [intent.work_id for intent in database.pending_intents(
        limit=32, now=now, reset_limit=64, **poll)]


def _pages(database: CollectorDatabase) -> int:
    """The collector_work pages read so far, once this session reports its own."""
    with database.connection() as connection:
        connection.execute("SELECT pg_stat_force_next_flush()")
    with database.connection() as connection:
        return connection.execute(
            "SELECT heap_blks_read + heap_blks_hit + idx_blks_read + idx_blks_hit"
            " FROM pg_statio_user_tables WHERE relid = 'collector_work'::regclass"
        ).fetchone()[0]


def _poll_pages(database: CollectorDatabase, now: datetime, *, interactive: bool) -> float:
    """Pages one of the two polls reads on a connection that makes both in turn."""
    for _ in range(POLLS):
        _polled(database, now, interactive=True)
        _polled(database, now, interactive=False)
    before = _pages(database)
    for _ in range(POLLS):
        _polled(database, now, interactive=interactive)
    return (_pages(database) - before) / POLLS


def test_refresh_poll_reads_no_other_lanes_dead_work(database_url: str) -> None:
    with domain_database(database_url) as connection_info:
        _finish_waited_checks(connection_info)
        database = CollectorDatabase(connection_info, max_size=1)
        try:
            empty = _poll_pages(database, NOW, interactive=True)
            refreshes = _refreshes(connection_info, *(
                (f"#{tag}", "live_refresh", "pending", NOW - timedelta(seconds=n))
                for n, tag in enumerate(("2PP", "8PP", "9PP"))))
            waiting = _poll_pages(database, NOW, interactive=True)
            picked = _polled(database, NOW, interactive=True)
        finally:
            database.close()
    assert picked == list(refreshes.values())[::-1]
    assert (empty <= POLL_PAGES, waiting <= POLL_PAGES) == (True, True), (empty, waiting)


def test_two_collectors_pick_the_same_due_refreshes_and_survive_a_lost_connection(
    database_url: str,
) -> None:
    with domain_database(database_url) as connection_info:
        work = _refreshes(
            connection_info,
            ("#2PP", "live_refresh", "pending", NOW - timedelta(seconds=5)),
            ("#8PP", "initial_collection", "pending", NOW - timedelta(seconds=10)),
            ("#9PP", "live_refresh", "waiting_retry", NOW - timedelta(minutes=5)),
            ("#PPP", "initial_collection", "waiting_retry", NOW + timedelta(seconds=5)),
            ("#YPP", "live_refresh", "pending", NOW - timedelta(seconds=20)),
            ("#LPP", "live_refresh", "complete", NOW - timedelta(seconds=30)),
        )
        held = [work["#YPP"]]
        due = [work["#9PP"], work["#8PP"], work["#2PP"]]
        first, second = (CollectorDatabase(connection_info, max_size=1) for _ in range(2))
        try:
            with ThreadPoolExecutor(2) as pool:
                for _ in range(POLLS):
                    picks = pool.map(
                        lambda each: _polled(each, NOW, interactive=True, held=held),
                        (first, second))
                    assert list(picks) == [due, due]
                assert _polled(first, NOW, interactive=False) == []
                assert _polled(first, NOW, held=held) == due

                with first.connection() as connection:
                    backend = connection.info.backend_pid
                with psycopg.connect(connection_info, autocommit=True) as admin:
                    with admin.transaction():
                        admin.execute("LOCK TABLE collector_work IN ACCESS EXCLUSIVE MODE")
                        lost = pool.submit(_polled, first, NOW, interactive=True, held=held)
                        while not admin.execute(
                            "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE pid = %s AND NOT granted)",
                            (backend,),
                        ).fetchone()[0]:
                            assert not lost.done()
                        admin.execute("SELECT pg_terminate_backend(%s)", (backend,))
                    with pytest.raises(psycopg.OperationalError):
                        lost.result(timeout=30)
                assert _polled(first, NOW, interactive=True, held=held) == due
        finally:
            first.close()
            second.close()


def _collect_reset(story: Story, database: CollectorDatabase, boundary: datetime,
                   trophies: dict[str, int]) -> list[tuple[int, str]]:
    """Save the readings of the Reset's pairs as the collector's polls pick
    them, two at a time, and return each pair's work ID and tag in that order."""
    at = boundary + READ_AFTER
    order = []
    while picked := [
        intent for intent in database.pending_intents(
            limit=32, now=at, interactive=False, reset_limit=2)
        if intent.kind == "reset_baseline"
    ]:
        for intent in picked:
            tag = intent.normalized_tag
            bodies = {"profile": story.players[tag].profile(trophies[tag], SEASON),
                      "battle_log": story.players[tag].log(at)}
            saved = [store_observation(
                story.connection_info, story.archive_server, endpoint=endpoint, body=body,
                occurrence_key=f"picked-{intent.work_id}-{endpoint}", observed_at=at,
                normalized_tag=tag)[0] for endpoint, body in bodies.items()]
            with psycopg.connect(story.connection_info) as connection:
                connection.execute(
                    "UPDATE collector_work SET profile_status = 'observed',"
                    " battle_log_status = 'observed', profile_observation_id = %s,"
                    " battle_log_observation_id = %s WHERE id = %s",
                    (*saved, intent.work_id))
            assert database.complete_intent(intent.work_id)
            order.append((intent.work_id, tag))
    return order


def test_reset_polls_beside_refreshes_reach_the_published_board(
    database_url: str, archive_server, monkeypatch
) -> None:
    """The Reset's pairs, picked by the polls and read by the real worker, make
    the Daily board, while a waiting Refresh is found without reading them and
    the Reset's own poll reads the waiting work once.
    Opponents are not tracked, so the Reset reads only the five."""
    tags, reset = ("#2PP", "#8PP", "#9PP", "#PPP", "#YPP"), day(4)
    with domain_database(database_url) as connection_info:
        _finish_waited_checks(connection_info)
        story = _story(connection_info, archive_server, monkeypatch, *tags)
        for gain, tag in enumerate(tags):
            story.players[tag].battles = (
                attacks(day(2), 40, 40) + defenses(day(2), 30, 30)
                + attacks(day(3), 40, 20 + gain) + defenses(day(3), 30, 30))
        story.reset(day(2), dict.fromkeys(tags, (5300, SEASON)))
        story.reset(day(3), dict.fromkeys(tags, (5320, SEASON)))
        ended = {tag: 5320 + gain for gain, tag in enumerate(tags)}
        with psycopg.connect(connection_info) as connection:
            connection.execute("UPDATE players SET active = normalized_tag = ANY(%s),"
                               " next_due_at = CASE WHEN normalized_tag = ANY(%s) THEN %s END",
                               (list(tags), list(tags), reset))
        database = CollectorDatabase(connection_info, max_size=1)
        try:
            assert database.begin_reset(reset) is not None
            refresh = _refreshes(connection_info, ("#LPP", "live_refresh", "pending", reset))
            pages = _poll_pages(database, reset + READ_AFTER, interactive=True)
            reset_pages = _poll_pages(database, reset + READ_AFTER, interactive=False)
            found = _polled(database, reset + READ_AFTER, interactive=True)
            order = _collect_reset(story, database, reset, ended)
        finally:
            database.close()
        story._at(reset + READ_AFTER)
        story.run_worker()
        board = story.served_board(reset)
    assert found == list(refresh.values())
    assert order == sorted(order)
    assert {tag for _work_id, tag in order} == set(tags)
    assert _ranked(board) == ended
    assert pages <= POLL_PAGES, pages
    assert reset_pages <= ONE_READ_PAGES, reset_pages


def test_reset_poll_reads_waiting_work_once(database_url: str) -> None:
    """The Reset's share and everyone else's come from one read of the waiting
    work, 671 pages here; reading it once for each took 1,342."""
    with domain_database(database_url) as connection_info:
        _finish_waited_checks(connection_info)
        database = CollectorDatabase(connection_info, max_size=1)
        try:
            for _ in range(POLLS):
                assert _polled(database, NOW, interactive=False) == []
            before = _pages(database)
            for _ in range(POLLS):
                _polled(database, NOW, interactive=False)
            pages = (_pages(database) - before) / POLLS
        finally:
            database.close()
    assert pages <= ONE_READ_PAGES, pages


def test_season_opening_reset_is_picked_from_memory_in_order(database_url: str) -> None:
    """15,000 players' Reset pairs, settlement checks and Season history checks,
    all due, are read without a disk file, and a held pair is passed over."""
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info) as connection:
            connection.execute(
                "INSERT INTO players (normalized_tag, active, next_due_at)"
                " SELECT '#' || translate(to_char(n, 'FM000000'), '1345679', 'QGRJCUV'), true, %s"
                " FROM generate_series(1, 15000) AS n", (SEASON,))
        database = CollectorDatabase(connection_info, max_size=1)
        try:
            assert database.begin_reset(SEASON) is not None
            at = SEASON + timedelta(minutes=25)
            with psycopg.connect(connection_info, autocommit=True) as connection:
                work = {kind: ids for kind, ids in connection.execute(
                    "SELECT kind, array_agg(id ORDER BY id) FROM collector_work GROUP BY kind")}
                held = work["reset_baseline"][:2]
                for _ in range(POLLS):
                    picked = _polled(database, at, interactive=False, held=held)
                no_reset = [intent.work_id for intent in database.pending_intents(
                    limit=32, now=at, interactive=False, held=held, reset_limit=0)]
                _pages(database)
                spilled = connection.execute(
                    "SELECT temp_files FROM pg_stat_database WHERE datname = current_database()"
                ).fetchone()[0]
        finally:
            database.close()
    assert {kind: len(ids) for kind, ids in work.items()} == dict.fromkeys(
        ("reset_baseline", "reset_settlement", "league_history_refresh"), 15_000)
    history = work["league_history_refresh"][:32]
    assert picked == work["reset_baseline"][2:66] + history
    assert no_reset == history
    assert spilled == 0
