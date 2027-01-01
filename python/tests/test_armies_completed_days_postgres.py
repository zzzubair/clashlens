"""End-to-end: the Armies view reads only the Legend days the worker has counted.

The worker counts no armies from 04:30 to 07:00 UTC. After each Reset the
view added up the day that had just ended from its attacks, about 90,000 on
25 October 2026, and every player group timed out until about 07:00. It now
leaves that day out until its counts are saved.
"""

from __future__ import annotations

from datetime import timedelta

import psycopg
from domain_test_support import domain_database
from reset_scenarios_postgres_support import (
    SEASON,
    THROWER,
    _story,
    attacks,
    day,
    defenses,
)

PLAYERS = ("#2PP", "#8PP", "#9PP")


def test_armies_leave_out_a_finished_day_until_it_is_counted(
    database_url: str, archive_server, monkeypatch
) -> None:
    """Three players attack 8 times a day with Thrower, 40 trophies each, and
    defend 8 times for 30: each day ends 80 up with no automatic loss. Day 9
    is counted at noon on Day 10. Day 10 ends at the Day 11 Reset and its
    board publishes, but the worker's army counts wait out the quiet window:
    at 06:00 the view serves Day 9 alone, from saved counts, and at 07:00,
    once Day 10 is counted, Days 9 and 10."""
    first, second, third = day(9), day(10), day(11)
    with domain_database(database_url) as connection_info:
        story = _story(connection_info, archive_server, monkeypatch, *PLAYERS)
        for player in story.players.values():
            player.battles = [
                battle
                for start in (first, second)
                for battle in (attacks(start + timedelta(hours=8), *[40] * 8, army=THROWER)
                               + defenses(start, *[30] * 8))
            ]
        story.reset(day(8), dict.fromkeys(PLAYERS, (5300, SEASON)))
        story.reset(first, dict.fromkeys(PLAYERS, (5300, SEASON)))
        story.reset(second, dict.fromkeys(PLAYERS, (5380, SEASON)))
        story.wait(timedelta(hours=1))
        story.count_armies(second + timedelta(hours=7))
        story.reset(third, dict.fromkeys(PLAYERS, (5460, SEASON)))
        story.wait(timedelta(hours=1))
        # Inside the quiet window only the rank band totals are counted.
        story.count_armies(third + timedelta(minutes=30))
        before = story.served_army_types(third + timedelta(hours=1))
        story.count_armies(third + timedelta(hours=2))
        after = story.served_army_types(third + timedelta(hours=2))
        unfinished = story.unfinished_jobs()

    assert unfinished == []
    for view, days in ((before, [9]), (after, [9, 10])):
        assert view is not None
        assert view["collection_coverage"]["covered_days"][-1] == days[-1]
        assert [day for day in view["collection_coverage"]["covered_days"]
                if day >= 9] == days
        assert [(row["label"], row["usage_count"]) for row in view["rows"]] == [
            ("Thrower", 24 * len(days)),
        ]


def test_armies_look_up_only_the_chosen_players_when_statistics_are_older_than_the_days(
    database_url: str, archive_server, monkeypatch
) -> None:
    """On 1 January 2027 the newest four Legend days were newer than
    PostgreSQL's statistics, which then expected one saved count in them, not
    137,000, and looked every one up on the boards: the first visits timed out
    at 5 s. Here 2,000 other players have counts on both days and no place on
    the boards, and the statistics are from before either day. The view's
    numbers are the chosen players' alone, its first read looks up at most the
    chosen players, and after another day is counted it reads that day too."""
    first, second, third = day(9), day(10), day(11)
    others = """
        INSERT INTO army_package_day_counts (
            ranked_day_start, population_player_id, exact_army_id, attacks,
            one_star, two_star, three_star, destruction, trophies)
        SELECT %s::timestamptz - n * interval '1 day', 1000000 + player, 0, 8, 0, 0, 8, 800, 320
        FROM generate_series(%s::integer, %s) AS n, generate_series(1, 2000) AS player
    """
    lookups: list[int] = []
    execute = psycopg.Connection.execute

    def measured(connection, query, params=None, **kwargs):
        if "label.type_id" in str(query):
            plan = execute(
                connection, f"EXPLAIN (ANALYZE, TIMING OFF, FORMAT JSON) {query}", params
            ).fetchone()[0][0]["Plan"]
            lookups.append(most_loops(plan))
        return execute(connection, query, params, **kwargs)

    def most_loops(plan) -> int:
        return max(plan["Actual Loops"], *map(most_loops, plan.get("Plans", [])), 0)

    with domain_database(database_url) as connection_info:
        story = _story(connection_info, archive_server, monkeypatch, *PLAYERS)
        for player in story.players.values():
            player.battles = [
                battle
                for start in (first, second)
                for battle in (attacks(start + timedelta(hours=8), *[40] * 8, army=THROWER)
                               + defenses(start, *[30] * 8))
            ]
        story.reset(day(8), dict.fromkeys(PLAYERS, (5300, SEASON)))
        story.reset(first, dict.fromkeys(PLAYERS, (5300, SEASON)))
        with psycopg.connect(connection_info, autocommit=True) as connection:
            connection.execute("ALTER TABLE army_package_day_counts SET (autovacuum_enabled = off)")
            connection.execute(others, (first, 30, 39))
            connection.execute("ANALYZE army_package_day_counts")
        story.reset(second, dict.fromkeys(PLAYERS, (5380, SEASON)))
        story.wait(timedelta(hours=1))
        story.count_armies(second + timedelta(hours=7))
        with psycopg.connect(connection_info) as connection:
            connection.execute(others, (first, 0, 0))
        with monkeypatch.context() as patch:
            patch.setattr(psycopg.Connection, "execute", measured)
            before = story.served_army_types(second + timedelta(hours=8))
        story.reset(third, dict.fromkeys(PLAYERS, (5460, SEASON)))
        story.wait(timedelta(hours=1))
        story.count_armies(third + timedelta(hours=7))
        with psycopg.connect(connection_info) as connection:
            connection.execute(others, (second, 0, 0))
        with monkeypatch.context() as patch:
            patch.setattr(psycopg.Connection, "execute", measured)
            after = story.served_army_types(third + timedelta(hours=8))

    for view, days in ((before, [9]), (after, [9, 10])):
        assert view is not None
        assert view["collection_coverage"]["covered_days"][-len(days):] == days
        assert [(row["label"], row["usage_count"]) for row in view["rows"]] == [
            ("Thrower", 24 * len(days)),
        ]
    assert len(lookups) == 2
    for view, most in zip((before, after), lookups, strict=True):
        assert most <= len(view["collection_coverage"]["covered_days"]) * len(PLAYERS)
