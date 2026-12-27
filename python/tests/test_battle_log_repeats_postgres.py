"""A battle log repeats most of its rows from the last one. Saving it must
look up by fingerprint only the reports the player's newest other saved
log does not list, write only the battles that are new or reported
differently, and save exactly what a full save would: the same battles,
reports, armies, day results and board.

From 05:00 to 05:45 on 12 and 13 November 2026, saving a battle log's
battles took 41% of each log's time on production, and looking up every
row's report by its fingerprint was its largest cost. At the 22 December
2026 Reset, saving each log's reports and battles still took 38.5% of its
time, and checking its armies 14.2%.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta

import psycopg
from domain_test_support import close_kept_databases, domain_database, text
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from reset_scenarios_postgres_support import (
    SEASON,
    THROWER,
    Player,
    Story,
    _even,
    _ranked,
    _story,
    _tag,
    attacks,
    day,
    defenses,
)

from clashlens import army_ingestion

STEADY, CLIMBER = "#9PP", "#2PP"
RIVAL = f"#{_tag(1)}"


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
    army waits; the 06:00 log repeats the attack and saves the army. The
    08:00 log repeats it with nothing left to save. A log read at 07:00 but
    processed after that one shows the attack worth 32 trophies with another
    army: older than the 08:00 log, it changes nothing. The 12:00 log shows
    that same report: now the newest, it replaces the first. The day and the
    board count 32."""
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
        story.run_jobs(story.read(STEADY, wednesday + timedelta(hours=8)))
        steady.battles = corrected + others
        older = story.run_jobs(story.read(STEADY, wednesday + timedelta(hours=7)))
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


class Rival(Player):
    """The other side of STEADY's earliest battle, and of nothing else:
    ``Player.log`` names the first battle's opponent ``_tag(1)``."""

    def log(self, at: datetime) -> bytes:
        return super().log(at).replace(RIVAL.encode(), STEADY.encode())


def _rivals(connection_info: str, archive_server, monkeypatch) -> tuple[Story, datetime]:
    """STEADY's even Legend day, its first battle an attack on RIVAL, whose
    log of 02:05 is saved. The Legend day's start comes with it."""
    wednesday = day(10)
    story = _story(connection_info, archive_server, monkeypatch, STEADY)
    story.players[STEADY].battles = attacks(
        wednesday, 40, army="u8x58"
    ) + attacks(wednesday + timedelta(hours=1), *[40] * 5) + defenses(
        wednesday + timedelta(hours=1), *[30] * 8)
    story.players[RIVAL] = Rival(
        RIVAL, defenses(wednesday + timedelta(minutes=30), 40, army="u8x58"))
    story.reset(wednesday, {STEADY: (5200, SEASON)})
    story.run_jobs(story.read(RIVAL, wednesday + timedelta(hours=2, minutes=5)))
    return story, wednesday


def _start(story: Story, name: str, job: int, outcomes: dict) -> threading.Thread:
    thread = threading.Thread(
        name=name, target=lambda: outcomes.update({name: story.run_jobs(job)}))
    thread.start()
    return thread


def _until(happened: Callable[[], bool]) -> None:
    for _ in range(200):
        if happened():
            return
        time.sleep(0.05)
    raise AssertionError("it did not happen within 10 seconds")


def _waiting(connection_info: str) -> int:
    """How many of the worker's connections wait for a lock."""
    with psycopg.connect(connection_info) as connection:
        return connection.execute(
            "SELECT count(*) FROM pg_stat_activity"
            " WHERE datname = current_database() AND wait_event_type = 'Lock'"
        ).fetchone()[0]


def _shared_armies(connection_info: str, start: datetime) -> dict[str, tuple]:
    """By side of STEADY's battle with RIVAL: the selected report's army and
    the one saved for it."""
    with psycopg.connect(connection_info) as connection:
        return {
            text(side): (text(shown), text(saved))
            for side, shown, saved in connection.execute(
                """
                SELECT side.perspective, report.army_share_code, army.raw_code
                FROM battle_perspectives AS side
                JOIN battle_evidence AS report ON report.id = side.evidence_id
                LEFT JOIN battle_army_decodes AS army
                  ON army.evidence_id = report.id AND army.is_active
                 AND army.status = 'decoded'
                WHERE report.battle_timestamp = %s
                """,
                (start + timedelta(hours=1),),
            ).fetchall()
        }


def test_a_repeat_saving_an_army_does_not_cost_the_other_player_theirs(
    database_url: str, archive_server, monkeypatch
) -> None:
    """STEADY's 02:10 log leaves the shared battle's army for later, as
    another job holds it. STEADY's 06:00 log repeats the battle and saves
    that army. Before it commits, RIVAL's 06:05 log corrects their side's
    army. With no later log, both sides end with their report's army."""
    with domain_database(database_url) as connection_info:
        story, wednesday = _rivals(connection_info, archive_server, monkeypatch)
        with psycopg.connect(connection_info) as another_job:
            another_job.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended("
                "'army-redecode-battle:' || id, 0)) FROM generate_series(1, 20) AS id")
            story.run_jobs(story.read(STEADY, wednesday + timedelta(hours=2, minutes=10)))
        before = _shared_armies(connection_info, wednesday)
        repeat = story.read(STEADY, wednesday + timedelta(hours=6))
        rival = story.players[RIVAL]
        rival.battles = [replace(rival.battles[0], army=THROWER)]
        correction = story.read(RIVAL, wednesday + timedelta(hours=6, minutes=5))

        saved, commit = threading.Event(), threading.Event()
        save_armies = army_ingestion._upsert_army_decodes

        def held_before_commit(*args, **kwargs) -> None:
            save_armies(*args, **kwargs)
            if threading.current_thread().name == "repeat":
                saved.set()
                assert commit.wait(20)

        monkeypatch.setattr(army_ingestion, "_upsert_army_decodes", held_before_commit)
        outcomes: dict[str, list] = {}
        jobs = [_start(story, "repeat", repeat, outcomes)]
        try:
            assert saved.wait(10)
            jobs.append(_start(story, "correction", correction, outcomes))
            _until(lambda: "correction" in outcomes or _waiting(connection_info) == 1)
        finally:
            commit.set()
            for job in jobs:
                job.join(20)
        after = _shared_armies(connection_info, wednesday)
        story.reset(day(11), {STEADY: (5200, SEASON)})
        unfinished = story.unfinished_jobs()
        board = _ranked(story.served_board())

    assert before == {"attacker": ("u8x58", None), "defender": ("u8x58", "u8x58")}
    assert outcomes == {
        "repeat": [("processed", None)], "correction": [("processed", None)]}
    assert after == {"attacker": ("u8x58", "u8x58"), "defender": (THROWER, THROWER)}
    assert unfinished == []
    assert board == {STEADY: 5200}


def test_two_logs_each_correcting_what_the_other_repeats_take_turns(
    database_url: str, archive_server, monkeypatch
) -> None:
    """The 02:10 log saves two attacks of 40, the day's only battles so far.
    The 03:00 log shows the first worth 32 and repeats the second; the 04:00
    log repeats the first and shows the second worth 32. Both are saved at
    the same time, each once, with no deadlock. Four more attacks and eight
    defenses follow, and the day and the board count the 04:00 log."""
    wednesday = day(10)
    with domain_database(database_url) as connection_info:
        story = _story(connection_info, archive_server, monkeypatch, STEADY)
        steady = story.players[STEADY]
        first, second = attacks(wednesday, 40, 40)
        others = attacks(wednesday + timedelta(hours=5), *[40] * 4) + defenses(
            wednesday + timedelta(hours=5), *[30] * 8)
        steady.battles = [first, second, *others]
        story.reset(wednesday, {STEADY: (5200, SEASON)})
        story.run_jobs(story.read(STEADY, wednesday + timedelta(hours=2, minutes=10)))
        steady.battles = [replace(first, trophies=32), second, *others]
        older = story.read(STEADY, wednesday + timedelta(hours=3))
        steady.battles = [first, replace(second, trophies=32), *others]
        newer = story.read(STEADY, wednesday + timedelta(hours=4))
        outcomes: dict[str, list] = {}
        with psycopg.connect(connection_info) as another_job:
            another_job.execute("SELECT id FROM legend_battles FOR UPDATE")
            jobs = [_start(story, "older", older, outcomes)]
            _until(lambda: _waiting(connection_info) == 1)
            jobs.append(_start(story, "newer", newer, outcomes))
            _until(lambda: _waiting(connection_info) == 2)
        for job in jobs:
            job.join(20)
        story.run_worker()
        story.reset(day(11), {STEADY: (5192, SEASON)})
        unfinished = story.unfinished_jobs()
        result = story.saved_day(STEADY, wednesday)
        board = _ranked(story.served_board())
        with psycopg.connect(connection_info) as connection:
            deadlocks = connection.execute(
                "SELECT deadlocks FROM pg_stat_database WHERE datname = current_database()"
            ).fetchone()[0]

    assert outcomes == {"older": [("processed", None)], "newer": [("processed", None)]}
    assert deadlocks == 0
    assert unfinished == []
    assert (result["state"], result["end"], result["attacks"], result["defenses"]) == (
        "Complete", 5192, 6, 8)
    assert board == {STEADY: 5192}


def test_a_repeated_battle_reads_again_an_army_an_older_unit_list_failed(
    database_url: str, archive_server, monkeypatch
) -> None:
    """Until 9 October 2026 an army was saved as failed when its unit list
    could not be read. A log repeating such a battle reads both sides'
    armies again, with no other job in its way."""
    with domain_database(database_url) as connection_info:
        story, wednesday = _rivals(connection_info, archive_server, monkeypatch)
        story.run_jobs(story.read(STEADY, wednesday + timedelta(hours=2, minutes=10)))
        with psycopg.connect(connection_info) as connection:
            connection.execute(
                """
                UPDATE battle_army_decodes
                SET status = 'failed', failure_category = 'catalog_version_unavailable',
                    failure_detail = 'pinned unit catalog is unavailable or has the wrong hash',
                    catalog_version = 'unit-catalog-v2', exact_army_id = NULL,
                    identity_hash = NULL
                """
            )
        failed = _shared_armies(connection_info, wednesday)
        outcome = story.run_jobs(story.read(STEADY, wednesday + timedelta(hours=6)))
        read_again = _shared_armies(connection_info, wednesday)

    assert failed == {"attacker": ("u8x58", None), "defender": ("u8x58", None)}
    assert outcome == [("processed", None)]
    assert read_again == {
        "attacker": ("u8x58", "u8x58"), "defender": ("u8x58", "u8x58")}
