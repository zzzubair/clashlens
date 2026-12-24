"""End-to-end: a Reset reads and processes its board's players first.

Until its deadline the Daily board waits for its members. On 23 December 2026,
2,682 of the 17,413 players swept at 05:00 UTC were already recorded below
Legend I that week, spread through the sweep, so the board waited behind their
responses. Board players go first (speed request of 23 December 2026) and it is
order only: the others are still read in the same Reset. The story asks the collector,
under its own database role, what to read next, saves what the game would
have answered in that order, and runs the real worker up to the served board.
"""

from __future__ import annotations

import hashlib
from dataclasses import replace
from datetime import datetime, timedelta

import psycopg
import pytest
from collector_db_postgres_support import _handoff
from domain_test_support import domain_database, text
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from reset_scenarios_postgres_support import (
    SEASON,
    Player,
    Story,
    _even,
    _ranked,
    _story,
    day,
)

from clashlens import collector_reset
from clashlens.collector_db import CollectorDatabase, CollectorIntent
from clashlens.collector_uploads import claim_upload, complete_upload

(DROPPED, ALSO_DROPPED, STEADY, MISTAKEN, NEW) = ("#2YY", "#8YY", "#9YY", "#PYY", "#LYY")
SUNDAY, MONDAY, TUESDAY = day(7), day(8), day(9)


def _read_in_order(story: Story, collector: CollectorDatabase, boundary: datetime,
                   trophies: int, fails_first: str | None) -> None:
    """The Reset's requests one at a time, each saved before the collector is
    asked for the next. ``fails_first``'s first profile request gets no answer
    and is due again five seconds later. Only two profiles are read before battle logs may
    start, as on 23 December, when profiles were still owed until 05:12."""
    at = boundary + collector_reset.PROFILE_PASS_FROM
    read = 0
    while owed := [intent for intent in collector.pending_intents(100, at, interactive=False)
                   if intent.kind == "reset_baseline"]:
        intent = owed[0]
        if intent.normalized_tag == fails_first:
            story._at(at)
            assert collector.fail_intent(
                intent.work_id, category="provider_failure", retryable=True) == "waiting_retry"
            at += timedelta(seconds=6)
            fails_first = None
            continue
        for endpoint, required in (("profile", intent.profile_required),
                                   ("battle_log", intent.battle_log_required)):
            if required:
                _save(story, collector, intent, endpoint, boundary, at, trophies)
                at += timedelta(seconds=1)
                read += 1
        collector.complete_intent(intent.work_id)
        if read == 2:
            at = boundary + collector_reset.BATTLE_LOG_PASS_FROM


def _save(story: Story, collector: CollectorDatabase, intent: CollectorIntent, endpoint: str,
          boundary: datetime, at: datetime, trophies: int) -> None:
    """Players with the same battles share one saved log, archived once."""
    story._at(at)
    player: Player = story.players[intent.normalized_tag]
    body = player.profile(trophies, SEASON) if endpoint == "profile" else player.log(at)
    digest = hashlib.sha256(body).hexdigest()
    handoff = _handoff(
        occurrence_key=f"{player.tag}-{boundary.isoformat()}-{endpoint}",
        response_hash=digest, player_id=intent.player_id, tag=player.tag,
        endpoint=endpoint, completed_at=at, collector_work_id=intent.work_id)
    collector.record_response(replace(handoff, byte_size=len(body)))
    if upload := claim_upload(collector, owner="uploader"):
        story.archive_server[3].objects[upload.spool_key] = body
        complete_upload(
            collector, upload, archive_reference=f"s3://evidence/{upload.spool_key}",
            archive_instance_id="fixture-instance")


def _processed(connection_info: str, boundary: datetime) -> list[tuple[str, str]]:
    """The Reset's responses in the order the worker finished them."""
    with psycopg.connect(connection_info) as connection:
        return [(text(endpoint), text(tag)) for endpoint, tag in connection.execute(
            """
            SELECT observation.endpoint, observation.normalized_tag
            FROM collector_work AS work
            JOIN collector_reset_sweeps AS sweep ON sweep.id = work.sweep_id
            JOIN collector_observations AS observation
              ON observation.id IN (work.profile_observation_id, work.battle_log_observation_id)
            JOIN python_processing_jobs AS job ON job.observation_id = observation.id
            WHERE sweep.boundary_at = %s AND work.kind = 'reset_baseline'
              AND work.status = 'complete' AND job.status = 'complete'
            ORDER BY job.completed_at, job.id
            """,
            (boundary,),
        ).fetchall()]


@pytest.mark.parametrize("fails_first", [None, STEADY])
def test_board_players_are_read_and_processed_before_the_rest(
    database_url: str, archive_server, monkeypatch, fixed_clock, fails_first: str | None
) -> None:
    """DROPPED and ALSO_DROPPED, saved before everyone else, left Legend I at
    Monday's Reset: the game shows them in Legend II twice that morning.
    MISTAKEN played Monday in Legend I, and the game wrongly showed it in
    Legend II once, at 04:51 on Tuesday. NEW was first read on Monday, so it
    was on no board before. Tuesday's Reset, whose board is Monday's, reads and
    processes STEADY, MISTAKEN and NEW first in each pass, still reads the two
    others, and its board holds exactly those three. The order holds when
    STEADY's first profile request fails and its retry answers."""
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

            assert collector.begin_reset(TUESDAY) is not None
            _read_in_order(story, collector, TUESDAY, 5200, fails_first)
            story.run_worker()
            order = _processed(connection_info, TUESDAY)
            board = _ranked(story.served_board(TUESDAY))
        finally:
            collector.close()

    assert NEW not in before
    first, last = (STEADY, MISTAKEN, NEW), (DROPPED, ALSO_DROPPED)
    assert order == [(endpoint, tag) for endpoint in ("profile", "battle_log")
                     for tag in (*first, *last)]
    assert board == dict.fromkeys(first, 5200)
