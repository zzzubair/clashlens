"""Unit tests for the bundled 90-day rank predictor (rank_predictor.py)."""

from __future__ import annotations

from datetime import UTC, datetime
from time import perf_counter

import numpy as np

from clashlens import projected_place, rank_predictor

NOW = datetime(2026, 12, 20, 13, 0, tzinfo=UTC)


def _sample_meta() -> rank_predictor.PredictorMeta:
    pace = tuple(v for _ in rank_predictor.REF_SLOTS for v in (30.0, 30.0, 4.0))
    return rank_predictor.PredictorMeta(
        field_slot_pace=pace,
        global_att_avg=30.0,
        global_def_avg=30.0,
        tier_averages={5200: (31.0, 30.0), 5400: (34.0, 32.0)},
    )


def _history(att_avg: float, def_avg: float, *, rate: float = 8.0) -> rank_predictor.PlayerHistoryRow:
    feats = (
        att_avg, 7.0, 0.55 if att_avg > 34 else 0.20, 0.05, att_avg, att_avg,
        def_avg, 7.0, 0.35, def_avg, def_avg,
        rate, rate, 0.8 if rate >= 7.5 else 0.2, 0.02,
        rate, rate * 2.0, 8.0,
        0.1, 0.1, 0.1,
        8.0 * (att_avg - def_avg), 8.0 * (att_avg - def_avg),
        rate, rate, 18.0, 3.0, 0.0,
        0.0, 3.0, 1.0,
    )
    exp = tuple(rate * (1.0 - s / 96.0) for s in rank_predictor.REF_SLOTS)
    frac = tuple(1.0 - s / 96.0 for s in rank_predictor.REF_SLOTS)
    return rank_predictor.PlayerHistoryRow(features=feats, exp_after=exp, frac_after=frac)


def test_bundled_weights_load_and_predict_valid_ranges() -> None:
    weights = rank_predictor.load_weights()
    assert "__mean__" in weights and "head_z.weight" in weights and "head_b.weight" in weights
    assert weights["__mean__"].shape == (71,)

    # 30 players with valid Supercell base-14 tags; first is strong, last is weak.
    alpha = "0289PYLQGRJCUV"
    tags = [f"#2P{alpha[i // 14]}{alpha[i % 14]}P" for i in range(30)]
    stats = [
        rank_predictor.LivePlayerStats(
            start_trophies=5300,
            cur_trophies=5300,
            done_attacks=2,
            done_defenses=2,
            done_attack_gain=60,
            done_defense_loss=60,
            done_attack_triples=1,
            done_defense_triples=1,
            open_attacks=6,
            open_defenses=6,
            mins_since_attack=30.0,
            attacks_last_2h=2,
            latest_change=NOW,
        )
        for _ in tags
    ]
    histories = [
        _history(39.0, 26.0) if i == 0 else _history(20.0, 36.0) if i == 29 else _history(30.0, 30.0)
        for i in range(30)
    ]
    key = projected_place.situations([5300], [6], [6], [2])[0]
    examples = [([key] * 25, [10] * 25, [True] * 25)]

    pred = rank_predictor.predict_board(
        NOW, tags, stats, [2] * 30, examples, histories, _sample_meta(), seed=42
    )
    assert pred.model_version == rank_predictor.MODEL_VERSION
    assert pred.sim_sorted is not None
    assert pred.sim_sorted.shape == (rank_predictor.DRAWS, 30)
    for tag in tags:
        p50 = pred.places[tag]
        lo, hi = pred.likely_ranges[tag]
        assert 1 <= lo <= p50 <= hi <= 30
    # Strong attacker with identical today state outranks weak attacker.
    assert pred.places[tags[0]] < pred.places[tags[29]]
    # With 30 players, Top 10 milestone is eligible; Top 50+ are skipped.
    for odds in pred.milestone_odds.values():
        assert len(odds) <= 2
        for item in odds:
            assert item["rank"] < 30
            assert 5 <= item["percent"] <= 95


def test_single_player_rescore_is_fast_and_moves_in_expected_direction() -> None:
    rng = np.random.default_rng(7)
    base_worlds = np.sort(
        rng.normal(5350.0, 60.0, size=(rank_predictor.DRAWS, 2000)).astype(np.float32),
        axis=1,
    )
    t0 = perf_counter()
    before_p50, before_band, _ = rank_predictor.rescore_single_player(
        base_worlds, 5300, 4, 4, 30.0, 30.0, seed=11
    )
    after_p50, after_band, _ = rank_predictor.rescore_single_player(
        base_worlds, 5340, 3, 4, 30.0, 30.0, seed=11
    )
    elapsed_ms = (perf_counter() - t0) * 1000.0
    assert elapsed_ms < 250.0
    assert before_band[0] <= before_p50 <= before_band[1]
    assert after_band[0] <= after_p50 <= after_band[1]
    # Winning a +40 attack immediately improves projected rank.
    assert after_p50 < before_p50


def test_fallback_without_history_matches_contract() -> None:
    tags = ["#2PP", "#8PP"]
    stats = [
        rank_predictor.LivePlayerStats(5400, 5460, 8, 8, 320, 240, 8, 0, 0, 0, 120.0, 0, NOW),
        rank_predictor.LivePlayerStats(5400, 5410, 6, 8, 240, 240, 6, 0, 2, 0, 30.0, 2, NOW),
    ]
    key_open = projected_place.situations([5410], [2], [0], [2])[0]
    key_done = projected_place.situations([5460], [0], [0], [2])[0]
    examples = [([key_done, key_open], [0, 80], [False, True])]
    pred = rank_predictor.predict_board(
        NOW, tags, stats, [2, 2], examples, [None, None], None, seed=5
    )
    assert pred.model_version == "fallback-7d"
    assert pred.places == {"#2PP": 2, "#8PP": 1}
    assert pred.likely_ranges["#8PP"][0] <= 1 <= pred.likely_ranges["#8PP"][1]
