"""End to end: the rank predictor, from saved game data through the real
worker's maintenance to the Legend day card's API response and the
morning-after comparison with the published Daily board. The place and range
follow each player's recent form, move with every battle and are checked
against what really happened, without holding up the Reset's boards.

``FORM`` is what each player's attacks win and their defenses lose, every
day. ``LEVEL`` is the total their form brings all of them to today. ``NOW`` is
09:00 UTC, one of the hours whose predictions are graded.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Self

import numpy as np
import psycopg
from dashboard_bases_postgres_support import Facing
from domain_test_support import as_api_role, domain_database
from reconciliation_postgres_support import _processor
from reset_scenarios_postgres_support import (
    SEASON,
    Battle,
    Story,
    _story,
    attacks,
    day,
    defenses,
)

from clashlens import (
    api_dashboard,
    boundary,
    projected_place,
    queue_refresh,
    rank_history,
    rank_predictor,
    worker,
)
from clashlens.api_db import ApiDatabase
from clashlens.stage_metrics import StageMetrics

STRONG, WEAK = "#2PP", "#8PP"
PEERS = ("#9PP", "#QPP", "#CPP", "#UPP", "#VPP", "#YPP")
TAGS = (STRONG, WEAK, *PEERS)
FORM = {tag: (30, 30) for tag in PEERS} | {STRONG: (40, 20), WEAK: (16, 40)}
LEVEL = 5600
TODAY = day(5)
NOW = TODAY + timedelta(hours=4)
MORNING_AFTER = day(6) + timedelta(hours=2, minutes=10)


def _finished_days(story: Story) -> None:
    """Day 1, on which nobody plays, then Days 2 to 4, on which everyone plays
    all 16 battles in their form and climbs or falls to ``LEVEL``."""
    trophies = {tag: LEVEL - 24 * (gain - loss) for tag, (gain, loss) in FORM.items()}
    story.reset(day(1), {tag: (trophies[tag], SEASON) for tag in TAGS})
    for start in (day(2), day(3), day(4)):
        story.reset(start, {tag: (trophies[tag], SEASON) for tag in TAGS})
        for tag, (gain, loss) in FORM.items():
            story.players[tag].battles += (
                attacks(start, *[gain] * 8) + defenses(start, *[loss] * 8)
            )
            trophies[tag] += 8 * (gain - loss)
        story.reads(start + timedelta(hours=23, minutes=45), trophies)
        story.run_worker()


def _this_morning(story: Story) -> None:
    """Everyone starts today on ``LEVEL`` and has the same 2 attacks and 2
    defenses behind them by 09:00."""
    story.reset(TODAY, {tag: (LEVEL, SEASON) for tag in TAGS})
    for player in story.players.values():
        player.battles += attacks(TODAY, 30, 30) + defenses(TODAY, 30, 30)
    story.reads(NOW - timedelta(minutes=5), dict.fromkeys(TAGS, LEVEL))
    story.run_worker()


def _battles_known_at_once(connection_info: str) -> None:
    """Production saves a battle a median 1.3-1.7 minutes after it ends
    (12 October 2026); this worker ran weeks later."""
    with psycopg.connect(connection_info) as connection:
        connection.execute(
            """
            UPDATE legend_battles AS battle SET created_at = seen.at
            FROM (
                SELECT battle_id, min(battle_timestamp) + interval '2 minutes' AS at
                FROM battle_evidence GROUP BY battle_id
            ) AS seen
            WHERE seen.battle_id = battle.id
            """
        )


class Maintenance:
    """The real worker's maintenance timer, one turn at a time at ``at``,
    without the twice-daily recheck, which follows the real clock."""

    def __init__(self, connection_info: str, archive_server, monkeypatch) -> None:
        self.database, _ = _processor(connection_info, archive_server)
        self.timer = worker.TimedMaintenance(self.database, StageMetrics())
        self.monkeypatch = monkeypatch
        monkeypatch.setattr(queue_refresh, "due_recheck_slot", lambda _connection, _now: None)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_error: object) -> None:
        self.timer.close()
        self.database.close()

    def turn(self, at: datetime) -> None:
        for module in (projected_place, rank_history, rank_predictor):
            self.monkeypatch.setattr(module, "_now", lambda: at)
        for module in (projected_place, rank_history):
            self.monkeypatch.setattr(module, "_next_refresh_at", float("-inf"))
        self.monkeypatch.setattr(rank_predictor, "_next_accuracy_at", float("-inf"))
        self.timer.next_reevaluation_at = float("-inf")
        self.timer.run_due()


def _rows(connection_info: str, query: str, *params: object) -> list[tuple]:
    with psycopg.connect(connection_info) as connection:
        return connection.execute(query, params).fetchall()


def _card(
    api: ApiDatabase, board: api_dashboard.DashboardBoard, tag: str, now: datetime = NOW
) -> dict:
    return api_dashboard.get_player_today(
        api, board, tag, now=now, board_wait=api_dashboard.BOARD_WAIT_SECONDS
    )


def _shown(card: dict) -> tuple[int, dict[str, int]]:
    return card["projected_rank"], card["likely_range"]


def test_form_decides_a_tied_morning_and_the_finished_day_grades_it(
    database_url: str, archive_server, monkeypatch, fixed_clock
) -> None:
    """At 09:00 STRONG, WEAK and six others are level: the same trophies,
    battles and attacks on the days before. The 7-day method cannot tell
    STRONG from WEAK; their form can. Then WEAK's three triples arrive after
    the board was read, and their next visit already counts them while
    everyone else's card stays as it was. The next Reset's board grades the
    09:00 predictions, and a newer version of it grades them again.

    The history is read a day a turn, never in the Reset's quiet hours, and
    until it is built the card keeps the 7-day place, without a Likely
    range. The last Reset's board is still waiting when the reading starts:
    the first turn starts its build while older days are left to read.

    The worker and the database share the story's clock, as a day under way
    is saved only while it lasts."""
    with domain_database(database_url, clock=fixed_clock) as connection_info:
        story = _story(
            connection_info, archive_server, monkeypatch, *TAGS, wall_clock=fixed_clock
        )
        _finished_days(story)
        with monkeypatch.context() as waiting:
            waiting.setattr(boundary, "past_reset_build_waits", lambda *_: True)
            _this_morning(story)
        _battles_known_at_once(connection_info)
        newest_board = """
            SELECT max(boundary_at) FROM leaderboard_snapshots
            WHERE snapshot_kind = 'frozen' AND state = 'published'
        """
        published = [_rows(connection_info, newest_board)[0][0]]
        read_days = "SELECT ranked_day_start FROM rank_predictor_days ORDER BY 1 DESC"
        built = "SELECT as_of_day, cardinality(player_ids) FROM rank_predictor_history"
        api = ApiDatabase(as_api_role(connection_info))
        try:
            with Maintenance(connection_info, archive_server, monkeypatch) as maintenance:
                with monkeypatch.context() as waiting:
                    waiting.setattr(boundary, "past_reset_build_waits", lambda *_: True)
                    maintenance.turn(TODAY + timedelta(minutes=10))
                turns = [_rows(connection_info, read_days)]
                maintenance.turn(NOW)
                turns.append(_rows(connection_info, read_days))
                story.run_jobs(*story.jobs("build_snapshot"))
                published.append(_rows(connection_info, newest_board)[0][0])
                for _ in range(3):
                    maintenance.turn(NOW)
                    turns.append(_rows(connection_info, read_days))
                before = _rows(connection_info, built)
                without = _card(api, api_dashboard.DashboardBoard(), STRONG)
                maintenance.turn(NOW)
            history = _rows(connection_info, built)
            board = api_dashboard.DashboardBoard()
            morning = {tag: _card(api, board, tag) for tag in TAGS}

            story.players[WEAK].battles += [
                Battle(NOW - timedelta(minutes=minutes), 40, True) for minutes in (12, 9, 6)
            ]
            story.read(WEAK, NOW - timedelta(minutes=1))
            story.run_worker()
            visit = {tag: _card(api, board, tag) for tag in TAGS}
        finally:
            api.close()

        for tag, (gain, loss) in FORM.items():
            left = 3 if tag == WEAK else 6
            story.players[tag].battles += [
                Battle(TODAY + timedelta(hours=6 + n), gain, True) for n in range(left)
            ] + [
                Battle(TODAY + timedelta(hours=6 + n, minutes=30), -loss, False)
                for n in range(6)
            ]
        final = {
            tag: LEVEL + (3 * 40 + 3 * gain if tag == WEAK else 6 * gain) - 6 * loss
            for tag, (gain, loss) in FORM.items()
        }
        story.reads(TODAY + timedelta(hours=23, minutes=45), final)
        story.reset(day(6), {tag: (final[tag], SEASON) for tag in TAGS})
        story.reads(day(6) + timedelta(minutes=20), final)
        story.run_worker()
        grades = (
            "SELECT ranked_day_start, slot, model_version, players, median_miss,"
            " in_likely_range, snapshot_id FROM rank_predictor_accuracy"
        )
        with Maintenance(connection_info, archive_server, monkeypatch) as maintenance:
            maintenance.turn(MORNING_AFTER)
            graded = _rows(connection_info, grades)
            with psycopg.connect(connection_info) as connection:
                connection.execute(
                    "UPDATE rank_predictor_accuracy SET median_miss = 99, snapshot_id ="
                    " (SELECT min(id) FROM leaderboard_snapshots)"
                )
            maintenance.turn(MORNING_AFTER)
            regraded = _rows(connection_info, grades)
        ended = dict(_rows(
            connection_info,
            """
            SELECT player.normalized_tag, entry.position
            FROM leaderboard_snapshot_entries AS entry
            JOIN players AS player ON player.id = entry.player_id
            WHERE snapshot_id = (
                SELECT id FROM leaderboard_snapshots
                WHERE snapshot_kind = 'frozen' AND state = 'published' AND boundary_at = %s
                ORDER BY version DESC LIMIT 1
            )
            """, day(6),
        ))

    assert published == [day(4), TODAY]
    assert turns == [
        [],
        [(day(3),)],
        [(day(4),), (day(3),)],
        [(day(4),), (day(3),), (day(2),)],
        [(day(4),), (day(3),), (day(2),), (day(1),)],
    ]
    assert before == []
    assert history == [(day(4), len(TAGS))]
    assert {card["open_defenses"] for card in morning.values()} == {6}
    assert without["projected_rank"] is not None
    assert without["likely_range"] is None and without["milestone_odds"] is None

    assert morning[STRONG]["projected_rank"] < min(
        morning[tag]["projected_rank"] for tag in PEERS
    )
    assert morning[WEAK]["projected_rank"] > max(
        morning[tag]["projected_rank"] for tag in PEERS
    )
    for card in (*morning.values(), *visit.values()):
        outer, likely, place = (
            card["rank_range"], card["likely_range"], card["projected_rank"]
        )
        assert outer["best"] <= likely["best"] <= place <= likely["worst"] <= outer["worst"]

    assert visit[WEAK]["projected_rank"] < morning[WEAK]["projected_rank"]
    assert {tag: _shown(card) for tag, card in visit.items() if tag != WEAK} == {
        tag: _shown(card) for tag, card in morning.items() if tag != WEAK
    }

    assert ended[STRONG] == 1 and ended[WEAK] == len(TAGS)
    misses = sorted(abs(morning[tag]["projected_rank"] - ended[tag]) for tag in TAGS)
    inside = [
        morning[tag]["likely_range"]["best"] <= ended[tag]
        <= morning[tag]["likely_range"]["worst"] for tag in TAGS
    ]
    assert [row[:-1] for row in graded] == [(
        TODAY, 16, rank_predictor.MODEL_VERSION, len(TAGS),
        (misses[3] + misses[4]) / 2, np.float32(sum(inside) / len(TAGS)),
    )]
    assert regraded == graded


def test_a_visit_orders_equal_trophies_by_when_their_battle_ended(
    database_url: str, archive_server, monkeypatch, fixed_clock
) -> None:
    """By 15:00 everyone has finished level, but HIT's log was last read
    before their 8th defense, reported at 14:00. RAIDER's own log says that
    attack ended at 14:00:30, LATER's last attack ended at 14:01 and RAIDER's
    last defense after 14:02. When HIT's log arrives their next visit places
    them 3rd, as the next read of the whole board does, not ahead of LATER,
    where a defense ending 155 seconds after its report would."""
    raider, hit, later, *_ = PEERS
    last = TODAY + timedelta(hours=9)
    now = last + timedelta(hours=1)
    ended = last + timedelta(seconds=30)
    with domain_database(database_url, clock=fixed_clock) as connection_info:
        story = _story(
            connection_info, archive_server, monkeypatch, *TAGS, wall_clock=fixed_clock
        )
        _finished_days(story)
        story.reset(TODAY, {tag: (LEVEL, SEASON) for tag in TAGS})
        own = {tag: (attacks(TODAY, *[30] * 8), defenses(TODAY, *[30] * 8)) for tag in TAGS}
        own[raider][0][-1] = Battle(ended, 30, True)
        own[raider][1][-1] = Battle(last + timedelta(minutes=2), -30, False)
        own[later][0][-1] = Battle(last + timedelta(minutes=1), 30, True)
        own[hit][1][-1:] = []
        for tag, sides in own.items():
            story.players[tag].battles += [battle for side in sides for battle in side]
        for tag, faced in ((raider, {ended: hit}), (hit, {last: raider})):
            story.players[tag] = Facing(tag, story.players[tag].battles, faced=faced)
        story.reads(last - timedelta(minutes=5), {hit: LEVEL + 30})
        story.reads(last + timedelta(minutes=10), {tag: LEVEL for tag in TAGS if tag != hit})
        story.run_worker()
        _battles_known_at_once(connection_info)
        with Maintenance(connection_info, archive_server, monkeypatch) as maintenance:
            for _ in range(6):
                maintenance.turn(now)
        api = ApiDatabase(as_api_role(connection_info))
        try:
            board = api_dashboard.DashboardBoard()
            before = _card(api, board, hit, now)
            story.players[hit].battles.append(Battle(last, -30, False))
            story.read(hit, now - timedelta(minutes=1))
            story.run_worker()
            visit = _card(api, board, hit, now)
            whole = _card(api, api_dashboard.DashboardBoard(), hit, now)
        finally:
            api.close()

    assert [card["open_defenses"] for card in (before, visit, whole)] == [1, 0, 0]
    assert _shown(visit) == _shown(whole) == (3, {"best": 3, "worst": 3})


def test_history_follows_a_corrected_board_and_survives_a_failed_build(
    database_url: str, archive_server, monkeypatch, capsys
) -> None:
    """A day is read again once a newer board replaced the one it was read
    from over 6 hours ago, and a day 31 days back is dropped. A build that
    fails leaves the last history in place for the dashboard, and the next
    turn builds it."""
    with domain_database(database_url) as connection_info:
        story = _story(connection_info, archive_server, monkeypatch, *TAGS)
        _finished_days(story)
        story.reset(TODAY, {tag: (LEVEL, SEASON) for tag in TAGS})
        _battles_known_at_once(connection_info)

        def boards() -> list[tuple]:
            return _rows(
                connection_info,
                "SELECT ranked_day_start, snapshot_id FROM rank_predictor_days ORDER BY 1",
            )

        def built_at() -> datetime:
            return _rows(connection_info, "SELECT built_at FROM rank_predictor_history")[0][0]

        with Maintenance(connection_info, archive_server, monkeypatch) as maintenance:
            for _ in range(6):
                maintenance.turn(NOW)
            read, first = boards(), built_at()
            newest = read[-1][1]
            with psycopg.connect(connection_info) as connection:
                connection.execute(
                    """
                    INSERT INTO rank_predictor_days (
                        ranked_day_start, snapshot_id, player_ids, trophies, counts, pace
                    ) SELECT %s, snapshot_id, player_ids, trophies, counts, pace
                    FROM rank_predictor_days WHERE ranked_day_start = %s
                    """, (TODAY - timedelta(days=31), day(4)),
                )
                older = "UPDATE rank_predictor_days SET snapshot_id = %s, built_at = %s" \
                        " WHERE ranked_day_start = %s"
                connection.execute(older, (read[0][1], NOW - timedelta(hours=5), day(4)))
            maintenance.turn(NOW)
            too_soon = boards()
            with psycopg.connect(connection_info) as connection:
                connection.execute(older, (read[0][1], NOW - timedelta(hours=7), day(4)))
            with monkeypatch.context() as broken:
                broken.setattr(rank_history, "count_day", lambda *_: 1 / 0)
                capsys.readouterr()
                maintenance.turn(NOW)
                said = capsys.readouterr().out
                failed = boards(), built_at()
            maintenance.turn(NOW)
            corrected = boards()
            maintenance.turn(NOW)
            last = built_at()

    assert read[-1][0] == day(4) and too_soon == [*read[:-1], (day(4), read[0][1])]
    assert failed == (too_soon, first)
    assert {
        "event": "worker_maintenance", "status": "failed", "task": "rank_history",
        "error": "ZeroDivisionError",
    } in [json.loads(line) for line in said.splitlines() if line.startswith("{")]
    assert corrected == [*read[:-1], (day(4), newest)]
    assert last > first
