"""A day's calculation finds the player's battles by player, however old the
database's statistics about saved battles are.

At the 20 December 2026 Reset production's statistics about saved battles
were 3 days old and knew no Legend day after 16 December. PostgreSQL then
expected one battle in each newer day and read every battle of 2 to 3 days to
find one player's: one load read 206,509 pages in 209 ms, each ended-day
calculation took 1.65 s instead of 0.93 s, and the first Daily board left out
1,835 players. Here the statistics know battles up to the Season's day 4,
so days 5 to 7 are as new to them as 18 to 20 December were.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import psycopg
from domain_test_support import domain_database
from reset_scenarios_postgres_support import (
    SEASON,
    _even,
    _ranked,
    _story,
    _tag,
    attacks,
    day,
)

from clashlens import ranked_day_inputs
from clashlens.domain import MAX_DAILY_DEFENSES

PLAYERS, OLDER_DAYS = 40, 60
LOOKUPS = ("load_contributions", "load_unshown_reports", "load_first_reports")
OWN_BATTLES = 3 * 2 * MAX_DAILY_DEFENSES
"""A lookup spans at most 3 Legend days, each with at most 8 attacks and 8
defenses of the player's."""


def test_day_calculations_look_up_battles_by_player_under_stale_statistics(
    database_url: str, archive_server, monkeypatch
) -> None:
    friday, saturday, sunday = day(5), day(6), day(7)
    tags = [f"#P{_tag(n)[1:]}" for n in range(1, PLAYERS + 1)]
    with domain_database(database_url) as connection_info:
        story = _story(connection_info, archive_server, monkeypatch, *tags)
        for tag in tags:
            story.players[tag].battles = (
                _even(day(4)) + _even(friday) + _even(saturday)
                + attacks(saturday + timedelta(hours=6), 40, 40))
        story.reset(day(4), dict.fromkeys(tags, (5300, SEASON)))
        story.reset(friday, dict.fromkeys(tags, (5300, SEASON)))
        _stale_statistics(connection_info)
        plans = _explain_lookups(monkeypatch, _player_ids(connection_info, tags))
        story.reset(saturday, dict.fromkeys(tags, (5300, SEASON)))
        story.reset(sunday, dict.fromkeys(tags, (5380, SEASON)))
        unfinished = story.unfinished_jobs()
        days = {tag: story.saved_day(tag, saturday) for tag in tags}
        board = story.served_board(sunday)
    assert unfinished == []
    assert {tag: (saved["state"], saved["start"], saved["end"], saved["attacks"],
                  saved["defenses"]) for tag, saved in days.items()} == dict.fromkeys(
        tags, ("complete", 5300, 5380, 8, 8))
    assert _ranked(board) == dict.fromkeys(tags, 5380)
    assert {name: bool(plans[name]) for name in LOOKUPS} == dict.fromkeys(LOOKUPS, True)
    read = {name: max(_battles_read(plan) for plan in plans[name]) for name in LOOKUPS}
    assert all(count <= OWN_BATTLES for count in read.values()), read


def _stale_statistics(connection_info: str) -> None:
    """Statistics that know only the saved battles so far, as production's
    knew days up to 3 days before a Reset: the story's battles of day 4,
    copied onto OLDER_DAYS Legend days before July 2026, long before its
    Season, so the table holds enough battles that PostgreSQL looks them up
    through an index."""
    with psycopg.connect(connection_info, autocommit=True) as connection:
        connection.execute("SET session_replication_role = replica")
        connection.execute(
            """
            INSERT INTO legend_battles (ranked_day_start, attacker_player_id, defender_player_id)
            SELECT timestamptz '2026-07-01 05:00+00' - n * interval '1 day',
                   battle.attacker_player_id, battle.defender_player_id
            FROM legend_battles AS battle, generate_series(1, %s) AS n
            WHERE battle.ranked_day_start = %s
            """,
            (OLDER_DAYS, day(4)),
        )
        connection.execute("ANALYZE legend_battles")


def _player_ids(connection_info: str, tags: list[str]) -> set[int]:
    with psycopg.connect(connection_info) as connection:
        return {row[0] for row in connection.execute(
            "SELECT id FROM players WHERE normalized_tag = ANY(%s)", (tags,)).fetchall()}


def _explain_lookups(monkeypatch, players: set[int]) -> dict[str, list[dict]]:
    """From now on, the executed plan of each battle lookup for one of
    ``players``, by lookup: the story's opponents are no such player, and
    defend more than a Legend day allows."""
    plans: dict[str, list[dict]] = {name: [] for name in LOOKUPS}

    class Explaining:
        def __init__(self, connection: Any, name: str) -> None:
            self.connection, self.name = connection, name

        def execute(self, query: str, params: Any = None) -> Any:
            plans[self.name].append(self.connection.execute(
                f"EXPLAIN (ANALYZE, FORMAT JSON) {query}", params).fetchone()[0][0]["Plan"])
            return self.connection.execute(query, params)

    def explained(name: str, lookup: Any) -> Any:
        return lambda connection, player_id, *args: lookup(
            Explaining(connection, name) if player_id in players else connection,
            player_id, *args)

    for name in LOOKUPS:
        monkeypatch.setattr(ranked_day_inputs, name,
                            explained(name, getattr(ranked_day_inputs, name)))
    return plans


def _battles_read(plan: dict) -> int:
    """Saved battles the plan read, whether it kept them or filtered them out."""
    def nodes(node: dict) -> list[dict]:
        return [node, *(each for child in node.get("Plans", []) for each in nodes(child))]

    return sum(
        int((node["Actual Rows"] + node.get("Rows Removed by Filter", 0)
             + node.get("Rows Removed by Index Recheck", 0)) * node["Actual Loops"])
        for node in nodes(plan) if node.get("Relation Name") == "legend_battles"
    )
