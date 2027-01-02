from __future__ import annotations

import json
import threading
import time
from datetime import timedelta
from urllib.parse import urlencode

import pytest
from api_db_public_ops_support import NOW, seed_profile
from api_migration_support import migrated_production_database
from domain_test_support import as_api_role, seed_attacks
from fastapi.testclient import TestClient
from freshness_metrics_postgres_support import seed_check
from private_api_support import NOW_SECONDS, TS_CURRENT, signed_headers

from clashlens import analytics, api_leaderboard, api_players
from clashlens.analytics import tie_order_key
from clashlens.api import create_app
from clashlens.api_db import ApiDatabase
from clashlens.domain import ranked_day_for
from clashlens.shared_copy import (
    SHARED_COPY_FIRST_WAITERS,
    SHARED_COPY_WAIT_SECONDS,
    CopyBusy,
    SharedCopy,
)


@pytest.fixture()
def board_database(database_url: str):
    with migrated_production_database(
        database_url, include_compact_collector=True
    ) as connection_info:
        database = ApiDatabase(connection_info)
        try:
            alphabet = "0289PYLQGRJCUV"
            for index in range(105):
                tag = "#P" + alphabet[index // 14] + alphabet[index % 14]
                seed_profile(database, tag, 6000)
            yield database
        finally:
            database.close()


def test_shared_copy_reaches_visitors_failures_only_once_too_old(capsys):
    clock = [0.0]
    refreshes = []
    reads = []
    failing = [False]

    def read(_database, now):
        reads.append(now)
        if failing[0]:
            raise RuntimeError("database unavailable")
        return len(reads)

    copy = SharedCopy(
        read,
        key=lambda now: ranked_day_for(now).start,
        seconds=30,
        longest=60,
        name="test_copy",
        clock=lambda: clock[0],
        start=refreshes.append,
    )
    assert copy.current(None, NOW) == 1
    # The background read fails: the copy is still served, not read again
    # before its 30-second wait is over.
    clock[0] = 31
    failing[0] = True
    assert copy.current(None, NOW) == 1
    refreshes.pop()()
    assert '"event": "test_copy", "status": "refresh_failed"' in capsys.readouterr().out
    assert copy.current(None, NOW) == 1
    assert refreshes == []
    # Too old to serve: the visitor's own read fails, as with no copy at all.
    clock[0] = 60
    with pytest.raises(RuntimeError):
        copy.current(None, NOW)
    failing[0] = False
    assert copy.current(None, NOW) == 4
    # That read ends the wait: the copy is read again in the background
    # once 30 seconds old.
    clock[0] = 90
    assert copy.current(None, NOW) == 4
    assert len(refreshes) == 1
    # A new Legend day is read at once, even within the 30 seconds.
    assert copy.current(None, NOW + timedelta(days=1)) == 5
    # A background read started for the old day does not replace the new one.
    refreshes.pop()()
    assert copy.current(None, NOW + timedelta(days=1)) == 5
    assert len(reads) == 5


def test_no_visitor_waits_long_for_a_shared_copy_read_under_way():
    clock = [0.0]
    started, release = threading.Event(), threading.Event()
    reads = []

    def read(_database, _now):
        reads.append(clock[0])
        if len(reads) == 1:
            started.set()
            assert release.wait(10)
            raise RuntimeError("canceling statement due to statement timeout")
        return len(reads)

    copy = SharedCopy(read, key=lambda _now: None, seconds=20, longest=30,
                      name="test_copy", clock=lambda: clock[0], start=lambda _read: None)
    first: list[object] = []
    reader = threading.Thread(target=lambda: first.append(_outcome(copy.current, NOW)))
    reader.start()
    assert started.wait(5)
    # No copy yet and the first visitor's read is slow: the next visitor is
    # refused as busy at once instead of holding a request thread for it.
    waited = time.monotonic()
    with pytest.raises(CopyBusy):
        copy.current(None, NOW)
    assert time.monotonic() - waited < SHARED_COPY_WAIT_SECONDS + 0.5
    # A background reader (no request thread) still waits for it.
    background: list[object] = []
    behind = threading.Thread(
        target=lambda: background.append(_outcome(copy.current, NOW, wait=None)))
    behind.start()
    time.sleep(0.3)
    release.set()
    reader.join(5)
    behind.join(5)
    # The slow read failed for its own visitor only; the one behind it read
    # again, and later visitors share that copy.
    assert first == ["RuntimeError"] and background == [2]
    assert copy.current(None, NOW) == 2 and len(reads) == 2


def _outcome(current, now, **wait):
    try:
        return current(None, now, **wait)
    except Exception as error:  # noqa: BLE001 - the test compares outcomes
        return type(error).__name__


def test_a_copy_read_only_in_the_background_lets_few_requests_wait_for_it():
    release = threading.Event()

    def read(_database, _now):
        assert release.wait(10)
        return "copy"

    copy = SharedCopy(read, key=lambda _now: None, seconds=20, longest=30,
                      name="test_copy", first_wait=10)
    outcomes: list[object] = []
    waiting = [
        threading.Thread(target=lambda: outcomes.append(_outcome(copy.current, NOW)))
        for _request in range(SHARED_COPY_FIRST_WAITERS)
    ]
    for request in waiting:
        request.start()
    until = time.monotonic() + 5
    while copy._first_waiters < SHARED_COPY_FIRST_WAITERS and time.monotonic() < until:
        time.sleep(0.01)
    # The next request is refused at once, keeping request threads free.
    refused = time.monotonic()
    with pytest.raises(CopyBusy):
        copy.current(None, NOW)
    assert time.monotonic() - refused < 0.5
    release.set()
    for request in waiting:
        request.join(5)
    assert outcomes == ["copy"] * SHARED_COPY_FIRST_WAITERS


@pytest.mark.parametrize(
    ("seconds", "waited", "failed_at"),
    [
        (60, [60, 120, 240, 300, 300, 300], [60, 120, 240, 480, 780, 1080]),
        (3600, [3600] * 6, [3600, 7200, 10800, 14400, 18000, 21600]),
    ],
)
def test_shared_copy_waits_longer_after_each_failed_background_read(
    capsys, seconds, waited, failed_at
):
    """The wait starts at the copy's own refresh interval and doubles after
    each further failure up to 5 minutes, but is never shorter than that
    interval: a copy read once an hour tries once an hour while it fails."""
    clock = [0.0]
    refreshes = []
    reads = []
    failing = [True]

    def read(_database, _now):
        reads.append(clock[0])
        if failing[0] and len(reads) > 1:
            raise RuntimeError("canceling statement due to statement timeout")
        return len(reads)

    copy = SharedCopy(
        read,
        key=lambda _now: None,
        seconds=seconds,
        longest=24 * 60 * 60,
        name="test_copy",
        clock=lambda: clock[0],
        start=refreshes.append,
    )
    assert copy.current(None, NOW) == 1

    def failed_reads_and_waits():
        waits = []
        for _attempt in range(6):
            # Every request while a read waits gets the copy and starts none.
            while True:
                assert copy.current(None, NOW) == 1
                if refreshes:
                    break
                clock[0] += 1
            refreshes.pop()()
            ended = clock[0]
            for _request in range(50):
                assert copy.current(None, NOW) == 1
            assert refreshes == []
            out = capsys.readouterr().out
            assert out.count('"status": "refresh_failed"') == 1
            assert '"error": "RuntimeError"' in out and "statement" not in out
            waits.append((ended, json.loads(out)["retry_in_seconds"]))
        return waits

    clock[0] = seconds
    assert failed_reads_and_waits() == list(zip(failed_at, waited, strict=True))
    # A read that succeeds ends the wait: the copy is fresh for its interval
    # and the next failure waits that interval again.
    failing[0] = False
    clock[0] += waited[-1]
    assert copy.current(None, NOW) == 1
    refreshes.pop()()
    assert copy.current(None, NOW) == 8
    clock[0] += seconds - 1
    assert copy.current(None, NOW) == 8 and refreshes == []
    clock[0] += 1
    assert copy.current(None, NOW) == 8
    failing[0] = True
    refreshes.pop()()
    assert json.loads(capsys.readouterr().out)["retry_in_seconds"] == seconds
    assert len(reads) == 9


def test_search_keeps_whole_board_tie_ranks_and_focus_tracks_moves(board_database):
    database = board_database
    board = api_leaderboard.get_live_leaderboard(database, limit=200, now=NOW)
    target = board["entries"][102]
    # All 105 share 6,000 trophies: each row is a tie, with its own rank.
    assert all(entry["tied"] for entry in board["entries"])
    with database.pool.connection() as connection:
        connection.execute(
            "UPDATE player_profile_versions SET name = %s WHERE normalized_tag = %s",
            ("Nova 100%_winner", target["tag"]),
        )
    for query in ("nova", "100%_", target["tag"].lower(), target["tag"][1:]):
        found = api_leaderboard.search_live_leaderboard(database, query, now=NOW)
        assert found["results"] == [
            {
                "tag": target["tag"],
                "name": "Nova 100%_winner",
                "rank": 103,
                "trophies": 6000,
            }
        ]
        assert found["exact_tag"] == (target["tag"] if query.startswith("#") else None)
    focused = api_leaderboard.get_live_leaderboard(
        database, limit=100, now=NOW, focus_tag=target["tag"]
    )
    assert focused["page"] == 2
    assert focused["focus_neighbors"] == 5
    assert min(e["position"] for e in focused["entries"]) == 103 - focused["focus_neighbors"]
    assert [entry["position"] for entry in focused["entries"]] == list(range(98, 106))
    assert focused["entries"][5]["tag"] == target["tag"]
    with database.pool.connection() as connection:
        connection.execute(
            "UPDATE player_profile_versions SET trophies = 7000 WHERE normalized_tag = %s",
            (target["tag"],),
        )
    moved = api_leaderboard.get_live_leaderboard(
        database, limit=100, offset=100, now=NOW, focus_tag=target["tag"]
    )
    assert moved["page"] == 1
    assert moved["entries"][0]["tag"] == target["tag"]
    assert moved["entries"][0]["position"] == 1
    # Alone on 7,000 it is no longer a tie; the rest still are.
    assert [entry["tied"] for entry in moved["entries"][:3]] == [False, True, True]
    assert len(moved["entries"]) == 100


def test_home_and_rankings_share_one_live_board(board_database):
    database = board_database
    clock = [0.0]
    late, refreshes = [False], []

    def start(work):
        if late[0]:
            refreshes.append(work)
        else:
            work()

    cache = api_leaderboard.LiveBoardCache(clock=lambda: clock[0], start=start)
    home = api_leaderboard.get_live_leaderboard(database, limit=25, now=NOW, cache=cache)
    target = home["entries"][24]["tag"]
    with database.pool.connection() as connection:
        connection.execute(
            "UPDATE player_profile_versions SET trophies = 7000 WHERE normalized_tag = %s",
            (target,),
        )
    clock[0] = 19.9
    rankings = api_leaderboard.get_live_leaderboard(
        database, limit=100, now=NOW, cache=cache
    )
    assert rankings["entries"][:25] == home["entries"]
    assert refreshes == []
    # At 20 seconds old it is still served at once while one background read runs.
    clock[0] = 20.0
    late[0] = True
    expired = api_leaderboard.get_live_leaderboard(database, limit=100, now=NOW, cache=cache)
    api_leaderboard.get_live_leaderboard(database, limit=100, now=NOW, cache=cache)
    assert expired["entries"][:25] == home["entries"]
    assert len(refreshes) == 1
    refreshes.pop()()
    late[0] = False
    later = api_leaderboard.get_live_leaderboard(database, limit=100, now=NOW, cache=cache)
    assert later["entries"][0]["tag"] == target
    assert later["entries"][0]["trophies"] == 7000
    assert refreshes == []
    # A board read before a Reset is read again after it, within 30 seconds.
    climber = later["entries"][1]["tag"]
    with database.pool.connection() as connection:
        connection.execute(
            "UPDATE player_profile_versions SET trophies = 7100 WHERE normalized_tag = %s",
            (climber,),
        )
    after_reset = api_leaderboard.get_live_leaderboard(
        database,
        limit=100,
        now=ranked_day_for(NOW).end + timedelta(seconds=5),
        cache=cache,
    )
    assert (after_reset["entries"][0]["tag"], after_reset["entries"][0]["trophies"]) == (
        climber,
        7100,
    )
    # A new Season is read at once: these profiles still name the old one.
    next_season = api_leaderboard.get_live_leaderboard(
        database, limit=100, now=NOW + timedelta(days=28), cache=cache
    )
    assert next_season["total_entries"] == 0
    assert next_season["season_reset_pending"] == 105


def test_search_then_focus_read_the_same_cached_board(board_database):
    database = board_database
    clock = [0.0]
    late, refreshes = [False], []

    def start(work):
        if late[0]:
            refreshes.append(work)
        else:
            work()

    cache = api_leaderboard.LiveBoardCache(clock=lambda: clock[0], start=start)
    api_leaderboard.get_live_leaderboard(database, limit=25, now=NOW, cache=cache)
    late[0] = True
    seed_profile(database, "#PQQ", 7000)
    with database.pool.connection() as connection:
        connection.execute(
            "UPDATE player_profile_versions SET trophies = 6500 WHERE normalized_tag = '#P22'"
        )

    def search_then_focus(query):
        found = api_leaderboard.search_live_leaderboard(
            database, query, now=NOW, cache=cache
        )
        for result in found["results"]:
            focused = api_leaderboard.get_live_leaderboard(
                database, limit=100, now=NOW, focus_tag=result["tag"], cache=cache
            )
            entry = next(e for e in focused["entries"] if e["tag"] == result["tag"])
            assert (entry["position"], entry["trophies"]) == (
                result["rank"],
                result["trophies"],
            )
        return found

    clock[0] = 29.9
    assert search_then_focus("#PQQ") == {
        "exact_tag": None, "has_more": False, "results": []
    }
    assert search_then_focus("#P22")["results"][0]["trophies"] == 6000
    assert len(search_then_focus("Player")["results"]) == 20
    # Once the background read the stale copy started is done, both read its board.
    refreshes.pop()()
    found = search_then_focus("#PQQ")
    assert found["exact_tag"] == "#PQQ"
    assert [(r["rank"], r["trophies"]) for r in found["results"]] == [(1, 7000)]
    assert search_then_focus("#P22")["results"][0]["rank"] == 2


def test_equal_trophies_follow_season_attack_destruction(board_database, monkeypatch):
    database = board_database
    season_start = ranked_day_for(NOW).season_start
    # Per tag, the destruction of each attack this Season: 100% over one;
    # 80% over four beats 80% over two; three zero-star attacks at 0% beat
    # none at all.
    seeded = {"#P22": [100], "#P28": [100, 60, 80, 80], "#P29": [100, 60], "#P2P": [0, 0, 0]}
    with database.pool.connection() as connection:
        ids = dict(connection.execute("SELECT normalized_tag, id FROM players").fetchall())
        for tag, destructions in seeded.items():
            seed_attacks(
                connection,
                ids[tag],
                [(season_start + timedelta(days=day), d) for day, d in enumerate(destructions)],
            )
        # An attack from the previous Season does not count.
        seed_attacks(connection, ids["#P2Y"], [(season_start - timedelta(days=1), 100)])
    before = api_leaderboard.get_live_leaderboard(database, limit=200, now=NOW)
    monkeypatch.setattr(analytics, "_next_live_tally_at", float("-inf"))
    analytics.refresh_live_attack_tallies(database, now=NOW)
    reader = ApiDatabase(as_api_role(database.pool.conninfo))
    try:
        board = api_leaderboard.get_live_leaderboard(reader, limit=200, now=NOW)
        found = api_leaderboard.search_live_leaderboard(reader, "#P2P", now=NOW)
        with reader.pool.connection() as connection:
            positions = api_leaderboard.live_positions(connection, ["#P28"], now=NOW)
    finally:
        reader.close()

    tags = [entry["tag"] for entry in board["entries"]]
    assert tags[:4] == ["#P22", "#P28", "#P29", "#P2P"]
    # The Daily board's order for the same counts; before any count, the tag hash.
    counts = {tag: (len(values), sum(values)) for tag, values in seeded.items()}
    assert tags == sorted(tags, key=lambda tag: tie_order_key(*counts.get(tag, (0, 0)), tag))
    assert [entry["tag"] for entry in before["entries"]] == sorted(
        tags, key=lambda tag: tie_order_key(0, 0, tag)
    )
    assert board["ordering_rule_version"] == "tracked-trophies-attack-destruction-v2"
    assert found["results"][0]["rank"] == 4
    assert positions == {"#P28": 2}
    # Positions taken from the shared board follow the same tie order.
    reader = ApiDatabase(as_api_role(database.pool.conninfo))
    try:
        shared = api_leaderboard.LiveBoardCache().current(reader, NOW)
    finally:
        reader.close()
    assert shared.positions(["#P22", "#P28", "#P29", "#P2P", "#PQQ"]) == {
        "#P22": 1, "#P28": 2, "#P29": 3, "#P2P": 4
    }

    # Battles moved out of the Season leave a player with no attacks.
    with database.pool.connection() as connection, connection.transaction():
        connection.execute("SET LOCAL session_replication_role = replica")
        connection.execute(
            "UPDATE legend_battles SET ranked_day_start = %s WHERE attacker_player_id = %s",
            (season_start - timedelta(days=1), ids["#P22"]),
        )
    monkeypatch.setattr(analytics, "_next_live_tally_at", float("-inf"))
    analytics.refresh_live_attack_tallies(database, now=NOW)
    moved = api_leaderboard.get_live_leaderboard(database, limit=200, now=NOW)
    assert [entry["tag"] for entry in moved["entries"]][:3] == ["#P28", "#P29", "#P2P"]


def test_a_live_board_page_shows_one_moment(board_database, monkeypatch):
    """The first visitor sees one player, so the second visitor's page checks
    that player's days and then reads the next one's. Days saved between the
    two show on the third visit, for both players."""
    database = board_database
    cache = api_leaderboard.LiveBoardCache()
    whole = api_leaderboard.get_live_leaderboard(database, limit=200, now=NOW)
    first, second = (entry["tag"] for entry in whole["entries"][:2])

    def save_day(gain: int) -> None:
        with database.pool.connection() as connection:
            connection.execute(
                """
                INSERT INTO api_player_daily_logs (
                    player_id, ranked_day_start, version, state, coverage,
                    attack_count, attack_gain, defense_count, defense_loss
                ) SELECT id, %s, %s, 'Live', 'partial', 8, %s, 8, 0
                  FROM players WHERE normalized_tag = ANY(%s)
                """,
                (ranked_day_for(NOW).start, 10 + gain, gain, [first, second]),
            )

    def changes(limit: int) -> dict[str, int]:
        board = api_leaderboard.get_live_leaderboard(
            database, limit=limit, now=NOW, cache=cache)
        shown = {entry["tag"]: entry["today_change"] for entry in board["entries"]}
        return {tag: shown[tag] for tag in (first, second) if tag in shown}

    class SavedMeanwhile(dict):
        def __getitem__(self, tag):
            save_day(2)
            return super().__getitem__(tag)

    save_day(1)
    assert changes(1) == {first: 1}
    known = api_leaderboard.KeptResetDays.known
    with monkeypatch.context() as patch:
        patch.setattr(
            api_leaderboard.KeptResetDays, "known",
            lambda kept, *asked: SavedMeanwhile(known(kept, *asked)),
        )
        assert changes(200) == {first: 1, second: 1}
    assert changes(200) == {first: 2, second: 2}


def test_search_hides_not_found_inactive_and_unaccepted_players(board_database):
    database = board_database
    hidden = ("#P00", "#P02", "#P08")
    with database.pool.connection() as connection:
        seed_check(connection, hidden[0], "profile", None, not_found=NOW)
        connection.execute(
            "UPDATE players SET active = false WHERE normalized_tag = %s", (hidden[1],)
        )
        connection.execute(
            "UPDATE player_profile_versions SET source_contract_state = 'quarantined' "
            "WHERE normalized_tag = %s",
            (hidden[2],),
        )
    board = api_leaderboard.get_live_leaderboard(database, limit=200, now=NOW)
    for tag in hidden:
        assert api_leaderboard.search_live_leaderboard(database, tag, now=NOW)["results"] == []
        assert (
            api_leaderboard.get_live_leaderboard(
                database, limit=100, now=NOW, focus_tag=tag
            )
            is None
        )
    results = api_leaderboard.search_live_leaderboard(database, "Player", now=NOW)
    assert results["has_more"] is True
    assert len(results["results"]) == 20
    assert results["results"] == [
        {
            "tag": entry["tag"],
            "name": entry["name"],
            "rank": entry["position"],
            "trophies": entry["trophies"],
        }
        for entry in board["entries"][:20]
    ]
    assert board["total_entries"] == 102
    with database.pool.connection() as connection:
        connection.execute(
            "UPDATE collector_response_state SET last_success_at = %s + interval '1 second' "
            "WHERE identity_key = %s",
            (NOW, hidden[0]),
        )
    assert (
        api_leaderboard.search_live_leaderboard(database, hidden[0], now=NOW)["exact_tag"]
        == hidden[0]
    )


def test_leaderboard_search_and_focus_require_signed_requests(board_database):
    app = create_app(
        board_database,
        keys={("typescript-website", "current"): TS_CURRENT},
        clock=lambda: NOW_SECONDS,
        now=lambda: NOW,
    )
    search = "/v1/leaderboards/live/search?" + urlencode({"q": "#p00"})
    focus = "/v1/leaderboards/live?" + urlencode({"limit": 100, "focus_tag": "#P00"})
    with TestClient(app) as client:
        for target in (search, focus):
            assert client.get(target).status_code == 401
            response = client.get(target, headers=signed_headers(target))
            assert response.status_code == 200
        assert (
            client.get(search, headers=signed_headers(search)).json()["exact_tag"]
            == "#P00"
        )
        for query in (" ", "x" * 81):
            target = "/v1/leaderboards/live/search?" + urlencode({"q": query})
            assert client.get(target, headers=signed_headers(target)).status_code == 422
        for target in (
            "/v1/leaderboards/live?focus_tag=bad",
            "/v1/leaderboards/frozen?focus_tag=%23P00",
        ):
            assert client.get(target, headers=signed_headers(target)).status_code == 422


def test_focus_keeps_neighbors_across_page_edges(board_database):
    board = api_leaderboard.get_live_leaderboard(board_database, limit=200, now=NOW)

    def window(rank):
        focused = api_leaderboard.get_live_leaderboard(
            board_database,
            limit=100,
            now=NOW,
            focus_tag=board["entries"][rank - 1]["tag"],
        )
        return focused["page"], [entry["position"] for entry in focused["entries"]]

    assert window(101) == (2, list(range(96, 106)))
    assert window(100) == (1, list(range(1, 106)))
    assert window(50) == (1, list(range(1, 101)))


def test_only_hash_tags_select_and_name_matches_stay_listed(board_database):
    with board_database.pool.connection() as connection:
        connection.execute(
            "UPDATE player_profile_versions SET name = 'p00' WHERE normalized_tag = '#P02'"
        )
    board = api_leaderboard.get_live_leaderboard(board_database, limit=200, now=NOW)
    ranks = {entry["tag"]: entry["position"] for entry in board["entries"]}
    found = api_leaderboard.search_live_leaderboard(board_database, "p00", now=NOW)
    assert found["exact_tag"] is None
    assert [entry["tag"] for entry in found["results"]] == sorted(
        ("#P00", "#P02"), key=ranks.get
    )
    found = api_leaderboard.search_live_leaderboard(board_database, "#p00", now=NOW)
    assert found["exact_tag"] == "#P00"
    assert [entry["tag"] for entry in found["results"]] == ["#P00"]
    with board_database.pool.connection() as connection:
        connection.execute(
            "UPDATE player_profile_versions SET name = '#Nova' WHERE normalized_tag = '#P08'"
        )
    found = api_leaderboard.search_live_leaderboard(board_database, "#nova", now=NOW)
    assert found["exact_tag"] is None
    assert [entry["tag"] for entry in found["results"]] == ["#P08"]
    with board_database.pool.connection() as connection:
        connection.execute(
            "UPDATE player_profile_versions SET name = 'ΟΣ' WHERE normalized_tag = '#P09'"
        )
    found = api_leaderboard.search_live_leaderboard(board_database, "Σ", now=NOW)
    assert [entry["tag"] for entry in found["results"]] == ["#P09"]
    assert (
        api_leaderboard.search_live_leaderboard(board_database, "nobody", now=NOW)["results"]
        == []
    )


def test_players_waiting_for_their_season_reset_stay_off_the_live_board(
    database_url: str,
):
    from datetime import UTC, datetime, timedelta

    season_start = datetime(2026, 10, 5, 5, tzinfo=UTC)
    old_season = str(int((season_start - timedelta(days=28)).timestamp()))
    with migrated_production_database(
        database_url, include_compact_collector=True
    ) as connection_info:
        database = ApiDatabase(connection_info)
        try:
            read_at = season_start + timedelta(minutes=10)
            for tag, trophies in (
                ("#PP0", 6400), ("#PP2", 5000), ("#PP8", 5040), ("#PP9", 4900)
            ):
                seed_profile(database, tag, trophies, observed_at=read_at)

            def name_season(tag, season, trophies=None):
                with database.pool.connection() as connection:
                    connection.execute(
                        "UPDATE player_profile_versions SET"
                        " current_league_season_id = %s,"
                        " trophies = coalesce(%s, trophies) WHERE normalized_tag = %s",
                        (season, trophies, tag),
                    )

            name_season("#PP0", old_season)
            name_season("#PP9", old_season)
            # #PP8's 5,040 on the Season's first day comes from one recorded attack.
            with database.pool.connection() as connection:
                # A public day names its Legend I week; its row is left out.
                connection.execute("SET LOCAL session_replication_role = replica")
                connection.execute(
                    """
                    INSERT INTO api_player_daily_logs (
                        player_id, ranked_day_start, ranked_day_end, version,
                        state, coverage, net_trophy_change, attack_gain,
                        defense_loss, attack_count, defense_count, week_start, league
                    )
                    SELECT id, %s, %s, 1, 'Live', 'partial', 40, 40, 0, 1, 0,
                           clashlens_week_start(%s), 'legend_i'
                    FROM players WHERE normalized_tag = '#PP8'
                    """,
                    (season_start, season_start + timedelta(days=1), season_start),
                )
            now = season_start + timedelta(minutes=20)

            def ranks():
                board = api_leaderboard.get_live_leaderboard(
                    database, limit=100, now=now
                )
                found = api_leaderboard.search_live_leaderboard(
                    database, "Player", now=now
                )["results"]
                assert [(r["tag"], r["rank"]) for r in found] == [
                    (e["tag"], e["position"]) for e in board["entries"]
                ]
                return board, [e["tag"] for e in board["entries"]]

            def waiting(tag):
                with database.pool.connection() as page_connection:
                    page = api_players.read_player_page(
                        page_connection, tag, now=now, freshness_seconds=900
                    )
                labels = [q["label"] for q in page["screen_ready"]["data_quality"]]
                notice = "Waiting for this player's Season reset" in labels
                assert page["season_reset_pending"] is notice
                return notice

            board, tags = ranks()
            assert tags == ["#PP8", "#PP2"]
            assert board["total_entries"] == 2
            assert board["tracked_population"] == 4
            assert board["season_reset_pending"] == 2
            for tag in ("#PP0", "#PP9"):
                assert api_leaderboard.search_live_leaderboard(
                    database, tag, now=now
                )["results"] == []
                assert api_leaderboard.get_live_leaderboard(
                    database, limit=100, now=now, focus_tag=tag
                ) is None
            focused = api_leaderboard.get_live_leaderboard(
                database, limit=100, now=now, focus_tag="#PP2"
            )
            assert [e["tag"] for e in focused["entries"]] == ["#PP8", "#PP2"]
            metrics = api_leaderboard.live_freshness_metrics(database, now=now)
            assert metrics["entries"] == 2
            assert [waiting(tag) for tag in ("#PP0", "#PP2")] == [True, False]

            # Once the player's profile names the new Season, they rank again.
            name_season("#PP0", str(int(season_start.timestamp())), 5000)
            board, tags = ranks()
            assert sorted(tags[1:]) == ["#PP0", "#PP2"] and tags[0] == "#PP8"
            assert board["season_reset_pending"] == 1
            assert not waiting("#PP0")

            # The minutes before the Reset still belong to the old Season.
            now = season_start - timedelta(minutes=1)
            for tag in ("#PP2", "#PP8"):
                name_season(tag, old_season)
            name_season("#PP0", old_season, 6400)
            assert ranks()[1] == ["#PP0", "#PP8", "#PP2", "#PP9"]

            # A weekly Monday Reset inside a Season changes nothing.
            now = season_start - timedelta(days=7) + timedelta(minutes=20)
            assert ranks()[1] == ["#PP0", "#PP8", "#PP2", "#PP9"]
            assert not waiting("#PP0")
        finally:
            database.close()


def test_first_day_trophies_from_before_the_reset_wait_for_the_season_reset(
    database_url: str,
):
    from datetime import UTC, datetime, timedelta


    season_start = datetime(2026, 10, 5, 5, tzinfo=UTC)
    old_season = str(int((season_start - timedelta(days=28)).timestamp()))
    new_season = str(int(season_start.timestamp()))
    # (profile Season, trophies now, frozen September final trophies or None,
    #  day 1 recorded net change and attack count or None)
    players = {
        "#PH1": (new_season, 5000, 5957, None),  # reset by the game
        "#PH2": (old_season, 5957, 5957, None),  # still names September
        "#PH3": (new_season, 5957, 5957, None),  # names October, old trophies
        "#P50": (new_season, 5000, 5000, None),  # finished September on 5,000
        "#PMV": (new_season, 5040, 5957, (40, 1)),  # battled since the Reset
        # Missing from the frozen board, old trophies and no battles today.
        "#PNF": (new_season, 5745, None, None),
        # One recorded attack cannot explain 120 trophies.
        "#PXB": (new_season, 5120, None, (40, 1)),
    }
    with migrated_production_database(
        database_url, include_compact_collector=True
    ) as connection_info:
        database = ApiDatabase(connection_info)
        try:
            for tag, (season, trophies, _frozen, _day) in players.items():
                seed_profile(
                    database, tag, trophies, observed_at=season_start + timedelta(minutes=10)
                )
            with database.pool.connection() as connection:
                snapshot_id = connection.execute(
                    """
                    INSERT INTO leaderboard_snapshots (
                        snapshot_kind, boundary_at, version, ordering_rule_version,
                        freshness_rule_version, state, measured_coverage,
                        stale_entry_count, published_at
                    ) VALUES ('frozen', %s, 1, 'test', 'test', 'published', 1, 0, %s)
                    RETURNING id
                    """,
                    (season_start, season_start),
                ).fetchone()[0]
                position = 0
                for tag, (season, _trophies, frozen, day) in players.items():
                    connection.execute(
                        "UPDATE player_profile_versions SET current_league_season_id = %s"
                        " WHERE normalized_tag = %s",
                        (season, tag),
                    )
                    if day is not None:
                        # A public day names its Legend I week; its row is left out.
                        connection.execute("SET LOCAL session_replication_role = replica")
                        connection.execute(
                            """
                            INSERT INTO api_player_daily_logs (
                                player_id, ranked_day_start, ranked_day_end,
                                version, state, coverage, net_trophy_change,
                                attack_gain, defense_loss, attack_count,
                                defense_count, week_start, league
                            )
                            SELECT id, %s, %s, 1, 'Live', 'partial', %s, %s, 0,
                                   %s, 0, clashlens_week_start(%s), 'legend_i'
                            FROM players WHERE normalized_tag = %s
                            """,
                            (
                                season_start,
                                season_start + timedelta(days=1),
                                day[0],
                                day[0],
                                day[1],
                                season_start,
                                tag,
                            ),
                        )
                        connection.execute("SET LOCAL session_replication_role = origin")
                    if frozen is None:
                        continue
                    position += 1
                    connection.execute(
                        """
                        INSERT INTO leaderboard_snapshot_entries (
                            snapshot_id, position, player_id, trophies,
                            trophy_observation_id, trophy_observed_at,
                            observation_age_seconds, freshness, confidence, tie_hash
                        )
                        SELECT %s, %s, player_id, %s, observation_id, %s, 0,
                               'fresh', 'confirmed', repeat('0', 64)
                        FROM player_profile_versions WHERE normalized_tag = %s
                        """,
                        (snapshot_id, position, frozen, season_start, tag),
                    )

            def check(now, waiting):
                board = api_leaderboard.get_live_leaderboard(
                    database, limit=100, now=now
                )
                assert sorted(e["tag"] for e in board["entries"]) == sorted(
                    set(players) - waiting
                )
                assert board["season_reset_pending"] == len(waiting)
                found = api_leaderboard.search_live_leaderboard(
                    database, "Player", now=now
                )["results"]
                assert {r["tag"] for r in found} == set(players) - waiting
                known = api_players.search_known_players(
                    database, "Player", now=now, freshness_seconds=900
                )
                # The header search's held copy decides the same way.
                assert api_players.search_known_players(
                    database, "Player", now=now, freshness_seconds=900,
                    names=api_players.KnownPlayerNames(),
                ) == known
                assert {r["tag"] for r in known if r["season_reset_pending"]} == waiting
                assert all(
                    r["trophies"] is None for r in known if r["season_reset_pending"]
                )
                for tag in players:
                    with database.pool.connection() as page_connection:
                        page = api_players.read_player_page(
                            page_connection, tag, now=now, freshness_seconds=900
                        )
                    labels = [q["label"] for q in page["screen_ready"]["data_quality"]]
                    pending = "Waiting for this player's Season reset" in labels
                    assert (page["season_reset_pending"], pending) == (
                        tag in waiting,
                        tag in waiting,
                    )
                with database.pool.connection() as connection:
                    ids = connection.execute(
                        "SELECT id, normalized_tag, NULL, NULL, NULL FROM players"
                    ).fetchall()
                    cards = api_players.player_cards(connection, ids, now=now)
                    shared = api_players.player_cards(connection, ids, now=now, ranks=False)
                    api_players.rank_cards(
                        shared, api_leaderboard.LiveBoardCache().current(database, now).positions
                    )
                    assert shared == cards
                assert {c["tag"] for c in cards if c["season_reset_pending"]} == waiting

            # Day 1: the frozen September trophies, other than 5,000, still
            # wait, and so do trophies the day's recorded battles cannot explain.
            check(
                season_start + timedelta(minutes=20), {"#PH2", "#PH3", "#PNF", "#PXB"}
            )
            # Day 2 compares the Season id alone.
            check(season_start + timedelta(days=1, minutes=20), {"#PH2"})
            # The header search's copy held from the Season's last Legend day
            # is served after the opening Reset with every player waiting.
            names = api_players.KnownPlayerNames(start=lambda read: read())
            names.current(database, season_start - timedelta(minutes=10))
            held = api_players.search_known_players(
                database, "Player", now=season_start + timedelta(minutes=20),
                freshness_seconds=900, names=names,
            )
            assert {r["tag"] for r in held} == set(players)
            assert all(r["season_reset_pending"] for r in held)
            assert all(r["trophies"] is None for r in held)
        finally:
            database.close()
