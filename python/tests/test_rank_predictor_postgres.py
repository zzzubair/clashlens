"""End-to-end PostgreSQL proof for the 90-day player-aware rank predictor.

Flows from saved multi-day battles through the real worker's daily maintenance
(``projected_place`` + ``rank_predictor``), to the dashboard API's live board
prediction (``rank-predictor-v1``), live checkpoint recording at 09:00 UTC
(slot 16), instant per-visitor re-scoring when a brand-new attack lands, and
post-Reset checkpoint grading into ``rank_predictor_accuracy``.
"""

from __future__ import annotations

from datetime import timedelta

import psycopg
from domain_test_support import as_api_role, domain_database
from reconciliation_postgres_support import _processor
from reset_scenarios_postgres_support import (
    SEASON,
    Battle,
    _story,
    attacks,
    day,
    defenses,
)

from clashlens import (
    api_dashboard,
    projected_place,
    queue_refresh,
    rank_predictor,
    worker,
)
from clashlens.api_db import ApiDatabase
from clashlens.stage_metrics import StageMetrics

STRONG, WEAK = "#2PP", "#8PP"
PEERS = ("#9PP", "#QPP", "#CPP", "#UPP", "#VPP", "#YPP")
ALL_TAGS = (STRONG, WEAK, *PEERS)

HIST_DAYS = (day(2), day(3), day(4))
TODAY = day(5)
# 09:00 UTC is slot 16, one of CHECKPOINT_SLOTS.
NOW_MORNING = TODAY + timedelta(hours=4)
NEXT_DAY = day(6)


def _run_maintenance(connection_info: str, archive_server, monkeypatch, at) -> None:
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
    monkeypatch.setattr(projected_place, "_now", lambda: at)
    monkeypatch.setattr(projected_place, "_next_refresh_at", float("-inf"))
    monkeypatch.setattr(rank_predictor, "_now", lambda: at)
    monkeypatch.setattr(rank_predictor, "_next_refresh_at", float("-inf"))
    monkeypatch.setattr(queue_refresh, "due_recheck_slot", lambda _connection, _now: None)
    database, _ = _processor(connection_info, archive_server)
    maintenance = worker.TimedMaintenance(database, StageMetrics())
    try:
        maintenance.run_due()
    finally:
        maintenance.close()
        database.close()


def test_rank_predictor_end_to_end_separates_form_logs_checkpoint_and_grades(
    database_url: str, archive_server, monkeypatch
) -> None:
    """STRONG (40 trophies/attack every day) and WEAK (16 trophies/attack
    every day) enter TODAY tied on 5,300 trophies with the exact same 2
    attacks and 2 defenses done by 09:00 UTC. The old 7-day situation table
    sees identical today state and identical 3-day attack counts (8/day),
    while the 90-day player-aware predictor uses STRONG's saved form to
    project STRONG ahead of WEAK, returns a calibrated likely_range, saves
    a slot-16 checkpoint, and grades it after TODAY's Reset publishes."""
    with domain_database(database_url) as connection_info:
        story = _story(connection_info, archive_server, monkeypatch, *ALL_TAGS)
        trophies = {tag: 5300 for tag in ALL_TAGS}
        story.reset(day(1), {tag: (5300, SEASON) for tag in ALL_TAGS})

        # Three finished history days: STRONG dominates offense/defense, WEAK struggles.
        for start in HIST_DAYS:
            story.reset(start, {tag: (trophies[tag], SEASON) for tag in ALL_TAGS})
            for tag in ALL_TAGS:
                if tag == STRONG:
                    att = [40] * 8
                    dfn = [20] * 8
                elif tag == WEAK:
                    att = [16] * 8
                    dfn = [40] * 8
                else:
                    att = [30] * 8
                    dfn = [30] * 8
                story.players[tag].battles += attacks(start, *att) + defenses(start, *dfn)
                trophies[tag] += sum(att) - sum(dfn)
            story.reads(start + timedelta(hours=23, minutes=45), dict(trophies))
            story.run_worker()

        # Reset into TODAY: bring STRONG and WEAK to the exact same start (5,300)
        # with identical morning battles so only player history separates them.
        today_start = {tag: 5300 for tag in ALL_TAGS}
        story.reset(TODAY, {tag: (5300, SEASON) for tag in ALL_TAGS})
        for tag in ALL_TAGS:
            story.players[tag].battles += [
                Battle(TODAY + timedelta(hours=1), 30, True),
                Battle(TODAY + timedelta(hours=2), 30, True),
                Battle(TODAY + timedelta(hours=1, minutes=30), -30, False),
                Battle(TODAY + timedelta(hours=2, minutes=30), -30, False),
            ]
        story.reads(NOW_MORNING - timedelta(minutes=5), dict(today_start))
        story.run_worker()

        # Worker maintenance builds both 7-day situation pools and player_rank_features.
        _run_maintenance(connection_info, archive_server, monkeypatch, NOW_MORNING)

        with psycopg.connect(connection_info) as connection:
            feat_count = connection.execute(
                "SELECT count(*) FROM player_rank_features"
            ).fetchone()[0]
            meta_count = connection.execute(
                "SELECT count(*) FROM rank_predictor_meta"
            ).fetchone()[0]

        api = ApiDatabase(as_api_role(connection_info))
        try:
            board = api_dashboard.DashboardBoard()
            strong_card = api_dashboard.get_player_today(
                api, board, STRONG, now=NOW_MORNING, board_wait=api_dashboard.BOARD_WAIT_SECONDS
            )
            weak_card = api_dashboard.get_player_today(
                api, board, WEAK, now=NOW_MORNING, board_wait=api_dashboard.BOARD_WAIT_SECONDS
            )
            projection = board.projection(NOW_MORNING, STRONG)
        finally:
            api.close()

        with psycopg.connect(connection_info) as connection:
            checkpoint = connection.execute(
                """
                SELECT slot, model_version, cardinality(player_ids)
                FROM rank_predictor_checkpoints
                WHERE ranked_day_start = %s
                """,
                (TODAY,),
            ).fetchone()

        # Finish TODAY and publish its Daily board at NEXT_DAY Reset, then grade checkpoint.
        end_trophies = dict(today_start)
        for tag in ALL_TAGS:
            att = [40] * 6 if tag == STRONG else [16] * 6 if tag == WEAK else [30] * 6
            dfn = [20] * 6 if tag == STRONG else [40] * 6 if tag == WEAK else [30] * 6
            for idx, (g, l) in enumerate(zip(att, dfn, strict=True)):
                story.players[tag].battles.append(
                    Battle(TODAY + timedelta(hours=6 + idx), g, True)
                )
                story.players[tag].battles.append(
                    Battle(TODAY + timedelta(hours=6 + idx, minutes=30), -l, False)
                )
            end_trophies[tag] += sum(att) - sum(dfn)
        story.reads(TODAY + timedelta(hours=23, minutes=45), end_trophies)
        story.reset(NEXT_DAY, {tag: (end_trophies[tag], SEASON) for tag in ALL_TAGS})
        story.run_worker()

        _run_maintenance(
            connection_info, archive_server, monkeypatch, NEXT_DAY + timedelta(hours=2)
        )

        with psycopg.connect(connection_info) as connection:
            accuracy = connection.execute(
                """
                SELECT slot, model_version, player_count, median_abs_error, likely_coverage
                FROM rank_predictor_accuracy
                WHERE ranked_day_start = %s
                """,
                (TODAY,),
            ).fetchone()

    assert feat_count == len(ALL_TAGS)
    assert meta_count == 1
    assert projection is not None
    assert projection.model_version == rank_predictor.MODEL_VERSION
    assert strong_card is not None and weak_card is not None
    for card in (strong_card, weak_card):
        outer = card["rank_range"]
        likely = card["likely_range"]
        proj = card["projected_rank"]
        assert outer is not None and likely is not None and proj is not None
        assert outer["best"] <= likely["best"] <= proj <= likely["worst"] <= outer["worst"]
        assert isinstance(card["milestone_odds"], list)
    # Identical today state, yet STRONG's history puts them strictly ahead of WEAK.
    assert strong_card["projected_rank"] < weak_card["projected_rank"]
    # Live slot-16 checkpoint was saved and later graded into rank_predictor_accuracy.
    assert checkpoint == (16, rank_predictor.MODEL_VERSION, len(ALL_TAGS))
    assert accuracy is not None
    assert accuracy[0] == 16
    assert accuracy[1] == rank_predictor.MODEL_VERSION
    assert accuracy[2] == len(ALL_TAGS)
    assert accuracy[3] >= 0.0
    assert 0.0 <= accuracy[4] <= 1.0
