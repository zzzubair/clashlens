"""End-to-end: the Season's attacks the Live board breaks ties by, kept up to
date by reading only the Legend days with a new battle report.

Players tied on trophies send battle logs, the real worker saves them, its
timed count runs, and the API serves the Live board. After every way a
counted battle can change, the saved counts must equal a count of the whole
Season, and a turn must not read the whole Season to get there: in December
2026 each five-minute turn read 7 GB on production. FEW_ROWS is more than a
busy turn here needs, and far under one count of the Season.
"""

from __future__ import annotations

import importlib.util
import json
import threading
import time
from datetime import timedelta

import psycopg
import pytest
from domain_test_support import (
    as_api_role,
    close_kept_databases,
    domain_database,
    seed_attacks,
)
from psycopg.conninfo import make_conninfo
from reset_scenarios_postgres_support import (
    PREVIOUS_SEASON,
    SEASON,
    _story,
    attacks,
    day,
)

from clashlens import analytics, api_leaderboard
from clashlens.analytics import tie_order_key
from clashlens.api_db import ApiDatabase
from clashlens.db import Database
from clashlens.domain import ranked_day_for

ALICE, BOB, CAROL = "#2PP", "#8PP", "#9PP"
MINUTE, HOUR, DAY = timedelta(minutes=1), timedelta(hours=1), timedelta(days=1)
NOW = day(27) + 12 * HOUR
FEW_ROWS = 300


class Worker:
    """One worker process's timed count, with its own memory and connection."""

    def __init__(self, connection_info: str, capsys) -> None:
        spec = importlib.util.spec_from_file_location("clashlens.analytics", analytics.__file__)
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.database = Database(
            make_conninfo(connection_info, application_name="counting"), max_size=1)
        self.capsys = capsys

    def turn(self, now=NOW, *, missed: int | None = 0) -> dict:
        """The next turn, as if five minutes had passed: what it logged. It
        finds ``missed`` changes no new report explains, or some if None."""
        if self.module._next_live_tally_at > 0:
            self.module._next_live_tally_at = 0.0
        self.capsys.readouterr()
        self.module.refresh_live_attack_tallies(self.database, now=now)
        logged = json.loads(self.capsys.readouterr().out.splitlines()[-1])
        found = logged.get("missed", 0)
        assert found > 0 if missed is None else found == missed
        return logged

    def rows_read(self, connection_info: str, now=NOW) -> int:
        """How many battle rows the next turn reads."""
        close_kept_databases(connection_info)
        with psycopg.connect(connection_info, autocommit=True) as connection:
            while connection.execute(
                "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()"
                " AND backend_type = 'client backend' AND application_name <> 'counting'"
            ).fetchone()[0] > 1:
                time.sleep(0.05)

            def read() -> int:
                with self.database.pool.connection() as mine:
                    mine.execute("SELECT pg_stat_force_next_flush()")
                return int(connection.execute(
                    "SELECT sum(seq_tup_read + COALESCE(idx_tup_fetch, 0))"
                    " FROM pg_stat_user_tables WHERE relname IN"
                    " ('legend_battles', 'battle_perspectives', 'battle_evidence')"
                ).fetchone()[0])

            before = read()
            assert self.turn(now)["status"] == "complete"
            return read() - before

    def close(self) -> None:
        self.database.close()


def _whole_count(connection, now=NOW) -> dict[int, tuple[int, int]]:
    season = ranked_day_for(now)
    return {row[0]: (row[1], row[2]) for row in connection.execute(
        """
        SELECT b.attacker_player_id, count(*)::int, sum(e.destruction_percentage)::int
        FROM legend_battles b
        JOIN battle_perspectives p ON p.battle_id = b.id AND p.perspective = 'attacker'
        JOIN battle_evidence e ON e.id = p.evidence_id
        WHERE b.ranked_day_start >= %s AND b.ranked_day_start < %s GROUP BY 1
        """, (season.season_start, season.season_end)).fetchall()}


def _saved(connection, now=NOW) -> dict[int, tuple[int, int]]:
    return {row[0]: (row[1], row[2]) for row in connection.execute(
        "SELECT player_id, attacks, destruction FROM live_attack_tallies"
        " WHERE official_season_id = %s AND attacks > 0",
        (ranked_day_for(now).official_season_id,)).fetchall()}


def _exact(connection_info: str, now=NOW) -> dict[int, tuple[int, int]]:
    """The saved counts, once they equal a count of the whole Season."""
    with psycopg.connect(connection_info) as connection:
        saved = _saved(connection, now)
        assert saved == _whole_count(connection, now)
    return saved


def _seed_season(connection_info: str) -> list[int]:
    """200 players with 8 attacks on each of the Season's first 26 days,
    enough for the database to prefer its indexes, as production's does."""
    with psycopg.connect(connection_info) as connection:
        ids = [row[0] for row in connection.execute(
            "INSERT INTO players (normalized_tag, active)"
            " SELECT '#QC' || n, false FROM generate_series(1000, 1199) AS n RETURNING id")]
        connection.execute("SET LOCAL session_replication_role = replica")
        connection.execute(
            """
            WITH battle AS (
                INSERT INTO legend_battles
                    (ranked_day_start, attacker_player_id, defender_player_id)
                SELECT %(start)s + number * interval '1 day', (%(ids)s::bigint[])[n + 1],
                       (%(ids)s::bigint[])[(n + attack) %% 200 + 1]
                FROM generate_series(0, 25) AS number, generate_series(0, 199) AS n,
                     generate_series(1, 8) AS attack
                RETURNING id, attacker_player_id, ranked_day_start + interval '1 hour' AS at
            ), evidence AS (
                INSERT INTO battle_evidence (
                    battle_id, source_row_id, observation_id, reporting_player_id,
                    perspective, battle_timestamp, stars, destruction_percentage,
                    army_share_code, attacker_gain, defender_loss, trophy_rule_version,
                    source_observed_at, parser_version)
                SELECT id, -id, -id, attacker_player_id, 'attacker', at, 1, 50 + id %% 50,
                       repeat('u9x132-', 17), 0, 0, 'test', at, 'test'
                FROM battle RETURNING id, battle_id, source_observed_at
            )
            INSERT INTO battle_perspectives
                (battle_id, perspective, evidence_id, source_observed_at)
            SELECT battle_id, 'attacker', id, source_observed_at FROM evidence
            """, {"start": SEASON, "ids": ids})
    with psycopg.connect(connection_info, autocommit=True) as connection:
        for table in ("legend_battles", "battle_perspectives", "battle_evidence"):
            connection.execute(f"ANALYZE {table}")
    return ids


@pytest.fixture
def season(database_url: str, capsys):
    """A database deep in a Season, its players and a way to start workers."""
    workers = []
    with domain_database(database_url) as connection_info:
        ids = _seed_season(connection_info)

        def start() -> Worker:
            workers.append(Worker(connection_info, capsys))
            return workers[-1]

        try:
            yield connection_info, ids, start
        finally:
            for worker in workers:
                worker.close()


def test_the_live_board_follows_every_changed_battle(
    season, archive_server, monkeypatch
) -> None:
    """In order: ALICE wins at 100%, BOB and CAROL at less. A quiet turn, then
    one with new battles, read few rows. BOB's battle in the last minute of
    Day 26 is first reported on Day 27. The game corrects ALICE's result,
    then dates it a day later. Rows are moved by hand, as migration 0057 once
    did, to another day, attacker and Season: the slow full count finds them,
    and so does a restart. Then the Season ends: a last battle of the old one,
    reported after the Reset, does not count in the new one."""
    connection_info, _, start = season
    story = _story(connection_info, archive_server, monkeypatch, ALICE, BOB, CAROL)
    worker = start()

    def board(now=NOW) -> list[str]:
        """The tied players as the API serves them, in the order of an
        independent count of the whole Season."""
        counts = _exact(connection_info, now)
        with psycopg.connect(connection_info) as connection:
            ids = dict(connection.execute("SELECT normalized_tag, id FROM players").fetchall())
        api = ApiDatabase(as_api_role(connection_info))
        try:
            served = api_leaderboard.get_live_leaderboard(api, limit=100, now=now)
        finally:
            api.close()
        tags = [entry["tag"] for entry in served["entries"]]
        assert tags == sorted(
            tags, key=lambda tag: tie_order_key(*counts.get(ids[tag], (0, 0)), tag))
        return tags

    def logs(at, *tags: str) -> None:
        for tag in tags:
            story.read(tag, at)
        story.run_worker()

    story.players[ALICE].battles = attacks(day(26), 40)
    story.players[BOB].battles = attacks(day(26), 20)
    story.players[CAROL].battles = attacks(day(26), 5)
    story.reads(day(26) + 9 * HOUR, {ALICE: 5300, BOB: 5300, CAROL: 5300})
    story.run_worker()
    assert worker.turn()["status"] == "complete"
    assert board() == [ALICE, BOB, CAROL]

    assert worker.rows_read(connection_info) < FEW_ROWS
    story.players[CAROL].battles += attacks(day(27), 40, 40)
    logs(day(27) + 4 * HOUR, CAROL)
    assert worker.rows_read(connection_info) < FEW_ROWS
    board()

    story.players[BOB].battles += attacks(day(27) - HOUR - MINUTE, 40)
    logs(day(27) + 5 * HOUR, BOB)
    worker.turn()
    assert board()[0] == ALICE

    before = _exact(connection_info)
    story.players[ALICE].battles = attacks(day(26), 5)
    logs(day(27) + 6 * HOUR, ALICE)
    worker.turn()
    assert _exact(connection_info) != before
    assert board()[-1] == ALICE

    story.players[ALICE].battles = attacks(day(27), 40)
    logs(day(27) + 7 * HOUR, ALICE)
    worker.turn()
    board()

    with psycopg.connect(connection_info) as connection:
        ids = dict(connection.execute("SELECT normalized_tag, id FROM players").fetchall())
        move = ("UPDATE legend_battles SET {} WHERE id = (SELECT min(id) FROM legend_battles"
                " WHERE attacker_player_id = %s AND ranked_day_start >= %s)")
        connection.execute(move.format("ranked_day_start = ranked_day_start - interval '3 days'"),
                           (ids[BOB], SEASON))
        connection.execute(move.format(f"attacker_player_id = {ids[BOB]}"), (ids[CAROL], SEASON))
        connection.execute(move.format(f"ranked_day_start = '{PREVIOUS_SEASON.isoformat()}'"),
                           (ids[ALICE], SEASON))
    monkeypatch.setattr(worker.module, "FULL_TALLY_SECONDS", 0, raising=False)
    if getattr(worker.module, "_live_counts", None) is not None:
        worker.module._live_counts = worker.module._live_counts._replace(full_at=0.0)
    worker.turn(missed=None)
    board()
    restarted = start()
    restarted.turn()
    board()

    new = day(29)
    story.players[BOB].battles += attacks(new - HOUR - MINUTE, 40)
    story.players[CAROL].battles += attacks(new, 20)
    story.reads(new + 2 * HOUR, {ALICE: 5300, BOB: 5300, CAROL: 5300}, new)
    story.run_worker()
    for process in (worker, restarted):
        process.turn(new + 3 * HOUR)
        assert len(_exact(connection_info, new + 3 * HOUR)) == 1
    story.players[ALICE].battles += attacks(new + 3 * HOUR, 40)
    logs(new + 5 * HOUR, ALICE)
    assert restarted.rows_read(connection_info, new + 6 * HOUR) < FEW_ROWS
    assert len(_exact(connection_info, new + 6 * HOUR)) == 2
    assert story.unfinished_jobs() == []


def test_a_report_saved_late_under_a_lower_number_is_counted(season, monkeypatch) -> None:
    """``slow`` numbers its report, then saves it only after later-numbered
    ones are counted. A worker that starts meanwhile cannot know it has every
    report. Each turn saves the whole count its process holds, so spoiling the
    saved counts between turns shows that each holds the late report."""
    connection_info, ids, start = season
    worker, later = start(), start()
    worker.turn()
    monkeypatch.setattr(later.module, "FIRST_TALLY_WAIT_SECONDS", 0.2, raising=False)
    with psycopg.connect(connection_info) as slow, psycopg.connect(connection_info) as quick:
        slow.execute("BEGIN")
        seed_attacks(slow, ids[0], [(day(20), 100)])
        for _ in range(3):
            seed_attacks(quick, ids[1], [(day(27), 90)])
            quick.commit()
            worker.turn()
            later.turn()
            _exact(connection_info)
        before = _exact(connection_info)[ids[0]]
        slow.commit()
        for process in (worker, later):
            process.turn()
            _exact(connection_info)
            with quick.transaction():
                quick.execute("UPDATE live_attack_tallies SET attacks = 1, destruction = 1")
        for process in (worker, later):
            process.turn()
            _exact(connection_info)
            with quick.transaction():
                quick.execute("UPDATE live_attack_tallies SET attacks = 1, destruction = 1")
        worker.turn()
    assert _exact(connection_info)[ids[0]] == (before[0] + 1, before[1] + 100)
    assert worker.rows_read(connection_info) < FEW_ROWS


@pytest.mark.parametrize("failure", [
    "PERFORM pg_terminate_backend(pg_backend_pid())", "RAISE EXCEPTION 'disk full'",
])
def test_a_failed_turn_is_made_up_by_the_next(season, failure: str) -> None:
    connection_info, ids, start = season
    worker = start()
    worker.turn()
    with psycopg.connect(connection_info, autocommit=True) as connection:
        before = _saved(connection)
        connection.execute(
            f"""
            CREATE FUNCTION fail_turn() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER AS $$
            BEGIN {failure}; RETURN NULL; END $$;
            CREATE TRIGGER fail_turn AFTER INSERT ON live_attack_tallies
            FOR EACH STATEMENT EXECUTE FUNCTION fail_turn()
            """)
        seed_attacks(connection, ids[0], [(day(27), 100), (day(3), 7)])
        for _ in range(2):
            assert worker.turn()["status"] == "failed"
            assert _saved(connection) == before
        seed_attacks(connection, ids[1], [(day(27), 100)])
        connection.execute("DROP TRIGGER fail_turn ON live_attack_tallies")
    assert worker.rows_read(connection_info) < FEW_ROWS
    _exact(connection_info)


def test_two_workers_taking_turns_or_overlapping_stay_exact(season) -> None:
    """Leadership passes back and forth, and a process that has just lost it
    is still in its turn when the other's runs: both wait on a player's row."""
    connection_info, ids, start = season
    first, second = start(), start()
    with psycopg.connect(connection_info, autocommit=True) as connection:
        for number, process in enumerate((first, second, first, second, second, first)):
            seed_attacks(connection, ids[number], [(day(27), 80), (day(number + 1), 60)])
            process.turn()
            _exact(connection_info)
        seed_attacks(connection, ids[0], [(day(27), 33)])
        for process in (first, second):
            process.module._next_live_tally_at = 0.0
        with psycopg.connect(connection_info) as holder:
            holder.execute("SELECT 1 FROM live_attack_tallies WHERE player_id = %s FOR UPDATE",
                           (ids[0],))
            turns = [threading.Thread(target=process.module.refresh_live_attack_tallies,
                                      args=(process.database,), kwargs={"now": NOW})
                     for process in (first, second)]
            turns[0].start()
            time.sleep(0.5)
            seed_attacks(connection, ids[0], [(day(27), 44)])
            turns[1].start()
            time.sleep(0.5)
        for turn in turns:
            turn.join(30)
            assert not turn.is_alive()
    _exact(connection_info)


def test_a_player_with_every_attack_of_the_season(season) -> None:
    connection_info, ids, start = season
    worker = start()
    worker.turn()
    last = day(28) + 23 * HOUR
    with psycopg.connect(connection_info, autocommit=True) as connection:
        seed_attacks(connection, ids[0], [(day(n), 100) for n in (27, 28) for _ in range(8)])
        connection.execute("ANALYZE legend_battles")
    assert worker.rows_read(connection_info, last) < FEW_ROWS
    assert _exact(connection_info, last)[ids[0]][0] == 28 * 8


def test_a_change_today_without_a_report_is_fixed_and_logged_next_turn(season) -> None:
    connection_info, ids, start = season
    worker = start()
    with psycopg.connect(connection_info, autocommit=True) as connection:
        seed_attacks(connection, ids[0], [(day(27), 100), (day(27), 60)])
        seed_attacks(connection, ids[1], [(day(27), 70)])
        worker.turn()
        connection.execute(
            "UPDATE battle_evidence SET destruction_percentage = 10 WHERE id ="
            " (SELECT max(id) FROM battle_evidence WHERE destruction_percentage = 60)")
        seed_attacks(connection, ids[2], [(day(27), 80)])
    worker.turn(missed=1)
    _exact(connection_info)
    worker.turn()
