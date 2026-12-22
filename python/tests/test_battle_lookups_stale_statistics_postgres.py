"""Day calculations, Daily boards, the reconcile pass and live battle logs
find saved battles by player, or by battle, however old the database's
statistics about saved battles are.

At the 20 December 2026 Reset production's statistics about saved battles
were 3 days old and knew no Legend day after 16 December. PostgreSQL then
expected one battle in each newer day and read every battle of 2 to 3 days to
find one player's: one load read 206,509 pages in 209 ms, each ended-day
calculation took 1.65 s instead of 0.93 s, and the first Daily board left out
1,835 players. The same day the live recalculation of a battle log read all
94,182 battles of its day to return one player's 16, and finding the players
of 3 changed battles read all 94,195. Here the statistics know battles up to
the Season's day 4, so days 5 to 7 are as new to them as 18 to 20 December
were, and they hold the battles of players no lookup asks for, as each day
holds the rest of the League's.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
from domain_test_support import (
    BATTLE_FIXTURE,
    _processor,
    _seed_battle_anchor,
    decide_leagues,
    domain_database,
    store_observation,
)
from reconcile_pass_postgres_support import _open, _run_pass
from reset_scenarios_postgres_support import (
    SEASON,
    _even,
    _ranked,
    _story,
    _tag,
    attacks,
    day,
)

from clashlens import (
    analytics,
    battle_ingestion,
    ranked_day_inputs,
    reconcile_pass,
    reconciliation_db,
)
from clashlens.domain import MAX_DAILY_DEFENSES, ranked_day_for

PLAYERS, OTHER_BATTLES = 40, 1000
OLDER_DAYS = [datetime(2026, 7, 1, 5, tzinfo=UTC) - timedelta(days=n) for n in range(1, 61)]
"""60 Legend days long before the tests' Season, for battles the statistics know."""
LOOKUPS = ("load_contributions", "load_unshown_reports", "load_first_reports")
OWN_BATTLES = 3 * 2 * MAX_DAILY_DEFENSES
"""A lookup spans at most 3 Legend days, each with at most 8 attacks and 8
defenses of the player's."""
ATTACKERS, DEFENDER = ("#2PP", "#2PY", "#2PL"), "#8PP"
"""The battle log fixture's first row is an attack on DEFENDER."""
OTHERS = 10**12
"""Player ids above every saved player's, for battles no lookup asks for."""
WATCHED = {
    battle_ingestion._PERSPECTIVE_PLAYERS: "changed battles' players",
    reconciliation_db._LIVE_PROJECTION: "live day",
    reconcile_pass._RECOUNT: "recount",
    reconcile_pass._COPIES: "copies",
    analytics._LATEST_CHANGE_SQL: "latest change",
}


def test_day_calculations_boards_and_pass_look_up_battles_by_player_under_stale_statistics(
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
        _other_players_battles(connection_info, [friday, saturday, sunday])
        plans = _explain_lookups(monkeypatch, _player_ids(connection_info, tags))
        watched = _explain_watched(monkeypatch)
        story.reset(saturday, dict.fromkeys(tags, (5300, SEASON)))
        story.reset(sunday, dict.fromkeys(tags, (5380, SEASON)))
        _run_pass(story, monkeypatch, sunday + timedelta(hours=18))
        unfinished = story.unfinished_jobs()
        days = {tag: story.saved_day(tag, saturday) for tag in tags}
        board = story.served_board(sunday)
        recount_findings = {found for found in _open(connection_info) if found[0] == "recount"}
    assert unfinished == []
    assert {tag: (saved["state"], saved["start"], saved["end"], saved["attacks"],
                  saved["defenses"]) for tag, saved in days.items()} == dict.fromkeys(
        tags, ("Complete", 5300, 5380, 8, 8))
    assert _ranked(board) == dict.fromkeys(tags, 5380)
    # The pass counted each player's saved battles of each day as their saved day.
    assert recount_findings == set()
    assert {name: bool(plans[name]) for name in LOOKUPS} == dict.fromkeys(LOOKUPS, True)
    read = {name: max(_battles_read(plan) for plan in plans[name]) for name in LOOKUPS}
    assert all(count <= OWN_BATTLES for count in read.values()), read
    assert {"recount", "copies", "latest change"} <= watched.keys(), watched.keys()
    assert _over_bound(watched) == {}


def test_live_battle_logs_look_up_battles_by_player_under_stale_statistics(
    database_url: str, archive_server, monkeypatch, fixed_clock
) -> None:
    """The defender's log of the live day disagrees with each of 3 attackers',
    which queues a live recalculation of all 4 players' days: each player's
    battles are found by player, and the battles' players by the battles,
    as at production's 20 December 2026 lookup of 3 changed battles."""
    with domain_database(database_url, clock=fixed_clock) as connection_info:
        today = ranked_day_for(fixed_clock.now()).start
        _seed_battle_anchor(connection_info, today)
        _other_players_battles(connection_info, OLDER_DAYS)
        with psycopg.connect(connection_info, autocommit=True) as connection:
            _analyze_and_keep(connection)
        _other_players_battles(connection_info, [today])
        observed_at = today + timedelta(hours=2)
        attack = json.loads(BATTLE_FIXTURE.read_bytes())["items"][0]
        attacks = {tag: dict(attack, battleTimestamp=(
            today + timedelta(hours=1, minutes=10 * n)).strftime("%Y%m%dT%H%M%S.000Z"))
            for n, tag in enumerate(ATTACKERS)}
        defenses = [dict(row, attack=False, armyShareCode="disagreed-share-code",
                         opponentPlayerTag=tag, opponentName="Synthetic Attacker")
                    for tag, row in attacks.items()]
        watched = _explain_watched(monkeypatch)
        database, processor = _processor(connection_info, archive_server)
        try:
            for tag, row in attacks.items():
                assert processor.process_job(_log_job(
                    connection_info, archive_server, tag, [row], observed_at),
                    owner=tag) is not None
            decide_leagues(database, observed_at)
            for job, _player in _pending_live(connection_info):
                assert processor.process_job(job, owner="attackers-live").outcome == "processed"
            assert processor.process_job(_log_job(
                connection_info, archive_server, DEFENDER, defenses,
                observed_at + timedelta(minutes=3)), owner=DEFENDER) is not None
        finally:
            database.close()
        live = {player for _job, player in _pending_live(connection_info)}
        players = _player_ids(connection_info, [*ATTACKERS, DEFENDER])
    assert live == players
    assert {"changed battles' players", "live day"} <= watched.keys(), watched.keys()
    assert _over_bound(watched) == {}


def _stale_statistics(connection_info: str) -> None:
    """Statistics that know only the saved battles so far, as production's
    knew days up to 3 days before a Reset: the story's battles of day 4,
    copied onto OLDER_DAYS, so the table holds enough battles that
    PostgreSQL looks them up through an index, and other players' battles
    on those days, so the statistics know a thousand players, as
    production's knew over 20,000. Knowing only the story's few dozen
    players, PostgreSQL found a day's attacks by searching the defenders'
    index once for each defender it knew, reading the whole day, a path
    that 20,000 known defenders would make far too costly to choose."""
    with psycopg.connect(connection_info, autocommit=True) as connection:
        connection.execute("SET session_replication_role = replica")
        connection.execute(
            """
            INSERT INTO legend_battles (ranked_day_start, attacker_player_id, defender_player_id)
            SELECT older.day, battle.attacker_player_id, battle.defender_player_id
            FROM legend_battles AS battle, unnest(%s::timestamptz[]) AS older(day)
            WHERE battle.ranked_day_start = %s
            """,
            (OLDER_DAYS, day(4)),
        )
        _other_players_battles(connection_info, OLDER_DAYS)
        _analyze_and_keep(connection)


def _analyze_and_keep(connection: Any) -> None:
    """Statistics of the battles saved so far, never refreshed by PostgreSQL
    itself for the rest of the test, as production's went days between
    refreshes: the battles a test saves next pass PostgreSQL's default
    trigger of 10% of the table, which could otherwise refresh them mid-test.
    Turning refreshes off waits for, or cancels, one already running, so
    this ANALYZE is the last."""
    connection.execute("ALTER TABLE legend_battles SET (autovacuum_enabled = off)")
    connection.execute("ANALYZE legend_battles")


def _other_players_battles(connection_info: str, days: list[datetime]) -> None:
    """OTHER_BATTLES battles on each of ``days`` between players no lookup
    asks for, saved bare: only a lookup reading whole days meets them."""
    with psycopg.connect(connection_info, autocommit=True) as connection:
        connection.execute("SET session_replication_role = replica")
        connection.execute(
            """
            INSERT INTO legend_battles (ranked_day_start, attacker_player_id, defender_player_id)
            SELECT day, %(others)s + n, %(others)s + n + 1
            FROM unnest(%(days)s::timestamptz[]) AS day, generate_series(1, %(count)s) AS n
            """,
            {"others": OTHERS, "days": days, "count": OTHER_BATTLES},
        )


def _log_job(connection_info: str, archive_server, tag: str, rows: list[dict],
             observed_at: datetime) -> int:
    return store_observation(
        connection_info, archive_server, occurrence_key=f"{tag}-{observed_at.isoformat()}",
        endpoint="battle_log", body=json.dumps({"items": rows}).encode(),
        observed_at=observed_at, normalized_tag=tag)[1]


def _pending_live(connection_info: str) -> list[tuple[int, int]]:
    """Each waiting live recalculation: its job and player."""
    with psycopg.connect(connection_info) as connection:
        return [(int(job), int(player)) for job, player in connection.execute(
            """
            SELECT id, (input_json ->> 'player_id')::bigint FROM python_processing_jobs
            WHERE work_type = 'reconcile_ranked_day' AND status = 'pending'
              AND input_json ->> 'trigger' = 'live_battle_projection'
            ORDER BY id
            """).fetchall()]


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


def _explain_watched(monkeypatch) -> dict[str, list[tuple[int, int]]]:
    """From now on, for each run of a WATCHED query, by its name: the saved
    battles its executed plan read, and the most it may read, which is what
    the asked players can have on the days it spans, or the asked battles."""
    runs: dict[str, list[tuple[int, int]]] = {}
    execute = psycopg.Connection.execute

    def explained(connection, query, params=None, **kwargs):
        name = WATCHED.get(query) if isinstance(query, str) else None
        if name is not None:
            plan = execute(connection, f"EXPLAIN (ANALYZE, FORMAT JSON) {query}",
                           params).fetchone()[0][0]["Plan"]
            runs.setdefault(name, []).append(
                (_battles_read(plan), _bound(connection, name, params)))
        return execute(connection, query, params, **kwargs)

    monkeypatch.setattr(psycopg.Connection, "execute", explained)
    return runs


def _bound(connection: Any, name: str, params: Any) -> int:
    """The asked battles, or the saved battles of the asked players on the
    days the query spans, once for each side they are asked on: the story's
    opponents are asked too, and fight more than a Legend day allows."""
    if name == "changed battles' players":
        return len(params[0])
    if name == "live day":
        return 2 * MAX_DAILY_DEFENSES
    players = params.get("players", params.get("player_ids"))
    asked_day = params.get("day", params.get("day_start"))
    days = [asked_day + timedelta(days=n) for n in ((-1, 0, 1) if name == "recount" else (0,))]
    return connection.execute(
        """
        SELECT count(*) FILTER (WHERE attacker_player_id = ANY(%(players)s::bigint[]))
             + count(*) FILTER (WHERE defender_player_id = ANY(%(players)s::bigint[]))
        FROM legend_battles WHERE ranked_day_start = ANY(%(days)s::timestamptz[])
        """, {"players": players, "days": days}).fetchone()[0]


def _over_bound(runs: dict[str, list[tuple[int, int]]]) -> dict[str, list[tuple[int, int]]]:
    """Each run that read more battles than it may, by query."""
    over = {name: [run for run in each if run[0] > run[1]] for name, each in runs.items()}
    return {name: each for name, each in over.items() if each}


def _battles_read(plan: dict) -> int:
    """Saved battles the plan read, whether it kept them or filtered them out."""
    def nodes(node: dict) -> list[dict]:
        return [node, *(each for child in node.get("Plans", []) for each in nodes(child))]

    return sum(
        int((node["Actual Rows"] + node.get("Rows Removed by Filter", 0)
             + node.get("Rows Removed by Index Recheck", 0)) * node["Actual Loops"])
        for node in nodes(plan) if node.get("Relation Name") == "legend_battles"
    )
