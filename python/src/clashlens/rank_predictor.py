"""90-day player-aware rank predictor for the next Reset.

Uses a bundled pure-NumPy distributional residual MLP (``models/rank_predictor_v1.npz``,
trained offline on multi-Season Legend I history) combined with each player's
daily rolling form (``player_rank_features``) and the last 7 days' live
situation statistics (``dashboard_remaining_changes``).

At inference time, all active board players are scored together in one ~1s
vectorized pass (200 draws) in the dashboard's child process, producing:
- ``projected_rank``: median simulated rank (clamped inside outer bounds)
- ``likely_range``: calibrated 8-of-10 finish band (6th to 94th percentile)
- ``milestone_odds``: up to two nearby ladder milestone probabilities (5%–95%)
- ``sim_sorted``: sorted simulated scores per draw so a visitor with a brand-new
  battle can be re-scored in <1 ms without waiting for the next board pass.

When ``player_rank_features`` has not yet been populated (e.g., a fresh
database before its first daily refresh), ``predict_board`` falls back cleanly
to ``projected_place.ProjectedPlaces`` while still emitting likely ranges and
milestone odds in the same shape.
"""

from __future__ import annotations

import json
import math
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from time import monotonic
from typing import Any

import numpy as np
from psycopg.types.json import Jsonb

from . import projected_place
from .analytics import latest_change_order_key
from .domain import (
    MAX_BATTLE_TROPHIES,
    SEASON_DAY_COUNT,
    ranked_day_for,
)
from .reconciliation import MAX_DAILY_ATTACKS

MODEL_VERSION = "rank-predictor-v1"
MODEL_PATH = Path(__file__).resolve().parent / "models" / "rank_predictor_v1.npz"

REF_SLOTS = (4, 16, 32, 48, 64, 72, 76, 80, 84, 88, 92)
CHECKPOINT_SLOTS = frozenset((16, 32, 48, 64, 80, 88))
MILESTONES: tuple[tuple[int, str], ...] = (
    (10, "Top 10"),
    (50, "Top 50"),
    (100, "Top 100"),
    (200, "Top 200"),
    (500, "Top 500"),
    (1000, "Top 1,000"),
    (2500, "Top 2,500"),
    (5000, "Top 5,000"),
)

FEATURE_COUNT = 31
BIN_STEP = 4.0
BIN_MIN = -320.0
N_BINS = 161
BIN_CENTERS = np.linspace(-320.0, 320.0, N_BINS, dtype=np.float32)
DRAWS = projected_place.DRAWS
DAY_SHOCK_SD = 5.0
LIKELY_LOW_Q = 0.06
LIKELY_HIGH_Q = 0.94

HISTORY_DAYS = 30
ACCURACY_RETENTION_DAYS = 90
CHECKPOINT_RETENTION_DAYS = 2
REFRESH_SECONDS = 300
RETRY_SECONDS = 600
_next_refresh_at = float("-inf")


@dataclass(frozen=True, slots=True)
class PlayerHistoryRow:
    features: tuple[float, ...]
    exp_after: tuple[float, ...]
    frac_after: tuple[float, ...]


@dataclass(frozen=True, slots=True)
class PredictorMeta:
    field_slot_pace: tuple[float, ...]
    global_att_avg: float
    global_def_avg: float
    tier_averages: dict[int, tuple[float, float]]


@dataclass(frozen=True, slots=True)
class LivePlayerStats:
    start_trophies: int
    cur_trophies: int
    done_attacks: int
    done_defenses: int
    done_attack_gain: int
    done_defense_loss: int
    done_attack_triples: int
    done_defense_triples: int
    open_attacks: int
    open_defenses: int
    mins_since_attack: float
    attacks_last_2h: int
    latest_change: datetime | None


@dataclass(frozen=True, slots=True)
class BoardPrediction:
    places: dict[str, int]
    likely_ranges: dict[str, tuple[int, int]]
    milestone_odds: dict[str, tuple[dict[str, Any], ...]]
    model_version: str
    sim_sorted: np.ndarray | None = None  # shape (DRAWS, N) ascending float64
    tag_index: dict[str, int] | None = None


@lru_cache(maxsize=2)
def load_weights(path: Path = MODEL_PATH) -> dict[str, np.ndarray]:
    """Load compressed fp16/fp32 weights once per process, upcast to float32."""
    with np.load(path) as archive:
        return {
            key: (
                archive[key].astype(np.float32)
                if archive[key].dtype == np.float16
                else archive[key].copy()
            )
            for key in archive.files
        }


def _now() -> datetime:
    return datetime.now(UTC)


def _silu(x: np.ndarray) -> np.ndarray:
    return x / (1.0 + np.exp(-np.clip(x, -20.0, 20.0)))


def _layernorm(x: np.ndarray, w: np.ndarray, b: np.ndarray) -> np.ndarray:
    mean = x.mean(axis=1, keepdims=True)
    var = ((x - mean) ** 2).mean(axis=1, keepdims=True)
    return (x - mean) / np.sqrt(var + 1e-5) * w + b


def _softmax(logits: np.ndarray) -> np.ndarray:
    shifted = logits - logits.max(axis=1, keepdims=True)
    ex = np.exp(shifted)
    return ex / ex.sum(axis=1, keepdims=True)


def _forward(
    weights: Mapping[str, np.ndarray],
    x: np.ndarray,
    open_a: np.ndarray,
    open_d: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """Pure-NumPy forward pass of the zero-inflated 3-block residual MLP."""
    h = (x.astype(np.float32) - weights["__mean__"]) / weights["__std__"]
    h = _silu(
        _layernorm(
            h @ weights["inp.0.weight"].T + weights["inp.0.bias"],
            weights["inp.1.weight"],
            weights["inp.1.bias"],
        )
    )
    for blk in ("b1", "b2", "b3"):
        r = _silu(
            _layernorm(
                h @ weights[f"{blk}.0.weight"].T + weights[f"{blk}.0.bias"],
                weights[f"{blk}.1.weight"],
                weights[f"{blk}.1.bias"],
            )
        )
        r = _layernorm(
            r @ weights[f"{blk}.4.weight"].T + weights[f"{blk}.4.bias"],
            weights[f"{blk}.5.weight"],
            weights[f"{blk}.5.bias"],
        )
        h = _silu(h + r)
    z_logit = (h @ weights["head_z.weight"].T + weights["head_z.bias"]).squeeze(1)
    b_logits = h @ weights["head_b.weight"].T + weights["head_b.bias"]
    lo = (-MAX_BATTLE_TROPHIES * open_d.astype(np.float32))[:, None]
    hi = (MAX_BATTLE_TROPHIES * open_a.astype(np.float32))[:, None]
    legal = (BIN_CENTERS[None, :] >= lo) & (BIN_CENTERS[None, :] <= hi)
    b_logits = np.where(legal, b_logits, -1e9)
    p_zero = np.where(
        (open_a + open_d) > 0,
        1.0 / (1.0 + np.exp(-np.clip(z_logit, -20.0, 20.0))),
        1.0,
    )
    return p_zero, _softmax(b_logits)


def _select_milestones(
    ranks_sorted: np.ndarray, total_players: int
) -> tuple[dict[str, Any], ...]:
    """Pick up to two nearby milestones with live probability in [5%, 95%]."""
    picked: list[dict[str, Any]] = []
    draws = len(ranks_sorted)
    for cutoff, label in MILESTONES:
        if cutoff >= total_players:
            continue
        pct = round(100.0 * int(np.searchsorted(ranks_sorted, cutoff, side="right")) / draws)
        if 5 <= pct <= 95:
            picked.append({"label": label, "rank": cutoff, "percent": pct})
    if len(picked) <= 2:
        return tuple(picked)
    # Keep the two closest to 50% (most informative live milestones)
    picked.sort(key=lambda item: abs(item["percent"] - 50))
    return tuple(sorted(picked[:2], key=lambda item: item["rank"]))


def _m0_situation_stats(
    examples: Sequence[tuple[list[int], list[int], list[bool]]],
    cur_t: Sequence[int],
    open_a: Sequence[int],
    open_d: Sequence[int],
    activities: Sequence[int],
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Compute exact 7-day rolling M0 situation mean, no-move rate, and SD."""
    steps = (1, projected_place.LEVELS, projected_place.LEVELS * projected_place.ACTIVITIES)
    s_sum: list[dict[int, float]] = [defaultdict(float) for _ in steps]
    s_sq: list[dict[int, float]] = [defaultdict(float) for _ in steps]
    s_z: list[dict[int, float]] = [defaultdict(float) for _ in steps]
    s_cnt: list[dict[int, int]] = [defaultdict(int) for _ in steps]

    for day_keys, day_changes, day_moved in examples:
        for key, change, moved in zip(day_keys, day_changes, day_moved, strict=True):
            lo, hi = projected_place._open_bounds(key)
            val = float(min(hi, max(lo, change))) if (moved and lo < hi) else 0.0
            is_z = 0.0 if (moved and lo < hi and val != 0.0) else 1.0
            for lv, stp in enumerate(steps):
                pk = key // stp
                s_sum[lv][pk] += val
                s_sq[lv][pk] += val * val
                s_z[lv][pk] += is_z
                s_cnt[lv][pk] += 1

    keys = projected_place.situations(cur_t, open_a, open_d, activities)
    n = len(keys)
    out_m = np.zeros(n, dtype=np.float32)
    out_z = np.zeros(n, dtype=np.float32)
    out_sd = np.full(n, 20.0, dtype=np.float32)
    out_b = np.full(n, -1, dtype=np.int64)
    for i, key in enumerate(keys):
        chosen = None
        for lv, stp in enumerate(steps):
            pk = key // stp
            if s_cnt[lv].get(pk, 0) >= projected_place.MIN_POOL:
                chosen = (lv, pk)
                break
        if chosen is None:
            lv, pk = 2, key // steps[2]
            if s_cnt[lv].get(pk, 0) > 0:
                chosen = (lv, pk)
        if chosen is not None:
            lv, pk = chosen
            c = s_cnt[lv][pk]
            mean = s_sum[lv][pk] / c
            var = max(1.0, s_sq[lv][pk] / c - mean * mean)
            out_m[i] = mean
            out_z[i] = s_z[lv][pk] / c
            out_sd[i] = math.sqrt(var)
            out_b[i] = lv * 10_000_000 + pk
    return out_m, out_z, out_sd, out_b


def _slot_index(slot: int) -> int:
    return min(range(len(REF_SLOTS)), key=lambda i: abs(REF_SLOTS[i] - slot))


def _assemble_features(
    now: datetime,
    stats: Sequence[LivePlayerStats],
    history_rows: Sequence[PlayerHistoryRow | None],
    meta: PredictorMeta,
    m0_m: np.ndarray,
    m0_z: np.ndarray,
    m0_sd: np.ndarray,
) -> np.ndarray:
    """Build the exact 71-column float32 feature matrix expected by rank_predictor_v1."""
    n = len(stats)
    day = ranked_day_for(now)
    slot = min(projected_place.SLOTS - 1, max(0, int((now - day.start) / projected_place.SLOT)))
    si = _slot_index(slot)
    season_day = day.day_number
    dow = day.start.weekday()
    is_mon = 1.0 if dow == 0 else 0.0
    is_wkend = dow >= 5
    cur_hr = slot * 0.25
    default_frac = 1.0 - slot / 96.0

    cur_t = np.array([s.cur_trophies for s in stats], dtype=np.float32)
    start_t = np.array([s.start_trophies for s in stats], dtype=np.float32)
    done_a = np.array([s.done_attacks for s in stats], dtype=np.float32)
    done_d = np.array([s.done_defenses for s in stats], dtype=np.float32)
    open_a = np.array([s.open_attacks for s in stats], dtype=np.float32)
    open_d = np.array([s.open_defenses for s in stats], dtype=np.float32)
    done_ag = np.array([s.done_attack_gain for s in stats], dtype=np.float32)
    done_dl = np.array([s.done_defense_loss for s in stats], dtype=np.float32)
    done_a3 = np.array([s.done_attack_triples for s in stats], dtype=np.float32)
    done_d3 = np.array([s.done_defense_triples for s in stats], dtype=np.float32)
    mins_att = np.array([s.mins_since_attack for s in stats], dtype=np.float32)
    att_2h = np.array([s.attacks_last_2h for s in stats], dtype=np.float32)

    cur_sorted = np.sort(cur_t)
    p50_t = float(cur_sorted[n // 2])
    p90_t = float(cur_sorted[int(0.90 * n)])
    p99_t = float(cur_sorted[int(0.99 * n)])
    lo_d = np.searchsorted(cur_sorted, cur_t - 20.0, side="left")
    hi_d = np.searchsorted(cur_sorted, cur_t + 20.0, side="right")
    local_dens = (hi_d - lo_d).astype(np.float32) / max(1.0, float(n))

    ord_cur = np.argsort(-cur_t)
    cur_rank = np.empty(n, dtype=np.float32)
    cur_rank[ord_cur] = np.arange(1, n + 1, dtype=np.float32)
    ord_st = np.argsort(-start_t)
    start_rank = np.empty(n, dtype=np.float32)
    start_rank[ord_st] = np.arange(1, n + 1, dtype=np.float32)

    da_sum = float(done_a.sum())
    dd_sum = float(done_d.sum())
    f_att_now = float(done_ag.sum()) / max(1.0, da_sum)
    f_def_now = float(done_dl.sum()) / max(1.0, dd_sum)
    f_done_now = da_sum / max(1, n)
    f_att_7 = meta.field_slot_pace[si * 3]
    f_def_7 = meta.field_slot_pace[si * 3 + 1]
    f_done_7 = meta.field_slot_pace[si * 3 + 2]

    # Unpack 31-scalar per-player history with clean tier fallbacks for new players
    mu_a7 = np.empty(n, dtype=np.float32)
    sd_a7 = np.empty(n, dtype=np.float32)
    p3_a7 = np.empty(n, dtype=np.float32)
    plow_a7 = np.empty(n, dtype=np.float32)
    mu_a28 = np.empty(n, dtype=np.float32)
    mu_a3 = np.empty(n, dtype=np.float32)
    mu_d7 = np.empty(n, dtype=np.float32)
    sd_d7 = np.empty(n, dtype=np.float32)
    p3_d7 = np.empty(n, dtype=np.float32)
    mu_d28 = np.empty(n, dtype=np.float32)
    mu_d3 = np.empty(n, dtype=np.float32)
    rate_7 = np.empty(n, dtype=np.float32)
    rate_28 = np.empty(n, dtype=np.float32)
    pct_all8 = np.empty(n, dtype=np.float32)
    pct_zero = np.empty(n, dtype=np.float32)
    yest_a = np.empty(n, dtype=np.float32)
    bef2_a = np.empty(n, dtype=np.float32)
    yest_d = np.empty(n, dtype=np.float32)
    exp_after = np.empty(n, dtype=np.float32)
    frac_after = np.empty(n, dtype=np.float32)
    prev_rk = np.empty(n, dtype=np.float32)
    eos_rk = np.empty(n, dtype=np.float32)
    avg_rk28 = np.empty(n, dtype=np.float32)
    net_7 = np.empty(n, dtype=np.float32)
    net_28 = np.empty(n, dtype=np.float32)
    dow_rate = np.empty(n, dtype=np.float32)
    fin_hr = np.empty(n, dtype=np.float32)
    st_full = np.empty(n, dtype=np.float32)
    st_zero = np.empty(n, dtype=np.float32)
    sw_3d = np.empty(n, dtype=np.float32)
    fam = np.empty(n, dtype=np.float32)
    div_7d = np.empty(n, dtype=np.float32)

    for i, row in enumerate(history_rows):
        if row is not None:
            f = row.features
            mu_a7[i], sd_a7[i], p3_a7[i], plow_a7[i], mu_a28[i], mu_a3[i] = f[0:6]
            mu_d7[i], sd_d7[i], p3_d7[i], mu_d28[i], mu_d3[i] = f[6:11]
            rate_7[i], rate_28[i], pct_all8[i], pct_zero[i] = f[11:15]
            yest_a[i], bef2_a[i], yest_d[i] = f[15:18]
            prev_rk[i], eos_rk[i], avg_rk28[i] = f[18:21]
            net_7[i], net_28[i] = f[21:23]
            dow_rate[i] = f[24] if is_wkend else f[23]
            fin_hr[i] = f[25] - cur_hr
            st_full[i], st_zero[i] = f[26], f[27]
            sw_3d[i], fam[i], div_7d[i] = f[28], f[29], f[30]
            exp_after[i] = row.exp_after[si]
            frac_after[i] = row.frac_after[si]
        else:
            bkt = int(start_t[i] // 100) * 100
            pa, pd = meta.tier_averages.get(bkt, (meta.global_att_avg, meta.global_def_avg))
            mu_a7[i] = mu_a28[i] = mu_a3[i] = pa
            sd_a7[i] = sd_d7[i] = 8.5
            p3_a7[i] = p3_d7[i] = 0.40
            plow_a7[i] = 0.08
            mu_d7[i] = mu_d28[i] = mu_d3[i] = pd
            rate_7[i] = rate_28[i] = dow_rate[i] = 6.5
            pct_all8[i] = 0.5
            pct_zero[i] = 0.1
            yest_a[i] = bef2_a[i] = yest_d[i] = 0.0
            prev_rk[i] = eos_rk[i] = avg_rk28[i] = 0.5
            net_7[i] = net_28[i] = 0.0
            fin_hr[i] = 18.0 - cur_hr
            st_full[i] = st_zero[i] = 0.0
            sw_3d[i], fam[i], div_7d[i] = 0.0, 3.0, 1.0
            exp_after[i] = 6.5 * default_frac
            frac_after[i] = default_frac

    today_a_avg = np.where(done_a > 0, done_ag / np.maximum(1.0, done_a), mu_a7).astype(np.float32)
    today_d_avg = np.where(done_d > 0, done_dl / np.maximum(1.0, done_d), mu_d7).astype(np.float32)
    pace_vs_usual = done_a - np.maximum(0.0, rate_7 - exp_after)

    return np.column_stack([
        cur_t - p50_t, cur_t - p90_t, cur_t - p99_t, cur_t - start_t,
        np.log1p(cur_rank), np.log1p(start_rank), cur_rank / max(1.0, float(n)), local_dens,
        done_a, done_d, open_a, open_d, done_ag, done_dl,
        today_a_avg, today_d_avg, today_a_avg - mu_a7, today_d_avg - mu_d7,
        done_a3, done_d3, mins_att, att_2h,
        mu_a7, sd_a7, p3_a7, plow_a7, mu_a28, mu_a3,
        mu_d7, sd_d7, p3_d7, mu_d28, mu_d3,
        rate_7, rate_28, pct_all8, pct_zero, yest_a, bef2_a, yest_d,
        exp_after, frac_after, pace_vs_usual,
        prev_rk, eos_rk, avg_rk28, net_7, net_28, dow_rate, fin_hr, st_full, st_zero,
        open_a * mu_a7, open_d * mu_d7,
        np.minimum(open_a, np.maximum(0.0, rate_7 - done_a)) * mu_a7 - open_d * mu_d7,
        np.full(n, slot / 96.0, dtype=np.float32),
        np.full(n, season_day / float(SEASON_DAY_COUNT), dtype=np.float32),
        np.full(n, 1.0 if season_day == 1 else 0.0, dtype=np.float32),
        np.full(n, 1.0 if season_day <= 7 else 0.0, dtype=np.float32),
        np.full(n, 1.0 if season_day >= 26 else 0.0, dtype=np.float32),
        np.full(n, is_mon, dtype=np.float32),
        np.full(n, 1.0 if is_wkend else 0.0, dtype=np.float32),
        np.full(n, f_att_now - f_att_7, dtype=np.float32),
        np.full(n, f_def_now - f_def_7, dtype=np.float32),
        np.full(n, f_done_now - f_done_7, dtype=np.float32),
        m0_m, m0_z, m0_sd,
        sw_3d, fam, div_7d,
    ]).astype(np.float32)


def _fallback_prediction(
    tags: Sequence[str],
    stats: Sequence[LivePlayerStats],
    activities: Sequence[int],
    examples: list[tuple[list[int], list[int], list[bool]]],
    seed: int,
) -> BoardPrediction:
    """Fallback to 7-day situation pools when daily player history is not ready."""
    n = len(tags)
    cur_t = [s.cur_trophies for s in stats]
    open_a = [s.open_attacks for s in stats]
    open_d = [s.open_defenses for s in stats]
    latest = [s.latest_change for s in stats]
    proj = projected_place.ProjectedPlaces(
        cur_t, open_a, open_d, activities, latest, tags, examples, seed=seed
    )
    inv_pos = np.empty(n, dtype=np.int32)
    for player, pos in enumerate(proj.position):
        inv_pos[pos] = player
    ranks = np.empty((DRAWS, n), dtype=np.int32)
    for d_i, keys in enumerate(proj.keys):
        arr = np.frombuffer(keys, dtype=np.int64)
        order = np.argsort(-arr, kind="mergesort")
        r_pos = np.empty(n, dtype=np.int32)
        r_pos[order] = np.arange(1, n + 1, dtype=np.int32)
        ranks[d_i, inv_pos] = r_pos
    ranks.sort(axis=0)
    places = {}
    likely = {}
    odds = {}
    for i, tag in enumerate(tags):
        col = ranks[:, i]
        p50 = int((int(col[DRAWS // 2 - 1]) + int(col[DRAWS // 2]) + 1) // 2)
        p_lo = int(col[int(0.10 * DRAWS)])
        p_hi = int(col[int(0.90 * DRAWS)])
        places[tag] = p50
        likely[tag] = (min(p_lo, p50), max(p_hi, p50))
        odds[tag] = _select_milestones(col, n)
    return BoardPrediction(
        places=places,
        likely_ranges=likely,
        milestone_odds=odds,
        model_version="fallback-7d",
    )


def predict_board(
    now: datetime,
    tags: Sequence[str],
    stats: Sequence[LivePlayerStats],
    activities: Sequence[int],
    examples: list[tuple[list[int], list[int], list[bool]]],
    history_rows: Sequence[PlayerHistoryRow | None],
    meta: PredictorMeta | None,
    *,
    seed: int,
    model_path: Path = MODEL_PATH,
) -> BoardPrediction:
    """Score every board player in one vectorized pass (200 draws)."""
    n = len(tags)
    if n == 0:
        return BoardPrediction({}, {}, {}, MODEL_VERSION)
    has_history = meta is not None and any(r is not None for r in history_rows)
    if not has_history or not model_path.exists():
        return _fallback_prediction(tags, stats, activities, examples, seed)

    assert meta is not None
    day = ranked_day_for(now)
    slot = min(projected_place.SLOTS - 1, max(0, int((now - day.start) / projected_place.SLOT)))
    season_day = day.day_number

    cur_t = np.array([s.cur_trophies for s in stats], dtype=np.int32)
    oa = np.array([s.open_attacks for s in stats], dtype=np.int16)
    od = np.array([s.open_defenses for s in stats], dtype=np.int16)

    m0_m, m0_z, m0_sd, b_id = _m0_situation_stats(
        examples, cur_t.tolist(), oa.tolist(), od.tolist(), activities
    )
    x = _assemble_features(now, stats, history_rows, meta, m0_m, m0_z, m0_sd)
    weights = load_weights(model_path)
    p_zero, probs = _forward(weights, x, oa, od)

    # Exact Clash tiebreak for non-movers
    order = sorted(
        range(n),
        key=lambda i: latest_change_order_key(stats[i].latest_change, tags[i]),
    )
    tie_still = np.empty(n, dtype=np.float64)
    for place, player in enumerate(order):
        tie_still[player] = 0.45 * (n - 1 - place) / max(1, n)

    # Automatic 7-day rolling situation drift calibration (skipped on Day 1)
    mu_nz = (probs * BIN_CENTERS[None, :]).sum(axis=1)
    pz_cal = p_zero.copy()
    cal_shift = np.zeros(n, dtype=np.float64)
    if season_day >= 2:
        cal_w = 0.35 if slot < 76 else 0.90
        groups: dict[int, list[int]] = defaultdict(list)
        for i in range(n):
            if (oa[i] > 0 or od[i] > 0) and b_id[i] >= 0:
                groups[int(b_id[i])].append(i)
        for idxs in groups.values():
            if len(idxs) < 12:
                continue
            m = np.array(idxs, dtype=np.int32)
            tm, tz = float(m0_m[m[0]]), float(m0_z[m[0]])
            cz = float(np.mean(p_zero[m]))
            if 0.01 < cz < 0.99 and 0.01 < tz < 0.99:
                dl = math.log(tz / (1.0 - tz)) - math.log(cz / (1.0 - cz))
                clipped = np.clip(p_zero[m], 1e-5, 1.0 - 1e-5)
                lz = np.log(clipped / (1.0 - clipped)) + cal_w * dl
                pz_cal[m] = 1.0 / (1.0 + np.exp(-lz))
            new_exp = float(np.mean((1.0 - pz_cal[m]) * mu_nz[m]))
            move_rate = max(0.15, float(np.mean(1.0 - pz_cal[m])))
            cal_shift[m] = np.clip(cal_w * (tm - new_exp) / move_rate, -10.0, 10.0)

    rng = np.random.default_rng(seed)
    lo = (-MAX_BATTLE_TROPHIES * od).astype(np.float64)
    hi = (MAX_BATTLE_TROPHIES * oa).astype(np.float64)
    active = (oa + od) > 0
    cdf = np.cumsum(probs, axis=1)
    cdf[:, -1] = 1.0

    moves = active[None, :] & (rng.random((DRAWS, n), dtype=np.float32) >= pz_cal[None, :])
    u_bin = rng.random((DRAWS, n), dtype=np.float32)
    day_shocks = rng.normal(0.0, DAY_SHOCK_SD, size=DRAWS).astype(np.float64)
    scale_shock = ((oa + od) / 8.0).astype(np.float64)
    tie_move = rng.uniform(0.50, 0.95, size=(DRAWS, n))

    sim = np.empty((DRAWS, n), dtype=np.float64)
    step = 1024
    for i0 in range(0, n, step):
        i1 = min(n, i0 + step)
        bins = np.minimum(
            (u_bin[:, i0:i1, None] > cdf[None, i0:i1, :]).sum(axis=2),
            N_BINS - 1,
        )
        c_val = BIN_CENTERS[bins].astype(np.float64)
        sub = rng.uniform(-BIN_STEP * 0.5, BIN_STEP * 0.5, size=c_val.shape)
        at_edge = (c_val <= lo[None, i0:i1] + 0.1) | (c_val >= hi[None, i0:i1] - 0.1)
        rem_nz = (
            c_val
            + np.where(at_edge, 0.0, sub)
            + cal_shift[None, i0:i1]
            + day_shocks[:, None] * scale_shock[None, i0:i1]
        )
        rem_nz = np.clip(np.round(rem_nz), lo[None, i0:i1], hi[None, i0:i1])
        mv = moves[:, i0:i1]
        sim[:, i0:i1] = (
            cur_t[None, i0:i1]
            + np.where(mv, rem_nz, 0.0)
            + np.where(mv, tie_move[:, i0:i1], tie_still[None, i0:i1])
        )

    ranks = np.empty((DRAWS, n), dtype=np.int32)
    sim_sorted = np.empty((DRAWS, n), dtype=np.float32)
    for d_i in range(DRAWS):
        order_d = np.argsort(-sim[d_i])
        r = np.empty(n, dtype=np.int32)
        r[order_d] = np.arange(1, n + 1, dtype=np.int32)
        ranks[d_i] = r
        sim_sorted[d_i] = np.sort(sim[d_i].astype(np.float32))
    ranks.sort(axis=0)

    places: dict[str, int] = {}
    likely: dict[str, tuple[int, int]] = {}
    odds: dict[str, tuple[dict[str, Any], ...]] = {}
    idx_lo = int(LIKELY_LOW_Q * DRAWS)
    idx_hi = min(DRAWS - 1, int(LIKELY_HIGH_Q * DRAWS))
    for i, tag in enumerate(tags):
        col = ranks[:, i]
        p50 = int((int(col[DRAWS // 2 - 1]) + int(col[DRAWS // 2]) + 1) // 2)
        p_lo = int(col[idx_lo])
        p_hi = int(col[idx_hi])
        places[tag] = p50
        likely[tag] = (min(p_lo, p50), max(p_hi, p50))
        odds[tag] = _select_milestones(col, n)

    return BoardPrediction(
        places=places,
        likely_ranges=likely,
        milestone_odds=odds,
        model_version=MODEL_VERSION,
        sim_sorted=sim_sorted,
        tag_index={tag: i for i, tag in enumerate(tags)},
    )


def rescore_single_player(
    sim_sorted: np.ndarray,
    new_trophies: int,
    new_open_a: int,
    new_open_d: int,
    expected_att_avg: float,
    expected_def_avg: float,
    *,
    seed: int,
) -> tuple[int, tuple[int, int], tuple[dict[str, Any], ...]]:
    """Instant (<1 ms) re-score of one visitor who finished a battle after the
    last 1-minute board pass, ranked against everyone else's saved 200 worlds."""
    draws, total = sim_sorted.shape
    rng = np.random.default_rng(seed)
    lo = -MAX_BATTLE_TROPHIES * new_open_d
    hi = MAX_BATTLE_TROPHIES * new_open_a
    if new_open_a == 0 and new_open_d == 0:
        scores = np.full(draws, float(new_trophies) + 0.25, dtype=np.float32)
    else:
        mean = new_open_a * expected_att_avg - new_open_d * expected_def_avg
        sd = math.sqrt(max(1.0, (new_open_a + new_open_d) * 72.25))
        rem = np.clip(np.round(rng.normal(mean, sd, size=draws)), lo, hi)
        scores = (new_trophies + rem + rng.uniform(0.50, 0.95, size=draws)).astype(np.float32)
    ranks = np.empty(draws, dtype=np.int32)
    for d_i in range(draws):
        above = total - int(np.searchsorted(sim_sorted[d_i], scores[d_i], side="right"))
        ranks[d_i] = min(total, max(1, above + 1))
    ranks.sort()
    p50 = int((int(ranks[draws // 2 - 1]) + int(ranks[draws // 2]) + 1) // 2)
    p_lo = int(ranks[int(LIKELY_LOW_Q * draws)])
    p_hi = int(ranks[min(draws - 1, int(LIKELY_HIGH_Q * draws))])
    return p50, (min(p_lo, p50), max(p_hi, p50)), _select_milestones(ranks, total)


def read_player_features(
    connection: Any, player_ids: Sequence[int]
) -> tuple[dict[int, PlayerHistoryRow], PredictorMeta | None]:
    """Read cached daily player history and latest field pace for the API."""
    meta_row = connection.execute(
        """
        SELECT field_slot_pace, global_att_avg, global_def_avg, tier_averages
        FROM rank_predictor_meta
        ORDER BY as_of_day DESC
        LIMIT 1
        """
    ).fetchone()
    if meta_row is None:
        return {}, None
    raw_tiers = meta_row[3] if isinstance(meta_row[3], dict) else {}
    tier_map = {
        int(k): (float(v[0]), float(v[1]))
        for k, v in raw_tiers.items()
        if isinstance(v, list) and len(v) == 2
    }
    meta = PredictorMeta(
        field_slot_pace=tuple(float(v) for v in meta_row[0]),
        global_att_avg=float(meta_row[1]),
        global_def_avg=float(meta_row[2]),
        tier_averages=tier_map,
    )
    if not player_ids:
        return {}, meta
    rows = connection.execute(
        """
        SELECT player_id, features, exp_after, frac_after
        FROM player_rank_features
        WHERE player_id = ANY(%s)
        """,
        (list(player_ids),),
    ).fetchall()
    out = {
        int(r[0]): PlayerHistoryRow(
            features=tuple(float(v) for v in r[1]),
            exp_after=tuple(float(v) for v in r[2]),
            frac_after=tuple(float(v) for v in r[3]),
        )
        for r in rows
    }
    return out, meta


def expected_avgs(
    tags: Sequence[str],
    history_rows: Sequence[PlayerHistoryRow | None],
    meta: PredictorMeta | None,
) -> dict[str, tuple[float, float]]:
    g_att = 30.0 if meta is None else meta.global_att_avg
    g_def = 30.0 if meta is None else meta.global_def_avg
    return {
        tag: (g_att, g_def) if row is None else (row.features[0], row.features[6])
        for tag, row in zip(tags, history_rows, strict=True)
    }


def save_checkpoint_if_due(
    database: Any,
    day_start: datetime,
    computed_at: datetime,
    prediction: BoardPrediction,
    tags: Sequence[str],
    player_ids: Sequence[int | None],
    seen: set[tuple[datetime, int, str]],
) -> set[tuple[datetime, int, str]]:
    """Best-effort checkpoint save once per (day, slot, model_version)."""
    slot = min(
        projected_place.SLOTS - 1,
        max(0, int((computed_at - day_start) / projected_place.SLOT)),
    )
    key = (day_start, slot, prediction.model_version)
    if slot not in CHECKPOINT_SLOTS or key in seen:
        return seen
    pids, p50s, p10s, p90s = [], [], [], []
    for tag, pid in zip(tags, player_ids, strict=True):
        if pid is None or tag not in prediction.places:
            continue
        mid = prediction.places[tag]
        lo, hi = prediction.likely_ranges.get(tag, (mid, mid))
        pids.append(pid)
        p50s.append(mid)
        p10s.append(lo)
        p90s.append(hi)
    if not pids:
        return seen
    try:
        with database.pool.connection() as connection, connection.transaction():
            record_checkpoint(
                connection, day_start, slot, prediction.model_version,
                pids, p50s, p10s, p90s,
            )
        updated = seen | {key}
        return {k for k in updated if k[0] == day_start} if len(updated) > 24 else updated
    except Exception:  # noqa: BLE001 - checkpoint logging never blocks predictions
        return seen


def record_checkpoint(
    connection: Any,
    day_start: datetime,
    slot: int,
    model_version: str,
    player_ids: Sequence[int],
    p50: Sequence[int],
    p10: Sequence[int],
    p90: Sequence[int],
) -> None:
    """Save one live checkpoint (once per day/slot/model) for post-Reset grading."""
    if slot not in CHECKPOINT_SLOTS or not player_ids:
        return
    connection.execute(
        """
        INSERT INTO rank_predictor_checkpoints (
            ranked_day_start, slot, model_version, player_ids, p50, p10, p90
        ) VALUES (%s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (ranked_day_start, slot, model_version) DO NOTHING
        """,
        (
            day_start,
            slot,
            model_version,
            list(player_ids),
            list(p50),
            list(p10),
            list(p90),
        ),
    )


def refresh_player_features(database: Any) -> None:
    """Worker maintenance task: rebuild daily player rolling features once per
    new finished Legend day and grade any finished checkpoints."""
    global _next_refresh_at
    if monotonic() < _next_refresh_at:
        return
    _next_refresh_at = monotonic() + REFRESH_SECONDS
    started = monotonic()
    try:
        result = _refresh(database, _now())
    except Exception as error:  # noqa: BLE001 - retried after RETRY_SECONDS
        _next_refresh_at = monotonic() + RETRY_SECONDS
        print(
            json.dumps({
                "event": "rank_predictor_features",
                "status": "failed",
                "error": type(error).__name__,
            }),
            flush=True,
        )
        return
    if result is not None:
        print(
            json.dumps({
                "event": "rank_predictor_features",
                "status": "complete",
                **result,
                "seconds": round(monotonic() - started, 1),
            }),
            flush=True,
        )


def _refresh(database: Any, now: datetime) -> dict[str, Any] | None:
    today = ranked_day_for(now).start
    with database.pool.connection() as connection, connection.transaction():
        if not connection.execute(
            "SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 0))",
            ("rank-predictor-features",),
        ).fetchone()[0]:
            return None

        graded = _grade_finished_checkpoints(connection, today)

        latest_board = connection.execute(
            """
            SELECT DISTINCT ON (boundary_at)
                   (boundary_at - interval '1 day') AS day_start, id
            FROM leaderboard_snapshots
            WHERE snapshot_kind = 'frozen' AND state = 'published'
              AND boundary_at <= %(today)s
            ORDER BY boundary_at DESC, version DESC
            LIMIT 1
            """,
            {"today": today},
        ).fetchone()
        if latest_board is None:
            return {"graded_checkpoints": graded} if graded else None
        newest_day = latest_board[0]
        existing = connection.execute(
            "SELECT 1 FROM rank_predictor_meta WHERE as_of_day = %s",
            (newest_day,),
        ).fetchone()
        if existing is not None:
            return {"graded_checkpoints": graded} if graded else None

        boards = connection.execute(
            """
            SELECT DISTINCT ON (boundary_at)
                   (boundary_at - interval '1 day') AS day_start, id
            FROM leaderboard_snapshots
            WHERE snapshot_kind = 'frozen' AND state = 'published'
              AND boundary_at <= %(today)s
              AND boundary_at > %(first)s
            ORDER BY boundary_at ASC, version DESC
            """,
            {"today": today, "first": today - timedelta(days=HISTORY_DAYS)},
        ).fetchall()
        if not boards:
            return None

        player_rows, meta_row = _build_history_from_db(connection, boards)
        connection.execute("DELETE FROM player_rank_features")
        if player_rows:
            with connection.cursor() as cursor:
                cursor.executemany(
                    """
                    INSERT INTO player_rank_features (
                        player_id, as_of_day, features, exp_after, frac_after
                    ) VALUES (%s, %s, %s, %s, %s)
                    """,
                    player_rows,
                )
        connection.execute(
            """
            INSERT INTO rank_predictor_meta (
                as_of_day, field_slot_pace, global_att_avg, global_def_avg, tier_averages
            ) VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (as_of_day) DO UPDATE SET
                field_slot_pace = EXCLUDED.field_slot_pace,
                global_att_avg = EXCLUDED.global_att_avg,
                global_def_avg = EXCLUDED.global_def_avg,
                tier_averages = EXCLUDED.tier_averages,
                built_at = clock_timestamp()
            """,
            meta_row,
        )
        connection.execute(
            "DELETE FROM rank_predictor_meta WHERE as_of_day < %s",
            (today - timedelta(days=HISTORY_DAYS),),
        )
        return {
            "as_of_day": newest_day.astimezone(UTC).isoformat(),
            "players": len(player_rows),
            "days_used": len(boards),
            "graded_checkpoints": graded,
        }


def _grade_finished_checkpoints(connection: Any, today: datetime) -> int:
    """Grade live checkpoints for finished days against their published Daily boards."""
    rows = connection.execute(
        """
        SELECT cp.ranked_day_start, cp.slot, cp.model_version,
               cp.player_ids, cp.p50, cp.p10, cp.p90, board.id
        FROM rank_predictor_checkpoints AS cp
        JOIN LATERAL (
            SELECT id FROM leaderboard_snapshots
            WHERE snapshot_kind = 'frozen' AND state = 'published'
              AND boundary_at = cp.ranked_day_start + interval '1 day'
            ORDER BY version DESC
            LIMIT 1
        ) AS board ON true
        LEFT JOIN rank_predictor_accuracy AS acc
          ON acc.ranked_day_start = cp.ranked_day_start
         AND acc.slot = cp.slot
         AND acc.model_version = cp.model_version
        WHERE cp.ranked_day_start < %s AND acc.ranked_day_start IS NULL
        """,
        (today,),
    ).fetchall()
    graded = 0
    for day_start, slot, version, pids, p50, p10, p90, snap_id in rows:
        truth = dict(
            connection.execute(
                """
                SELECT player_id, position
                FROM leaderboard_snapshot_entries
                WHERE snapshot_id = %s
                """,
                (snap_id,),
            ).fetchall()
        )
        errs, e200, e1k, cov = [], [], [], []
        for pid, pred, lo, hi in zip(pids, p50, p10, p90, strict=True):
            actual = truth.get(int(pid))
            if actual is None:
                continue
            err = abs(int(pred) - int(actual))
            errs.append(err)
            if actual <= 200:
                e200.append(err)
            if actual <= 1000:
                e1k.append(err)
            cov.append(1.0 if lo <= actual <= hi else 0.0)
        if not errs:
            continue
        connection.execute(
            """
            INSERT INTO rank_predictor_accuracy (
                ranked_day_start, slot, model_version, snapshot_id,
                player_count, median_abs_error, top200_median_error,
                top1000_median_error, likely_coverage
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (ranked_day_start, slot, model_version) DO NOTHING
            """,
            (
                day_start,
                slot,
                version,
                int(snap_id),
                len(errs),
                float(np.median(errs)),
                float(np.median(e200)) if e200 else None,
                float(np.median(e1k)) if e1k else None,
                float(np.mean(cov)),
            ),
        )
        graded += 1
    connection.execute(
        "DELETE FROM rank_predictor_checkpoints WHERE ranked_day_start < %s",
        (today - timedelta(days=CHECKPOINT_RETENTION_DAYS),),
    )
    connection.execute(
        "DELETE FROM rank_predictor_accuracy WHERE ranked_day_start < %s",
        (today - timedelta(days=ACCURACY_RETENTION_DAYS),),
    )
    return graded


def _build_history_from_db(
    connection: Any, boards: Sequence[tuple[datetime, int]]
) -> tuple[list[tuple[Any, ...]], tuple[Any, ...]]:
    """Compute exact 31-scalar per-player rolling history + 11-slot timing
    curves + 7-day field pace across the finished ``boards`` in chronological order."""
    d7, d28 = 0.85, 0.94
    a_c7: dict[int, float] = defaultdict(float)
    a_g7: dict[int, float] = defaultdict(float)
    a_g2_7: dict[int, float] = defaultdict(float)
    a_3_7: dict[int, float] = defaultdict(float)
    a_low7: dict[int, float] = defaultdict(float)
    d_c7: dict[int, float] = defaultdict(float)
    d_l7: dict[int, float] = defaultdict(float)
    d_l2_7: dict[int, float] = defaultdict(float)
    d_3_7: dict[int, float] = defaultdict(float)
    days_w7: dict[int, float] = defaultdict(float)
    att_tot7: dict[int, float] = defaultdict(float)
    net_tot7: dict[int, float] = defaultdict(float)
    all8_w7: dict[int, float] = defaultdict(float)
    zero_w7: dict[int, float] = defaultdict(float)
    after_w7: list[dict[int, float]] = [defaultdict(float) for _ in REF_SLOTS]
    fin_hr_w: dict[int, float] = defaultdict(float)
    fin_hr_c: dict[int, float] = defaultdict(float)

    a_c28: dict[int, float] = defaultdict(float)
    a_g28: dict[int, float] = defaultdict(float)
    d_c28: dict[int, float] = defaultdict(float)
    d_l28: dict[int, float] = defaultdict(float)
    days_w28: dict[int, float] = defaultdict(float)
    att_tot28: dict[int, float] = defaultdict(float)
    net_tot28: dict[int, float] = defaultdict(float)
    rank_w28: dict[int, float] = defaultdict(float)
    rank_c28: dict[int, float] = defaultdict(float)
    wkday_att: dict[int, float] = defaultdict(float)
    wkday_cnt: dict[int, float] = defaultdict(float)
    wkend_att: dict[int, float] = defaultdict(float)
    wkend_cnt: dict[int, float] = defaultdict(float)

    prev_rank: dict[int, float] = {}
    prev_eos_rank: dict[int, float] = {}
    streak_full8: dict[int, int] = defaultdict(int)
    streak_zero: dict[int, int] = defaultdict(int)
    tier_ag: dict[int, float] = defaultdict(float)
    tier_ac: dict[int, float] = defaultdict(float)
    tier_dl: dict[int, float] = defaultdict(float)
    tier_dc: dict[int, float] = defaultdict(float)
    g_ag = g_ac = g_dl = g_dc = 0.0

    recent3: list[dict[int, tuple[int, int, int, int]]] = []
    field_slot_hist: list[list[tuple[float, float, float]]] = []
    # Army-type daily counts for causal switch detection
    army_ring: list[dict[int, dict[int, int]]] = []
    cutoffs = [s * 900 for s in REF_SLOTS]

    last_day_players: list[tuple[int, int]] = []

    for day_start, snap_id in boards:
        # Decay rolling accumulators
        for dct in (
            a_c7, a_g7, a_g2_7, a_3_7, a_low7,
            d_c7, d_l7, d_l2_7, d_3_7,
            days_w7, att_tot7, net_tot7, all8_w7, zero_w7,
            fin_hr_w, fin_hr_c, tier_ag, tier_ac, tier_dl, tier_dc,
        ):
            for k in list(dct):
                v = dct[k] * d7
                if v < 1e-4:
                    del dct[k]
                else:
                    dct[k] = v
        for sd in after_w7:
            for k in list(sd):
                v = sd[k] * d7
                if v < 1e-4:
                    del sd[k]
                else:
                    sd[k] = v
        for dct in (
            a_c28, a_g28, d_c28, d_l28,
            days_w28, att_tot28, net_tot28, rank_w28, rank_c28,
            wkday_att, wkday_cnt, wkend_att, wkend_cnt,
        ):
            for k in list(dct):
                v = dct[k] * d28
                if v < 1e-4:
                    del dct[k]
                else:
                    dct[k] = v
        g_ag *= d7
        g_ac *= d7
        g_dl *= d7
        g_dc *= d7

        entries = connection.execute(
            """
            SELECT player_id, position, trophies
            FROM leaderboard_snapshot_entries
            WHERE snapshot_id = %s
            ORDER BY position
            """,
            (snap_id,),
        ).fetchall()
        n = len(entries)
        if n == 0:
            continue
        p_set = {int(r[0]) for r in entries}
        last_day_players = [(int(r[0]), int(r[2])) for r in entries]

        ac_d: dict[int, int] = defaultdict(int)
        ag_d: dict[int, int] = defaultdict(int)
        ag2_d: dict[int, int] = defaultdict(int)
        a3_d: dict[int, int] = defaultdict(int)
        alow_d: dict[int, int] = defaultdict(int)
        dc_d: dict[int, int] = defaultdict(int)
        dl_d: dict[int, int] = defaultdict(int)
        dl2_d: dict[int, int] = defaultdict(int)
        d3_d: dict[int, int] = defaultdict(int)
        last_a_d: dict[int, int] = {}
        aft_d: list[dict[int, int]] = [defaultdict(int) for _ in REF_SLOTS]

        slot_da = [0] * len(REF_SLOTS)
        slot_dag = [0] * len(REF_SLOTS)
        slot_dd = [0] * len(REF_SLOTS)
        slot_ddl = [0] * len(REF_SLOTS)

        for att_id, def_id, sec, gain, loss in connection.execute(
            """
            SELECT battle.attacker_player_id, battle.defender_player_id,
                   EXTRACT(EPOCH FROM (battle.created_at + interval '60 seconds' - %(start)s))::int,
                   COALESCE(attacker.attacker_gain, defender.attacker_gain, 0),
                   COALESCE(defender.defender_loss, attacker.defender_loss, 0)
            FROM legend_battles AS battle
            LEFT JOIN battle_perspectives AS attacker_side
              ON attacker_side.battle_id = battle.id AND attacker_side.perspective = 'attacker'
            LEFT JOIN battle_evidence AS attacker ON attacker.id = attacker_side.evidence_id
            LEFT JOIN battle_perspectives AS defender_side
              ON defender_side.battle_id = battle.id AND defender_side.perspective = 'defender'
            LEFT JOIN battle_evidence AS defender ON defender.id = defender_side.evidence_id
            WHERE battle.ranked_day_start = %(start)s
              AND (attacker.battle_timestamp IS NULL OR attacker.battle_timestamp < %(end)s)
            """,
            {"start": day_start, "end": day_start + timedelta(days=1)},
        ):
            s_val = int(sec)
            g_val = int(gain)
            l_val = int(loss)
            ai = int(att_id)
            di = int(def_id)
            if ai in p_set:
                ac_d[ai] += 1
                ag_d[ai] += g_val
                ag2_d[ai] += g_val * g_val
                if g_val == MAX_BATTLE_TROPHIES:
                    a3_d[ai] += 1
                elif g_val <= 16:
                    alow_d[ai] += 1
                if s_val > last_a_d.get(ai, -1):
                    last_a_d[ai] = s_val
                for si, cut in enumerate(cutoffs):
                    if s_val > cut:
                        aft_d[si][ai] += 1
                    else:
                        slot_da[si] += 1
                        slot_dag[si] += g_val
            if di in p_set:
                dc_d[di] += 1
                dl_d[di] += l_val
                dl2_d[di] += l_val * l_val
                if l_val == MAX_BATTLE_TROPHIES:
                    d3_d[di] += 1
                for si, cut in enumerate(cutoffs):
                    if s_val <= cut:
                        slot_dd[si] += 1
                        slot_ddl[si] += l_val

        # Daily army type counts for switch detection
        day_armies: dict[int, dict[int, int]] = defaultdict(dict)
        for pid, tid, cnt in connection.execute(
            """
            SELECT c.population_player_id, t.type_id, SUM(c.attacks)::int
            FROM army_package_day_counts AS c
            JOIN army_package_types AS t ON t.exact_army_id = c.exact_army_id
            WHERE c.ranked_day_start = %s
            GROUP BY c.population_player_id, t.type_id
            """,
            (day_start,),
        ):
            day_armies[int(pid)][int(tid)] = int(cnt)
        army_ring.append(day_armies)
        if len(army_ring) > 28:
            army_ring.pop(0)

        sday = ranked_day_for(day_start).day_number
        is_wkend = day_start.weekday() >= 5
        day_rec: dict[int, tuple[int, int, int, int]] = {}
        new_prev: dict[int, float] = {}
        for pid_raw, pos_raw, ft_raw in entries:
            p = int(pid_raw)
            rk_pct = float(pos_raw) / max(1.0, float(n))
            new_prev[p] = rk_pct
            if sday == SEASON_DAY_COUNT:
                prev_eos_rank[p] = rk_pct
            aci, agi, dci, dli = ac_d[p], ag_d[p], dc_d[p], dl_d[p]
            neti = agi - dli
            day_rec[p] = (aci, agi, dci, dli)
            days_w7[p] += 1.0
            att_tot7[p] += aci
            net_tot7[p] += neti
            if aci >= MAX_DAILY_ATTACKS:
                all8_w7[p] += 1.0
                streak_full8[p] = min(14, streak_full8[p] + 1)
                streak_zero[p] = 0
            elif aci == 0:
                zero_w7[p] += 1.0
                streak_zero[p] = min(14, streak_zero[p] + 1)
                streak_full8[p] = 0
            else:
                streak_full8[p] = 0
                streak_zero[p] = 0
            if p in last_a_d and last_a_d[p] >= 0:
                fin_hr_w[p] += min(24.0, last_a_d[p] / 3600.0)
                fin_hr_c[p] += 1.0
            days_w28[p] += 1.0
            att_tot28[p] += aci
            net_tot28[p] += neti
            rank_w28[p] += rk_pct
            rank_c28[p] += 1.0
            if is_wkend:
                wkend_att[p] += aci
                wkend_cnt[p] += 1.0
            else:
                wkday_att[p] += aci
                wkday_cnt[p] += 1.0
            bkt = (int(ft_raw) // 100) * 100
            if aci > 0:
                a_c7[p] += aci
                a_g7[p] += agi
                a_g2_7[p] += ag2_d[p]
                a_3_7[p] += a3_d[p]
                a_low7[p] += alow_d[p]
                a_c28[p] += aci
                a_g28[p] += agi
                tier_ag[bkt] += agi
                tier_ac[bkt] += aci
                g_ag += agi
                g_ac += aci
                for si in range(len(REF_SLOTS)):
                    v = aft_d[si].get(p, 0)
                    if v > 0:
                        after_w7[si][p] += v
            if dci > 0:
                d_c7[p] += dci
                d_l7[p] += dli
                d_l2_7[p] += dl2_d[p]
                d_3_7[p] += d3_d[p]
                d_c28[p] += dci
                d_l28[p] += dli
                tier_dl[bkt] += dli
                tier_dc[bkt] += dci
                g_dl += dli
                g_dc += dci

        prev_rank = new_prev
        recent3.append(day_rec)
        if len(recent3) > 3:
            recent3.pop(0)
        field_slot_hist.append([
            (
                slot_dag[si] / max(1.0, float(slot_da[si])),
                slot_ddl[si] / max(1.0, float(slot_dd[si])),
                slot_da[si] / max(1.0, float(n)),
            )
            for si in range(len(REF_SLOTS))
        ])
        if len(field_slot_hist) > 7:
            field_slot_hist.pop(0)

    # Aggregate army-switch features from army_ring (last 3d, last 7d, prior 14d, last 28d)
    c3: dict[int, dict[int, int]] = defaultdict(lambda: defaultdict(int))
    c7: dict[int, dict[int, int]] = defaultdict(lambda: defaultdict(int))
    c28: dict[int, dict[int, int]] = defaultdict(lambda: defaultdict(int))
    cp14: dict[int, dict[int, int]] = defaultdict(lambda: defaultdict(int))
    ring_len = len(army_ring)
    for idx, dm in enumerate(army_ring):
        age = ring_len - 1 - idx  # 0 = newest day
        for p, tm in dm.items():
            for tid, cnt in tm.items():
                c28[p][tid] += cnt
                if age < 3:
                    c3[p][tid] += cnt
                elif age < 17:
                    cp14[p][tid] += cnt
                if age < 7:
                    c7[p][tid] += cnt

    g_att = g_ag / max(1.0, g_ac) if g_ac > 0 else 30.0
    g_def = g_dl / max(1.0, g_dc) if g_dc > 0 else 30.0
    tier_json = {
        str(bkt): [
            round(tier_ag[bkt] / tier_ac[bkt], 3) if tier_ac.get(bkt, 0.0) > 20.0 else round(g_att, 3),
            round(tier_dl[bkt] / tier_dc[bkt], 3) if tier_dc.get(bkt, 0.0) > 20.0 else round(g_def, 3),
        ]
        for bkt in set(tier_ac) | set(tier_dc)
    }

    newest_day = boards[-1][0]
    d1 = recent3[-1] if len(recent3) >= 1 else {}
    d2 = recent3[-2] if len(recent3) >= 2 else {}
    d3 = recent3[-3] if len(recent3) >= 3 else {}
    default_fracs = [1.0 - s / 96.0 for s in REF_SLOTS]

    # Save rows for all players seen in the newest board (plus any recent active player)
    last_t_map = dict(last_day_players)
    all_pids = set(last_t_map) | set(days_w7)
    out_rows: list[tuple[Any, ...]] = []
    for p in all_pids:
        t_ref = last_t_map.get(p, 5000)
        bkt = (t_ref // 100) * 100
        pa = tier_ag[bkt] / tier_ac[bkt] if tier_ac.get(bkt, 0.0) > 20.0 else g_att
        pd = tier_dl[bkt] / tier_dc[bkt] if tier_dc.get(bkt, 0.0) > 20.0 else g_def

        ac = a_c7.get(p, 0.0)
        ag = a_g7.get(p, 0.0)
        ma7 = (ag + 12.0 * pa) / (ac + 12.0)
        var_a = max(4.0, a_g2_7.get(p, 0.0) / ac - (ag / ac) ** 2) if ac > 1.5 else 72.25
        sd_a = math.sqrt((ac * var_a + 10.0 * 72.25) / (ac + 10.0))
        p3_a = (a_3_7.get(p, 0.0) + 4.0 * 0.40) / (ac + 4.0)
        plow_a = (a_low7.get(p, 0.0) + 4.0 * 0.08) / (ac + 4.0)
        ma28 = (a_g28.get(p, 0.0) + 16.0 * pa) / (a_c28.get(p, 0.0) + 16.0)

        dc = d_c7.get(p, 0.0)
        dl = d_l7.get(p, 0.0)
        md7 = (dl + 14.0 * pd) / (dc + 14.0)
        var_d = max(4.0, d_l2_7.get(p, 0.0) / dc - (dl / dc) ** 2) if dc > 1.5 else 72.25
        sd_d = math.sqrt((dc * var_d + 10.0 * 72.25) / (dc + 10.0))
        p3_d = (d_3_7.get(p, 0.0) + 4.0 * 0.40) / (dc + 4.0)
        md28 = (d_l28.get(p, 0.0) + 18.0 * pd) / (d_c28.get(p, 0.0) + 18.0)

        w7 = days_w7.get(p, 0.0)
        r7 = (att_tot7.get(p, 0.0) + 6.5) / (w7 + 1.0)
        w28 = days_w28.get(p, 0.0)
        r28 = (att_tot28.get(p, 0.0) + 1.5 * 6.5) / (w28 + 1.5)
        p_all8 = (all8_w7.get(p, 0.0) + 0.5) / (w7 + 1.0)
        p_zero = (zero_w7.get(p, 0.0) + 0.1) / (w7 + 1.0)

        r1 = d1.get(p, (0, 0, 0, 0))
        r2 = d2.get(p, (0, 0, 0, 0))
        r3 = d3.get(p, (0, 0, 0, 0))
        ma3 = (r1[1] + r2[1] + r3[1] + 6.0 * ma7) / (r1[0] + r2[0] + r3[0] + 6.0)
        md3 = (r1[3] + r2[3] + r3[3] + 6.0 * md7) / (r1[2] + r2[2] + r3[2] + 6.0)

        rc28 = rank_c28.get(p, 0.0)
        ark = (rank_w28.get(p, 0.0) + 0.25) / (rc28 + 0.5)
        prk = prev_rank.get(p, ark)
        erk = prev_eos_rank.get(p, ark)
        n7 = net_tot7.get(p, 0.0) / (w7 + 1.0)
        n28 = net_tot28.get(p, 0.0) / (w28 + 1.5)
        wdr = (wkday_att.get(p, 0.0) + 1.5 * r7) / (wkday_cnt.get(p, 0.0) + 1.5)
        wer = (wkend_att.get(p, 0.0) + 1.5 * r7) / (wkend_cnt.get(p, 0.0) + 1.5)
        fhr = (fin_hr_w.get(p, 0.0) + 18.0) / (fin_hr_c.get(p, 0.0) + 1.0)

        tm3 = c3.get(p)
        if tm3:
            tot3 = sum(tm3.values())
            cur_main = max(tm3.items(), key=lambda kv: kv[1])[0]
            pm = cp14.get(p)
            if pm:
                prior_main = max(pm.items(), key=lambda kv: kv[1])[0]
                sw = 1.0 - (tm3.get(prior_main, 0) / max(1, tot3))
            else:
                sw = 0.0
            fam_v = math.log1p(c28[p].get(cur_main, 0)) if p in c28 else math.log1p(tot3)
            div_v = float(min(6, len(c7[p]))) if p in c7 else 1.0
        else:
            sw, fam_v, div_v = 0.0, 3.0, 1.0

        feats = [
            float(ma7), float(sd_a), float(p3_a), float(plow_a), float(ma28), float(ma3),
            float(md7), float(sd_d), float(p3_d), float(md28), float(md3),
            float(r7), float(r28), float(p_all8), float(p_zero),
            float(r1[0]), float(r2[0] + r3[0]), float(r1[2]),
            float(prk), float(erk), float(ark),
            float(n7), float(n28),
            float(wdr), float(wer),
            float(fhr), float(streak_full8.get(p, 0)), float(streak_zero.get(p, 0)),
            float(sw), float(fam_v), float(div_v),
        ]
        exp_a = [
            float((after_w7[si].get(p, 0.0) + r7 * default_fracs[si]) / (w7 + 1.0))
            for si in range(len(REF_SLOTS))
        ]
        frac_a = [
            float((after_w7[si].get(p, 0.0) + 2.0 * default_fracs[si]) / (ac + 2.0))
            for si in range(len(REF_SLOTS))
        ]
        out_rows.append((p, newest_day, feats, exp_a, frac_a))

    # Average 7-day field pace across the 11 reference slots (33 floats)
    pace_flat: list[float] = []
    for si in range(len(REF_SLOTS)):
        if field_slot_hist:
            pace_flat.extend([
                float(np.mean([h[si][0] for h in field_slot_hist])),
                float(np.mean([h[si][1] for h in field_slot_hist])),
                float(np.mean([h[si][2] for h in field_slot_hist])),
            ])
        else:
            pace_flat.extend([g_att, g_def, 4.0])

    meta_row = (newest_day, pace_flat, float(g_att), float(g_def), Jsonb(tier_json))
    return out_rows, meta_row
