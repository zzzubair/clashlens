"""The Discord bot while the Live board is slow to read, end to end: saved
game data through the real worker to a published Daily board, then the bot's
alert and summary loops, run as its own database role, sending to a fake
Discord. From 19 to 21 December 2026 the bot ranked every tracked player
inside each player read, which ran past its time limit near the Reset: 3
summaries and 11 alert rounds failed and were sent late."""

from __future__ import annotations

import asyncio
import threading
from datetime import timedelta

import psycopg
from discord_alerts_postgres_support import SITE, FakeDiscord, _summary_switch, _switch
from discord_bot_postgres_support import DISCORD_ID, _account, _verify
from domain_test_support import as_api_role, as_bot_role, domain_database
from freshness_metrics_postgres_support import seed_check
from reset_scenarios_postgres_support import (
    PREVIOUS_SEASON,
    SEASON,
    Battle,
    Player,
    Story,
    _tag,
    attacks,
    day,
    defenses,
    multiplayer,
)

from bot import picture
from bot.alerts import AlertLoop, AlertStore
from bot.store import Store
from bot.summaries import Summaries, SummaryLoop
from clashlens import api_db, api_leaderboard, league_days, reconciliation_db
from clashlens.api_db import ApiDatabase

DEFENDER = "#2PP"
# The fixture names a log row's opponent by its place in the log: DEFENDER's
# 10th and 11th battles are against these two.
CLIMBER, LEADER = f"#{_tag(10)}", f"#{_tag(11)}"
PLAYERS = [DEFENDER, CLIMBER, LEADER]


def test_a_slow_live_board_leaves_out_ranks_but_never_holds_back_a_dm(
    database_url: str, archive_server, monkeypatch
) -> None:
    """Day 2 ends with LEADER at 5,160, CLIMBER at 5,060 and DEFENDER at
    4,960. On Day 3, CLIMBER attacks DEFENDER while the board cannot be read:
    the Day 2 summary, the alert and its picture still go out, the last two
    without a rank. Once the board can be read, CLIMBER takes 3 attacks to
    5,180 and LEADER attacks DEFENDER: that alert, the first in 25 seconds,
    shows LEADER 2nd, not 1st as in the bot's copy of the board, and its
    picture DEFENDER 3rd. While the board cannot be read again, the bot shows
    the ranks it last read, but none once that copy turns 10 minutes old,
    even while a reply waits for a newer one. A player who leaves the board
    after the copy was read shows no rank."""
    day_2, day_3 = day(2), day(3)
    now = day_3 + timedelta(hours=6)
    with domain_database(database_url) as connection_info:
        story = Story(connection_info, archive_server, monkeypatch,
                      {tag: Player(tag) for tag in PLAYERS})
        # 8 defenses each, so no automatic loss changes the totals at Reset.
        for player in story.players.values():
            player.battles = attacks(day_2, 40) + defenses(day_2, *[10] * 8)
        ends = {DEFENDER: 4960, CLIMBER: 5060, LEADER: 5160}
        story.reset(day_2, {tag: (end + 40, SEASON) for tag, end in ends.items()})
        story.reads(day_2 + timedelta(minutes=20), {tag: end + 40 for tag, end in ends.items()})
        story.run_worker()
        story.reads(day_3 - timedelta(minutes=10), ends)
        story.reset(day_3, {tag: (end, SEASON) for tag, end in ends.items()})
        story.reads(day_3 + timedelta(minutes=20), ends)
        story.run_worker()
        story.wait(timedelta(hours=1))

        # A statement stops after 2 seconds, not 10, and before its wait for
        # a lock does, so a locked table is a read that runs past its limit.
        monkeypatch.setattr(api_db, "API_STATEMENT_TIMEOUT", "2s")
        monkeypatch.setattr(api_db, "API_LOCK_TIMEOUT", "50s")
        monkeypatch.setattr(api_leaderboard, "LIVE_BOARD_FIRST_WAIT_SECONDS", 0.5)
        owner = ApiDatabase(connection_info)
        api = ApiDatabase(as_api_role(connection_info))
        bot = ApiDatabase(as_bot_role(connection_info))
        slow = psycopg.connect(connection_info)
        clock, reads, passes = [0.0], [], [0.0]

        def start(work):
            reads.append(work)
            clock[0] += passes[0]
            threading.Thread(target=work, daemon=True).start()

        discord, summaries = FakeDiscord(), FakeDiscord()
        drawn: list[dict] = []
        draw = picture.draw
        monkeypatch.setattr(
            "bot.picture.draw", lambda day, dark: drawn.append(day) or draw(day, dark)
        )
        try:
            mine = _account(owner, "discord", DISCORD_ID, "drift")
            _verify(owner, mine, DEFENDER)
            assert _switch(api, mine, DEFENDER, True) == 200
            assert _summary_switch(api, mine, DEFENDER, True) == 200
            store = Store(bot)
            store.live_board = api_leaderboard.LiveBoardCache(
                clock=lambda: clock[0], start=start)
            alerts = AlertLoop(AlertStore(bot, store), discord, SITE, now=lambda: now)
            confirmed = asyncio.run(alerts.tick())
            story.players[DEFENDER].battles.append(
                Battle(day_3 + timedelta(hours=1), -30, False))
            story.read(DEFENDER, day_3 + timedelta(hours=2))
            # The worker queues the day under way by the real clock, long past Day 3.
            reconciliation_db.enqueue_reconciliation(
                owner, player_tag=DEFENDER, day_start=day_3, now=now, request_key="day-3")
            story.run_worker()

            # Only the Live board reads this table.
            slow.execute("LOCK TABLE live_attack_tallies IN ACCESS EXCLUSIVE MODE")
            summarised = asyncio.run(
                SummaryLoop(Summaries(bot, store, SITE, now=lambda: now), summaries).tick())
            reads_by_summary = len(reads)
            while_slow = asyncio.run(alerts.tick())
            asyncio.run(alerts.tick())
            pictures_while_slow = len(discord.pictures)
            slow.rollback()
            store.live_board.current(bot, now, wait=None)
            first = {tag: store.player_page(tag, now)["rank"] for tag in PLAYERS}

            story.players[CLIMBER].battles += [
                *multiplayer(day_3 + timedelta(hours=1), 1),
                *attacks(day_3 + timedelta(hours=1), 40, 40, 40),
            ]
            story.reads(day_3 + timedelta(hours=5), {CLIMBER: 5180})
            story.players[DEFENDER].battles.append(
                Battle(day_3 + timedelta(hours=3), -20, False))
            story.read(DEFENDER, day_3 + timedelta(hours=5))
            story.run_worker()
            reconciliation_db.enqueue_reconciliation(
                owner, player_tag=DEFENDER, day_start=day_3, now=now, request_key="day-3-later")
            story.run_worker()
            clock[0] = 25
            asyncio.run(alerts.tick())
            asyncio.run(alerts.tick())
            pictures_once_read = len(discord.pictures)
            with owner.pool.connection() as connection:
                ranked_afresh = api_leaderboard.live_positions(connection, PLAYERS, now=now)
            second = {tag: store.player_page(tag, now)["rank"] for tag in PLAYERS}

            slow.execute("LOCK TABLE live_attack_tallies IN ACCESS EXCLUSIVE MODE")
            clock[0] = 50
            slow_again = store.player_page(LEADER, now)["rank"]
            slow.rollback()
            store.live_board.current(bot, now, stale_wait=30)

            # The copy from 50 is 599 seconds old when the reply starts to
            # wait and 603 when it stops.
            slow.execute("LOCK TABLE live_attack_tallies IN ACCESS EXCLUSIVE MODE")
            clock[0], passes[0] = 649, 4
            expired_while_waiting = store.player_page(LEADER, now)["rank"]
            passes[0] = 0
            slow.rollback()
            copy = store.live_board.current(bot, now, wait=None)

            def rank_after(change: str, tag: str) -> int | None:
                with owner.pool.connection() as connection:
                    changed = connection.execute(change, {
                        "tag": tag, "now": now, "last_season": str(int(PREVIOUS_SEASON.timestamp())),
                    }).rowcount
                assert changed > 0
                return store.player_page(tag, now)["rank"]

            # As the worker takes a week out of Legend I: its days first.
            with owner.pool.connection() as connection:
                leader_id = connection.execute(
                    "SELECT id FROM players WHERE normalized_tag = %s", (LEADER,)).fetchone()[0]
                league_days.withdraw(owner, connection, leader_id, [SEASON])
            left = [
                rank_after(
                    "UPDATE player_profile_versions SET current_league_season_id = %(last_season)s"
                    " WHERE normalized_tag = %(tag)s", CLIMBER),
                rank_after(
                    "UPDATE player_league_weeks SET league = 'below_legend_i', entry = NULL"
                    " WHERE player_id = (SELECT id FROM players WHERE normalized_tag = %(tag)s)",
                    LEADER),
                rank_after(
                    "UPDATE players SET active = false WHERE normalized_tag = %(tag)s", DEFENDER),
            ]
            with owner.pool.connection() as connection:
                connection.execute(
                    "UPDATE players SET active = true WHERE normalized_tag = %s", (DEFENDER,))
            back = store.player_page(DEFENDER, now)["rank"]
            with owner.pool.connection() as connection:
                seed_check(connection, DEFENDER, "profile", None, not_found=now)
            left.append(store.player_page(DEFENDER, now)["rank"])
        finally:
            slow.close()
            bot.close()
            api.close()
            owner.close()

    assert (confirmed, summarised, while_slow, pictures_while_slow) == (1, 1, 1, 1)
    assert reads_by_summary == 0
    [(_, summary)] = summaries.sent
    assert "# 🌍 #3   🏆 4,960" in summary.text
    first_alert, second_alert = [reply.text for _, reply in discord.sent[1:]]
    assert "Attacker stats" in first_alert and "🎯" in first_alert
    assert "🌍" not in first_alert
    assert ([defense["trophies"] for defense in drawn[0]["defenses"]], drawn[0]["rank"]) == (
        [-30], None)
    assert first == {LEADER: 1, CLIMBER: 2, DEFENDER: 3}
    assert "🌍 **#2**" in second_alert
    assert second == ranked_afresh == {CLIMBER: 1, LEADER: 2, DEFENDER: 3}
    assert (pictures_once_read, drawn[1]["rank"]) == (2, 3)
    assert (slow_again, expired_while_waiting) == (2, None)
    assert copy.positions(PLAYERS) == second
    assert (left, back) == ([None] * 4, 3)
