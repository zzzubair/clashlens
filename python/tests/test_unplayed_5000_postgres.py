"""A Legend I player at 5,000 who has not played a Legend battle this Season
is tracked and ranked at 5,000, whatever Season their profile names.

On 11 October 2026, 1,374 tracked players' Reset profiles said Legend I,
5,000 trophies and Season ID 0, and none had a Legend battle; each was
rejected and left off both boards. These tests run saved profile and battle
log responses through the worker's Reset checks, Legend day results and the
frozen Daily board, then read the live board.
"""

from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import psycopg
from domain_test_support import (
    decide_leagues,
    domain_database,
    record_seasons_to,
    repair_season,
    seed_battles,
    store_observation,
)
from first_battle_log_postgres_support import (
    DAY_1,
    DAY_2,
    LOSS,
    WIN,
    _log,
    _new_season_profile,
)
from frozen_board_locator_postgres_support import _rows_read
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from reconciliation_postgres_support import _processor, _profile
from snapshot_publication_postgres_support import _process_snapshot_and_analytics

from clashlens import (
    api_player_lookup,
    boundary_manifest,
    domain_repair,
    live_board,
    reset_baselines,
)
from clashlens.api_db import ApiDatabase
from clashlens.api_leaderboard import _read_live_board
from clashlens.api_players import read_player_page
from clashlens.db import Database
from clashlens.domain import ranked_day_for

UNPLAYED, STARTER, ORDINARY = "#2PP", "#8QQ", "#9YY"
DAY_0 = DAY_1 - timedelta(days=1)  # The previous Season's last day.
DAY_3, DAY_4 = DAY_1 + timedelta(days=2), DAY_1 + timedelta(days=3)
# Reset sweeps read profiles from 05:03:40.
READ_AFTER = timedelta(minutes=4)


def _season_zero(tag: str) -> bytes:
    payload = json.loads(_new_season_profile(5000, tag))
    payload["currentLeagueSeasonId"] = 0
    return json.dumps(payload).encode()


def _sweep(connection_info, archive_server, boundary, readings) -> list[int]:
    """Save one Reset sweep: each tag's profile and battle log at the Reset."""
    jobs, ids = [], {}
    for tag, (profile, log) in readings.items():
        for endpoint, body in (("profile", profile), ("battle_log", log)):
            ids[tag, endpoint], job = store_observation(
                connection_info, archive_server,
                occurrence_key=f"{tag}-{boundary.isoformat()}-{endpoint}",
                endpoint=endpoint, body=body, observed_at=boundary + READ_AFTER,
                normalized_tag=tag,
            )
            jobs.append(job)
    with psycopg.connect(connection_info) as connection:
        players = [
            connection.execute(
                "SELECT id FROM players WHERE normalized_tag = %s", (tag,)
            ).fetchone()[0]
            for tag in readings
        ]
        sweep = connection.execute(
            """
            INSERT INTO collector_reset_sweeps (boundary_at, member_ids, membership_captured_at)
            VALUES (%s, %s, %s) RETURNING id
            """,
            (boundary, players, boundary),
        ).fetchone()[0]
        for tag, player in zip(readings, players, strict=True):
            connection.execute(
                """
                INSERT INTO collector_work (
                    kind, lane, scope, player_id, normalized_tag, sweep_id, due_at,
                    coalescing_key, status, profile_status, battle_log_status,
                    profile_observation_id, battle_log_observation_id, completed_at
                ) VALUES ('reset_baseline', 'reset', 'player', %s, %s, %s, %s,
                          %s, 'complete', 'observed', 'observed', %s, %s, %s)
                """,
                (player, tag, sweep, boundary, f"reset-{tag}-{boundary}",
                 ids[tag, "profile"], ids[tag, "battle_log"], boundary),
            )
    return jobs


def _run(connection_info, archive_server, jobs) -> None:
    """Process the saved responses, let the weekly league record decide, as
    it does within seconds of the newest, then every queued day and board."""
    database, processor = _processor(connection_info, archive_server)
    try:
        for job in jobs:
            assert processor.process_job(job, owner=f"job-{job}") is not None
        with database.pool.connection() as connection:
            newest = connection.execute(
                "SELECT max(response_completed_at) FROM collector_observations").fetchone()[0]
        if newest is not None:
            decide_leagues(database, newest + timedelta(seconds=1))
        while True:
            with database.pool.connection() as connection:
                pending = connection.execute(
                    """
                    SELECT id, work_type FROM python_processing_jobs
                    WHERE status = 'pending'
                      AND work_type IN ('reconcile_ranked_day', 'build_snapshot')
                    ORDER BY work_type = 'build_snapshot', id LIMIT 1
                    """
                ).fetchone()
            if pending is None:
                return
            if pending[1] == "build_snapshot":
                _process_snapshot_and_analytics(
                    connection_info, database, processor, int(pending[0]),
                    owner_prefix=f"board-{pending[0]}",
                )
            else:
                processor.process_job(int(pending[0]), owner="day")
    finally:
        database.close()


def _live(connection, now):
    """The Live board after the worker saves who it ranks at 5,000."""
    live_board.save_live_unplayed(connection, now)
    return _read_live_board(connection, now)


def _days(connection) -> dict:
    return {
        (row[0], row[1]): row[2:]
        for row in connection.execute(
            """
            SELECT DISTINCT ON (player.normalized_tag, day.ranked_day_start)
                   player.normalized_tag, day.ranked_day_start, day.attack_count,
                   day.defense_count, day.start_trophies, day.next_start_trophies,
                   day.automatic_defense_loss
            FROM ranked_day_versions AS day
            JOIN players AS player ON player.id = day.player_id
            ORDER BY player.normalized_tag, day.ranked_day_start, day.version DESC
            """
        )
    }


def _boards(connection) -> dict:
    boards: dict = {}
    for boundary, tag, trophies in connection.execute(
        """
        SELECT snapshot.boundary_at, player.normalized_tag, entry.trophies
        FROM (
            SELECT DISTINCT ON (boundary_at) id, boundary_at
            FROM leaderboard_snapshots WHERE snapshot_kind = 'frozen'
            ORDER BY boundary_at, version DESC, id DESC
        ) AS snapshot
        JOIN leaderboard_snapshot_entries AS entry ON entry.snapshot_id = snapshot.id
        JOIN players AS player ON player.id = entry.player_id
        ORDER BY snapshot.boundary_at, entry.position
        """
    ):
        boards.setdefault(boundary, []).append((tag, trophies))
    return boards


def test_unplayed_players_rank_at_5000_until_their_first_battle(
    database_url: str, archive_server
) -> None:
    # The starter signs up and wins one attack at 10:00 on Day 2; the
    # ordinary player attacks and defends once on Day 1, at 5,000 on Day 0.
    starter_battle = (DAY_2 + timedelta(hours=5), True)
    ordinary_battles = (
        (DAY_1 + timedelta(hours=2), True), (DAY_1 + timedelta(hours=3), False),
    )
    ordinary_end = 5000 + WIN - LOSS
    resets = {
        DAY_0: {
            UNPLAYED: (_season_zero(UNPLAYED), _log()),
            STARTER: (_season_zero(STARTER), _log()),
            ORDINARY: (_profile(5000, ORDINARY), _log()),
        },
        DAY_1: {
            UNPLAYED: (_season_zero(UNPLAYED), _log()),
            STARTER: (_season_zero(STARTER), _log()),
            ORDINARY: (_new_season_profile(5000, ORDINARY), _log()),
        },
        DAY_2: {
            UNPLAYED: (_season_zero(UNPLAYED), _log()),
            STARTER: (_season_zero(STARTER), _log()),
            ORDINARY: (_new_season_profile(ordinary_end, ORDINARY), _log(*ordinary_battles)),
        },
        DAY_3: {
            UNPLAYED: (_season_zero(UNPLAYED), _log()),
            STARTER: (_new_season_profile(5000 + WIN, STARTER), _log(starter_battle)),
            ORDINARY: (_new_season_profile(ordinary_end, ORDINARY), _log(*ordinary_battles)),
        },
        DAY_4: {
            UNPLAYED: (_season_zero(UNPLAYED), _log()),
            STARTER: (_new_season_profile(5000 + WIN, STARTER), _log(starter_battle)),
            ORDINARY: (_new_season_profile(ordinary_end, ORDINARY), _log(*ordinary_battles)),
        },
    }
    with domain_database(database_url) as connection_info:
        for boundary, readings in resets.items():
            jobs = _sweep(connection_info, archive_server, boundary, readings)
            if boundary == DAY_3:
                # The starter signed up at 05:19 on Day 2, before its battle.
                jobs.append(store_observation(
                    connection_info, archive_server, occurrence_key="sign-up",
                    endpoint="profile", body=_new_season_profile(5000, STARTER),
                    observed_at=DAY_2 + timedelta(minutes=19), normalized_tag=STARTER,
                )[1])
            _run(connection_info, archive_server, jobs)
        with psycopg.connect(connection_info) as connection:
            days, boards = _days(connection), _boards(connection)
            rejected = connection.execute(
                """
                SELECT player.normalized_tag, evidence.boundary_at, evidence.failure_reasons
                FROM reset_baseline_evidence AS evidence
                JOIN players AS player ON player.id = evidence.player_id
                WHERE failure_reasons ? 'profile_invalid'
                """
            ).fetchall()
            live = _live(connection, DAY_4 + timedelta(hours=1))
        api = ApiDatabase(connection_info)
        try:
            with api.pool.connection() as page_connection:
                pages = {
                    tag: read_player_page(
                        page_connection, tag, now=DAY_4 + timedelta(hours=1), freshness_seconds=900
                    )
                    for tag in (UNPLAYED, STARTER)
                }
        finally:
            api.close()

    # No Reset reading was rejected.
    assert rejected == []
    # (a) Never played: every Legend day of the Season is 0 attacks and 0
    # defenses from 5,000 to 5,000, and no automatic defense loss applies.
    for day in (DAY_1, DAY_2, DAY_3):
        assert days[UNPLAYED, day] == (0, 0, 5000, 5000, None)
    # (b) Started on Day 2: Day 1 is the same; from Day 2 the day is the
    # ordinary calculation from 5,000.
    assert days[STARTER, DAY_1] == (0, 0, 5000, 5000, None)
    assert days[STARTER, DAY_2] == (1, 0, 5000, 5000 + WIN, None)
    assert days[STARTER, DAY_3] == (0, 0, 5000 + WIN, 5000 + WIN, None)
    # (c) The ordinary player's days are their own battles.
    assert days[ORDINARY, DAY_1] == (1, 1, 5000, ordinary_end, 0)
    assert days[ORDINARY, DAY_2][2:4] == (ordinary_end, ordinary_end)
    # Each Daily board ranks the unplayed at 5,000, the starter from its
    # battles on, and the ordinary player at their own total.
    # Neither 5,000 player has attacked, so the tag hash orders them.
    assert boards[DAY_2] == [(ORDINARY, ordinary_end), (STARTER, 5000), (UNPLAYED, 5000)]
    assert boards[DAY_3] == [(STARTER, 5000 + WIN), (ORDINARY, ordinary_end), (UNPLAYED, 5000)]
    assert boards[DAY_4] == [(STARTER, 5000 + WIN), (ORDINARY, ordinary_end), (UNPLAYED, 5000)]
    # The previous Season's last board, its final ranking, ranks them at
    # 5,000 too. No one attacked, so the tag hash orders all three.
    assert boards[DAY_1] == [(STARTER, 5000), (UNPLAYED, 5000), (ORDINARY, 5000)]
    assert [(row[0], row[2]) for row in live.rows] == [
        (STARTER, 5000 + WIN), (ORDINARY, ordinary_end), (UNPLAYED, 5000),
    ]
    # Their pages show them at 5,000 with each day before their first battle
    # complete: 0 attacks and 0 defenses from 5,000, a change of 0.
    assert (pages[UNPLAYED]["trophies"], pages[UNPLAYED]["season_reset_pending"]) == (
        5000, False,
    )
    shown = {
        (tag, day["ranked_day_start"]): (
            day["attack_count"], day["defense_count"], day["start_trophies"],
            day["net_trophy_change"], day["state"], day["partial_reasons"],
        )
        for tag, page in pages.items() for day in page["screen_ready"]["days"]
    }
    for tag, day in ((UNPLAYED, DAY_1), (UNPLAYED, DAY_2), (UNPLAYED, DAY_3), (STARTER, DAY_1)):
        assert shown[tag, day.isoformat()] == (0, 0, 5000, 0, "Complete", [])


def test_season_zero_after_a_higher_season_end_starts_at_5000(
    database_url: str, archive_server
) -> None:
    # Legend I at 6,400 on the previous Season's last day, then Season 0 at
    # 5,000 with no battle from the opening Reset on.
    with domain_database(database_url) as connection_info:
        for boundary, profile in (
            (DAY_0, _profile(6400, UNPLAYED)),
            (DAY_1, _season_zero(UNPLAYED)),
            (DAY_2, _season_zero(UNPLAYED)),
            (DAY_3, _season_zero(UNPLAYED)),
        ):
            _run(connection_info, archive_server, _sweep(
                connection_info, archive_server, boundary, {UNPLAYED: (profile, _log())},
            ))
        with psycopg.connect(connection_info) as connection:
            days = _days(connection)

    for day in (DAY_1, DAY_2):
        assert days[UNPLAYED, day][:4] == (0, 0, 5000, 5000)


def test_the_season_repair_brings_days_and_boards_saved_before_the_rule(
    database_url: str, archive_server, monkeypatch
) -> None:
    season = ranked_day_for(DAY_1).official_season_id
    with domain_database(database_url) as connection_info:
        # Saved before the rule: the readings were rejected and the boards
        # left the player out. The weekly league record's Season start
        # already starts their days at 5,000.
        monkeypatch.setattr(reset_baselines, "_unplayed", lambda *args: False)
        monkeypatch.setattr(boundary_manifest, "unplayed_profiles", lambda *args: {})
        for boundary in (DAY_1, DAY_2, DAY_3):
            _run(connection_info, archive_server, _sweep(
                connection_info, archive_server, boundary, {
                    UNPLAYED: (_season_zero(UNPLAYED), _log()),
                    ORDINARY: (_new_season_profile(5000, ORDINARY), _log()),
                },
            ))
        with psycopg.connect(connection_info) as connection:
            assert _days(connection)[UNPLAYED, DAY_2][2:4] == (5000, 5000)
            assert _boards(connection)[DAY_3] == [(ORDINARY, 5000)]
        monkeypatch.undo()

        _, queued = repair_season(connection_info, season)
        _run(connection_info, archive_server, [])
        database = Database(connection_info)
        try:
            boards = domain_repair.season_repair(database, season, "queue", max_jobs=100)
        finally:
            database.close()
        with psycopg.connect(connection_info) as connection:
            days = _days(connection)
            corrections = connection.execute(
                "SELECT boundary_at FROM boundary_publication_corrections ORDER BY 1"
            ).fetchall()

    assert queued["phase"] == "days"
    for day in (DAY_1, DAY_2):
        assert days[UNPLAYED, day] == (0, 0, 5000, 5000, None)
    # Both boards that left the player out are queued for a rebuild.
    assert boards["phase"] == "boards"
    assert corrections == [(DAY_2,), (DAY_3,)]


def test_a_newer_season_zero_profile_replaces_an_accepted_one_at_5000(
    database_url: str, archive_server
) -> None:
    # Accepted at 5,000 naming the Season at the Day 1 Reset, then renamed
    # in a profile naming Season 0, still at 5,000 and with no battle.
    renamed = json.loads(_season_zero(UNPLAYED))
    renamed["name"] = "Renamed"
    renamed = json.dumps(renamed).encode()
    with domain_database(database_url) as connection_info:
        for boundary, profile in (
            (DAY_1, _new_season_profile(5000, UNPLAYED)),
            (DAY_2, renamed),
            (DAY_3, renamed),
        ):
            _run(connection_info, archive_server, _sweep(
                connection_info, archive_server, boundary, {UNPLAYED: (profile, _log())},
            ))
        now = DAY_3 + timedelta(hours=1)
        with psycopg.connect(connection_info) as connection:
            lookup = api_player_lookup.read_lookup(connection, UNPLAYED, now)
            live = _live(connection, now)
            board = connection.execute(
                """
                SELECT entry.trophies, entry.trophy_observed_at
                FROM leaderboard_snapshots AS snapshot
                JOIN leaderboard_snapshot_entries AS entry
                  ON entry.snapshot_id = snapshot.id
                WHERE snapshot.snapshot_kind = 'frozen' AND snapshot.boundary_at = %s
                ORDER BY snapshot.version DESC, snapshot.id DESC LIMIT 1
                """,
                (DAY_3,),
            ).fetchone()
        api = ApiDatabase(connection_info)
        try:
            with api.pool.connection() as page_connection:
                page = read_player_page(page_connection, UNPLAYED, now=now, freshness_seconds=900)
        finally:
            api.close()

    assert "reason" not in lookup
    assert (page["name"], page["trophies"]) == ("Renamed", 5000)
    assert [(row[0], row[1], row[2]) for row in live.rows] == [
        (UNPLAYED, "Renamed", 5000),
    ]
    # The Day 3 board ranks them from the renamed profile read after the
    # Day 2 Reset.
    assert board == (5000, DAY_2 + READ_AFTER)


def test_weeks_before_a_player_first_seen_unplayed_have_no_legend_days(
    database_url: str, archive_server, monkeypatch
) -> None:
    # First seen at the Day 8 Reset at 5,000 with no battle: one already
    # naming the Season, one not signed up who signs up by the Day 10 Reset,
    # and one never signed up. The Day 9 Reset reading ends Day 8. The week
    # before has no evidence, so its league is not confirmed and it has no
    # Legend days; the week first seen in starts at 5,000.
    record_seasons_to(monkeypatch, DAY_1 + timedelta(days=28))
    signed, joins, never = "#2PP", "#8QQ", "#9YY"
    day_8, day_9, day_10 = (DAY_1 + timedelta(days=n) for n in (7, 8, 9))
    with domain_database(database_url) as connection_info:
        for boundary, joined in ((day_8, _season_zero(joins)),
                                 (day_9, _season_zero(joins)),
                                 (day_10, _new_season_profile(5000, joins))):
            _run(connection_info, archive_server, _sweep(
                connection_info, archive_server, boundary, {
                    signed: (_new_season_profile(5000, signed), _log()),
                    joins: (joined, _log()),
                    never: (_season_zero(never), _log()),
                },
            ))
        with psycopg.connect(connection_info) as connection:
            days = _days(connection)
            not_enrolled = connection.execute(
                "SELECT count(*) FROM ranked_day_versions"
                " WHERE failure_reasons ? 'not_enrolled'"
            ).fetchone()[0]

    for tag in (signed, joins, never):
        for day in range(7):
            assert (tag, DAY_1 + timedelta(days=day)) not in days
        for day in (7, 8):
            assert days[tag, DAY_1 + timedelta(days=day)][:4] == (0, 0, 5000, 5000)
    assert not_enrolled == 0


def test_a_malformed_season_at_5000_stays_rejected(
    database_url: str, archive_server
) -> None:
    # Legend I at 5,000 with no battle, but the Season ID reads "00".
    malformed = json.loads(_new_season_profile(5000, UNPLAYED))
    malformed["currentLeagueSeasonId"] = "00"
    malformed = json.dumps(malformed).encode()
    with domain_database(database_url) as connection_info:
        for boundary in (DAY_2, DAY_3):
            _run(connection_info, archive_server, _sweep(
                connection_info, archive_server, boundary, {
                    UNPLAYED: (malformed, _log()),
                    ORDINARY: (_new_season_profile(5000, ORDINARY), _log()),
                },
            ))
        now = DAY_3 + timedelta(hours=1)
        with psycopg.connect(connection_info) as connection:
            rejected = connection.execute(
                """
                SELECT count(DISTINCT evidence.boundary_at)
                FROM reset_baseline_evidence AS evidence
                JOIN players AS player ON player.id = evidence.player_id
                WHERE player.normalized_tag = %s
                  AND evidence.failure_reasons ? 'profile_invalid'
                """,
                (UNPLAYED,),
            ).fetchone()[0]
            live = _live(connection, now)
            boards = _boards(connection)
        api = ApiDatabase(connection_info)
        try:
            with api.pool.connection() as page_connection:
                page = read_player_page(page_connection, UNPLAYED, now=now, freshness_seconds=900)
        finally:
            api.close()

    assert rejected == 2
    assert [row[0] for row in live.rows] == [ORDINARY]
    assert boards[DAY_3] == [(ORDINARY, 5000)]
    assert page is None


def test_the_live_board_reads_only_saved_days_of_players_at_5000(
    database_url: str, monkeypatch
) -> None:
    # 11 October 2026: the Live Leaderboard looked for a battle among every
    # saved Legend day of the Season, about 370,000 with their battles, and
    # every read passed the API's 10 second limit. Later it searched each
    # 5,000 player's profiles and days on every read: 8 s from disk for 1,365
    # players. The worker's search should read only the profiles and days of
    # players a 5,000 profile could rank: here 12 unplayed and 6 playing at
    # 5,000, beside 300 others. The board read should search nothing.
    now, days = DAY_4 + timedelta(hours=1), 4
    season = ranked_day_for(now)
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info, autocommit=True) as connection:
            connection.execute("SET session_replication_role = replica")
            connection.execute(
                """
                INSERT INTO players (id, normalized_tag, active, eligibility_state,
                                     current_profile_version_id, current_observed_at)
                OVERRIDING SYSTEM VALUE
                SELECT i, '#LIVE' || i, true, 'eligible', i, %(now)s
                FROM generate_series(1, 318) AS i
                """,
                {"now": now},
            )
            # Players 1 to 12 name Season 0 at 5,000; from 13, every 50th
            # player is at 5,000 after playing.
            connection.execute(
                """
                INSERT INTO player_profile_versions (
                    id, player_id, observation_id, normalized_tag, endpoint_version,
                    schema_version, parser_version, observed_at, source_http_status,
                    name, trophies, league_tier_id, league_tier_name,
                    eligibility_state, current_league_season_id, eligibility_reason,
                    source_contract_state, profile_json)
                OVERRIDING SYSTEM VALUE
                SELECT i, i, i, '#LIVE' || i, 'v1', 'v1', 'p1', %(now)s, 200,
                       'Player ' || i,
                       CASE WHEN i <= 12 OR i %% 50 = 0 THEN 5000 ELSE 5000 + i END,
                       105000034, 'Legend League', 'eligible',
                       CASE WHEN i <= 12 THEN '0' ELSE %(season)s END,
                       'confirmed_legend_i',
                       CASE WHEN i <= 12 THEN 'conflict' ELSE 'accepted' END, '{}'
                FROM generate_series(1, 318) AS i
                """,
                {"now": now, "season": season.official_season_id},
            )
            connection.execute(
                """
                INSERT INTO api_player_daily_logs (
                    player_id, ranked_day_start, version, state, coverage, battles)
                SELECT i, %(start)s + day * interval '1 day', 1, 'Complete', 'complete',
                       CASE WHEN i <= 12 THEN '[]'::jsonb ELSE '[{"stars": 3}]' END
                FROM generate_series(1, 318) AS i, generate_series(0, %(days)s - 1) AS day
                """,
                {"start": season.season_start, "days": days},
            )
            connection.execute("ANALYZE")
        queries: list[tuple[str, dict]] = []
        refresh_queries: list[tuple[str, dict]] = []
        execute = psycopg.Connection.execute

        def record(connection, query, params=None, **kwargs):
            if "candidates AS MATERIALIZED" in str(query):
                queries.append((str(query), params))
            if "INSERT INTO live_unplayed_profiles" in str(query):
                refresh_queries.append((str(query), params))
            return execute(connection, query, params, **kwargs)

        # The worker's refresh, as the production worker role.
        options = conninfo_to_dict(connection_info).get("options", "")
        worker = Database(make_conninfo(
            connection_info, options=f"{options} -c role=clashlens_python_worker"
        ))
        monkeypatch.setattr(live_board, "_next_unplayed_refresh_at", float("-inf"))
        monkeypatch.setattr(psycopg.Connection, "execute", record)
        try:
            live_board.refresh_live_unplayed(worker, now=now)
        finally:
            worker.close()
        monkeypatch.setattr(psycopg.Connection, "execute", record)
        with psycopg.connect(connection_info) as connection:
            live = _read_live_board(connection, now)
        monkeypatch.undo()
        (query, params), = queries
        (refresh_query, refresh_params), = refresh_queries
        with psycopg.connect(connection_info) as connection:
            search = connection.execute(
                "EXPLAIN (ANALYZE, FORMAT JSON) " + refresh_query, refresh_params
            ).fetchone()[0]
            connection.rollback()
            board = connection.execute(
                "EXPLAIN (ANALYZE, FORMAT JSON) " + query, params
            ).fetchone()[0]
    search, board = (json.loads(plan) if isinstance(plan, str) else plan
                     for plan in (search, board))

    assert len(live.rows) == 318
    assert {row[0] for row in live.rows if row[2] == 5000} == {
        f"#LIVE{i}" for i in [*range(1, 13), 50, 100, 150, 200, 250, 300]
    }
    # 18 players at 5,000, one profile and `days` saved days each.
    assert _rows_read(search[0]["Plan"], "api_player_daily_logs") <= 18 * days, search
    assert _rows_read(search[0]["Plan"], "player_profile_effects") <= 18, search
    assert _rows_read(board[0]["Plan"], "api_player_daily_logs") == 0, board
    assert _rows_read(board[0]["Plan"], "player_profile_effects") == 0, board


def _refresh(connection_info, monkeypatch, now) -> None:
    worker = Database(connection_info)
    monkeypatch.setattr(live_board, "_next_unplayed_refresh_at", float("-inf"))
    try:
        live_board.refresh_live_unplayed(worker, now=now)
    finally:
        worker.close()


def test_the_refresh_reads_only_each_players_newest_profiles(
    database_url: str, archive_server, monkeypatch
) -> None:
    """31 December 2026: each refresh looked up the newest sighting of every
    profile its players ever had, about 406,000, and took 113 seconds. Here a
    player renamed 40 times goes back to their first name, then a check finds
    no player and a newer response waits for the worker."""
    def named(name: str) -> bytes:
        return json.dumps({**json.loads(_season_zero(UNPLAYED)), "name": name}).encode()

    def read(minute: int, body: bytes, status: int = 200) -> int:
        return store_observation(
            connection_info, archive_server, occurrence_key=f"read-{minute}",
            endpoint="profile", body=body, http_status=status,
            observed_at=DAY_2 + timedelta(hours=1, minutes=minute),
            normalized_tag=UNPLAYED,
        )[1]

    now = DAY_2 + timedelta(hours=3)
    with domain_database(database_url) as connection_info:
        _run(connection_info, archive_server, _sweep(
            connection_info, archive_server, DAY_2, {UNPLAYED: (named("First"), _log())}))
        _run(connection_info, archive_server, [
            read(minute, named(f"Name {minute}")) for minute in range(40)])
        _refresh(connection_info, monkeypatch, now)
        with psycopg.connect(connection_info) as connection:
            before = [row[1] for row in _read_live_board(connection, now).rows]
        _run(connection_info, archive_server, [read(50, named("First"))])
        _run(connection_info, archive_server, [read(51, b'{"reason":"notFound"}', 404)])
        read(52, named("Waiting"))

        with psycopg.connect(connection_info, autocommit=True) as admin:
            with psycopg.connect(connection_info) as holder:
                holder.execute("LOCK TABLE live_unplayed_profiles IN EXCLUSIVE MODE")
                with ThreadPoolExecutor(1) as pool:
                    dropped = pool.submit(_refresh, connection_info, monkeypatch, now)
                    while not admin.execute(
                        """
                        SELECT pg_terminate_backend(pid) FROM pg_stat_activity
                        WHERE datname = current_database() AND wait_event_type = 'Lock'
                        """
                    ).fetchall():
                        assert not dropped.done()
                        time.sleep(0.01)
                    dropped.result()
            after_drop = [row[1] for row in _read_live_board(admin, now).rows]
        _refresh(connection_info, monkeypatch, now)
        with psycopg.connect(connection_info) as connection:
            after = [row[1] for row in _read_live_board(connection, now).rows]
            connection.execute("ANALYZE")
            connection.execute("SET enable_seqscan = off")
            plan = connection.execute(
                "EXPLAIN (ANALYZE, FORMAT JSON) " + live_board._REFRESH_UNPLAYED_SQL,
                live_board.season_params(now),
            ).fetchone()[0]

    assert (before, after_drop, after) == (["Name 39"], ["Name 39"], ["First"])
    assert _rows_read(plan[0]["Plan"], "player_profile_effects") <= 4, plan
    assert _rows_read(plan[0]["Plan"], "player_profile_versions") <= 6, plan


def test_the_refresh_finds_the_profile_the_full_search_finds(
    database_url: str, monkeypatch
) -> None:
    """Each reading is the player's profile, its minute and how it was saved:
    sighted, by a response still waiting or not found, or an older-format
    profile with no sighting. They are saved in the order listed, so a later
    one in the list with an earlier minute was processed late."""
    now = DAY_2 + timedelta(hours=3)
    season = ranked_day_for(now).official_season_id
    profiles = {
        "zero": (5000, "0", "conflict", "eligible"),
        "renamed": (5000, "0", "conflict", "eligible"),
        "signed": (5000, season, "accepted", "eligible"),
        "played": (5040, season, "accepted", "eligible"),
        "malformed": (5000, "00", "conflict", "eligible"),
        "lower": (1450, season, "accepted", "ineligible"),
    }
    cases: dict[str, tuple[list[tuple[str, int, str]], str | None]] = {
        "one": ([("zero", 1, "sighted")], "zero"),
        "repeated": ([("zero", 1, "sighted"), ("renamed", 2, "sighted"),
                      ("zero", 3, "sighted")], "zero"),
        "processed late": ([("zero", 5, "sighted"), ("renamed", 3, "sighted")], "zero"),
        "tied": ([("zero", 1, "sighted"), ("renamed", 1, "sighted")], "renamed"),
        "tied, the older profile sighted last": (
            [("zero", 1, "sighted"), ("renamed", 2, "sighted"),
             ("renamed", 5, "sighted"), ("zero", 5, "sighted")], "renamed"),
        "one profile twice at once": (
            [("zero", 4, "sighted"), ("zero", 4, "sighted")], "zero"),
        "waiting": ([("zero", 1, "sighted"), ("", 5, "waiting")], "zero"),
        "only waiting": ([("", 5, "waiting")], None),
        "older format": ([("zero", 1, "older"), ("renamed", 2, "older")], "renamed"),
        "older format newest": ([("zero", 1, "sighted"), ("renamed", 3, "older")], "renamed"),
        "older format tied": ([("zero", 3, "sighted"), ("renamed", 3, "older")], "renamed"),
        "older format tied, saved first": (
            [("renamed", 3, "older"), ("zero", 3, "sighted")], "zero"),
        "older format passed": ([("renamed", 2, "older"), ("zero", 3, "sighted")], "zero"),
        "rejected": ([("zero", 1, "sighted"), ("malformed", 2, "sighted")], None),
        "playing": ([("zero", 1, "sighted"), ("played", 2, "sighted")], None),
        "left Legend I": ([("signed", 1, "sighted"), ("lower", 2, "sighted")], None),
        "promoted": ([("lower", 1, "sighted"), ("zero", 2, "sighted")], "zero"),
        "signed up": ([("zero", 1, "sighted"), ("signed", 2, "sighted")], "signed"),
    }
    full_search = f"""
        SELECT player.normalized_tag, unplayed.name, unplayed.id,
               unplayed.observation_id, unplayed.sighted_at, sighting.observation_id
        FROM players AS player
        {live_board.CURRENT_PROFILE_JOINS}
        JOIN LATERAL ({live_board.UNPLAYED_SEARCH_SQL}) AS unplayed ON true
        LEFT JOIN player_profile_effects AS sighting ON sighting.id = unplayed.sighting_id
        WHERE player.active ORDER BY player.id
        """

    def compare(at) -> dict[str, str]:
        """The saved profile's name by case, after checking every saved
        value against the full search."""
        _refresh(connection_info, monkeypatch, at)
        saved = connection.execute(
            """
            SELECT player.normalized_tag, saved.name, saved.profile_version_id,
                   saved.observation_id, saved.sighted_at, saved.sighting_observation_id
            FROM live_unplayed_profiles AS saved
            JOIN players AS player ON player.id = saved.player_id ORDER BY player.id
            """
        ).fetchall()
        assert saved == connection.execute(
            full_search, live_board.season_params(at)).fetchall()
        return {row[0]: row[1] for row in saved}

    with domain_database(database_url) as connection_info, psycopg.connect(
        connection_info, autocommit=True
    ) as connection:
        connection.execute("SET session_replication_role = replica")
        for case, (readings, _) in cases.items():
            player = connection.execute(
                "INSERT INTO players (normalized_tag, active, eligibility_state)"
                " VALUES (%s, true, 'eligible') RETURNING id", (case,)
            ).fetchone()[0]
            versions: dict[str, int] = {}
            for number, (name, minute, how) in enumerate(readings):
                read_at = DAY_2 + timedelta(hours=1, minutes=minute)
                observation = connection.execute(
                    """
                    INSERT INTO collector_observations (
                        occurrence_key, player_id, normalized_tag, endpoint,
                        request_started_at, response_completed_at, http_status,
                        response_hash, collector_version, key_label, evidence_headers,
                        request_method, request_path, request_query,
                        paging_envelope_state, source_adapter_version)
                    VALUES (%s, %s, '#2PP', 'profile', %s, %s, 200, repeat('0', 64),
                            'test', 'test', '{}', 'GET', '/v1/players/%%232PP', '',
                            'not_applicable', 'test')
                    RETURNING id
                    """,
                    (f"{case}-{number}", player, read_at, read_at),
                ).fetchone()[0]
                if how == "waiting":
                    continue
                if name not in versions:
                    trophies, named_season, state, eligibility = profiles[name]
                    versions[name] = connection.execute(
                        """
                        INSERT INTO player_profile_versions (
                            player_id, observation_id, normalized_tag, endpoint_version,
                            schema_version, parser_version, observed_at,
                            source_http_status, name, trophies, league_tier_id,
                            league_tier_name, eligibility_state, current_league_season_id,
                            eligibility_reason, source_contract_state, profile_json)
                        VALUES (%s, %s, %s, 'v1', 'v1', 'p1', %s, 200, %s, %s, 105000034,
                                'Legend League', %s, %s, 'test', %s, '{}')
                        RETURNING id
                        """,
                        (player, observation, case, read_at, name, trophies, eligibility,
                         named_season, state),
                    ).fetchone()[0]
                if how == "sighted":
                    connection.execute(
                        """
                        INSERT INTO player_profile_effects (
                            profile_version_id, observation_id, effect_kind, observed_at,
                            source_http_status, endpoint_version, schema_version,
                            parser_version)
                        VALUES (%s, %s, 'current_profile', %s, 200, 'v1', 'v1', 'p1')
                        """,
                        (versions[name], observation, read_at),
                    )
                if profiles[name][2] == "accepted":
                    connection.execute(
                        "UPDATE players SET current_profile_version_id = %s,"
                        " current_observed_at = %s WHERE id = %s",
                        (versions[name], read_at, player),
                    )
        found = compare(now)
        connection.execute(
            "UPDATE player_profile_versions SET source_contract_state = 'conflict'"
            " WHERE normalized_tag = 'signed up' AND name = 'signed'")
        corrected = compare(now)
        next_season = compare(now + timedelta(days=28))

    expected = {case: name for case, (_, name) in cases.items() if name}
    assert found == expected
    del expected["signed up"]
    assert corrected == expected
    assert next_season == expected


def _reading_at_5000(connection, tag: str, read_at) -> tuple[int, int]:
    """A tracked player and their one Legend I profile at 5,000, accepted
    for the Season of ``read_at``: (player id, profile id)."""
    player = connection.execute(
        "INSERT INTO players (normalized_tag) VALUES (%s) RETURNING id", (tag,)
    ).fetchone()[0]
    profile = connection.execute(
        """
        INSERT INTO player_profile_versions (
            player_id, observation_id, normalized_tag, endpoint_version,
            schema_version, parser_version, observed_at, source_http_status,
            name, trophies, league_tier_id, league_tier_name,
            eligibility_state, current_league_season_id, eligibility_reason,
            source_contract_state, profile_json)
        VALUES (%s, %s, %s, 'v1', 'v1', 'p1', %s, 200, %s, 5000, 105000034,
                'Legend League', 'eligible', %s, 'confirmed_legend_i',
                'accepted', '{}')
        RETURNING id
        """,
        (player, -player, tag, read_at, tag,
         ranked_day_for(read_at).official_season_id),
    ).fetchone()[0]
    return player, profile


def test_only_a_battle_of_the_season_before_the_reading_shows_a_player_played(
    database_url: str,
) -> None:
    # Each player's one profile at 5,000 is read after a Reset. A battle
    # belongs to the Legend day of its end time less 5 minutes.
    cases = {
        # name: (Reset, read after it, battles (end, trophy change), unplayed)
        "no battle": (DAY_3, 4, [], True),
        "attack only": (DAY_3, 4, [(DAY_2 + timedelta(hours=1), WIN)], False),
        "defense only": (DAY_3, 4, [(DAY_2 + timedelta(hours=1), -LOSS)], False),
        "defense on Day 1": (DAY_3, 4, [(DAY_1 + timedelta(hours=1), -LOSS)], False),
        "defense ending the day before, after the Reset": (
            DAY_3, 4, [(DAY_3 + timedelta(minutes=2), -LOSS)], False),
        "defense after the reading": (
            DAY_3, 4, [(DAY_3 + timedelta(minutes=6), -LOSS)], True),
        "battles only in the previous Season": (
            DAY_3, 4, [(DAY_0 + timedelta(hours=1), WIN),
                       (DAY_0 + timedelta(hours=2), -LOSS)], True),
        "Day 1, defense ending the previous Season": (
            DAY_1, 4, [(DAY_1 + timedelta(minutes=2), -LOSS)], True),
        "Day 1, defense of Day 1 before the reading": (
            DAY_1, 10, [(DAY_1 + timedelta(minutes=6), -LOSS)], False),
    }
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info) as connection:
            connection.execute("SET session_replication_role = replica")
            readings = {}
            for number, (name, (reset, minutes, battles, _)) in enumerate(
                cases.items()
            ):
                read_at = reset + timedelta(minutes=minutes)
                player, profile = _reading_at_5000(
                    connection, f"#CASE{number}", read_at
                )
                seed_battles(connection, player, battles)
                readings[name] = (player, reset, profile, read_at)
            unplayed = {
                name: reset_baselines._unplayed(connection, *reading)
                for name, reading in readings.items()
            }

    assert unplayed == {name: case[3] for name, case in cases.items()}


def test_a_player_promoted_back_has_not_played_since_the_promotion(
    database_url: str,
) -> None:
    # Each player attacks on Day 2 and reads Legend I at 5,000 at the
    # Tuesday Reset of the Season's second week. A Monday promotion into
    # Legend I starts the count again, as Daily boards count it; staying
    # in Legend I does not. A Legend II answer at 05:10 after the promotion
    # is the game's display lagging, not a Legend I battle.
    monday = DAY_1 + timedelta(days=7)
    reset = monday + timedelta(days=1)
    cases = {
        "promoted back": ("promoted", False, True),
        "promoted back, Legend II shown after": ("promoted", True, True),
        "stayed": ("stayed", False, False),
    }
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info) as connection:
            connection.execute("SET session_replication_role = replica")
            readings = {}
            for number, (name, (entry, legend_ii, _)) in enumerate(cases.items()):
                player, profile = _reading_at_5000(
                    connection, f"#BACK{number}", reset + READ_AFTER
                )
                if legend_ii:
                    connection.execute(
                        """
                        INSERT INTO player_profile_versions (
                            player_id, observation_id, normalized_tag,
                            endpoint_version, schema_version, parser_version,
                            observed_at, source_http_status, name, trophies,
                            league_tier_id, league_tier_name, eligibility_state,
                            current_league_season_id, eligibility_reason,
                            source_contract_state, profile_json)
                        SELECT player_id, observation_id - 1000000,
                               normalized_tag, endpoint_version, schema_version,
                               parser_version, %s, 200, name, 1450, 105000033,
                               'Legend League II', 'ineligible',
                               current_league_season_id, 'not_legend_i',
                               'accepted', '{}'
                        FROM player_profile_versions WHERE id = %s
                        """,
                        (monday + timedelta(minutes=10), profile),
                    )
                seed_battles(connection, player, [(DAY_2 + timedelta(hours=1), WIN)])
                connection.execute(
                    """
                    INSERT INTO player_league_weeks (
                        player_id, week_start, league, entry, strength,
                        proof_kind, proof_at, proof_source_id, rule_version)
                    VALUES (%s, %s, 'legend_i', %s, 3, 'accepted_answer', %s, -1, 1)
                    """,
                    (player, monday, entry, monday + READ_AFTER),
                )
                readings[name] = (player, reset, profile, reset + READ_AFTER)
            unplayed = {
                name: reset_baselines._unplayed(connection, *reading)
                for name, reading in readings.items()
            }

    assert unplayed == {name: case[2] for name, case in cases.items()}


def test_the_never_played_check_reads_only_the_players_own_battles(
    database_url: str, monkeypatch
) -> None:
    # 12 October 2026: the check searched every saved battle for the player
    # as attacker or defender, 500 ms a call among production's 1.2 million,
    # and Legend day results fell 88,000 behind after the Reset. Here 40,000
    # battles among 2,000 other players, over the previous Season's last day
    # and three days of this one.
    reset = DAY_4
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info, autocommit=True) as connection:
            connection.execute("SET session_replication_role = replica")
            connection.execute(
                """
                INSERT INTO players (id, normalized_tag) OVERRIDING SYSTEM VALUE
                SELECT 100000 + i, '#OTHER' || i FROM generate_series(1, 2000) AS i
                """
            )
            connection.execute(
                """
                WITH battle AS (
                    INSERT INTO legend_battles
                        (ranked_day_start, attacker_player_id, defender_player_id)
                    SELECT %(day_0)s + day * interval '24 hours',
                           100001 + i %% 2000,
                           100001 + (i %% 2000 + 1 + i / 2000 * 37 + day) %% 2000
                    FROM generate_series(0, 3) AS day, generate_series(0, 9999) AS i
                    RETURNING id, ranked_day_start, attacker_player_id
                )
                INSERT INTO battle_evidence (
                    battle_id, source_row_id, observation_id, reporting_player_id,
                    perspective, battle_timestamp, stars, destruction_percentage,
                    army_share_code, attacker_gain, defender_loss,
                    trophy_rule_version, source_observed_at, parser_version)
                SELECT id, -id, -id, attacker_player_id, 'attacker',
                       ranked_day_start + interval '1 hour', 3, 100, '', 40, 40,
                       'test', ranked_day_start + interval '1 hour', 'test'
                FROM battle
                """,
                {"day_0": DAY_0},
            )
            player, profile = _reading_at_5000(
                connection, "#NEVER", reset + READ_AFTER
            )
            connection.execute("ANALYZE")
        queries: list[tuple[str, dict]] = []
        execute = psycopg.Connection.execute

        def record(connection, query, params=None, **kwargs):
            if "legend_battles" in str(query):
                queries.append((str(query), params))
            return execute(connection, query, params, **kwargs)

        monkeypatch.setattr(psycopg.Connection, "execute", record)
        with psycopg.connect(connection_info) as connection:
            unplayed = reset_baselines._unplayed(
                connection, player, reset, profile, reset + READ_AFTER
            )
        monkeypatch.undo()
        (query, params), = queries
        with psycopg.connect(connection_info) as connection:
            plan = connection.execute(
                "EXPLAIN (ANALYZE, FORMAT JSON) " + query, params
            ).fetchone()[0]
    plan = json.loads(plan) if isinstance(plan, str) else plan

    assert unplayed
    assert _rows_read(plan[0]["Plan"], "legend_battles") == 0, plan
