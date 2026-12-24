"""End-to-end: a Reset reads and processes its board's players first.

Until its deadline the Daily board waits for its members. On 23 December 2026,
2,682 of the 17,413 players swept at 05:00 UTC were already recorded below
Legend I that week, spread through the sweep, so the board waited behind their
responses. Board players go first (speed request of 23 December 2026) and it is
order only: the others are still read in the same Reset. The real collector,
under its own database role, reads a local stand-in for the game's API, and the
real worker takes what it saved up to the served board.
"""

from __future__ import annotations

import asyncio
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote

import psycopg
import pytest
from domain_test_support import domain_database, text
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from reset_scenarios_postgres_support import (
    SEASON,
    Story,
    _even,
    _ranked,
    _story,
    day,
)

from clashlens import collector_reset
from clashlens.collector import Collector
from clashlens.collector_db import CollectorDatabase
from clashlens.collector_http import ApiKey, KeyPool, OfficialApiClient
from clashlens.collector_uploads import claim_upload, complete_upload
from clashlens.spool import Spool

(DROPPED, ALSO_DROPPED, STEADY, MISTAKEN, NEW) = ("#2YY", "#8YY", "#9YY", "#PYY", "#LYY")
SUNDAY, MONDAY, TUESDAY = day(7), day(8), day(9)


@contextmanager
def _game(story: Story, failing: tuple[str, int] | None):
    """A local stand-in for the game's API that answers from the story, and the
    (endpoint, player) of every request in order. ``failing`` names a player
    and how many of its first profile requests get a server error."""
    requests: list[tuple[str, str]] = []

    class Game(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, _format: str, *_args: object) -> None:
            return

        def do_GET(self) -> None:
            _, _, _, tag, *rest = unquote(self.path).split("/")
            endpoint = "battle_log" if rest else "profile"
            requests.append((endpoint, tag))
            down = failing is not None and (
                ("profile", failing[0]) == (endpoint, tag)
                and requests.count((endpoint, tag)) <= failing[1])
            player = story.players[tag]
            body = b"{}" if down else (
                player.log(story.clock) if rest else player.profile(5200, SEASON))
            self.send_response(503 if down else 200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Game)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", requests
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def _due_at(connection_info: str, work_id: int) -> datetime:
    with psycopg.connect(connection_info) as connection:
        return connection.execute(
            "SELECT due_at FROM collector_work WHERE id = %s", (work_id,)).fetchone()[0]


def _read_in_order(story: Story, database: CollectorDatabase, origin: str, spool: Spool,
                   boundary: datetime, sweep_id: int) -> None:
    """The collector's own Reset work, one player at a time. Only two profiles
    are saved before battle logs may start, as on 23 December, when profiles
    were still owed until 05:12. Two other players' turns come four and two
    seconds before a failed one's retry is due, however long the failed
    requests took and in the order they are made. The retry's turn follows as
    soon as it is due, or once battle logs may start if that is later."""
    def keys(label: str) -> KeyPool:
        return KeyPool([ApiKey(label, "secret")], starts_per_second=25, concurrency_per_key=6)

    collector = Collector(
        database=database, spool=spool, archive=None,
        client=OfficialApiClient(origin, allow_insecure_test_origin=True),
        regular_keys=keys("regular-1"), interactive_keys=keys("interactive-1"),
        archive_instance_id="fixture", collector_version="board-first-test",
        max_body_bytes=spool.max_body_bytes)
    at, saved = boundary + collector_reset.PROFILE_PASS_FROM, 0
    planned: list[datetime] = []
    for _run in range(20):
        if database.reset_ready(sweep_id):
            break
        story._at(at)
        intent = next(intent for intent in database.pending_intents(100, at, interactive=False)
                      if intent.kind == "reset_baseline")
        ended = asyncio.run(collector.intents.collect(intent))
        saved += ended == "profile_saved"
        if ended == "retrying":
            due_at = _due_at(story.connection_info, intent.work_id)
            planned = [due_at - timedelta(seconds=wait) for wait in (4, 2, 0)]
        at = planned.pop(0) if planned else at + timedelta(seconds=2)
        if saved == 2:
            at = max(at, boundary + collector_reset.BATTLE_LOG_PASS_FROM)
    else:
        pytest.fail("the Reset's work never finished")
    while upload := claim_upload(database, owner="uploader"):
        story.archive_server[3].objects[upload.spool_key] = spool.verify(upload.response_hash)
        complete_upload(database, upload, archive_reference=f"s3://evidence/{upload.spool_key}",
                        archive_instance_id="fixture-instance")


def _processed(connection_info: str, boundary: datetime) -> list[tuple[str, str]]:
    """The Reset's saved pairs, each log requested after its profile arrived,
    in the order the worker finished their responses."""
    with psycopg.connect(connection_info) as connection:
        return [(text(endpoint), text(tag)) for endpoint, tag in connection.execute(
            """
            SELECT observation.endpoint, observation.normalized_tag
            FROM collector_work AS work
            JOIN collector_reset_sweeps AS sweep ON sweep.id = work.sweep_id
            JOIN collector_observations AS profile ON profile.id = work.profile_observation_id
            JOIN collector_observations AS log ON log.id = work.battle_log_observation_id
             AND log.request_started_at >= profile.response_completed_at
            JOIN collector_observations AS observation
              ON observation.id IN (profile.id, log.id)
            JOIN python_processing_jobs AS job ON job.observation_id = observation.id
            WHERE sweep.boundary_at = %s AND work.kind = 'reset_baseline'
              AND work.status = 'complete' AND job.status = 'complete'
            ORDER BY job.completed_at, job.id
            """,
            (boundary,),
        ).fetchall()]


def _reads(endpoint: str, *tags: str) -> list[tuple[str, str]]:
    return [(endpoint, tag) for tag in tags]


@pytest.mark.parametrize(("failing", "requests"), [
    pytest.param(None, [
        *_reads("profile", STEADY, MISTAKEN, NEW, DROPPED, ALSO_DROPPED),
        *_reads("battle_log", STEADY, MISTAKEN, NEW, DROPPED, ALSO_DROPPED),
    ], id="every-request-answers"),
    pytest.param((STEADY, 3), [
        *_reads("profile", STEADY, STEADY, STEADY, MISTAKEN, NEW),
        *_reads("profile", STEADY, DROPPED, ALSO_DROPPED),
        *_reads("battle_log", STEADY, MISTAKEN, NEW, DROPPED, ALSO_DROPPED),
    ], id="a-board-player-fails-before-logs-open"),
    pytest.param((NEW, 3), [
        *_reads("profile", STEADY, MISTAKEN), *_reads("profile", NEW, NEW, NEW),
        *_reads("battle_log", NEW), *_reads("profile", DROPPED, ALSO_DROPPED, NEW),
        *_reads("battle_log", STEADY, MISTAKEN, NEW, DROPPED, ALSO_DROPPED),
    ], id="a-board-player-fails-after-logs-open"),
])
def test_board_players_are_read_and_processed_before_the_rest(
    database_url: str, archive_server, monkeypatch, fixed_clock, tmp_path,
    failing: tuple[str, int] | None, requests: list[tuple[str, str]],
) -> None:
    """DROPPED and ALSO_DROPPED, saved before everyone else, left Legend I at
    Monday's Reset: the game shows them in Legend II twice that morning, and
    ALSO_DROPPED's evidence was then recorded as conflicting, so its league is
    unknown. MISTAKEN played Monday in Legend I, and the game wrongly showed
    it in Legend II once, at 04:51 on Tuesday. NEW was first read on Monday,
    so it was on no board before. Tuesday's Reset, whose board is Monday's,
    reads and processes STEADY, MISTAKEN and NEW first in each pass, still
    reads the two others, and its board holds exactly those three.

    A profile the game fails three times may be asked for again five seconds
    later, and then takes its place back; its log is read after it. STEADY
    fails before battle logs may start, and its next turn is when they do.
    NEW fails after, so its own log is asked for at once, and its next turn
    is when those five seconds end."""
    with domain_database(database_url, clock=fixed_clock) as connection_info:
        options = conninfo_to_dict(connection_info).get("options", "")
        collector = CollectorDatabase(make_conninfo(
            connection_info, options=f"{options} -c role=clashlens_collector"))
        story = _story(connection_info, archive_server, monkeypatch,
                       DROPPED, ALSO_DROPPED, STEADY, MISTAKEN, NEW,
                       wall_clock=fixed_clock)
        players = story.players
        known = dict.fromkeys((DROPPED, ALSO_DROPPED, STEADY, MISTAKEN), (5200, SEASON))
        for tag in known:
            players[tag].battles = _even(SUNDAY)
        for tag in (STEADY, MISTAKEN, NEW):
            players[tag].battles += _even(MONDAY)
        try:
            story.reset(SUNDAY, known)
            story.reset(MONDAY, known)
            for tag in (DROPPED, ALSO_DROPPED):
                players[tag].dropped = True
            for hours in (1, 2):
                story.reads(MONDAY + timedelta(hours=hours, minutes=10),
                            {DROPPED: 5200, ALSO_DROPPED: 5200})
            story.reads(MONDAY + timedelta(hours=10), {STEADY: 5200, MISTAKEN: 5200, NEW: 5200})
            story.run_worker()
            players[MISTAKEN].dropped = True
            story.read(MISTAKEN, TUESDAY - timedelta(minutes=9), 5200, None)
            story.run_worker()
            players[MISTAKEN].dropped = False
            with psycopg.connect(connection_info) as connection:
                connection.execute("UPDATE players SET active = normalized_tag = ANY(%s)",
                                   (list(players),))
            before = _ranked(story.served_board(MONDAY))

            with psycopg.connect(connection_info) as connection:
                connection.execute(
                    """
                    UPDATE player_league_weeks AS week
                    SET league = 'unknown', unknown_reason = 'conflicting_evidence',
                        against_kind = proof_kind, against_at = proof_at,
                        against_source_id = proof_source_id
                    FROM players AS player
                    WHERE player.id = week.player_id AND player.normalized_tag = %s
                      AND week.week_start = %s
                    """,
                    (ALSO_DROPPED, MONDAY),
                )
            story._at(TUESDAY)
            sweep_id = collector.begin_reset(TUESDAY)
            assert sweep_id is not None
            with _game(story, failing) as (origin, made):
                spool = Spool(tmp_path / "spool", max_body_bytes=1 << 20)
                _read_in_order(story, collector, origin, spool, TUESDAY, sweep_id)
            story.run_worker()
            order = _processed(connection_info, TUESDAY)
            board = _ranked(story.served_board(TUESDAY))
        finally:
            collector.close()

    assert NEW not in before
    assert made == requests
    last_asked = {read: index for index, read in enumerate(requests)}
    assert order == sorted(last_asked, key=last_asked.get)
    assert board == dict.fromkeys((STEADY, MISTAKEN, NEW), 5200)
