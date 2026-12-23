"""End-to-end: the Live Leaderboard's shared copy around a Reset.

Saved game data goes through the real worker, which publishes the Reset's
Daily board; the Live Leaderboard, its search and public profiles' ranks then
read one shared copy of the board, which also names the Daily board
published at the last Reset, so a page and a public profile's days read each
player's place there without searching every published board again. A copy
is never served for a Legend day it was not read for, one 20 seconds old is
replaced in the background instead of making a visitor wait, it is still served while those reads fail or run late,
and one 10 minutes old is never served. A read still running at a Reset
delays the new day's read until it ends, but its failure adds no wait to it,
and a read that cannot start is retried like a failed one. Only the background read reads the
board, with 60 seconds instead of the API's 10: on 30 November 2026 every read
ran past 10 seconds under Season-end load and Live and Home showed no
standings for four hours. While the one read of a missing copy is slow, a few
visitors wait for it and the rest are refused as busy at once, so the health
checks still answer.
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import wait as wait_for
from datetime import timedelta

import psycopg
import pytest
from api_db_organization_support import create_owner
from domain_test_support import as_api_role, domain_database
from fastapi.testclient import TestClient
from group_comparison_postgres_support import link_player
from private_api_support import NOW_SECONDS, TS_CURRENT, signed_headers
from reset_scenarios_postgres_support import (
    SEASON,
    Battle,
    _ranked,
    _story,
    attacks,
    day,
    defenses,
)

from clashlens import api_accounts, api_leaderboard
from clashlens.api import create_app
from clashlens.api_db import ApiDatabase
from clashlens.shared_copy import CopyBusy

FIRST, SECOND, THIRD = "#2PP", "#8PP", "#9PP"


def test_live_board_copy_follows_the_reset_and_refreshes_in_the_background(
    database_url: str, archive_server, monkeypatch
) -> None:
    """Day 3 of the Season from 5 October 2026: FIRST and THIRD end tied at
    5,340 and SECOND at 5,100. On Day 4 SECOND attacks at 05:30 and FIRST at
    07:30."""
    day_3, day_4 = day(3), day(4)
    with domain_database(database_url) as connection_info:
        story = _story(connection_info, archive_server, monkeypatch, FIRST, SECOND, THIRD)
        # 8 defenses each, so no automatic loss changes the totals at Reset.
        story.players[FIRST].battles = attacks(day_3, 40, 40, 40) + defenses(day_3, *[10] * 8)
        story.players[SECOND].battles = attacks(day_3, 40) + defenses(day_3, *[30] * 8)
        story.players[THIRD].battles = attacks(day_3, 40, 40, 40, 40) + defenses(
            day_3, *[5] * 8)
        story.reset(day_3, {FIRST: (5300, SEASON), SECOND: (5300, SEASON),
                            THIRD: (5220, SEASON)})
        story.reads(day_4 - timedelta(minutes=10), {FIRST: 5340, SECOND: 5100, THIRD: 5340})
        story.run_worker()

        api = ApiDatabase(as_api_role(connection_info))
        owner = ApiDatabase(connection_info)
        clock = [0.0]
        late, refreshes, limits, fail_before = [False], [], [], [None]
        unstartable = [False]

        def start(work):
            if unstartable[0]:
                raise RuntimeError("can't start new thread")
            if late[0]:
                refreshes.append(work)
            else:
                work()

        read_live_board = api_leaderboard._read_live_board

        def timed_read(connection, now):
            limits.append(connection.execute("SHOW statement_timeout").fetchone()[0])
            if fail_before[0] is not None and now < fail_before[0]:
                raise psycopg.errors.QueryCanceled("canceling statement due to statement timeout")
            return read_live_board(connection, now)

        monkeypatch.setattr(api_leaderboard, "_read_live_board", timed_read)
        cache = api_leaderboard.LiveBoardCache(clock=lambda: clock[0], start=start)

        def live(now):
            board = api_leaderboard.get_live_leaderboard(
                api, limit=100, now=now, cache=cache)
            return {entry["tag"]: entry["trophies"] for entry in board["entries"]}

        try:
            before_reset = live(day_4 - timedelta(minutes=2))
            late[0] = True
            clock[0] = 25
            live(day_4 - timedelta(minutes=1))
            day_3_read = refreshes.pop()
            late[0] = False

            story.reset(day_4, {FIRST: (5340, SEASON), SECOND: (5100, SEASON),
                                THIRD: (5340, SEASON)})
            story.players[SECOND].battles.append(
                Battle(day_4 + timedelta(minutes=30), 40, True))
            story.reads(day_4 + timedelta(minutes=45), {SECOND: 5140})
            story.run_worker()
            unfinished = story.unfinished_jobs()
            daily = story.served_board()

            # A new Legend day: Day 3's late read fails, then Day 4's starts.
            clock[0] = 30
            fail_before[0] = day_4
            with ThreadPoolExecutor(max_workers=1) as pool:
                waiting = pool.submit(live, day_4 + timedelta(minutes=50))
                day_3_read()
                after_reset = waiting.result()
            fail_before[0] = None
            search = api_leaderboard.search_live_leaderboard(
                api, "Synthetic", now=day_4 + timedelta(minutes=50), cache=cache)

            # Public profiles take their ranks from the same copy.
            account_id = create_owner(owner)
            for tag in (FIRST, THIRD):
                link_player(owner, account_id, tag)
            cards = api_accounts.get_public_user(
                api, "groupowner", now=day_4 + timedelta(minutes=50), live_board=cache,
            )["verified_players"]
            searches = []
            execute = psycopg.Connection.execute

            def recording(connection, query, params=None, **kwargs):
                if "boundary_publication_generations" in str(query):
                    searches.append(str(query))
                return execute(connection, query, params, **kwargs)

            monkeypatch.setattr(psycopg.Connection, "execute", recording)
            places = {
                entry["tag"]: entry["reset_position"]
                for entry in api_leaderboard.get_live_leaderboard(
                    api, limit=100, now=day_4 + timedelta(minutes=50), cache=cache,
                )["entries"]
            }
            profile_places = {
                player["tag"]: player["reset_position"]
                for player in api_accounts.get_public_user_days(
                    api, "groupowner", now=day_4 + timedelta(minutes=50), live_board=cache,
                )["players"]
            }
            monkeypatch.setattr(psycopg.Connection, "execute", execute)
            with api.pool.connection() as connection:
                ranked_now = api_leaderboard.live_positions(
                    connection, [FIRST, SECOND, THIRD], now=day_4 + timedelta(minutes=50))

            with api.pool.connection() as connection:
                page_limit = connection.execute("SHOW statement_timeout").fetchone()[0]

            # FIRST's next reading lands; the copy is 25 seconds old, so the
            # next visitor still gets it at once and one background read follows.
            story.players[FIRST].battles.append(
                Battle(day_4 + timedelta(hours=2, minutes=30), 40, True))
            story.reads(day_4 + timedelta(hours=3), {FIRST: 5380})
            story.run_worker()
            later = day_4 + timedelta(hours=3, minutes=5)
            late[0] = True
            clock[0] = 55
            stale = live(later)
            clock[0] = 9 * 60 + 30
            running_late = live(later)
            queued = len(refreshes)
            fail_before[0] = later + timedelta(seconds=1)
            refreshes.pop()()
            late[0] = False
            clock[0] = 10 * 60 + 40
            with pytest.raises(CopyBusy):
                live(later)
            fail_before[0] = None
            clock[0] = 11 * 60 + 30
            refreshed = live(later)
            unstartable[0] = True
            clock[0] = 12 * 60
            not_started = live(later)
            unstartable[0] = False
            reads_before = len(limits)
            clock[0] = 12 * 60 + 25
            live(later)
            restarted = len(limits) - reads_before
        finally:
            api.close()
            owner.close()

    assert unfinished == []
    # The Reset's Daily board, from the saved days: Day 3's ends.
    assert _ranked(daily) == {FIRST: 5340, THIRD: 5340, SECOND: 5100}
    assert before_reset == {FIRST: 5340, THIRD: 5340, SECOND: 5100}
    # The copy read before the Reset is not served after it.
    assert after_reset == {FIRST: 5340, THIRD: 5340, SECOND: 5140}
    # Ranks are the same positions as ranking every tracked player afresh,
    # in the same tie order, for search and public profiles alike.
    assert sorted(ranked_now.values()) == [1, 2, 3] and ranked_now[SECOND] == 3
    assert {result["tag"]: result["rank"] for result in search["results"]} == ranked_now
    assert [(card["tag"], card["rank"]) for card in cards] == [
        (FIRST, ranked_now[FIRST]), (THIRD, ranked_now[THIRD])]
    assert places == {FIRST: 1, THIRD: 2, SECOND: 3}
    assert profile_places == {FIRST: 1, THIRD: 2}
    assert searches == []
    assert stale == running_late == after_reset
    assert queued == 1
    assert refreshed == {FIRST: 5380, THIRD: 5340, SECOND: 5140}
    assert not_started == refreshed and restarted == 1
    assert set(limits) == {"1min"} and page_limit == "10s"


def test_a_rebuilt_reset_board_moves_places_from_the_next_copy(
    database_url: str, archive_server, monkeypatch
) -> None:
    """On the Legend day ending 7 October 2026 each player attacks once for
    40, so FIRST ends at 5,340, THIRD at 5,240 and SECOND at 5,140. The Reset
    did not sweep THIRD, so its first board ranks the other two. THIRD's day
    is saved after it, and an hour later the worker rebuilds that board with
    THIRD second. The copy read before the rebuild keeps its places; the next
    one, 20 seconds later, moves THIRD and SECOND on the Live board and on a
    public profile alike, on the same Legend day."""
    start, end = day(2), day(3)
    with domain_database(database_url) as connection_info:
        story = _story(connection_info, archive_server, monkeypatch, FIRST, SECOND, THIRD)
        for player in story.players.values():
            player.battles = attacks(start, 40)
        story.reset(start, {FIRST: (5300, SEASON), SECOND: (5100, SEASON)})
        story.reads(end - timedelta(minutes=10), {FIRST: 5340, SECOND: 5140})
        story.reset(end, {FIRST: (5340, SEASON), SECOND: (5140, SEASON)})
        story.reads(end - timedelta(minutes=10), {THIRD: 5240})
        story.run_worker()
        first_board = story.served_board(end)

        owner = ApiDatabase(connection_info)
        try:
            account_id = create_owner(owner)
            for tag in (SECOND, THIRD):
                link_player(owner, account_id, tag)
        finally:
            owner.close()
        api = ApiDatabase(as_api_role(connection_info))
        clock = [0.0]
        cache = api_leaderboard.LiveBoardCache(
            clock=lambda: clock[0], start=lambda work: work())

        def places(now):
            board = api_leaderboard.get_live_leaderboard(api, limit=100, now=now, cache=cache)
            profile = api_accounts.get_public_user_days(
                api, "groupowner", now=now, live_board=cache)
            return tuple({row["tag"]: row["reset_position"] for row in rows}
                         for rows in (board["entries"], profile["players"]))

        try:
            before = places(end + timedelta(minutes=50))
            story.wait(timedelta(hours=1))
            rebuilt_board = story.served_board(end)
            later = end + timedelta(hours=2)
            clock[0] = 19
            same_copy = places(later)
            clock[0] = 21
            places(later)
            next_copy = places(later)
        finally:
            api.close()
        unfinished = story.unfinished_jobs()

    assert unfinished == []
    assert _ranked(first_board) == {FIRST: 5340, SECOND: 5140}
    assert _ranked(rebuilt_board) == {FIRST: 5340, THIRD: 5240, SECOND: 5140}
    assert before == same_copy == (
        {FIRST: 1, SECOND: 2, THIRD: None}, {SECOND: 2, THIRD: None})
    assert next_copy == ({FIRST: 1, THIRD: 2, SECOND: 3}, {THIRD: 2, SECOND: 3})


def test_a_slow_live_read_leaves_the_health_checks_answering(
    database_url: str, archive_server, monkeypatch
) -> None:
    """The first Live read after a restart is held until visitors have given
    up waiting for it, about 4 seconds, while 40 visitors ask for the board, as many as the API has request
    threads. Only one read runs; the first 8 visitors wait 4 seconds for it
    and are refused as busy, the other 32 are refused at once, and the health
    checks answer within the 3 seconds production allows them. Meanwhile a
    public profile's days, and an unknown profile, answer at once, the days
    with the same places on the Daily board saved at the last Reset as once
    the board is read: FIRST and THIRD, tied at 5,340, are first and second.
    Once the read ends, the next visitor gets its board. Day 3 as above, read
    50 minutes into Day 4."""
    day_3, day_4 = day(3), day(4)
    with domain_database(database_url) as connection_info:
        story = _story(connection_info, archive_server, monkeypatch, FIRST, SECOND, THIRD)
        story.players[FIRST].battles = attacks(day_3, 40, 40, 40) + defenses(day_3, *[10] * 8)
        story.players[SECOND].battles = attacks(day_3, 40) + defenses(day_3, *[30] * 8)
        story.players[THIRD].battles = attacks(day_3, 40, 40, 40, 40) + defenses(
            day_3, *[5] * 8)
        story.reset(day_3, {FIRST: (5300, SEASON), SECOND: (5300, SEASON),
                            THIRD: (5220, SEASON)})
        story.reads(day_4 - timedelta(minutes=10), {FIRST: 5340, SECOND: 5100, THIRD: 5340})
        story.reset(day_4, {FIRST: (5340, SEASON), SECOND: (5100, SEASON),
                            THIRD: (5340, SEASON)})
        story.run_worker()

        # The real read, held until the test lets it finish.
        read_live_board = api_leaderboard._read_live_board
        reading, release, reads = threading.Event(), threading.Event(), []

        def slow_read(connection, now):
            reads.append(now)
            reading.set()
            assert release.wait(30)
            return read_live_board(connection, now)

        monkeypatch.setattr(api_leaderboard, "_read_live_board", slow_read)
        owner = ApiDatabase(connection_info)
        try:
            account_id = create_owner(owner)
            for tag in (FIRST, THIRD):
                link_player(owner, account_id, tag)
        finally:
            owner.close()
        api = ApiDatabase(as_api_role(connection_info))
        app = create_app(api, keys={("typescript-website", "current"): TS_CURRENT},
                         clock=lambda: NOW_SECONDS, now=lambda: day_4 + timedelta(minutes=50))

        def get(target):
            started = time.monotonic()
            response = client.get(target, headers=signed_headers(target))
            return response.status_code, response.json(), time.monotonic() - started

        try:
            with TestClient(app) as client, ThreadPoolExecutor(max_workers=42) as pool:
                visitors = [pool.submit(get, "/v1/leaderboards/live")]
                assert reading.wait(10)
                visitors += [pool.submit(get, "/v1/leaderboards/live") for _ in range(39)]
                refused_at_once, _ = wait_for(visitors, timeout=3)
                health = [pool.submit(get, "/livez"), pool.submit(get, "/readyz")]
                answered, _ = wait_for(health, timeout=3)
                days_meanwhile = get("/v1/users/groupowner/days")
                nobody_meanwhile = get("/v1/users/nobody/days")
                answers = [visitor.result() for visitor in visitors]
                still_reading = not release.is_set() and len(reads) == 1
                release.set()
                after = get("/v1/leaderboards/live")
                days_after = get("/v1/users/groupowner/days")
        finally:
            release.set()
            api.close()

    assert len(answered) == 2
    assert [result[:2] for result in (h.result() for h in health)] == [
        (200, {"live": True}), (200, {"ready": True})]
    assert all(seconds < 3 for _status, _body, seconds in (h.result() for h in health))
    assert sorted(status for status, _body, _seconds in answers) == [503] * 40
    assert all(body == {"error": "busy"} for _status, body, _seconds in answers)
    assert len(refused_at_once) == 32
    waited = sorted(seconds for _status, _body, seconds in answers)[32:]
    assert len(waited) == 8 and all(3.9 < seconds < 5 for seconds in waited)
    assert still_reading
    assert after[0] == 200 and len(reads) == 1
    assert days_meanwhile[:2] == (200, days_after[1]) and days_meanwhile[2] < 3
    assert nobody_meanwhile[:2] == (404, {"error": "user_not_found"})
    assert nobody_meanwhile[2] < 3
    assert {player["tag"]: player["reset_position"]
            for player in days_after[1]["players"]} == {FIRST: 1, THIRD: 2}
    assert {e["tag"]: e["trophies"] for e in after[1]["entries"]} == {
        FIRST: 5340, THIRD: 5340, SECOND: 5100}
