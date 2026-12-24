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

DAY_5 = DAY_4 + timedelta(days=1)
FAILED_RUN = 2_000
TRACK = "UPDATE players SET active = true, next_due_at = now() WHERE NOT active"


def _save_missing(connection_info: str, monkeypatch) -> None:
    """One full round of the worker's maintenance pass, as the worker's own
    database role; the pass saves only tracked players."""
    monkeypatch.setattr(newest_profiles, "_after_player", 0)
    monkeypatch.setattr(newest_profiles, "_next_save_at", float("-inf"))
    monkeypatch.setattr(newest_profiles, "SAVE_SECONDS", 60)
    with psycopg.connect(connection_info) as connection:
        connection.execute(TRACK)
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
    """The boards of two Resets, the players' first rows, then the starter
    renamed at 04:30 and the board of DAY_2. It takes the starter's new name
    and the others' readings of the Reset before, past the failed requests."""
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
                {tag: (_season_zero(tag), _log()) for tag in (UNPLAYED, STARTER)}
                | {ORDINARY: (ordinary, _log())},
            ))
        _failed_run(connection_info, UNPLAYED)
        _save_missing(connection_info, monkeypatch)
        _, job = store_observation(
            connection_info, archive_server, occurrence_key="renamed", endpoint="profile",
            body=json.dumps(renamed).encode(), observed_at=DAY_2 - timedelta(minutes=30),
            normalized_tag=STARTER,
        )
        pages.clear()
        _run(connection_info, archive_server, [job] + _sweep(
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

    def __init__(self, connection_info: str, archive_server, monkeypatch, tag=ORDINARY) -> None:
        self.connection_info, self.archive_server = connection_info, archive_server
        self.monkeypatch, self.tag = monkeypatch, tag
        self.names: dict[int, str] = {}

    def respond(self, name: str, at, body: bytes) -> int:
        response, job = store_observation(
            self.connection_info, self.archive_server, occurrence_key=name,
            endpoint="profile", body=body, observed_at=at, normalized_tag=self.tag)
        self.names[response] = name
        return job

    def save(self, name: str, at, body: bytes) -> None:
        job = self.respond(name, at, body)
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

    def id(self) -> int:
        with psycopg.connect(self.connection_info) as connection:
            return connection.execute(
                "SELECT id FROM players WHERE normalized_tag = %s", (self.tag,)).fetchone()[0]

    def newest(self, *resets) -> list[tuple[str | None, str | None]]:
        player = self.id()
        with psycopg.connect(self.connection_info) as connection:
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
                "SELECT count(*) FILTER (WHERE accepted) FROM player_newest_profiles"
                " WHERE player_id = %s", (self.id(),),
            ).fetchone()[0]


SET_STATE = """
    UPDATE player_profile_versions SET source_contract_state = '{state}'
    WHERE observation_id = (
        SELECT id FROM collector_observations WHERE occurrence_key = %(name)s)"""
REMOVE_READING = """
    DELETE FROM player_profile_effects WHERE observation_id = (
        SELECT id FROM collector_observations WHERE occurrence_key = %(name)s)"""


def _passes(capsys) -> list[tuple[int, ...]]:
    """What each pass since the last look said it did: players saved, busy
    and unsavable, and players still without rows."""
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()
              if '"newest_profiles_saved"' in line]
    assert all(event["left_in_pass"] == 0 for event in events)
    return [tuple(event[name] for name in ("saved", "busy", "unsavable", "without_rows"))
            for event in events]


def test_saved_newest_readings_stay_right_as_readings_come_and_change(
    database_url: str, archive_server, monkeypatch, capsys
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
            ("later still", DAY_2 + hour / 3, _new_season_profile(5040, ORDINARY)),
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
        capsys.readouterr()
        player.refill()
        assert _passes(capsys) == [(0, 0, 1, 1)]
        assert player.saved_days() == 0
        assert player.newest(DAY_4, DAY_5) == [("day 4", "day 4"), ("day 5", "day 5")]


SAVE_READING = """
    INSERT INTO player_profile_effects (
        profile_version_id, observation_id, effect_kind, observed_at,
        source_http_status, endpoint_version, schema_version, parser_version)
    SELECT version.id, response.id, 'current_profile', response.response_completed_at,
           200, version.endpoint_version, version.schema_version, version.parser_version
    FROM collector_observations AS response
    JOIN player_profile_versions AS version ON version.observation_id = (
        SELECT id FROM collector_observations WHERE occurrence_key = %(profile)s)
    WHERE response.occurrence_key = %(name)s"""


def _overlap(connection_info: str, first, second) -> None:
    """Run ``first``, then ``second`` on another connection until it waits or
    ends, and only then commit the first. The holder's own transaction block
    keeps one ``first`` opens from committing as it ends."""
    def follow() -> None:
        with psycopg.connect(connection_info, application_name="follower") as connection:
            second(connection)

    follower = threading.Thread(target=follow)
    with psycopg.connect(connection_info) as holder, holder.transaction():
        first(holder)
        follower.start()
        with psycopg.connect(connection_info, autocommit=True) as watch:
            while follower.is_alive() and not watch.execute(
                "SELECT EXISTS (SELECT FROM pg_stat_activity"
                " WHERE application_name = 'follower' AND wait_event_type = 'Lock')"
            ).fetchone()[0]:
                follower.join(0.02)
    follower.join()


def test_a_reading_saved_while_a_players_first_rows_are_is_kept(
    database_url: str, archive_server, monkeypatch
) -> None:
    """The reading waits for the rows, then finds them."""
    with domain_database(database_url) as connection_info:
        player = _Readings(connection_info, archive_server, monkeypatch)
        body = _new_season_profile(5000, ORDINARY)
        player.save("first", DAY_2 - timedelta(hours=2), body)
        player.respond("second", DAY_2 - timedelta(hours=1), body)
        outcomes, player_id = [], player.id()
        _overlap(
            connection_info,
            lambda pass_: outcomes.append(newest_profiles._save(pass_, player_id)),
            lambda reading: reading.execute(SAVE_READING, {"name": "second", "profile": "first"}),
        )
        assert outcomes == ["saved"]
        assert player.newest(DAY_2) == [("second", "second")]


def test_a_pass_skips_a_player_whose_reading_is_being_saved(
    database_url: str, archive_server, monkeypatch, capsys
) -> None:
    """One maintenance turn also publishes boards and keeps the queue, so it
    never waits for a player: the next one is saved, and the skipped one, with
    that reading, by a later pass."""
    hour = timedelta(hours=1)
    with domain_database(database_url) as connection_info:
        busy, other = (_Readings(connection_info, archive_server, monkeypatch, tag)
                       for tag in (ORDINARY, STARTER))
        busy.save("first", DAY_2 - 2 * hour, _new_season_profile(5000, ORDINARY))
        other.save("other", DAY_2 - hour, _new_season_profile(5000, STARTER))
        busy.respond("second", DAY_2 - hour, _new_season_profile(5000, ORDINARY))
        assert busy.id() < other.id()
        with psycopg.connect(connection_info) as connection:
            connection.execute(TRACK)
        capsys.readouterr()
        with psycopg.connect(connection_info) as reading:
            reading.execute(SAVE_READING, {"name": "second", "profile": "first"})
            turn = threading.Thread(target=other.refill)
            turn.start()
            turn.join(10)
            waited = turn.is_alive()
        turn.join()
        assert not waited
        busy.refill()
        assert _passes(capsys) == [(1, 1, 0, 1), (1, 0, 0, 0)]
        assert busy.newest(DAY_2) == [("second", "second")]


@pytest.mark.parametrize("reading_first", [True, False])
def test_a_profile_rejected_as_it_is_read_again_is_not_kept(
    reading_first: bool, database_url: str, archive_server, monkeypatch
) -> None:
    """An older profile with no reading left, accepted by mistake, is read
    again and rejected on two connections at once. Neither the freeze's
    lookup nor a rebuild's may take it as accepted; both see a player who has
    not played yet, as its new reading says."""
    hour = timedelta(hours=1)
    with domain_database(database_url) as connection_info:
        player = _Readings(connection_info, archive_server, monkeypatch)
        player.save("mistake", DAY_2 - 3 * hour, _season_zero(ORDINARY))
        player.change(SET_STATE.format(state="accepted"), "mistake")
        player.change(REMOVE_READING, "mistake")
        player.save("newer", DAY_2 - 2 * hour, _new_season_profile(5010, ORDINARY))
        player.refill()
        player.respond("again", DAY_2 - hour, _season_zero(ORDINARY))
        order = [
            lambda reading: reading.execute(SAVE_READING, {"name": "again", "profile": "mistake"}),
            lambda reject: reject.execute(SET_STATE.format(state="conflict"), {"name": "mistake"}),
        ]
        _overlap(connection_info, *(order if reading_first else order[::-1]))
        for _ in range(2):
            assert player.newest(DAY_2) == [("newer", "again")]
            with psycopg.connect(connection_info) as connection:
                assert connection.execute(
                    "SELECT count(*) FROM player_newest_profiles AS saved"
                    " JOIN player_profile_versions AS version ON version.id = profile_version_id"
                    " WHERE saved.accepted AND version.source_contract_state <> 'accepted'"
                ).fetchone() == (0,)
                assert boundary_manifest.accepted_since(
                    connection, DAY_2, [player.id()]) == {player.id()}
                assert set(boundary_manifest.unplayed_profiles(
                    connection, DAY_2, [player.id()])) == {player.id()}
            player.refill()


def test_a_profile_rejected_during_the_lookup_is_searched_for(
    database_url: str, archive_server, monkeypatch
) -> None:
    """The freeze reads the saved rows, then their profiles; a rejection
    saved between the two leaves the accepted profile before it."""
    hour = timedelta(hours=1)
    with domain_database(database_url) as connection_info:
        player = _Readings(connection_info, archive_server, monkeypatch)
        player.save("kept", DAY_2 - 2 * hour, _new_season_profile(5000, ORDINARY))
        player.save("rejected", DAY_2 - hour, _new_season_profile(5010, ORDINARY))
        player.refill()
        player_id = player.id()

        class Rejecting(psycopg.Connection):
            def execute(self, query, *args, **kwargs):
                result = super().execute(query, *args, **kwargs)
                if query is newest_profiles._SAVED_SQL:
                    player.change(SET_STATE.format(state="conflict"), "rejected")
                return result

        with Rejecting.connect(connection_info) as connection:
            found = newest_profiles.newest(connection, DAY_2, [player_id], accepted=True)
        assert player.names[found[player_id][1]] == "kept"
