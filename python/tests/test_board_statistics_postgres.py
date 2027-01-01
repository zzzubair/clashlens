"""End-to-end: a published board's statistics read one Legend day, not every
saved battle.

On 1 January 2027 each build took about 7 minutes on production. It counted
every row of 195,000 battle logs in one go, which spilled to disk, looked the
rows up in no order, and read all 18 million saved battle reports twice to
find the day's, because PostgreSQL's statistics did not know the newest days.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import psycopg
from domain_test_support import domain_database, kept_database, text
from reset_scenarios_postgres_support import (
    SEASON,
    Battle,
    Story,
    _ranked,
    _story,
    day,
)

FIRST, SECOND, THIRD = TAGS = ("#2RR", "#8RR", "#9RR")
START, END = day(5), day(6)
OLDER_REPORTS = 20_000


def _battle(hours: float, trophies: int, **shown: Any) -> Battle:
    return Battle(START + timedelta(hours=hours), trophies, trophies >= 0, **shown)


def _played(story: Story) -> None:
    """FIRST attacks SECOND, and the two logs show different armies. Each
    log also shows the day before, and FIRST's has every row that counts as
    malformed or without an army: one with a result but no opponent, and an
    attack with no army. The "no opponent, no battle" row counts as neither."""
    first, second, third = (story.players[tag].battles for tag in TAGS)
    for battles in (first, second, third):
        battles += [_battle(-20, 40, army="u1x10"), _battle(-19, -40, army="u2x10")]
    first += [_battle(1, 40, army="u1x50", opponent_tag=SECOND),
              _battle(2, 30, army=""),
              _battle(3, 16, opponent=False),
              Battle(START + timedelta(hours=4), 0, False, opponent=False),
              _battle(5, -40, army="u3x50")]
    second += [_battle(1, -40, army="u2x50", opponent_tag=FIRST),
               _battle(6, 40, army="u4x50")]
    third += [_battle(7, 16, army="u5x50")]


def test_statistics_match_the_saved_logs_through_a_rerun_and_a_corrected_log(
    database_url: str, archive_server, monkeypatch
) -> None:
    """FIRST's 2 rows that count are in its logs at 08:30, 12:30 and 20:30:
    6, though 2 of those logs are saved as older releases saved them.
    SECOND's and THIRD's logs have none. After the board published,
    THIRD's 01:00 log is saved late with 2 more battles, one of them with no
    army: the corrected board counts that row and samples the other."""
    with domain_database(database_url) as info:
        story = _story(info, archive_server, monkeypatch, *TAGS)
        _played(story)
        story.reset(START, dict.fromkeys(TAGS, (5300, SEASON)))
        _read_logs(story)
        _save_as_older_releases(info)
        story.reset(END, dict.fromkeys(TAGS, (5300, SEASON)))
        first_board, first = _ranked(story.served_board(END)), _statistics(info)
        again = _built_again(story, info)

        story.players[THIRD].battles += [_battle(8, 40, army=""), _battle(9, 30, army="u6x50")]
        story.read(THIRD, START + timedelta(hours=20))
        story.reads(END + timedelta(hours=2), {THIRD: 5300})
        story.wait(timedelta(hours=1))
        corrected_board, corrected = _ranked(story.served_board(END)), _statistics(info)
        unfinished = story.unfinished_jobs()

    assert unfinished == []
    assert first_board == {FIRST: 5300, SECOND: 5300, THIRD: 5316}
    assert corrected_board == {**first_board, THIRD: 5386}
    assert again == first
    shown = [{lens: (*saved[:5], saved[5]["army_share_codes"]) for lens, saved in board.items()}
             for board in corrected]
    defenses = ["u2x50", "u3x50"]
    offenses = ["u1x50", "u4x50", "u5x50"]
    assert shown == [
        {"offense": (3, 2, 1, 0, 6, offenses), "defense": (2, 2, 1, 0, 6, defenses)},
        {"offense": (4, 2, 1, 0, 7, [*offenses, "u6x50"]), "defense": (2, 2, 1, 0, 7, defenses)},
    ]


def test_statistics_read_only_the_days_reports_and_count_one_player_at_a_time(
    database_url: str, archive_server, monkeypatch
) -> None:
    with domain_database(database_url) as info:
        story = _story(info, archive_server, monkeypatch, *TAGS)
        _played(story)
        story.reset(START, dict.fromkeys(TAGS, (5300, SEASON)))
        _read_logs(story)
        story.reset(END, dict.fromkeys(TAGS, (5300, SEASON)), run=False)
        story.run_round(skip=("build_analytics",))
        assert _ranked(story.served_board(END))
        reports, listed = _day_sizes(info)
        _save_older_reports(info)
        jobs = story.jobs("build_analytics")
        plans = _explain_reads(monkeypatch)
        outcomes = story.run_jobs(*jobs)
        statistics = _statistics(info)

    assert outcomes == [("processed", None)] * len(jobs) and len(statistics) == 1
    read = [sum(_rows_read(node) for node in plan if node.get("Relation Name") == "battle_evidence")
            for plan in plans]
    counted = [child["Actual Rows"] for plan in plans for node in plan if node.get("Group Key")
               for child in node["Plans"] if child.get("Parent Relationship") == "Outer"]
    assert any(read) and counted
    assert (max(read) <= reports, max(counted) <= listed) == (True, True), (
        read, reports, counted, listed)


def _read_logs(story: Story) -> None:
    """Every player's battle log at 08:30, 12:30 and 20:30, each saved before
    the next is read."""
    for hours in (3, 7, 15):
        for tag in TAGS:
            story.read(tag, START + timedelta(hours=hours, minutes=30))
        story.run_worker()


def _save_as_older_releases(info: str) -> None:
    """FIRST's 12:30 log as one saved row per battle it lists, and its 20:30
    log as its own copy of each battle."""
    with psycopg.connect(info) as connection:
        connection.execute("SET session_replication_role = replica")
        members, copied = (connection.execute(
            """
            SELECT log.id, log.parsed_payload_id FROM battle_log_observations AS log
            JOIN players AS player ON player.id = log.player_id
            WHERE player.normalized_tag = %s AND log.observed_at = %s
            """, (FIRST, START + timedelta(hours=hours, minutes=30))).fetchone()
            for hours in (7, 15))
        for statement, values in (
            ("""
             INSERT INTO battle_payload_rows (
                 parsed_payload_id, reporting_player_id, source_row_index, source_row_id)
             SELECT list.parsed_payload_id, list.reporting_player_id, member.place - 1, member.id
             FROM battle_payload_row_lists AS list,
                  unnest(list.source_row_ids) WITH ORDINALITY AS member (id, place)
             WHERE list.parsed_payload_id = %s
             """, (members[1],)),
            ("""
             INSERT INTO battle_source_rows OVERRIDING SYSTEM VALUE
             SELECT (jsonb_populate_record(source, jsonb_build_object(
                 'id', 1000000 + source.id, 'battle_log_observation_id', %s::bigint,
                 'source_row_index', member.place - 1, 'report_hash', NULL))).*
             FROM battle_payload_row_lists AS list,
                  unnest(list.source_row_ids) WITH ORDINALITY AS member (id, place)
             JOIN battle_source_rows AS source ON source.id = member.id
             WHERE list.parsed_payload_id = %s
             """, copied),
            ("UPDATE battle_log_observations SET parsed_payload_id = NULL WHERE id = %s",
             copied[:1]),
            ("DELETE FROM battle_payload_row_lists WHERE parsed_payload_id = ANY(%s)",
             ([members[1], copied[1]],)),
        ):
            assert connection.execute(statement, values).rowcount


def _statistics(info: str) -> list[dict[str, tuple]]:
    """The statistics of each board the Reset published, oldest first, by lens."""
    with psycopg.connect(info) as connection:
        rows = connection.execute(
            """
            SELECT summary.snapshot_id, summary.lens, summary.sample_size,
                   breakdown.three_star_count, summary.disagreement_count,
                   summary.missing_code_count, summary.malformed_code_count,
                   breakdown.evidence_json, summary.input_hash, summary.id
            FROM analytics_summaries AS summary
            JOIN leaderboard_snapshots AS board
              ON board.id = summary.snapshot_id AND board.boundary_at = %s
            JOIN analytics_breakdowns AS breakdown ON breakdown.summary_id = summary.id
            ORDER BY summary.snapshot_id, summary.lens
            """, (END,)).fetchall()
    boards: dict[int, dict[str, tuple]] = {}
    for snapshot_id, lens, *saved in rows:
        boards.setdefault(snapshot_id, {})[text(lens)] = tuple(saved)
    return list(boards.values())


def _built_again(story: Story, info: str) -> list[dict[str, tuple]]:
    """The statistics after their job runs again, as it is and then with the
    samples lost, which reads every log again and refuses a changed input."""
    with psycopg.connect(info) as connection:
        job = connection.execute("SELECT id FROM python_processing_jobs"
                                 " WHERE work_type = 'build_analytics'"
                                 " ORDER BY id DESC LIMIT 1").fetchone()[0]
    saved = _statistics(info)
    kept_database(info).requeue_completed_job(job)
    assert story.run_jobs(job) == [("processed", None)]
    assert _statistics(info) == saved
    with psycopg.connect(info) as connection:
        connection.execute("SET session_replication_role = replica")
        connection.execute("DELETE FROM analytics_breakdowns")
        connection.execute("UPDATE boundary_publication_generations"
                           " SET snapshot_state = 'building' WHERE boundary_at = %s", (END,))
    kept_database(info).requeue_completed_job(job)
    assert story.run_jobs(job) == [("processed", None)]
    return _statistics(info)


def _day_sizes(info: str) -> tuple[int, int]:
    """The day's saved reports, and the most rows one player's logs listed."""
    with psycopg.connect(info) as connection:
        return connection.execute(
            """
            SELECT (SELECT count(*) FROM battle_evidence AS report
                    JOIN legend_battles AS battle ON battle.id = report.battle_id
                    WHERE battle.ranked_day_start = %(start)s),
                   (SELECT max(listed) FROM (
                        SELECT sum(row_count)::integer AS listed
                        FROM battle_log_observations
                        WHERE observed_at >= %(start)s AND observed_at < %(end)s
                        GROUP BY player_id) AS logs)
            """, {"start": START, "end": END}).fetchone()


def _save_older_reports(info: str) -> None:
    """OLDER_REPORTS battles of July 2026, each with its attacker's report."""
    with psycopg.connect(info, autocommit=True) as connection:
        connection.execute("SET session_replication_role = replica")
        connection.execute(
            """
            WITH battles AS (
                INSERT INTO legend_battles (
                    ranked_day_start, attacker_player_id, defender_player_id)
                SELECT timestamptz '2026-07-01 05:00+00', 1000000 + n, 2000000 + n
                FROM generate_series(1, %s) AS n
                RETURNING id, ranked_day_start, attacker_player_id
            ), reports AS (
                INSERT INTO battle_evidence (
                    battle_id, source_row_id, observation_id, reporting_player_id,
                    perspective, battle_timestamp, stars, destruction_percentage,
                    army_share_code, attacker_gain, defender_loss,
                    trophy_rule_version, source_observed_at, parser_version)
                SELECT id, 1000000 + id, 1000000 + id, attacker_player_id, 'attacker',
                       ranked_day_start + interval '1 hour', 3, 100, 'u1x50', 40, 40,
                       'older', ranked_day_start + interval '2 hours', 'older'
                FROM battles
                RETURNING battle_id, perspective, id, source_observed_at
            )
            INSERT INTO battle_perspectives (
                battle_id, perspective, evidence_id, source_observed_at)
            SELECT * FROM reports
            """, (OLDER_REPORTS,))
        connection.execute("ANALYZE legend_battles, battle_evidence, battle_perspectives")


def _explain_reads(monkeypatch) -> list[list[dict]]:
    """From now on, every part of the executed plan of each query that reads
    saved battle rows."""
    plans: list[list[dict]] = []
    execute = psycopg.Connection.execute

    def nodes(node: dict) -> list[dict]:
        return [node, *(each for child in node.get("Plans", []) for each in nodes(child))]

    def explaining(self: Any, query: Any, params: Any = None, **options: Any) -> Any:
        if "battle_source_rows AS source" in str(query):
            plans.append(nodes(execute(
                self, f"EXPLAIN (ANALYZE, FORMAT JSON) {query}", params).fetchone()[0][0]["Plan"]))
        return execute(self, query, params, **options)

    monkeypatch.setattr(psycopg.Connection, "execute", explaining)
    return plans


def _rows_read(node: dict) -> float:
    """Rows a part of a plan read, whether it kept them or filtered them out."""
    return (node["Actual Rows"] + node.get("Rows Removed by Filter", 0)) * node["Actual Loops"]
