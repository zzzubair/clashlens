"""A Daily board's freeze reads each member's newest profile from the saved
newest readings (migration 0158), and picks the ones today's search picks.

The first freeze of 23 December 2026 spent 119 of the 133 seconds its rows
took searching members' responses for that reading, so the first Daily board
came late. The ask: under 20 seconds, with the same frozen rows. These tests
run saved responses through the real worker, its maintenance and the board.
"""

from __future__ import annotations

import json
import threading
from datetime import timedelta

import psycopg
import pytest
from domain_test_support import (
    _processor,
    _WorkerRoleDatabase,
    domain_database,
    store_observation,
    text,
)
from first_battle_log_postgres_support import (
    DAY_1,
    DAY_2,
    LOSS,
    WIN,
    _log,
    _new_season_profile,
)
from freshness_metrics_postgres_support import seed_check
from reconciliation_postgres_support import _profile
from test_reset_reliability_postgres import _PAGES_READ, PAGE_BUDGET
from test_unplayed_5000_postgres import (
    DAY_0,
    DAY_3,
    DAY_4,
    ORDINARY,
    STARTER,
    UNPLAYED,
    _boards,
    _run,
    _season_zero,
    _sweep,
)

from clashlens import boundary_manifest, newest_profiles

GONE = "#2YY"
DAY_5 = DAY_4 + timedelta(days=1)
FAILED_RUN = 2_000


def _save_missing(connection_info: str, monkeypatch) -> None:
    """One full round of the worker's maintenance pass, as the worker's own
    database role; the pass saves only tracked players."""
    monkeypatch.setattr(newest_profiles, "_after_player", 0)
    monkeypatch.setattr(newest_profiles, "_next_save_at", float("-inf"))
    monkeypatch.setattr(newest_profiles, "SAVE_SECONDS", 60)
    with psycopg.connect(connection_info) as connection:
        connection.execute("UPDATE players SET active = true, next_due_at = now()")
    database = _WorkerRoleDatabase(connection_info)
    try:
        newest_profiles.save_missing(database)
    finally:
        database.close()


def _failed_run(connection_info: str, tag: str) -> None:
    """Seed ``FAILED_RUN`` profile requests of ``tag`` that failed with a
    server error, 20 seconds apart up to a minute before DAY_2."""
    with psycopg.connect(connection_info) as connection:
        connection.execute("SET LOCAL session_replication_role = replica")
        connection.execute(
            """
            INSERT INTO collector_observations (
                occurrence_key, player_id, normalized_tag, endpoint, request_started_at,
                response_completed_at, http_status, response_hash, archive_reference,
                archive_catalogue_hash, collector_version, key_label, evidence_headers,
                request_method, request_path, request_query, paging_envelope_state,
                source_adapter_version)
            SELECT 'failed:' || n, player.id, player.normalized_tag, 'profile', at, at,
                   503, repeat('a', 64), 'archive', repeat('a', 64), 'seed', 'seed', '{}',
                   'GET', 'path', '', 'not_applicable', 'player-profile-v1'
            FROM players AS player CROSS JOIN generate_series(1, %s) AS n
            CROSS JOIN LATERAL (
                SELECT %s - make_interval(secs => 20 * n) AS at) AS failed
            WHERE player.normalized_tag = %s
            """,
            (FAILED_RUN, DAY_2 - timedelta(minutes=1), tag),
        )
        connection.execute("ANALYZE")


def test_a_board_freezes_the_same_readings_from_the_saved_ones(
    database_url: str, archive_server, monkeypatch
) -> None:
    """The boards of two Resets, the players' first rows, then the board of
    DAY_2. Saved after those rows: the starter renamed at 04:30, and one
    player not found at 04:00. So the board takes the starter's new name and
    the others' readings of the Reset before, past the failed requests."""
    battles = ((DAY_1 + timedelta(hours=2), True), (DAY_1 + timedelta(hours=3), False))
    ordinary_end = 5000 + WIN - LOSS
    renamed = json.loads(_season_zero(STARTER)) | {"name": "Renamed"}
    freeze, pages = boundary_manifest._freeze, []

    def counted(connection, *args):
        before = connection.execute(_PAGES_READ).fetchone()[0]
        frozen = freeze(connection, *args)
        pages.append(connection.execute(_PAGES_READ).fetchone()[0] - before)
        return frozen

    monkeypatch.setattr(boundary_manifest, "_freeze", counted)
    with domain_database(database_url) as connection_info:
        for boundary, ordinary in (
            (DAY_0, _profile(5000, ORDINARY)), (DAY_1, _new_season_profile(5000, ORDINARY)),
        ):
            _run(connection_info, archive_server, _sweep(
                connection_info, archive_server, boundary,
                {tag: (_season_zero(tag), _log()) for tag in (UNPLAYED, STARTER, GONE)}
                | {ORDINARY: (ordinary, _log())},
            ))
        _failed_run(connection_info, UNPLAYED)
        _save_missing(connection_info, monkeypatch)
        jobs = [
            store_observation(
                connection_info, archive_server, occurrence_key=key, endpoint="profile",
                body=body, observed_at=DAY_2 - timedelta(minutes=minutes),
                normalized_tag=tag, http_status=status,
            )[1]
            for key, tag, body, minutes, status in (
                ("renamed", STARTER, json.dumps(renamed).encode(), 30, 200),
                ("gone", GONE, b'{"reason": "notFound"}', 60, 404),
            )
        ]
        with psycopg.connect(connection_info) as connection:
            for tag, not_found in (
                (UNPLAYED, None), (STARTER, None), (ORDINARY, None),
                (GONE, DAY_2 - timedelta(hours=1)),
            ):
                seed_check(connection, tag, "profile", DAY_2, not_found=not_found)
        pages.clear()
        _run(connection_info, archive_server, jobs + _sweep(
            connection_info, archive_server, DAY_2,
            {tag: (_season_zero(tag), _log()) for tag in (UNPLAYED, STARTER)}
            | {ORDINARY: (_new_season_profile(ordinary_end, ORDINARY), _log(*battles))},
        ))
        with psycopg.connect(connection_info) as connection:
            board = _boards(connection)[DAY_2]
            frozen = {
                (text(row[0]), text(row[1])) for row in connection.execute(
                    """
                    SELECT player.normalized_tag, response.occurrence_key
                    FROM boundary_publication_generations AS generation
                    CROSS JOIN boundary_publication_manifest_entries(
                        generation.snapshot_manifest_id) AS frozen
                    JOIN players AS player ON player.id = frozen.player_id
                    JOIN collector_observations AS response ON response.id =
                        (frozen.input_identity #>> '{profile_snapshot,observation_id}')::bigint
                    WHERE generation.boundary_at = %s
                      AND generation.snapshot_state = 'published'
                    """,
                    (DAY_2,),
                )
            }

    assert board == [(ORDINARY, ordinary_end), (STARTER, 5000), (UNPLAYED, 5000)]
    assert frozen == {
        (STARTER, "renamed"),
        (UNPLAYED, f"{UNPLAYED}-{DAY_1.isoformat()}-profile"),
        (ORDINARY, f"{ORDINARY}-{DAY_1.isoformat()}-profile"),
    }
    assert max(pages) < PAGE_BUDGET, pages


class _Readings:
    """One player's readings, saved by the worker in its own database role,
    and what a board of each Reset would take as the newest: by name, the
    newest accepted one and the newest of any state."""

    def __init__(self, connection_info: str, archive_server, monkeypatch) -> None:
        self.connection_info, self.archive_server = connection_info, archive_server
        self.monkeypatch = monkeypatch
        self.names: dict[int, str] = {}

    def save(self, name: str, at, body: bytes) -> None:
        response, job = store_observation(
            self.connection_info, self.archive_server, occurrence_key=name,
            endpoint="profile", body=body, observed_at=at, normalized_tag=ORDINARY)
        self.names[response] = name
        database, processor = _processor(
            self.connection_info, self.archive_server, database_factory=_WorkerRoleDatabase)
        try:
            assert processor.process_job(job, owner=name).outcome == "processed"
        finally:
            database.close()

    def change(self, statement: str, name: str) -> None:
        with psycopg.connect(self.connection_info) as connection:
            assert connection.execute(statement, {"name": name}).rowcount == 1

    def refill(self) -> None:
        _save_missing(self.connection_info, self.monkeypatch)

    def newest(self, *resets) -> list[tuple[str | None, str | None]]:
        with psycopg.connect(self.connection_info) as connection:
            player = connection.execute(
                "SELECT id FROM players WHERE normalized_tag = %s", (ORDINARY,)).fetchone()[0]
            return [
                tuple(
                    self.names.get(newest_profiles.newest(
                        connection, reset, [player], accepted=accepted
                    ).get(player, (None, None))[1])
                    for accepted in (True, False)
                )
                for reset in resets
            ]

    def saved_days(self) -> int:
        with psycopg.connect(self.connection_info) as connection:
            return connection.execute(
                "SELECT count(DISTINCT reset_at) FROM player_newest_profiles").fetchone()[0]


SET_STATE = """
    UPDATE player_profile_versions SET source_contract_state = '{state}'
    WHERE observation_id = (
        SELECT id FROM collector_observations WHERE occurrence_key = %(name)s)"""
REMOVE_READING = """
    DELETE FROM player_profile_effects WHERE observation_id = (
        SELECT id FROM collector_observations WHERE occurrence_key = %(name)s)"""


def test_saved_newest_readings_stay_right_as_readings_come_and_change(
    database_url: str, archive_server, monkeypatch
) -> None:
    """In order: a reading at exactly 05:00:00 counts for the board of that
    Reset and one a second later for the next; two readings saved after a
    newer refused one; a fifth day, when only three are kept; an accepted
    profile found wrong and then accepted again; and removed readings, right
    at once and after the worker has saved the player's rows again. A profile
    left with no reading counts by itself, as the oldest ones do: such a
    player is never saved, only searched for."""
    hour = timedelta(hours=1)
    with domain_database(database_url) as connection_info:
        player = _Readings(connection_info, archive_server, monkeypatch)
        player.save("first", DAY_2 - hour, _new_season_profile(5000, ORDINARY))
        player.refill()
        assert player.newest(DAY_1, DAY_2) == [(None, None), ("first", "first")]

        for name, at, body in (
            ("at the Reset", DAY_2, _new_season_profile(5010, ORDINARY)),
            ("a second later", DAY_2 + timedelta(seconds=1), _new_season_profile(5020, ORDINARY)),
            ("refused", DAY_3 - hour, _season_zero(ORDINARY)),
            ("late", DAY_3 - 2 * hour, _new_season_profile(5030, ORDINARY)),
            ("later still", DAY_3 - 3 * hour, _new_season_profile(5040, ORDINARY)),
        ):
            player.save(name, at, body)
        assert player.newest(DAY_1, DAY_2, DAY_3) == [
            (None, None), ("at the Reset", "at the Reset"), ("late", "refused")]

        player.save("day 4", DAY_4 - hour, _new_season_profile(5050, ORDINARY))
        player.save("day 5", DAY_5 - hour, _new_season_profile(5060, ORDINARY))
        assert player.saved_days() == 3
        whole = [("at the Reset", "at the Reset"), ("late", "refused"),
                 ("day 4", "day 4"), ("day 5", "day 5")]
        assert player.newest(DAY_2, DAY_3, DAY_4, DAY_5) == whole

        for state, newest in (("conflict", ("day 4", "day 5")), ("accepted", ("day 5", "day 5"))):
            player.change(SET_STATE.format(state=state), "day 5")
            assert player.newest(DAY_4, DAY_5) == [("day 4", "day 4"), newest]
            player.refill()
            assert player.saved_days() == 3
            assert player.newest(DAY_4, DAY_5) == [("day 4", "day 4"), newest]

        player.save("seen again", DAY_5 - hour / 2, _new_season_profile(5060, ORDINARY))
        assert player.newest(DAY_5) == [("seen again", "seen again")]
        player.change(REMOVE_READING, "seen again")
        assert player.newest(DAY_5) == [("day 5", "day 5")]
        player.change(REMOVE_READING, "day 5")
        player.refill()
        assert player.saved_days() == 0
        assert player.newest(DAY_4, DAY_5) == [("day 4", "day 4"), ("day 5", "day 5")]


@pytest.mark.parametrize("reading_first", [True, False])
def test_a_reading_saved_while_a_players_first_rows_are_is_kept(
    reading_first: bool, database_url: str, archive_server, monkeypatch
) -> None:
    """Whichever holds the player first, the other waits for it: the pass
    then sees the reading, or the reading finds the pass's rows."""
    hour = timedelta(hours=1)
    with domain_database(database_url) as connection_info:
        player = _Readings(connection_info, archive_server, monkeypatch)
        player.save("first", DAY_2 - 2 * hour, _new_season_profile(5000, ORDINARY))
        player.save("second", DAY_2 - hour, _new_season_profile(5010, ORDINARY))
        with psycopg.connect(connection_info) as connection:
            again = """
                INSERT INTO player_profile_effects (
                    profile_version_id, observation_id, effect_kind, observed_at,
                    source_http_status, endpoint_version, schema_version, parser_version)
                SELECT profile_version_id, observation_id, effect_kind, observed_at,
                       source_http_status, endpoint_version, schema_version, parser_version
                FROM reading"""
            connection.execute("CREATE TABLE reading AS SELECT * FROM player_profile_effects"
                               " ORDER BY observed_at DESC LIMIT 1")
            connection.execute("DELETE FROM player_profile_effects"
                               " WHERE id = (SELECT id FROM reading)")
            player_id = connection.execute("SELECT id FROM players").fetchone()[0]
        with psycopg.connect(connection_info) as holder:
            def saves_reading(connection):
                connection.execute(again)

            def saves_rows(connection):
                assert newest_profiles._save(connection, player_id)

            order = (saves_reading, saves_rows) if reading_first else (saves_rows, saves_reading)
            order[0](holder)

            def follow() -> None:
                with psycopg.connect(connection_info, application_name="follower") as follower:
                    order[1](follower)

            follower = threading.Thread(target=follow)
            follower.start()
            with psycopg.connect(connection_info, autocommit=True) as watch:
                while follower.is_alive() and not watch.execute(
                    "SELECT EXISTS (SELECT FROM pg_stat_activity"
                    " WHERE application_name = 'follower' AND wait_event_type = 'Lock')"
                ).fetchone()[0]:
                    follower.join(0.02)
            holder.commit()
            follower.join()
        assert player.saved_days() == 1
        assert player.newest(DAY_2) == [("second", "second")]
