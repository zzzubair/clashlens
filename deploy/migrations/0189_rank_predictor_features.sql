-- Clash Lens deployment migration 0189.
-- Rolling per-player history and live accuracy tracking for the 90-day rank
-- predictor (rank_predictor.py).
--
-- 1. player_rank_features holds one compact row per recent/active player
--    (~14,500 rows, ~2 MB total), overwritten once a day after Reset by the
--    worker so it never grows with Season count.
-- 2. rank_predictor_meta holds the latest 7-day rolling field pace (one row
--    per finished Legend day, pruned past 30 days).
-- 3. rank_predictor_checkpoints holds up to 6 live snapshots per day
--    (09:00, 13:00, 17:00, 21:00, 01:00, 03:00 UTC) for the last 2 days only
--    so the worker can grade each finished day's live predictions against its
--    published Daily board and delete the raw checkpoint arrays right after.
-- 4. rank_predictor_accuracy keeps the graded summary per (day, slot, model)
--    for the last 90 days (at most ~540 tiny rows, <50 KB).
BEGIN;

CREATE TABLE IF NOT EXISTS player_rank_features (
    player_id bigint PRIMARY KEY
        REFERENCES players (id) ON DELETE CASCADE,
    as_of_day timestamptz NOT NULL,
    -- 31 rolling scalars: 3d/7d/28d offense/defense averages and spreads,
    -- completion rates, weekday/weekend rate, typical finish hour, streaks,
    -- prior rank, last-Season EOS rank, and 3 army-switch metrics.
    features real[] NOT NULL
        CHECK (cardinality(features) = 31),
    -- Expected remaining attacks and fraction after the 11 reference slots.
    exp_after real[] NOT NULL
        CHECK (cardinality(exp_after) = 11),
    frac_after real[] NOT NULL
        CHECK (cardinality(frac_after) = 11),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE IF NOT EXISTS rank_predictor_meta (
    as_of_day timestamptz PRIMARY KEY,
    -- 11 reference slots x (att_avg, def_avg, done_a_per_player) = 33 floats.
    field_slot_pace real[] NOT NULL
        CHECK (cardinality(field_slot_pace) = 33),
    -- Global fallback attack gain and defense loss per battle.
    global_att_avg real NOT NULL,
    global_def_avg real NOT NULL,
    -- 100-trophy bucket averages stored as JSONB {"5000": [att, def], ...}.
    tier_averages jsonb NOT NULL DEFAULT '{}'::jsonb,
    built_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE IF NOT EXISTS rank_predictor_checkpoints (
    ranked_day_start timestamptz NOT NULL,
    slot smallint NOT NULL CHECK (slot BETWEEN 0 AND 95),
    model_version text NOT NULL,
    player_ids bigint[] NOT NULL,
    p50 integer[] NOT NULL
        CHECK (cardinality(p50) = cardinality(player_ids)),
    p10 integer[] NOT NULL
        CHECK (cardinality(p10) = cardinality(player_ids)),
    p90 integer[] NOT NULL
        CHECK (cardinality(p90) = cardinality(player_ids)),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (ranked_day_start, slot, model_version)
);

CREATE TABLE IF NOT EXISTS rank_predictor_accuracy (
    ranked_day_start timestamptz NOT NULL,
    slot smallint NOT NULL CHECK (slot BETWEEN 0 AND 95),
    model_version text NOT NULL,
    snapshot_id bigint NOT NULL
        REFERENCES leaderboard_snapshots (id) ON DELETE CASCADE,
    player_count integer NOT NULL CHECK (player_count >= 0),
    median_abs_error real NOT NULL,
    top200_median_error real,
    top1000_median_error real,
    likely_coverage real NOT NULL,
    logged_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (ranked_day_start, slot, model_version)
);

REVOKE ALL ON player_rank_features, rank_predictor_meta,
    rank_predictor_checkpoints, rank_predictor_accuracy FROM PUBLIC;

GRANT SELECT, INSERT, UPDATE, DELETE ON player_rank_features,
    rank_predictor_meta, rank_predictor_checkpoints, rank_predictor_accuracy
    TO clashlens_python_worker;

GRANT SELECT ON player_rank_features, rank_predictor_meta,
    rank_predictor_accuracy TO clashlens_python_api;
GRANT SELECT, INSERT ON rank_predictor_checkpoints TO clashlens_python_api;

INSERT INTO clash_lens_schema_migrations(version) VALUES (189)
ON CONFLICT (version) DO NOTHING;
COMMIT;
