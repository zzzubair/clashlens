"""End-to-end: a Reset from Tuesday to Sunday does not sweep known dropouts.

On 4 December 2026, 646 of the 15,009 players swept at 05:00 UTC were
already below Legend I that week by the weekly league record, kept tracked
only because two lower-league answers naming Season 0 may be the game's
mistake; 456 also had the second answer after Monday's display window and
were on the promotion list. Their Reset readings fed no board, but the board
waited behind them. The collector's own sweep, under its database role,
leaves them out from Tuesday to Sunday; regular checks, the Monday sweep
and the promotion re-check keep finding any who were in Legend I after all.
The story saves what the collector would have saved, runs the real worker
against PostgreSQL and reads back the sweep's members and the Daily board.
See docs/testing.md.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta

import psycopg
from domain_test_support import domain_database, store_observation, text
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from reset_scenarios_postgres_support import (
    READ_AFTER,
    SEASON,
    Battle,
    Player,
    Story,
    _even,
    _ranked,
    day,
)

from clashlens import promotion_recheck
from clashlens.collector_db import CollectorDatabase

(STEADY, DROPOUT, EARLY, UNLISTED, CONFLICT, PENDING, UNDECIDED, LATE) = (
    "#2YY", "#8YY", "#9YY", "#PYY", "#LYY", "#QYY", "#GYY", "#RYY")
DROPOUTS = (DROPOUT, EARLY, UNLISTED, CONFLICT, PENDING, UNDECIDED, LATE)


@dataclass
class Electro(Player):
    """A player whose lower-league answers show Electro League 33, a tier
    the promotion list does not hold."""

    def profile(self, trophies: int, season: datetime | None) -> bytes:
        payload = json.loads(super().profile(trophies, season))
        if self.dropped:
            payload["leagueTier"] = {"id": 105000033, "name": "Electro League 33"}
        return json.dumps(payload).encode()


def _sweep(story: Story, collector: CollectorDatabase, boundary: datetime,
           trophies: int = 5200) -> set[str]:
    """The collector's Reset sweep at ``boundary``: it freezes its members,
    reads each one's profile, showing ``trophies`` in the current Season,
    and battle log 4 minutes after the Reset, then the worker runs. Only the
    story's players are tracked: the opponents its battle logs name are
    not. Returns the members."""
    with psycopg.connect(story.connection_info) as connection:
        connection.execute("UPDATE players SET active = false WHERE NOT normalized_tag = ANY(%s)",
                           (list(story.players),))
    sweep_id = collector.begin_reset(boundary)
    assert sweep_id is not None
    at = boundary + READ_AFTER
    story._at(at)
    with psycopg.connect(story.connection_info) as connection:
        members = {text(tag): player_id for tag, player_id in connection.execute(
            """
            SELECT player.normalized_tag, player.id FROM collector_reset_sweeps AS sweep
            CROSS JOIN unnest(sweep.member_ids) AS member (player_id)
            JOIN players AS player ON player.id = member.player_id
            WHERE sweep.id = %s
            """,
            (sweep_id,),
        ).fetchall()}
        for tag, player_id in members.items():
            player = story.players[tag]
            profile, log = (store_observation(
                story.connection_info, story.archive_server,
                occurrence_key=f"{tag}-{boundary.isoformat()}-{endpoint}", endpoint=endpoint,
                body=body, observed_at=at, normalized_tag=tag,
                existing_connection=connection, commit=False,
            )[0] for endpoint, body in (("profile", player.profile(trophies, SEASON)),
                                        ("battle_log", player.log(at))))
            connection.execute(
                """
                UPDATE collector_work
                SET status = 'complete', profile_status = 'observed',
                    battle_log_status = 'observed', profile_observation_id = %s,
                    battle_log_observation_id = %s, completed_at = %s
                WHERE sweep_id = %s AND player_id = %s AND kind = 'reset_baseline'
                """,
                (profile, log, at, sweep_id, player_id),
            )
    story.run_worker()
    return set(members)


def _settlement_checks(connection_info: str, boundary: datetime, tags: list[str]) -> set[str]:
    with psycopg.connect(connection_info) as connection:
        return {text(row[0]) for row in connection.execute(
            """
            SELECT work.normalized_tag FROM collector_work AS work
            JOIN collector_reset_sweeps AS sweep ON sweep.id = work.sweep_id
            WHERE sweep.boundary_at = %s AND work.kind = 'reset_settlement'
              AND work.normalized_tag = ANY(%s)
            """,
            (boundary, tags),
        ).fetchall()}


def _weeks(connection_info: str, week: datetime) -> dict[str, str]:
    with psycopg.connect(connection_info) as connection:
        return {text(tag): text(proof) for tag, proof in connection.execute(
            """
            SELECT player.normalized_tag, week.league || ':' || coalesce(week.proof_kind, '')
            FROM player_league_weeks AS week
            JOIN players AS player ON player.id = week.player_id
            WHERE week.week_start = %s
            """,
            (week,),
        ).fetchall()}


def test_known_dropouts_skip_the_midweek_sweep_and_come_back(
    database_url: str, archive_server, monkeypatch
) -> None:
    """Every player is in Legend I through Sunday 11 October 2026. On Monday
    the game shows the dropouts in Legend II naming Season 0, twice:
    DROPOUT at 06:10 and 07:10. EARLY's two answers came at 05:20 and 05:40,
    inside the display window, as a false Season 0 does; UNLISTED's show a
    tier the promotion list does not hold; CONFLICT is shown in Legend I
    naming Season 0 at 08:10; PENDING's 04:51 Tuesday answer is not processed
    yet at 05:00, UNDECIDED's not decided. Only DROPOUT and LATE skip
    Tuesday's sweep and its settlement checks. LATE was in Legend I all
    along: its 04:56 Legend attack is first read at 05:26, after the sweep,
    so its Monday joins Tuesday's board late, at its last Legend I reading
    as when swept (the sweep would have read the game's mistaken Legend II),
    and Wednesday's sweep reads it again. On Wednesday PENDING and UNDECIDED
    skip too. The promotion re-check still lists DROPOUT. LATE drops at the
    next Monday Reset, shown in Legend II naming Season 0 at 06:10 and
    07:10; that Monday's sweep, started late, still reads every tracked
    player, LATE included. Once DROPOUT shows Legend I at 08:10, Tuesday's
    sweep reads it."""
    sunday, monday, tuesday, wednesday = day(7), day(8), day(9), day(10)
    next_monday, next_tuesday = day(15), day(16)
    with domain_database(database_url) as connection_info:
        options = conninfo_to_dict(connection_info).get("options", "")
        collector = CollectorDatabase(make_conninfo(
            connection_info, options=f"{options} -c role=clashlens_collector"))
        players = {tag: (Electro if tag == UNLISTED else Player)(tag)
                   for tag in (STEADY, *DROPOUTS)}
        story = Story(connection_info, archive_server, monkeypatch, players)
        for player in players.values():
            player.battles = _even(sunday)
        players[STEADY].battles += _even(monday) + _even(tuesday)
        players[LATE].battles.append(Battle(tuesday - timedelta(minutes=4), 26, True))
        everyone = dict.fromkeys(players, (5200, SEASON))
        try:
            story.reset(sunday, everyone)
            story.reset(monday, everyone)
            for tag in DROPOUTS:
                players[tag].dropped = True
            for at in (5 * 60 + 20, 5 * 60 + 40):
                story.reads(monday + timedelta(minutes=at - 300), {EARLY: 5200})
            for at in (6 * 60 + 10, 7 * 60 + 10):
                story.reads(monday + timedelta(minutes=at - 300),
                            dict.fromkeys(set(DROPOUTS) - {EARLY}, 5200))
            players[CONFLICT].dropped = False
            story.read(CONFLICT, monday + timedelta(hours=3, minutes=10), 5200, None)
            story.run_worker()
            monday_weeks = _weeks(connection_info, monday)
            story.reads(tuesday - timedelta(minutes=10), {STEADY: 5200, LATE: 5200})
            story.run_worker()
            story.run_jobs(story.read(UNDECIDED, tuesday - timedelta(minutes=9), 5200, None))
            story.read(PENDING, tuesday - timedelta(minutes=9), 5200, None)
            swept = {tuesday: _sweep(story, collector, tuesday)}
            checks = _settlement_checks(connection_info, tuesday, list(players))
            first_board = _ranked(story.served_board(tuesday))
            players[LATE].dropped = False
            story.reads(tuesday + timedelta(minutes=25), {LATE: 5186})
            story.run_worker()
            story.wait(timedelta(hours=1))
            late_board = _ranked(story.served_board(tuesday))
            swept[wednesday] = _sweep(story, collector, wednesday)
            due = promotion_recheck.due_tags(
                collector, next_monday + promotion_recheck.START_DELAY, [])
            players[LATE].dropped = True
            for minutes in (70, 130):
                story.reads(next_monday + timedelta(minutes=minutes), {LATE: 5200})
            story.run_worker()
            swept[next_monday] = _sweep(story, collector, next_monday)
            players[DROPOUT].dropped = False
            story.reads(next_monday + timedelta(hours=3, minutes=10), {DROPOUT: 5000})
            story.run_worker()
            swept[next_tuesday] = _sweep(story, collector, next_tuesday)
            with psycopg.connect(connection_info) as connection:
                writes = connection.execute(
                    """
                    SELECT has_table_privilege('clashlens_collector', 'player_league_weeks', kind)
                    FROM unnest(ARRAY['INSERT', 'UPDATE', 'DELETE', 'TRUNCATE']) AS kind
                    """
                ).fetchall()
        finally:
            collector.close()

    below = "below_legend_i:unconfirmed_pair"
    assert monday_weeks == {
        STEADY: "legend_i:previous_week", CONFLICT: "unknown:unconfirmed_answer",
        **dict.fromkeys(set(DROPOUTS) - {CONFLICT}, below)}
    assert swept[tuesday] == {STEADY, EARLY, UNLISTED, CONFLICT, PENDING, UNDECIDED}
    assert checks == swept[tuesday]
    assert first_board == {STEADY: 5200}
    assert late_board == {STEADY: 5200, CONFLICT: 5200, LATE: 5200}
    assert swept[wednesday] == {STEADY, EARLY, UNLISTED, CONFLICT, LATE}
    assert DROPOUT in due
    assert {STEADY, DROPOUT, PENDING, UNDECIDED, LATE} <= swept[next_monday]
    assert DROPOUT in swept[next_tuesday]
    assert writes == [(False,)] * 4
