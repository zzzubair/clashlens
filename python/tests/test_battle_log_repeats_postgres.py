"""A battle log repeats most of its rows from the last one. Saving it must
look up by fingerprint only the reports the player's newest other saved
log does not list, write only the battles that are new or reported
differently, and save exactly what a full save would: the same battles,
reports, armies, day results and board.

From 05:00 to 05:45 on 12 and 13 November 2026, saving a battle log's
battles took 41% of each log's time on production, and looking up every
row's report by its fingerprint was its largest cost. At the 22 December
2026 Reset, saving every repeated battle and rereading its armies was still
over half of each log's time.
"""

from __future__ import annotations

import json
import time
from dataclasses import replace
from datetime import datetime, timedelta

import psycopg
from domain_test_support import close_kept_databases, domain_database, text
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from reset_scenarios_postgres_support import (
    SEASON,
    THROWER,
    _even,
    _ranked,
    _story,
    attacks,
    day,
    defenses,
)

STEADY, CLIMBER = "#9PP", "#2PP"


def _fingerprint_lookups(connection_info: str) -> int:
    """Index reads of saved reports by fingerprint, once every worker
    connection has closed and so has reported its counts."""
    with psycopg.connect(connection_info, autocommit=True) as connection:
        for _ in range(100):
            if not connection.execute(
                "SELECT count(*) FROM pg_stat_activity"
                " WHERE datname = current_database() AND pid <> pg_backend_pid()"
            ).fetchone()[0]:
                break
            time.sleep(0.1)
        else:
            raise AssertionError("worker connections are still open")
        return int(connection.execute(
            "SELECT idx_scan FROM pg_stat_user_indexes"
            " WHERE indexrelname = 'battle_source_rows_report_hash'"
        ).fetchone()[0])


def test_a_repeated_battle_log_looks_up_only_its_new_reports(
    database_url: str, archive_server, monkeypatch
) -> None:
    """Two players are read through their Legend day as the collector reads
    them: a log every few hours, each repeating every earlier row, and the
    02:10 and 02:15 logs showing the same rows, with no battle between. The
    Reset sweep reads them again. Every log saves the rows it shows, both
    days save Complete, and the board publishes.

    Each player's log at the first Reset shows no battle yet, so the 10
    saved logs list 98 rows. The 14 and 16 battles are each reported once,
    by the player who fought them, and each army is saved once: 30 of each.
    Every log here lists all rows of the player's log before it, so each
    report is looked up by its fingerprint only when first shown: at most
    twice, once to save it and once to list it."""
    wednesday, thursday = day(10), day(11)
    with domain_database(database_url) as connection_info:
        story = _story(connection_info, archive_server, monkeypatch, STEADY, CLIMBER)
        story.players[STEADY].battles = _even(wednesday)
        story.players[CLIMBER].battles = (
            attacks(wednesday, *[40] * 8) + defenses(wednesday, *[30] * 8)
        )
        before = {STEADY: (5200, SEASON), CLIMBER: (5100, SEASON)}
        story.reset(wednesday, before)
        for hours, minutes in ((2, 10), (2, 15), (6, 0), (12, 0)):
            for tag in story.players:
                story.read(tag, wednesday + timedelta(hours=hours, minutes=minutes))
            story.run_worker()
        story.reset(thursday, {STEADY: (5200, SEASON), CLIMBER: (5180, SEASON)})
        unfinished = story.unfinished_jobs()
        days = {tag: story.saved_day(tag, wednesday) for tag in story.players}
        board = _ranked(story.served_board())
        close_kept_databases(connection_info)
        lookups = _fingerprint_lookups(connection_info)
        with psycopg.connect(connection_info) as connection:
            logs = connection.execute(
                """
                SELECT player.normalized_tag, log.observed_at,
                       array_agg(source.source_json ORDER BY source.source_row_index)
                FROM battle_log_observations AS log
                JOIN players AS player ON player.id = log.player_id
                JOIN battle_log_observation_source_rows AS source
                  ON source.battle_log_observation_id = log.id
                GROUP BY log.id, player.normalized_tag
                ORDER BY log.observed_at, player.normalized_tag
                """
            ).fetchall()
            saved = connection.execute(
                """
                SELECT (SELECT count(*) FROM battle_source_rows),
                       (SELECT count(*) FROM legend_battles),
                       (SELECT count(*) FROM battle_evidence),
                       (SELECT count(*) FROM battle_perspectives),
                       (SELECT count(*) FROM battle_army_decodes)
                """
            ).fetchone()

    assert unfinished == []
    assert days == {
        STEADY: {
            "state": "Complete", "start": 5200, "end": 5200, "next_start": 5200,
            "automatic_loss": None, "raise": 0, "attacks": 6, "defenses": 8,
            "residual": 0,
        },
        CLIMBER: {
            "state": "Complete", "start": 5100, "end": 5180, "next_start": 5180,
            "automatic_loss": None, "raise": 0, "attacks": 8, "defenses": 8,
            "residual": 0,
        },
    }
    assert board == {STEADY: 5200, CLIMBER: 5180}
    assert len(logs) == 2 * 5
    for tag, observed_at, rows in logs:
        shown = json.loads(story.players[text(tag)].log(observed_at))["items"]
        assert rows == shown, (tag, observed_at)
    assert saved == (30, 30, 30, 30, 30)
    assert sum(len(rows) for _, _, rows in logs) == 98
    assert lookups <= 2 * 30


def test_a_battle_log_leaves_the_battles_it_repeats_alone(
    database_url: str, archive_server, monkeypatch
) -> None:
    """The 02:10 log saves two attacks and two defenses. While another job
    holds those four battles, the 06:00 log, which repeats them and shows
    seven more, saves its seven without waiting for them. The day then saves
    Complete and the board publishes."""
    wednesday, thursday = day(10), day(11)
    with domain_database(database_url) as connection_info:
        story = _story(connection_info, archive_server, monkeypatch, STEADY)
        story.players[STEADY].battles = _even(wednesday)
        story.reset(wednesday, {STEADY: (5200, SEASON)})
        story.read(STEADY, wednesday + timedelta(hours=2, minutes=10))
        story.run_worker()
        options = conninfo_to_dict(connection_info)["options"]
        story.connection_info = make_conninfo(
            connection_info, options=f"{options} -c lock_timeout=2s")
        with psycopg.connect(connection_info) as another_job:
            held = another_job.execute("SELECT id FROM legend_battles FOR UPDATE").fetchall()
            log = story.read(STEADY, wednesday + timedelta(hours=6))
            outcome = story.run_jobs(log)
            saved = another_job.execute("SELECT count(*) FROM legend_battles").fetchone()[0]
        story.connection_info = connection_info
        story.reset(thursday, {STEADY: (5200, SEASON)})
        unfinished = story.unfinished_jobs()
        result = story.saved_day(STEADY, wednesday)
        board = _ranked(story.served_board())

    assert len(held) == 2 + 2
    assert outcome == [("processed", None)]
    assert saved == 5 + 6
    assert unfinished == []
    assert (result["state"], result["end"], result["attacks"], result["defenses"]) == (
        "Complete", 5200, 6, 8)
    assert board == {STEADY: 5200}


def _first_attack(connection_info: str, start: datetime) -> tuple[int, str | None]:
    """The trophies and saved army of the report selected for the attack
    made an hour after ``start``."""
    with psycopg.connect(connection_info) as connection:
        gain, army = connection.execute(
            """
            SELECT report.attacker_gain, army.raw_code
            FROM battle_perspectives AS side
            JOIN battle_evidence AS report ON report.id = side.evidence_id
            LEFT JOIN battle_army_decodes AS army
              ON army.evidence_id = report.id AND army.is_active
            WHERE side.perspective = 'attacker' AND report.battle_timestamp = %s
            """,
            (start + timedelta(hours=1),),
        ).fetchone()
    return gain, text(army)


def test_a_repeated_battle_still_takes_its_army_and_its_corrections(
    database_url: str, archive_server, monkeypatch
) -> None:
    """Another job holds the first attack while the 02:10 log saves it, so its
    army waits; the 06:00 log repeats the attack and saves the army. A log
    read at 04:00 but processed after it shows the attack worth 32 trophies
    with another army: older than the 06:00 log, it changes nothing. The
    12:00 log shows that same report: now the newest, it replaces the first.
    The day and the board count 32."""
    wednesday, thursday = day(10), day(11)
    with domain_database(database_url) as connection_info:
        story = _story(connection_info, archive_server, monkeypatch, STEADY)
        steady = story.players[STEADY]
        first = attacks(wednesday, 40, army="u8x58")
        others = attacks(wednesday + timedelta(hours=1), *[40] * 5) + defenses(
            wednesday, *[30] * 8)
        corrected = [replace(first[0], trophies=32, army=THROWER)]
        steady.battles = first + others
        story.reset(wednesday, {STEADY: (5200, SEASON)})
        with psycopg.connect(connection_info) as another_job:
            another_job.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended("
                "'army-redecode-battle:' || id, 0)) FROM generate_series(1, 20) AS id")
            story.run_jobs(story.read(STEADY, wednesday + timedelta(hours=2, minutes=10)))
            waiting = _first_attack(connection_info, wednesday)
        story.run_jobs(story.read(STEADY, wednesday + timedelta(hours=6)))
        repeated = _first_attack(connection_info, wednesday)
        steady.battles = corrected + others
        older = story.run_jobs(story.read(STEADY, wednesday + timedelta(hours=4)))
        after_older = _first_attack(connection_info, wednesday)
        story.read(STEADY, wednesday + timedelta(hours=12))
        story.run_worker()
        after_newer = _first_attack(connection_info, wednesday)
        story.reset(thursday, {STEADY: (5192, SEASON)})
        unfinished = story.unfinished_jobs()
        result = story.saved_day(STEADY, wednesday)
        board = _ranked(story.served_board())

    assert waiting == (40, None)
    assert repeated == (40, "u8x58")
    assert older == [("processed", None)]
    assert after_older == (40, "u8x58")
    assert after_newer == (32, THROWER)
    assert unfinished == []
    assert (result["state"], result["end"], result["attacks"], result["defenses"]) == (
        "Complete", 5192, 6, 8)
    assert board == {STEADY: 5192}
