"""The battle-day alert counts reports stamped in the Reset's no-attack window
and saved days with a 9th attack or defense."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from domain_test_support import domain_database
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from reset_acceptance_postgres_support import _as_worker

from clashlens import alerts


def test_battle_day_probe_counts_reports_stamped_in_the_no_attack_window(
    database_url, tmp_path, monkeypatch, capsys
):
    now = datetime.now(UTC)
    today = now.replace(hour=5, minute=0, second=0, microsecond=0)
    if now < today:
        today -= timedelta(days=1)
    with domain_database(database_url) as connection_info:
        url_file = tmp_path / "database-url"
        options = conninfo_to_dict(connection_info).get("options", "")
        url_file.write_text(
            make_conninfo(connection_info, options=f"{options} -c role=clashlens_python_worker")
        )
        monkeypatch.setenv("CLASHLENS_DATABASE_URL_FILE", str(url_file))
        with psycopg.connect(connection_info) as connection:
            # Battle evidence is seeded without its source rows.
            connection.execute("SET LOCAL session_replication_role = replica")
            attacker, *defenders = [
                row[0] for row in connection.execute(
                    "INSERT INTO players (normalized_tag)"
                    " SELECT '#Q' || n FROM generate_series(0, 7) AS n ORDER BY n RETURNING id"
                ).fetchall()
            ]
            for defender, (day, stamped) in zip(defenders, (
                (today - timedelta(days=1), today + timedelta(minutes=3, seconds=38)),  # ended day
                (today - timedelta(days=1), today + timedelta(minutes=3, seconds=40)),  # counted
                (today, today + timedelta(minutes=6, seconds=59)),  # counted
                (today, today + timedelta(minutes=7, seconds=20)),  # first new-day attacks
                (today - timedelta(days=2), today - timedelta(days=1, minutes=-4)),  # counted
                (today - timedelta(days=2), today - timedelta(days=2, minutes=-4)),  # two Resets ago
                (today - timedelta(days=3), today - timedelta(days=2, minutes=-4)),  # too old
            ), strict=True):
                connection.execute(
                    """
                    WITH battle AS (
                        INSERT INTO legend_battles (ranked_day_start, attacker_player_id,
                                                    defender_player_id)
                        VALUES (%(day)s, %(attacker)s, %(defender)s)
                        RETURNING id
                    )
                    INSERT INTO battle_evidence (
                        battle_id, source_row_id, observation_id, reporting_player_id,
                        perspective, battle_timestamp, stars, destruction_percentage,
                        army_share_code, attacker_gain, defender_loss,
                        trophy_rule_version, source_observed_at, parser_version
                    )
                    SELECT id, -id, -id, %(attacker)s, 'attacker', %(stamped)s, 3, 100,
                           '', 40, 40, 'test', %(stamped)s, 'test'
                    FROM battle
                    """,
                    {"day": day, "attacker": attacker, "defender": defender,
                     "stamped": stamped},
                )
            for player, day, attacks, defenses in (
                (attacker, today - timedelta(days=1), 9, 3),  # counted
                (defenders[0], today, 2, 9),  # counted
                (defenders[1], today - timedelta(days=1), 8, 8),
                (defenders[2], today - timedelta(days=2), 9, 0),  # too old
            ):
                connection.execute(
                    """
                    INSERT INTO ranked_day_versions (
                        player_id, ranked_day_start, ranked_day_end, official_season_id,
                        season_day_number, season_anchor_rule_version,
                        reconciliation_rule_version, input_hash, result_hash, version,
                        state, confidence, attack_count, defense_count
                    ) VALUES (%s, %s, %s, '2026-10', 7, 'test', 'test', repeat('a', 64),
                              repeat('b', 64), 1, 'Inconsistent', 'uncertain', %s, %s)
                    """,
                    (player, day, day + timedelta(days=1), attacks, defenses),
                )
        capsys.readouterr()
        alerts.battle_day_probe()
        assert int(capsys.readouterr().out) == 5


def _battle_history(connection):
    """Three Seasons with 11 untracked attackers, a ninth defense and one
    no-attack-window report. End on the day of four hours ago so discovery
    has had an hour and the probe can cross a Reset without losing a case."""
    connection.execute("SET LOCAL session_replication_role = replica")
    connection.execute(
        """
        INSERT INTO players (id, normalized_tag, active) OVERRIDING SYSTEM VALUE
        SELECT n, '#Q' || translate(lpad(n::text, 6, '0'), '0123456789', '0289PYLQGR'), n > 11
        FROM generate_series(1, 96) AS n ORDER BY n;

        WITH battle AS (
            INSERT INTO legend_battles (ranked_day_start, attacker_player_id,
                                        defender_player_id, created_at)
            SELECT day_start, n, n + 48, day_start + CASE WHEN n = 1 AND age = 1
                THEN interval '24 hours 5 minutes' ELSE interval '2 hours' END
            FROM generate_series(0, 83) AS age, generate_series(1, 48) AS n,
                 LATERAL (SELECT date_bin('24 hours', now() - interval '4 hours',
                                          timestamptz '2000-01-01 05:00+00')
                                 - age * interval '24 hours' AS day_start) AS day
            RETURNING id, attacker_player_id, created_at
        )
        INSERT INTO battle_evidence (
            battle_id, source_row_id, observation_id, reporting_player_id, perspective,
            battle_timestamp, stars, destruction_percentage, army_share_code, attacker_gain,
            defender_loss, trophy_rule_version, source_observed_at, parser_version
        )
        SELECT id, -id, -id, attacker_player_id, 'attacker',
               created_at - interval '1 minute',
               3, 100, '', 40, 40, 'test', created_at, 'test' FROM battle;

        INSERT INTO ranked_day_versions (
            player_id, ranked_day_start, ranked_day_end, official_season_id,
            season_day_number, season_anchor_rule_version, reconciliation_rule_version,
            input_hash, result_hash, version, state, confidence, defense_count
        )
        SELECT defender_player_id, ranked_day_start, ranked_day_start + interval '24 hours',
               to_char(ranked_day_start, 'YYYY-MM'), 7, 'test', 'test', repeat('a', 64),
               repeat('b', 64), 1, 'Inconsistent', 'uncertain',
               CASE WHEN defender_player_id = 49
                         AND ranked_day_start = (SELECT max(ranked_day_start) FROM legend_battles)
                    THEN 9 ELSE 1 END
        FROM legend_battles ORDER BY defender_player_id, ranked_day_start;
        ANALYZE ranked_day_versions, legend_battles, battle_evidence, players
        """
    )


@pytest.mark.parametrize(
    ("probe", "condition", "expected", "most_reads"),
    [(alerts.battle_day_probe, "battle_day", 2, 48),
     (alerts.completeness_probe, "completeness", 11, 48 * 10)],
)
def test_monitor_alerts_without_reading_battle_history(
    database_url, tmp_path, monkeypatch, capsys, runtime, probe, condition, expected,
    most_reads
):
    """The monitoring fix must still alert without scanning all saved days,
    battles or reports. Count both table rows and index entries read. The
    battle-day check, which ran past the alert's 25-second limit in
    production in December 2026 while it read every recent saved day and
    report, must read fewer than 48 rows, one Legend day's battles, from
    each table and its indexes, counted per table."""
    reads = {}
    connect = psycopg.connect

    @contextmanager
    def measured(url):
        with connect(url) as worker:
            yield worker
            reads.update(worker.execute(
                """
                SELECT t.relname, pg_stat_get_xact_tuples_returned(t.oid)
                       + sum(pg_stat_get_xact_tuples_returned(i.indexrelid))
                FROM pg_class AS t JOIN pg_index AS i ON i.indrelid = t.oid
                WHERE t.oid IN ('legend_battles'::regclass, 'battle_evidence'::regclass,
                                'ranked_day_versions'::regclass)
                GROUP BY t.oid
                """
            ).fetchall())

    with domain_database(database_url) as info:
        with connect(info) as owner:
            _battle_history(owner)
        url_file = tmp_path / "database-url"
        url_file.write_text(_as_worker(info))
        monkeypatch.setenv("CLASHLENS_DATABASE_URL_FILE", str(url_file))
        with monkeypatch.context() as patch:
            patch.setattr(psycopg, "connect", measured)
            capsys.readouterr()
            probe()
            count = int(capsys.readouterr().out)
        assert count == expected
        setattr(runtime, condition, str(count))
        assert runtime.run() == 0
        assert len(runtime.posts) == 1
        assert alerts.CONDITIONS[condition][0] in runtime.posts[0]["content"]
        assert 0 < max(reads.values()) < most_reads, reads
