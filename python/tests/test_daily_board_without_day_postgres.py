"""End-to-end: a Daily board that names no saved Legend day is never served.

A player whose profile the collector gave up on at a Reset has no saved
result for the Legend day that Reset ends, yet the Reset still publishes a
board listing them. Reading the newest Daily board then failed: the API took
that board and turned its missing Season day into a number. The story saves
the readings the collector would have saved, runs the real worker until the
boards publish, and reads the Daily board the API serves.
"""

from __future__ import annotations

from datetime import timedelta

import psycopg
from domain_test_support import domain_database
from reset_scenarios_postgres_support import (
    PREVIOUS_SEASON,
    SEASON,
    _ranked,
    _story,
    attacks,
    day,
    defenses,
)

TAG = "#2PP"


def test_a_board_naming_no_saved_day_is_skipped_for_the_next_one_that_does(
    database_url: str, archive_server, monkeypatch
) -> None:
    """Read at 5,300 on the last Season's last day, the player gets no answer
    again until after the Day 2 Reset, so Day 1 has no saved result then.
    Read at 5,000 before their first battle of Day 2, they win 2 attacks of
    40 and lose 2 defenses of 30, ending at 5,000 + 80 - 60 = 5,020, read at
    the Day 3 Reset."""
    day_2, day_3 = day(2), day(3)
    first_battle = day_2 + timedelta(hours=3)
    with domain_database(database_url) as connection_info:
        story = _story(connection_info, archive_server, monkeypatch, TAG)
        story.players[TAG].battles = (
            attacks(first_battle, 40, 40) + defenses(first_battle, 30, 30)
        )

        story.read(TAG, day(28, PREVIOUS_SEASON) + timedelta(hours=12), 5300, PREVIOUS_SEASON)
        story.reset(day_2, {TAG: (None, None)})
        story.wait(timedelta(hours=1))
        with psycopg.connect(connection_info) as connection:
            published_at_day_2 = connection.execute(
                """
                SELECT count(*) FROM leaderboard_snapshots
                WHERE boundary_at = %s AND snapshot_kind = 'frozen'
                  AND state = 'published'
                """,
                (day_2,),
            ).fetchone()[0]
        newest_then = story.served_board()
        day_1_then = story.served_board(day_2)

        story.reads(day_2 + timedelta(hours=2), {TAG: 5000})
        story.reads(day_3 - timedelta(minutes=10), {TAG: 5020})
        story.reset(day_3, {TAG: (5020, SEASON)})
        story.reads(day_3 + timedelta(minutes=20), {TAG: 5020})
        story.wait(timedelta(hours=1))
        served = story.served_board()
        unfinished = story.unfinished_jobs()

    assert published_at_day_2 == 1
    assert newest_then is None
    assert day_1_then is None
    assert unfinished == []
    assert _ranked(served) == {TAG: 5020}
    assert served["boundary_at"] == day_3.isoformat()
    assert served["season_day_number"] == 2
