from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import timedelta
from threading import Event
from types import SimpleNamespace
from typing import Any

import pytest
from api_db_public_ops_support import NOW, seed_profile
from api_migration_support import migrated_production_database
from api_security_support import KEY, FakeDatabase, _signed_headers
from api_security_support import NOW as SIGNED_AT
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from clashlens import (
    api_dashboard,
    api_dashboard_incoming,
    api_dashboard_peers,
    api_dashboard_review,
    api_dashboard_setups,
)
from clashlens.api import create_app
from clashlens.api_db import ApiDatabase
from clashlens.domain import ranked_day_for


def battle(
    lens: str, battle_id: str, at: str, opponent: str, stars: int, trophies: int
) -> dict[str, Any]:
    return {
        "lens": lens,
        "battle_id": battle_id,
        "battle_timestamp": at,
        "opponent": {"tag": opponent, "name": f"Player {opponent}"},
        "destruction_percentage": 100 if stars == 3 else 70,
        "stars": stars,
        "trophy_change": trophies,
    }


def publish_today(
    database: ApiDatabase,
    tag: str,
    *,
    attacks: int,
    defenses: int,
    tripled: int,
    defense_loss: int,
    battles: list[dict[str, Any]],
    attack_gain: int | None = None,
    start_trophies: int | None = None,
    input_evidence: dict[str, int] | None = None,
) -> None:
    with database.pool.connection() as connection:
        version_id = None
        if start_trophies is not None:
            version_id = connection.execute(
                """
                INSERT INTO ranked_day_versions (
                    player_id, ranked_day_start, ranked_day_end, official_season_id,
                    season_day_number, season_anchor_rule_version,
                    reconciliation_rule_version, result_hash, version, state,
                    confidence, start_trophies, input_evidence
                ) VALUES (
                    (SELECT id FROM players WHERE normalized_tag = %s),
                    '2026-08-06T05:00:00Z', '2026-08-07T05:00:00Z', 'test-season',
                    2, 'test-anchor', 'test-rules', %s, 1, 'Live', 'exact', %s, %s
                ) RETURNING id
                """,
                (tag, "a" * 64, start_trophies, Jsonb(input_evidence or {})),
            ).fetchone()[0]
        connection.execute(
            """
            UPDATE api_player_daily_logs
            SET coverage = 'complete', attack_count = %s, attack_gain = %s,
                defense_count = %s, defense_three_star_count = %s,
                defense_loss = %s, battles = %s, ranked_day_version_id = %s,
                published_at = '2026-08-06T11:30:00Z'
            WHERE player_id = (SELECT id FROM players WHERE normalized_tag = %s)
              AND ranked_day_start = '2026-08-06T05:00:00Z'
            """,
            (
                attacks, attack_gain, defenses, tripled, defense_loss,
                Jsonb(battles), version_id, tag,
            ),
        )
        connection.commit()


def publish_yesterday(
    database: ApiDatabase,
    tag: str,
    *,
    state: str,
    defenses: int,
    defense_loss: int,
    partial_reasons: list[str],
) -> None:
    with database.pool.connection() as connection:
        connection.execute(
            """
            INSERT INTO api_player_daily_logs (
                player_id, ranked_day_start, ranked_day_end, version, state,
                coverage, attack_count, defense_count, defense_loss,
                adjustments, battles, partial_reasons
            ) VALUES (
                (SELECT id FROM players WHERE normalized_tag = %s),
                '2026-08-05T05:00:00Z', '2026-08-06T05:00:00Z', 1,
                %s, 'complete', 8, %s, %s, '[]'::jsonb, '[]'::jsonb, %s
            )
            """,
            (tag, state, defenses, defense_loss, Jsonb(partial_reasons)),
        )
        connection.commit()


def read_board() -> api_dashboard.DashboardBoard:
    """A board read at once rather than in the background, so a test's first
    request sees it."""
    return api_dashboard.DashboardBoard(run=lambda read: read())


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("read", [
    "today", "armies?lens=defense&days=7", "armies/seasons",
    "armies/setups?days=season", "bases?day=3",
    "attacks/review?days=3", "peers?days=3", "incoming-armies",
])
def test_dashboard_reads_refuse_while_the_dashboard_is_off(
    monkeypatch, enabled: bool, read: str
) -> None:
    monkeypatch.setattr(
        api_dashboard, "get_player_today", lambda _db, _board, tag, **_: {"tag": tag}
    )
    monkeypatch.setattr(
        api_dashboard, "get_player_armies", lambda _db, _days, tag, **_: {"tag": tag}
    )
    monkeypatch.setattr(
        api_dashboard, "get_player_army_seasons", lambda _db, tag, **_: {"tag": tag}
    )
    monkeypatch.setattr(
        api_dashboard_setups, "get_player_setups", lambda _db, tag, **_: {"tag": tag}
    )
    monkeypatch.setattr(
        api_dashboard, "get_player_bases", lambda _db, _board, tag, **_: {"tag": tag}
    )
    monkeypatch.setattr(
        api_dashboard_review, "get_review_queue", lambda _db, tag, **_: {"tag": tag}
    )
    monkeypatch.setattr(
        api_dashboard_peers, "peers_payload", lambda _bands, _db, tag, **_: {"tag": tag}
    )
    monkeypatch.setattr(
        api_dashboard_incoming,
        "incoming_payload",
        lambda _inc, _live, _db, tag, **_: {"tag": tag},
    )
    app = create_app(
        FakeDatabase(),
        keys={("typescript-website", "current"): KEY},
        clock=lambda: SIGNED_AT,
        dashboard_enabled=enabled,
    )
    target = f"/v1/players/%232PP/{read}"
    with TestClient(app) as client:
        response = client.get(target, headers=_signed_headers(target))
    if enabled:
        assert (response.status_code, response.json()) == (200, {"tag": "#2PP"})
    else:
        assert (response.status_code, response.json()["error"]) == (
            404,
            "dashboard_disabled",
        )


def test_only_a_today_read_that_asks_waits_for_the_board(monkeypatch) -> None:
    waits: list[float] = []

    def today(_db: Any, _board: Any, tag: str, **kwargs: Any) -> dict[str, str]:
        waits.append(kwargs["board_wait"])
        return {"tag": tag}

    monkeypatch.setattr(api_dashboard, "get_player_today", today)
    app = create_app(
        FakeDatabase(),
        keys={("typescript-website", "current"): KEY},
        clock=lambda: SIGNED_AT,
        dashboard_enabled=True,
    )
    with TestClient(app) as client:
        for target in (
            "/v1/players/%232PP/today",
            "/v1/players/%232PP/today?wait_for_board=true",
        ):
            response = client.get(target, headers=_signed_headers(target))
            assert response.status_code == 200
    assert waits == [0, api_dashboard.BOARD_WAIT_SECONDS]


def test_bases_read_offers_only_earlier_days_of_this_season(
    database_url: str, monkeypatch
) -> None:
    """Bases you attacked's day button: Day 1 up to the day before today,
    one day's defenses read at a time, whatever the day, once an hour at
    most, and a Season's kept."""
    today = ranked_day_for(NOW)
    app = create_app(
        FakeDatabase(),
        keys={("typescript-website", "current"): KEY},
        clock=lambda: SIGNED_AT,
        dashboard_enabled=True,
    )
    with TestClient(app) as client:
        for day in (0, 29):
            target = f"/v1/players/%232PP/bases?day={day}"
            assert client.get(target, headers=_signed_headers(target)).status_code == 422

        def busy(*_args: Any, **_kwargs: Any) -> None:
            raise api_dashboard.PastDayBusy

        monkeypatch.setattr(api_dashboard, "get_player_bases", busy)
        target = "/v1/players/%232PP/bases?day=3"
        response = client.get(target, headers=_signed_headers(target))
        assert response.status_code == 503
        monkeypatch.undo()
    with migrated_production_database(
        database_url, include_compact_collector=True
    ) as connection_info:
        database = ApiDatabase(connection_info)
        clock = [0.0]
        board = api_dashboard.DashboardBoard(clock=lambda: clock[0])
        reads: list[object] = []
        go = Event()
        try:
            for day in (today.day_number, today.day_number + 1, 0):
                with pytest.raises(ValueError):
                    api_dashboard.get_player_bases(
                        database, board, "#2PP", day_number=day, now=NOW
                    )
            with database.pool.connection() as connection:

                def execute(sql: str, params: Any) -> Any:
                    # The first read finishes when the test lets it go.
                    reads.append(params)
                    go.wait(10)
                    return connection.execute(sql, params)

                counted: Any = SimpleNamespace(
                    pool=SimpleNamespace(
                        connection=lambda: nullcontext(SimpleNamespace(execute=execute))
                    )
                )
                # Eight requests at once for a day not read yet: one reads
                # it and the rest wait for its result.
                with ThreadPoolExecutor(8) as pool:
                    asked = [
                        pool.submit(board.past_day, counted, today.start - timedelta(days=1))
                        for _ in range(8)
                    ]
                    time.sleep(0.1)
                    # Another day waits its turn, here too long.
                    monkeypatch.setattr(api_dashboard, "PAST_DAY_WAIT_SECONDS", 0.05)
                    with pytest.raises(api_dashboard.PastDayBusy):
                        board.past_day(counted, today.start - timedelta(days=2))
                    monkeypatch.undo()
                    go.set()
                    first = asked[0].result(timeout=5)
                    assert all(each.result(timeout=5) is first for each in asked)
                assert len(reads) == 1
                assert board.past_day(counted, today.start - timedelta(days=1)) is first
                clock[0] = api_dashboard.PAST_DAY_SECONDS
                # An hour on it is read again, here by another request while
                # this one waits; another day's read then keeps the turn past
                # the wait, and this one is given that read, not busy.
                turn = board._past_read
                meanwhile: list[object] = []

                def wait_too_long(**_kwargs: Any) -> bool:
                    board._past_read = turn
                    meanwhile.append(
                        board.past_day(counted, today.start - timedelta(days=1))
                    )
                    return False

                monkeypatch.setattr(
                    board, "_past_read", SimpleNamespace(acquire=wait_too_long)
                )
                again = board.past_day(counted, today.start - timedelta(days=1))
                assert again is meanwhile[0]
                for back in range(2, 31):
                    board.past_day(counted, today.start - timedelta(days=back))
        finally:
            database.close()
    assert len(reads) == 31
    assert len(board._past) == 28
    assert min(board._past) == today.start - timedelta(days=28)


def test_armies_read_offers_attacks_3_7_days_or_season_and_defenses_1_to_28(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        api_dashboard, "get_player_armies", lambda _db, _days, tag, **_: {"tag": tag}
    )
    app = create_app(
        FakeDatabase(),
        keys={("typescript-website", "current"): KEY},
        clock=lambda: SIGNED_AT,
        dashboard_enabled=True,
    )
    with TestClient(app) as client:
        for query, status in (
            ("lens=offense&days=3", 200),
            ("lens=offense&days=7", 200),
            ("lens=offense&days=5", 422),
            ("lens=offense&days=28", 422),
            ("lens=offense&days=season", 200),
            ("lens=defense&days=5", 200),
            ("lens=defense&days=28", 200),
            ("lens=defense&days=29", 422),
            ("lens=defense&days=season", 422),
        ):
            target = f"/v1/players/%232PP/armies?{query}"
            response = client.get(target, headers=_signed_headers(target))
            assert response.status_code == status, query
            if status == 422:
                assert response.json() == {"error": "invalid_request"}


def test_dashboard_today_ranks_bases_and_automatic_defense(database_url: str) -> None:
    with migrated_production_database(
        database_url, include_compact_collector=True
    ) as connection_info:
        database = ApiDatabase(connection_info)
        try:
            seed_profile(database, "#2PP", 5000)
            seed_profile(database, "#8PY", 5100)
            seed_profile(database, "#9Q2", 4900)
            # You: 2 attacks and 2 defenses today, 6 of each still open, on
            # 5,000 after the Reset's 4,960, +70 and -30.
            publish_today(
                database,
                "#2PP",
                attacks=2,
                defenses=2,
                tripled=0,
                defense_loss=30,
                attack_gain=70,
                start_trophies=4960,
                battles=[
                    battle("offense", "a1", "2026-08-06T10:00:00Z", "#8PY", 3, 40),
                    battle("offense", "a2", "2026-08-06T11:00:00Z", "#9Q2", 2, 30),
                ],
            )
            # #8PY used every attack, and held 2 of its 3 defenses, one of them yours.
            publish_today(
                database,
                "#8PY",
                attacks=8,
                defenses=3,
                tripled=1,
                defense_loss=53,
                attack_gain=0,
                start_trophies=5153,
                battles=[
                    battle("defense", "d1", "2026-08-06T06:00:00Z", "#2PL", 1, -5),
                    battle("defense", "a1", "2026-08-06T10:00:00Z", "#2PP", 3, -40),
                    battle("defense", "d3", "2026-08-06T11:15:00Z", "#2PC", 2, -8),
                ],
            )
            # Yesterday's 8 defenses lost 200, so the loss for each open
            # defense averages both days: (200 + 30) // (8 + 2).
            publish_yesterday(
                database, "#2PP", state="Complete", defenses=8, defense_loss=200,
                partial_reasons=[],
            )

            board = read_board()
            today = api_dashboard.get_player_today(database, board, "#2PP", now=NOW)

            assert today is not None
            # Best: nobody's worst end (5,100 - 5 x 40, 4,900 - 8 x 40) beats
            # your best 5,000 + 6 x 40. Worst: both others can still reach
            # your worst 5,000 - 6 x 40.
            assert today["rank_range"] == {"best": 1, "worst": 3}
            assert api_dashboard.get_player_today(database, board, "#8PY", now=NOW)[
                "rank_range"
            ] == {"best": 1, "worst": 3}
            # Every player's 4 of 5 held is kept for the older website, but
            # under 50 defenses near a base gives that base no comparison.
            assert [row["legends_held"] for row in today["opponents"]] == [None] * 2
            assert today["open_defenses"] == 6
            assert today["automatic_defense_each"] == 23
            assert [
                (row["tag"], row["hit"]["stars"], row["defenses"])
                for row in today["opponents"]
            ] == [
                (
                    "#8PY",
                    3,
                    [
                        {"stars": 1, "trophy_change": -5, "yours": False},
                        {"stars": 3, "trophy_change": -40, "yours": True},
                        {"stars": 2, "trophy_change": -8, "yours": False},
                    ],
                ),
                # #9Q2's log has no battles yet; your attack is still shown,
                # costing it what you won.
                ("#9Q2", 2, [{"stars": 2, "trophy_change": -30, "yours": True}]),
            ]
            assert today["opponents"][0]["observed_at"] == "2026-08-06T11:30:00+00:00"
            # #9Q2's published log for today has no attacks: none, not unknown.
            assert api_dashboard.get_player_today(database, board, "#9Q2", now=NOW)[
                "opponents"
            ] == []
            # Without a published log for today its attacks are unknown, not none.
            with database.pool.connection() as connection:
                connection.execute(
                    "DELETE FROM api_player_daily_logs WHERE player_id = "
                    "(SELECT id FROM players WHERE normalized_tag = '#9Q2')"
                )
                connection.commit()
            assert api_dashboard.get_player_today(database, board, "#9Q2", now=NOW)[
                "opponents"
            ] is None

            assert api_dashboard.get_player_today(database, board, "#QQQ", now=NOW) is None
        finally:
            database.close()


def test_an_unknown_player_is_not_found_before_any_shared_board_read(
    database_url: str,
) -> None:
    """Today's read answers without waiting for the board, and a bases read
    is not refused while another day's read is busy."""

    def slow_board(_database: Any, _now: Any, *, wait: float = 0) -> None:
        raise AssertionError("read the board for a player Clash Lens does not have")

    def busy_day(_database: Any, _day_start: Any) -> None:
        raise api_dashboard.PastDayBusy

    board = SimpleNamespace(current=slow_board, past_day=busy_day)
    earlier_day = ranked_day_for(NOW).day_number - 1
    assert earlier_day >= 1
    with migrated_production_database(
        database_url, include_compact_collector=True
    ) as connection_info:
        database = ApiDatabase(connection_info)
        try:
            assert api_dashboard.get_player_today(
                database, board, "#QQQ", now=NOW,
                board_wait=api_dashboard.BOARD_WAIT_SECONDS,
            ) is None
            assert api_dashboard.get_player_bases(
                database, board, "#QQQ", day_number=earlier_day, now=NOW
            ) is None
        finally:
            database.close()


def test_dashboard_today_leaves_the_loss_unknown_without_yesterday(
    database_url: str,
) -> None:
    with migrated_production_database(
        database_url, include_compact_collector=True
    ) as connection_info:
        database = ApiDatabase(connection_info)
        try:
            seed_profile(database, "#2PP", 5000)
            publish_today(
                database, "#2PP", attacks=0, defenses=3, tripled=1, defense_loss=50,
                battles=[],
            )

            today = api_dashboard.get_player_today(
                database, read_board(), "#2PP", now=NOW
            )

            assert today is not None
            assert today["open_defenses"] == 5
            assert today["automatic_defense_each"] is None
            assert today["opponents"] == []
        finally:
            database.close()


def test_dashboard_range_counts_battles_with_their_trophies(database_url: str) -> None:
    with migrated_production_database(
        database_url, include_compact_collector=True
    ) as connection_info:
        database = ApiDatabase(connection_info)
        try:
            # Your profile still shows the Reset's 5,000, but the log already
            # counts a +40 attack.
            seed_profile(database, "#2PP", 5000)
            publish_today(
                database, "#2PP", attacks=1, defenses=0, tripled=0, defense_loss=0,
                battles=[], attack_gain=40, start_trophies=5000,
            )
            # #8PY finished its day on 5,300.
            seed_profile(database, "#8PY", 5300)
            publish_today(
                database, "#8PY", attacks=8, defenses=8, tripled=0, defense_loss=0,
                battles=[], attack_gain=0, start_trophies=5300,
            )

            today = api_dashboard.get_player_today(
                database, read_board(), "#2PP", now=NOW
            )

            # Your best is 5,040 + 7 x 40 = 5,320, so you can still pass #8PY.
            assert today is not None
            assert today["rank_range"] == {"best": 1, "worst": 2}
        finally:
            database.close()


def test_dashboard_range_counts_no_opponent_slots_as_used(database_url: str) -> None:
    with migrated_production_database(
        database_url, include_compact_collector=True
    ) as connection_info:
        database = ApiDatabase(connection_info)
        try:
            # Seven +40 attacks and one "no opponent, no battle" attack slot,
            # and seven zero-loss defenses and one such defense slot: your day
            # is over on 5,280.
            seed_profile(database, "#2PP", 5280)
            publish_today(
                database, "#2PP", attacks=7, defenses=7, tripled=0, defense_loss=0,
                battles=[], attack_gain=280, start_trophies=5000,
                input_evidence={
                    "zero_result_attack_slots": 1,
                    "zero_result_defense_slots": 1,
                },
            )
            seed_profile(database, "#8PY", 5300)
            publish_today(
                database, "#8PY", attacks=8, defenses=8, tripled=0, defense_loss=0,
                battles=[], attack_gain=0, start_trophies=5300,
            )

            today = api_dashboard.get_player_today(
                database, read_board(), "#2PP", now=NOW
            )

            assert today is not None
            assert today["rank_range"] == {"best": 2, "worst": 2}
        finally:
            database.close()


def test_dashboard_today_skips_a_yesterday_the_worker_rejects(
    database_url: str,
) -> None:
    with migrated_production_database(
        database_url, include_compact_collector=True
    ) as connection_info:
        database = ApiDatabase(connection_info)
        try:
            seed_profile(database, "#2PP", 5000)
            publish_today(
                database, "#2PP", attacks=0, defenses=3, tripled=0, defense_loss=30,
                battles=[],
            )
            # A 9th defense yesterday: the game went past its own cap.
            publish_yesterday(
                database, "#2PP", state="Partial", defenses=9, defense_loss=90,
                partial_reasons=["defense_count_exceeds_eight"],
            )

            today = api_dashboard.get_player_today(
                database, read_board(), "#2PP", now=NOW
            )

            assert today is not None
            assert today["open_defenses"] == 5
            assert today["automatic_defense_each"] is None
        finally:
            database.close()


def test_bases_compare_only_with_players_at_similar_trophies() -> None:
    class Rows:
        def __init__(self, rows: list[tuple[Any, ...]]) -> None:
            self.rows = rows

        def execute(self, _sql: str, _params: Any) -> Rows:
            return self

        def fetchall(self) -> list[tuple[Any, ...]]:
            return self.rows

    def player(tag: str, start: int | None, defended: int, tripled: int) -> tuple[Any, ...]:
        # A held defense loses 20 trophies and a tripled one 40.
        lost = 20 * (defended - tripled) + 40 * tripled
        return (tag, start, 0, 0, defended, lost, tripled, None, 0)

    def board_of(rows: list[tuple[Any, ...]]) -> Any:
        # Every player is on the Live Leaderboard at 5,000.
        live = [(row[0], None, 5000) for row in rows]
        return api_dashboard._read_board(Rows(rows), NOW, live, {})[0].similar

    # 24 defenses at 5,400 (6 held) and 196 at 5,000 (168 held), 400 away.
    rows = (
        [player(f"#A{n}", 5400, 8, 6) for n in range(3)]
        + [player(f"#B{n}", 5000, 4, 1) for n in range(28)]
        + [player(f"#C{n}", 5000, 4, 0) for n in range(21)]
    )
    board = board_of(rows)

    # 5,400: 24 within 300, under 50, so no comparison rather than the 174
    # of 220 (79%) that widening to the 5,000 players would give.
    assert api_dashboard.similar_held(board, 5400) is None
    # 5,000: 196 within 300, short of 200 but at least 50, so those.
    assert api_dashboard.similar_held(board, 5000) == {
        "held": 168, "defenses": 196, "lost": 168 * 20 + 28 * 40,
    }
    # Unknown Reset trophies: no comparison.
    assert api_dashboard.similar_held(board, None) is None

    # With 8 more defenses at 5,520, 5,250 has none within 20 and 24 within
    # 150, then 220 within 250, so it stops short of 5,520 at 270.
    wider = board_of(rows + [player("#D", 5520, 8, 8)])
    assert api_dashboard.similar_held(wider, 5250) == {
        "held": 174, "defenses": 220, "lost": 174 * 20 + 46 * 40,
    }


def test_a_failed_board_read_waits_its_turn() -> None:
    class Down:
        """A live board whose read always fails, counting the tries."""

        tries = 0

        def current(self, _database: Any, _now: Any, **_wait: Any) -> Any:
            self.tries += 1
            raise TimeoutError

    live, clock = Down(), [0.0]
    board = api_dashboard.DashboardBoard(
        live, run=lambda read: read(), clock=lambda: clock[0]
    )
    # Every request on the first day finds no board; only the first reads.
    for _ in range(5):
        assert board.current(None, NOW) is None  # type: ignore[arg-type]
    assert live.tries == 1
    # Its turn comes again a minute later.
    clock[0] = api_dashboard.BOARD_SECONDS
    assert board.current(None, NOW) is None  # type: ignore[arg-type]
    assert live.tries == 2


def test_only_a_follow_up_waits_for_todays_board_and_not_past_its_wait() -> None:
    go = Event()

    class Live:
        """A Live Leaderboard read that finishes when the test lets it go,
        with one player at 5,000."""

        def current(self, _database: Any, _now: Any, **_wait: Any) -> Any:
            go.wait(10)
            return SimpleNamespace(rows=[("#2PP", None, 5000)])

    class NoLogs:
        """A connection with no log saved today."""

        def execute(self, _sql: str, _params: Any) -> NoLogs:
            return self

        def fetchall(self) -> list[tuple[Any, ...]]:
            return []

    database = SimpleNamespace(
        pool=SimpleNamespace(connection=lambda: nullcontext(NoLogs()))
    )
    board = api_dashboard.DashboardBoard(Live())  # type: ignore[arg-type]
    # The first request answers at once, without the board.
    asked = time.monotonic()
    assert board.current(database, NOW) is None  # type: ignore[arg-type]
    assert time.monotonic() - asked < 0.2
    # A follow-up waits for the read, but no longer than it may.
    asked = time.monotonic()
    assert board.current(database, NOW, wait=0.3) is None  # type: ignore[arg-type]
    assert 0.3 <= time.monotonic() - asked < 2
    # A follow-up waiting when the read finishes gets the board at once.
    with ThreadPoolExecutor(1) as pool:
        waiting = pool.submit(board.current, database, NOW, wait=5)
        time.sleep(0.1)
        go.set()
        found = waiting.result(timeout=5)
    assert found is not None
    assert api_dashboard.rank_range(found, "#2PP") == {"best": 1, "worst": 1}

    # A read due seconds before the Reset finishes after it: a follow-up
    # waiting on the new Legend day gets that day's board, not nothing.
    go.clear()
    reset = ranked_day_for(NOW).end
    late = api_dashboard.DashboardBoard(Live())  # type: ignore[arg-type]
    assert late.current(database, reset - timedelta(seconds=10)) is None  # type: ignore[arg-type]
    with ThreadPoolExecutor(1) as pool:
        waiting = pool.submit(
            late.current, database, reset + timedelta(seconds=5), wait=5
        )
        time.sleep(0.1)
        go.set()
        found = waiting.result(timeout=5)
    assert found is not None and found.day_start == reset


def test_only_a_follow_up_waits_for_its_players_projected_place(monkeypatch) -> None:
    """The projection is worked out after the board read, so a request
    gets the range at once and the projected place once it is ready, told
    to ask again until then; a follow-up waits while its player's place is
    worked out, but no longer than it may: also for a player new to the
    board, and across a Reset while the day before's is still worked out.
    One 10 minutes old, or from another Legend day, is not shown."""
    go = Event()
    rows = [("#2PP", None, 5000), ("#8PP", None, 5000)]

    class Live:
        """Players on 5,000 with every battle left."""

        def current(self, _database: Any, _now: Any, **_wait: Any) -> Any:
            return SimpleNamespace(rows=list(rows))

    class NoLogs:
        def execute(self, _sql: str, _params: Any) -> NoLogs:
            return self

        def fetchall(self) -> list[tuple[Any, ...]]:
            return []

        def fetchone(self) -> tuple[int]:
            return (1,)

    def compute(_function: Any, trophies: list[int], *_args: Any, **_kwargs: Any) -> list[int]:
        go.wait(10)
        # The second player is projected first; the first's 3rd place is
        # kept inside their outer range while two are on the board.
        return [3, 1, 2][: len(trophies)]

    # Examples are saved; what the calculation is given is the method's own test.
    monkeypatch.setattr(
        api_dashboard, "_projection_inputs",
        lambda _connection, _now, board, reports: (api_dashboard._ProjectionInputs(
            list(board.players),
            [api_dashboard._Known(player, 0, None) for player in board.players.values()],
            [None] * len(board.players), [], None, {},
        ), reports),
    )
    database = SimpleNamespace(
        pool=SimpleNamespace(connection=lambda: nullcontext(NoLogs()))
    )
    clock = [0.0]
    board = api_dashboard.DashboardBoard(
        Live(), clock=lambda: clock[0], compute=compute  # type: ignore[arg-type]
    )

    def ranks(tag: str, now: Any = NOW, wait: float = 0) -> tuple[Any, Any]:
        found = board.current(database, now, wait=2)  # type: ignore[arg-type]
        assert found is not None
        projection = board.projection(now, tag, wait=wait)
        return (api_dashboard.rank_range(found, tag),
                api_dashboard.projected_rank(found, projection, tag))

    def pending(tag: str, now: Any = NOW) -> bool:
        """Whether the dashboard is told to ask again for ``tag``'s place."""
        today = api_dashboard.get_player_today(database, board, tag, now=now)  # type: ignore[arg-type]
        return today["projected_rank_pending"]

    def followed_up(tag: str, now: Any = NOW) -> tuple[Any, Any]:
        """A follow-up waiting when the calculation finishes."""
        with ThreadPoolExecutor(1) as pool:
            waiting = pool.submit(ranks, tag, now, 5)
            time.sleep(0.1)
            go.set()
            return waiting.result(timeout=5)

    def read_at(now: Any) -> None:
        """Waits until the board read for ``now`` is shown."""
        deadline = time.monotonic() + 5
        while getattr(board.current(database, now), "computed_at", None) != now:  # type: ignore[arg-type]
            assert time.monotonic() < deadline
            time.sleep(0.01)

    two = {"best": 1, "worst": 2}
    asked = time.monotonic()
    assert ranks("#2PP") == (two, None)
    assert time.monotonic() - asked < 1
    assert pending("#2PP")
    asked = time.monotonic()
    assert ranks("#2PP", wait=0.3) == (two, None)
    assert 0.3 <= time.monotonic() - asked < 2
    assert followed_up("#8PP") == (two, 1)
    assert ranks("#2PP") == (two, 2)
    assert not pending("#2PP")

    # A player new to the board waits for the next calculation, not the last.
    three = {"best": 1, "worst": 3}
    go.clear()
    rows.append(("#9PP", None, 5000))
    later = NOW + timedelta(minutes=1)
    clock[0] = api_dashboard.BOARD_SECONDS
    read_at(later)
    assert pending("#9PP", later)
    assert followed_up("#9PP", later) == (three, 2)

    # At the Reset the new day's board is worked out right after the day
    # before's.
    go.clear()
    reset = ranked_day_for(NOW).end
    clock[0] = 2 * api_dashboard.BOARD_SECONDS
    read_at(reset - timedelta(seconds=2))
    assert followed_up("#2PP", reset + timedelta(seconds=1)) == (three, 3)

    # Not on another Legend day, nor once 10 minutes old.
    assert board.projection(NOW, "#2PP") is None
    clock[0] += api_dashboard.BOARD_MAX_AGE_SECONDS
    assert board.projection(reset + timedelta(seconds=1), "#2PP") is None


@pytest.mark.parametrize(("maybe_above", "shown"), [(900, [500, 1000]), (299, [])])
def test_odds_leave_out_finishes_the_rank_range_already_settles(
    maybe_above: int, shown: list[int]
) -> None:
    """The board is read again before its projection is worked out again. By
    then 200 players are out of #2PP's reach and ``maybe_above`` more are
    not, so 201st to 1,101st or 500th is left: Top 200 is impossible and, in
    the second case, Top 500 and Top 1,000 are certain."""
    ends = {f"#A{n}": api_dashboard._Ends(6000, 5900) for n in range(200)}
    ends |= {f"#B{n}": api_dashboard._Ends(5450, 5350) for n in range(maybe_above)}
    ends["#2PP"] = api_dashboard._Ends(5500, 5400)
    board = SimpleNamespace(
        ends=ends,
        best_ends=sorted(end.best for end in ends.values()),
        worst_ends=sorted(end.worst for end in ends.values()),
    )
    projection = SimpleNamespace(
        places={"#2PP": 190}, known={"#2PP": (None, 0, None)}, history=None,
        scored=SimpleNamespace(
            likely={"#2PP": (150, 400)},
            odds={"#2PP": tuple({"rank": rank, "percent": 60} for rank in (200, 500, 1000))},
        ),
    )

    card = api_dashboard._shown_projection(board, projection, "#2PP", None)  # type: ignore[arg-type]

    assert card["rank_range"] == {"best": 201, "worst": 201 + maybe_above}
    assert card["projected_rank"] == 201
    assert card["likely_range"] == {"best": 201, "worst": 400}
    assert [odd["rank"] for odd in card["milestone_odds"]] == shown
