"""Legend II and III groups: the collector's database role saves a group's week
and nothing more, and the database refuses rows that break a group's record.

Players, groups and numbers are real game readings from 25 October 2026:
Legend II group #8V92PYG in its week from Monday 12 October, where
#29JCRU8UY and #2JLLRC9UJ tied on 1,232 trophies at places 34 and 35 and
#QL9RVYJLY finished 41st on 1,222 after 30 attacks and 29 defenses.
"""

from __future__ import annotations

import hashlib
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from time import monotonic, sleep

import psycopg
import pytest
from domain_test_support import domain_database

from clashlens.archive import immutable_reference

WEEK = datetime(2026, 10, 12, 5, tzinfo=UTC)
NEXT_MONDAY = WEEK + timedelta(days=7)
LEGEND_II = 105000035
TABLES = (
    "league_groups", "league_group_reads", "league_group_standings",
    "league_group_finals", "league_group_battles", "league_group_promotion_checks",
)


def _answer(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _as_collector(connection: psycopg.Connection) -> None:
    """Register the archive as ./ops does on deploy, then act as the collector."""
    connection.execute(
        """
        INSERT INTO archive_instances (
            instance_id, endpoint, region, bucket, marker_key, marker_hash,
            marker_payload_version
        ) VALUES ('fixture-instance', 'archive.test:443', 'us-east-1', 'evidence',
                  'clashlens/archive-instance.json', repeat('f', 64), 'v1')
        """
    )
    connection.execute("SET ROLE clashlens_collector")


def _archive(connection: psycopg.Connection, response_hash: str) -> str:
    """Catalogue an archived copy of one answer, as the uploader does once it
    has verified the upload."""
    reference = immutable_reference("evidence", response_hash)
    connection.execute(
        """
        INSERT INTO archive_catalogue (
            saved_response_hash, archive_reference, byte_size, archive_instance_id
        ) VALUES (%s, %s, 27512, 'fixture-instance')
        """,
        (response_hash, reference),
    )
    return reference


def _group(connection: psycopg.Connection) -> int:
    return connection.execute(
        """
        INSERT INTO league_groups (week_start, league_tier_id, group_tag, found_tag)
        VALUES (%s, %s, '#8V92PYG', '#QL9RVYJLY') RETURNING id
        """,
        (WEEK, LEGEND_II),
    ).fetchone()[0]


def _read(connection: psycopg.Connection, group_id: int, at: datetime, answer: str) -> int:
    return connection.execute(
        """
        INSERT INTO league_group_reads (group_id, read_at, asked_tag, response_hash)
        VALUES (%s, %s, '#QL9RVYJLY', %s) RETURNING id
        """,
        (group_id, at, _answer(answer)),
    ).fetchone()[0]


def _battle(connection: psycopg.Connection, group_id: int, read_id: int) -> None:
    connection.execute(
        """
        INSERT INTO league_group_battles (
            group_id, read_id, battle_at, stars, destruction, trophies, attack,
            player_tag, opponent_tag
        ) VALUES (%s, %s, %s, 2, 81, 32, true, '#QL9RVYJLY', '#29JCRU8UY')
        ON CONFLICT DO NOTHING
        """,
        (group_id, read_id, WEEK + timedelta(hours=12, minutes=39)),
    )


def _final(connection: psycopg.Connection, group_id: int, read_id: int,
           tag: str, place: int, trophies: int) -> None:
    connection.execute(
        """
        INSERT INTO league_group_finals (
            group_id, read_id, trophies, place, attack_wins, attack_losses,
            defense_wins, defense_losses, tied, player_tag, player_name
        ) VALUES (%s, %s, %s, %s, 28, 2, 17, 12, %s, %s, 'Clasher')
        """,
        (group_id, read_id, trophies, place, trophies == 1232, tag),
    )


def test_the_collector_saves_a_groups_week_and_keeps_each_battle_once(
    database_url: str,
) -> None:
    """The group reader and finder run inside the collector and save through
    its database role: groups, a light record per read, standings changes,
    the battles each read returns, final tables and the Monday comparison.
    A battle every later read lists again is kept once. Each Monday answer is
    filled by whichever of the scan, the group finals or the profile read comes
    later; #QL9RVYJLY's three answers disagree, the case the comparison is
    kept for, so each one shows in its own columns."""
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info, autocommit=True) as connection:
            _as_collector(connection)
            group_id = _group(connection)
            first = _read(connection, group_id, WEEK + timedelta(hours=13), "first")
            for tag, place, trophies in (
                ("#29JCRU8UY", 34, 410), ("#2JLLRC9UJ", 35, 410), ("#QL9RVYJLY", 41, 395),
            ):
                connection.execute(
                    """
                    INSERT INTO league_group_standings (
                        read_id, trophies, place, attack_wins, attack_losses,
                        defense_wins, defense_losses, tied, player_tag
                    ) VALUES (%s, %s, %s, 9, 1, 6, 3, %s, %s)
                    """,
                    (first, trophies, place, trophies == 410, tag),
                )
            _battle(connection, group_id, first)
            later = _read(connection, group_id, WEEK + timedelta(hours=13, minutes=30), "later")
            _battle(connection, group_id, later)

            reference = _archive(connection, _answer("first"))
            connection.execute(
                """
                UPDATE league_group_reads SET archive_reference = %s
                WHERE response_hash = %s AND archive_reference IS NULL
                """,
                (reference, _answer("first")),
            )

            final = _read(connection, group_id, NEXT_MONDAY + timedelta(minutes=40), "final")
            _final(connection, group_id, final, "#29JCRU8UY", 34, 1232)
            _final(connection, group_id, final, "#2JLLRC9UJ", 35, 1232)
            _final(connection, group_id, final, "#QL9RVYJLY", 41, 1222)

            scan_at, finals_at, proof_at = (
                NEXT_MONDAY + timedelta(hours=hours, minutes=minutes)
                for hours, minutes in ((1, 12), (5, 0), (5, 20))
            )
            connection.execute(
                """
                INSERT INTO league_group_promotion_checks (
                    monday_at, scan_at, scan_league, player_tag
                ) VALUES (%s, %s, 'not_found', '#QL9RVYJLY')
                """,
                (NEXT_MONDAY, scan_at),
            )
            connection.execute(
                """
                INSERT INTO league_group_promotion_checks (
                    monday_at, finals_group_id, finals_at, finals_league, player_tag
                ) VALUES (%s, %s, %s, 'legend_ii', '#QL9RVYJLY')
                ON CONFLICT (monday_at, player_tag) DO UPDATE SET
                    finals_group_id = EXCLUDED.finals_group_id,
                    finals_at = EXCLUDED.finals_at,
                    finals_league = EXCLUDED.finals_league
                """,
                (NEXT_MONDAY, group_id, finals_at),
            )
            connection.execute(
                """
                UPDATE league_group_promotion_checks
                SET proof_at = %s, proof_league = 'legend_iii'
                WHERE monday_at = %s AND player_tag = '#QL9RVYJLY'
                """,
                (proof_at, NEXT_MONDAY),
            )
            connection.execute(
                """
                INSERT INTO league_group_promotion_checks (
                    monday_at, finals_group_id, finals_at, finals_league, player_tag
                ) VALUES (%s, %s, %s, 'legend_ii', '#29JCRU8UY')
                """,
                (NEXT_MONDAY, group_id, finals_at),
            )
            connection.execute(
                """
                UPDATE league_group_promotion_checks
                SET scan_at = %s, scan_league = 'legend_ii'
                WHERE monday_at = %s AND player_tag = '#29JCRU8UY'
                """,
                (scan_at, NEXT_MONDAY),
            )

            assert connection.execute(
                "SELECT read_id, stars, destruction, trophies FROM league_group_battles"
            ).fetchall() == [(first, 2, 81, 32)]
            assert connection.execute(
                "SELECT id, archive_reference FROM league_group_reads ORDER BY id"
            ).fetchall() == [(first, reference), (later, None), (final, None)]
            assert connection.execute(
                "SELECT player_tag, tied FROM league_group_finals ORDER BY place"
            ).fetchall() == [("#29JCRU8UY", True), ("#2JLLRC9UJ", True), ("#QL9RVYJLY", False)]
            assert connection.execute(
                "SELECT count(*) FROM league_group_standings"
            ).fetchone()[0] == 3
            assert connection.execute(
                """
                SELECT player_tag, finals_group_id, finals_at, finals_league,
                       proof_at, proof_league, scan_at, scan_league
                FROM league_group_promotion_checks ORDER BY player_tag
                """
            ).fetchall() == [
                ("#29JCRU8UY", group_id, finals_at, "legend_ii", None, None,
                 scan_at, "legend_ii"),
                ("#QL9RVYJLY", group_id, finals_at, "legend_ii", proof_at, "legend_iii",
                 scan_at, "not_found"),
            ]


REWRITES = (
    "UPDATE league_groups SET group_tag = '#8VRCL8P'",
    "UPDATE league_group_reads SET response_hash = repeat('0', 64)",
    "UPDATE league_group_standings SET trophies = 0",
    "UPDATE league_group_finals SET place = 1",
    "UPDATE league_group_battles SET stars = 3",
    "UPDATE league_group_promotion_checks SET player_tag = '#2JLLRC9UJ'",
    *(f"DELETE FROM {table}" for table in TABLES),
    *(f"TRUNCATE {table}" for table in TABLES),
)
OTHER_ROLES = (
    "clashlens_python_worker", "clashlens_python_api", "clashlens_discord_bot",
    "clashlens_archive_retention", "clashlens_history_retention",
)
GROUP = "INSERT INTO league_groups (week_start, league_tier_id, group_tag, found_tag) VALUES "
BROKEN_RECORDS = (
    (GROUP + "('2026-10-13 05:00+00', 105000035, '#8VRCL8P', '#2VQ02CCV9')",
     psycopg.errors.CheckViolation),
    (GROUP + "('2026-10-12 05:00+00', 105000036, '#8VRCL8P', '#2VQ02CCV9')",
     psycopg.errors.CheckViolation),
    (GROUP + "('2026-10-12 05:00+00', 105000034, '#8V92PYG', '#2YL2R0QLU')",
     psycopg.errors.UniqueViolation),
    ("UPDATE league_group_reads SET archive_reference = "
     + "(SELECT archive_reference FROM archive_catalogue)",
     psycopg.errors.ForeignKeyViolation),
    ("""
     INSERT INTO league_group_finals (
         group_id, read_id, trophies, place, attack_wins, attack_losses, defense_wins,
         defense_losses, tied, player_tag, player_name
     )
     SELECT group_id, id, 1232, 34, 30, 0, 20, 9, true, '#2JLLRC9UJ', 'Clasher'
     FROM league_group_reads WHERE asked_tag = '#QL9RVYJLY'
     """, psycopg.errors.UniqueViolation),
    ("""
     INSERT INTO league_group_finals (
         group_id, read_id, trophies, place, attack_wins, attack_losses, defense_wins,
         defense_losses, tied, player_tag, player_name
     )
     SELECT groups.id, reads.id, 1232, 35, 30, 0, 20, 9, true, '#2JLLRC9UJ', 'Clasher'
     FROM league_groups AS groups, league_group_reads AS reads
     WHERE groups.group_tag = '#8V92PYG' AND reads.asked_tag = '#2VQ02CCV9'
     """, psycopg.errors.ForeignKeyViolation),
    ("""
     INSERT INTO league_group_battles (
         group_id, read_id, battle_at, stars, destruction, trophies, attack,
         player_tag, opponent_tag
     )
     SELECT groups.id, reads.id, '2026-10-12 17:39+00', 2, 81, 32, true,
            '#QL9RVYJLY', '#29JCRU8UY'
     FROM league_groups AS groups, league_group_reads AS reads
     WHERE groups.group_tag = '#8V92PYG' AND reads.asked_tag = '#2VQ02CCV9'
     """, psycopg.errors.ForeignKeyViolation),
    ("""
     INSERT INTO league_group_promotion_checks (
         monday_at, finals_group_id, finals_at, finals_league, player_tag
     )
     SELECT '2026-10-19 05:00+00', id, '2026-10-19 10:00+00', 'legend_ii', '#QL9RVYJLY'
     FROM league_groups WHERE group_tag = '#8V92PYG'
     """, psycopg.errors.ForeignKeyViolation),
)


def test_only_the_collector_uses_the_groups_record_and_it_only_adds_to_it(
    database_url: str,
) -> None:
    """The collector's role gets only what the group reader and finder need:
    it adds rows, fills a read's archive pointer and a Monday comparison's
    answers, and changes or deletes nothing else; no other role reads the
    tables while no page uses them (VISION.md: kept data is never deleted)."""
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info, autocommit=True) as connection:
            connection.execute("SET ROLE clashlens_collector")
            for statement in REWRITES:
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    connection.execute(statement)
            for role in OTHER_ROLES:
                connection.execute(f"SET ROLE {role}")
                for table in TABLES:
                    with pytest.raises(psycopg.errors.InsufficientPrivilege):
                        connection.execute(f"SELECT 1 FROM {table}")


def test_the_database_refuses_rows_that_break_a_groups_record(database_url: str) -> None:
    """A group belongs to one week from a Monday Reset and to Legend II or III,
    once per week; a read's archive pointer names only an archived copy of its
    own bytes (VISION.md: the exact responses are kept as proof); a final
    table's places are the game's list positions, one member each; finals and
    battles cite a read of their own group, and a Monday finals answer cites
    a saved final of that player."""
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info, autocommit=True) as connection:
            _as_collector(connection)
            _archive(connection, _answer("another group's answer"))
            group_id = _group(connection)
            final = _read(connection, group_id, NEXT_MONDAY + timedelta(minutes=40), "final")
            _final(connection, group_id, final, "#29JCRU8UY", 34, 1232)
            connection.execute(
                """
                WITH other AS (
                    INSERT INTO league_groups (week_start, league_tier_id, group_tag, found_tag)
                    VALUES (%s, %s, '#8VRCL8P', '#2VQ02CCV9') RETURNING id
                )
                INSERT INTO league_group_reads (group_id, read_at, asked_tag, response_hash)
                SELECT id, %s, '#2VQ02CCV9', %s FROM other
                """,
                (WEEK, LEGEND_II, NEXT_MONDAY + timedelta(minutes=41), _answer("other")),
            )
            for statement, error in BROKEN_RECORDS:
                with pytest.raises(error):
                    connection.execute(statement)


def test_a_read_links_only_a_verified_archive_copy_and_the_copy_still_retires(
    database_url: str,
) -> None:
    """Retention marks a copy retiring, then expired once its bytes are deleted,
    and keeps its catalogue row, so a read may link a copy only while it is
    still verified, whether the link comes with the read or is added later
    (VISION.md: the exact responses are kept as proof). A copy a read already
    links still retires on its schedule."""
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info, autocommit=True) as connection:
            _as_collector(connection)
            group_id = _group(connection)
            linked = _read(connection, group_id, WEEK + timedelta(hours=13), "first")
            reference = _archive(connection, _answer("first"))
            connection.execute(
                "UPDATE league_group_reads SET archive_reference = %s WHERE id = %s",
                (reference, linked),
            )
            connection.execute("SET ROLE clashlens_archive_retention")
            connection.execute(
                """
                UPDATE archive_catalogue
                SET availability = 'retiring', retiring_since = clock_timestamp()
                WHERE archive_reference = %s
                """,
                (reference,),
            )
            connection.execute("SET ROLE clashlens_collector")
            again = _read(connection, group_id, WEEK + timedelta(hours=13, minutes=30), "first")
            with pytest.raises(psycopg.errors.ForeignKeyViolation):
                connection.execute(
                    "UPDATE league_group_reads SET archive_reference = %s WHERE id = %s",
                    (reference, again),
                )
            with pytest.raises(psycopg.errors.ForeignKeyViolation):
                connection.execute(
                    """
                    INSERT INTO league_group_reads (
                        group_id, read_at, asked_tag, response_hash, archive_reference
                    ) VALUES (%s, %s, '#QL9RVYJLY', %s, %s)
                    """,
                    (group_id, WEEK + timedelta(hours=14), _answer("first"), reference),
                )
            connection.execute("SET ROLE clashlens_archive_retention")
            connection.execute(
                """
                UPDATE archive_catalogue SET availability = 'expired'
                WHERE archive_reference = %s AND availability = 'retiring'
                """,
                (reference,),
            )
            connection.execute("SET ROLE clashlens_collector")
            assert connection.execute(
                "SELECT id, archive_reference FROM league_group_reads ORDER BY id"
            ).fetchall() == [(linked, reference), (again, None)]
            assert connection.execute(
                "SELECT availability FROM archive_catalogue WHERE archive_reference = %s",
                (reference,),
            ).fetchone() == ("expired",)


LINKS = (
    """
    UPDATE league_group_reads SET archive_reference = %(reference)s
    WHERE response_hash = %(hash)s
    """,
    """
    INSERT INTO league_group_reads (
        group_id, read_at, asked_tag, response_hash, archive_reference
    )
    SELECT id, '2026-10-12 18:30+00', '#QL9RVYJLY', %(hash)s, %(reference)s
    FROM league_groups
    """,
)


def _link_as_collector(connection_info: str, statement: str, values: dict[str, str]) -> None:
    with psycopg.connect(
        connection_info, autocommit=True, application_name="racing-group-link"
    ) as racing:
        racing.execute("SET ROLE clashlens_collector")
        racing.execute("SET statement_timeout = '5s'")
        racing.execute(statement, values)


def test_a_link_set_while_cleanup_retires_its_copy_waits_and_is_refused(
    database_url: str,
) -> None:
    """Archive cleanup locks a copy's catalogue row while it decides to retire
    it (archive_retention.py). A link set in that moment, with a new read or
    added to a saved one, waits for cleanup and is then refused instead of
    being saved on the copy's old verified state (VISION.md: the exact
    responses are kept as proof)."""
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info, autocommit=True) as connection, psycopg.connect(
            connection_info, autocommit=True
        ) as cleanup:
            _as_collector(connection)
            group_id = _group(connection)
            cleanup.execute("SET ROLE clashlens_archive_retention")
            for number, link in enumerate(LINKS):
                connection.execute("SET ROLE clashlens_collector")
                answer = f"answer read while cleanup decides {number}"
                _read(connection, group_id, WEEK + timedelta(hours=13 + number), answer)
                values = {"hash": _answer(answer), "reference": _archive(connection, _answer(answer))}
                connection.execute("RESET ROLE")
                with ThreadPoolExecutor(max_workers=1) as executor:
                    with cleanup.transaction():
                        cleanup.execute(
                            "SELECT 1 FROM archive_catalogue WHERE archive_reference = %s FOR UPDATE",
                            (values["reference"],),
                        )
                        future = executor.submit(_link_as_collector, connection_info, link, values)
                        deadline = monotonic() + 3
                        while not connection.execute(
                            """
                            SELECT EXISTS (
                                SELECT 1 FROM pg_stat_activity
                                WHERE application_name = 'racing-group-link'
                                  AND wait_event_type = 'Lock'
                            )
                            """
                        ).fetchone()[0]:
                            assert monotonic() < deadline, "the link did not wait for cleanup"
                            sleep(0.01)
                        cleanup.execute(
                            """
                            UPDATE archive_catalogue
                            SET availability = 'retiring', retiring_since = clock_timestamp()
                            WHERE archive_reference = %s
                            """,
                            (values["reference"],),
                        )
                    with pytest.raises(psycopg.errors.ForeignKeyViolation):
                        future.result(timeout=5)
            assert connection.execute(
                "SELECT count(*), count(archive_reference) FROM league_group_reads"
            ).fetchone() == (2, 0)
