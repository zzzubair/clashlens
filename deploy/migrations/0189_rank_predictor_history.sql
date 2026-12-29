-- Clash Lens deployment migration 0189.
-- What the dashboard's rank predictor knows about each player before a
-- Legend day starts, and how far off its predictions were
-- (rank_history.py, rank_predictor.py).
--
-- rank_predictor_days: one row for each of the last 30 finished Legend days,
-- every Daily board player's battles that day as 21 small counts. About
-- 14,500 players take 0.8 MB a day before compression, at most 24 MB in all.
-- rank_predictor_history: one row, replaced as days come in, those days as 53
-- numbers per player. About 26,000 players take 6 MB.
-- rank_predictor_checkpoints: the predictions made at 6 hours of a day, about
-- 0.3 MB each, kept 2 days until the worker has compared them with the
-- finished board: at most 6 MB.
-- rank_predictor_accuracy: those comparisons, one small row each, 90 days.
-- Every table is pruned as it is written, so none grows with time.
BEGIN;

CREATE TABLE IF NOT EXISTS rank_predictor_days (
    ranked_day_start timestamptz PRIMARY KEY,
    -- The Daily board the day was counted from; players are in its order.
    snapshot_id bigint NOT NULL
        REFERENCES leaderboard_snapshots (id) ON DELETE CASCADE,
    player_ids bigint[] NOT NULL,
    trophies integer[] NOT NULL
        CHECK (cardinality(trophies) = cardinality(player_ids)),
    -- rank_history.count_day's counts, 21 little-endian int16 per player.
    counts bytea NOT NULL
        CHECK (octet_length(counts) = 42 * cardinality(player_ids)),
    -- The whole board's pace, 11 times of day x 3 little-endian float32.
    pace bytea NOT NULL CHECK (octet_length(pace) = 132),
    built_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE INDEX IF NOT EXISTS rank_predictor_days_snapshot
    ON rank_predictor_days (snapshot_id);

CREATE TABLE IF NOT EXISTS rank_predictor_history (
    -- The newest finished Legend day it includes, and the newest whose
    -- armies were counted when it was built.
    as_of_day timestamptz PRIMARY KEY,
    armies_day timestamptz,
    -- Sorted, with rank_history.History's little-endian float32 numbers.
    player_ids bigint[] NOT NULL,
    form bytea NOT NULL CHECK (octet_length(form) = 212 * cardinality(player_ids)),
    pace bytea NOT NULL CHECK (octet_length(pace) = 132),
    levels bytea NOT NULL CHECK (octet_length(levels) = 800),
    built_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE IF NOT EXISTS rank_predictor_checkpoints (
    ranked_day_start timestamptz NOT NULL,
    slot smallint NOT NULL CHECK (slot BETWEEN 0 AND 95),
    model_version text NOT NULL,
    player_ids bigint[] NOT NULL,
    places integer[] NOT NULL
        CHECK (cardinality(places) = cardinality(player_ids)),
    best integer[] NOT NULL
        CHECK (cardinality(best) = cardinality(player_ids)),
    worst integer[] NOT NULL
        CHECK (cardinality(worst) = cardinality(player_ids)),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (ranked_day_start, slot, model_version)
);

CREATE TABLE IF NOT EXISTS rank_predictor_accuracy (
    ranked_day_start timestamptz NOT NULL,
    slot smallint NOT NULL CHECK (slot BETWEEN 0 AND 95),
    model_version text NOT NULL,
    snapshot_id bigint NOT NULL
        REFERENCES leaderboard_snapshots (id) ON DELETE CASCADE,
    players integer NOT NULL CHECK (players > 0),
    -- Places between the projected and the real finish, in the middle.
    median_miss real NOT NULL,
    median_miss_top_200 real,
    median_miss_top_1000 real,
    -- The share who finished inside their Likely range, meant to be 0.8.
    in_likely_range real NOT NULL CHECK (in_likely_range BETWEEN 0 AND 1),
    graded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (ranked_day_start, slot, model_version)
);

CREATE INDEX IF NOT EXISTS rank_predictor_accuracy_snapshot
    ON rank_predictor_accuracy (snapshot_id);

REVOKE ALL ON rank_predictor_days, rank_predictor_history,
    rank_predictor_checkpoints, rank_predictor_accuracy FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON rank_predictor_days
    TO clashlens_python_worker;
GRANT SELECT, INSERT, DELETE ON rank_predictor_history, rank_predictor_accuracy
    TO clashlens_python_worker;
GRANT SELECT, DELETE ON rank_predictor_checkpoints TO clashlens_python_worker;
GRANT SELECT ON rank_predictor_history TO clashlens_python_api;
GRANT SELECT, INSERT ON rank_predictor_checkpoints TO clashlens_python_api;

INSERT INTO clash_lens_schema_migrations(version) VALUES (189)
ON CONFLICT (version) DO NOTHING;
COMMIT;
