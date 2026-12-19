-- Clash Lens deployment migration 0149.
-- Legend II and Legend III weekly groups: each is up to 100 players the game
-- ranks against each other from one Monday Reset to the next. The collector
-- will read every group of the week every 30 minutes on its own key and
-- each finished week's final table once. This migration only adds the
-- tables; nothing writes or reads them until the group reader and finder
-- land, and no Legend I table, function or grant changes.
--
-- Players are kept by tag, never as rows in players, so tracking and the
-- Weekly league record never see them. Rows are only added: the collector
-- may fill a read's archive pointer and a Monday comparison's answers, and
-- nothing else is changed or deleted.
--
-- Size at 2,800 groups (700 Legend II, 2,100 Legend III) read every 30
-- minutes, measured on PostgreSQL 18 with indexes: about 0.53 GB a day,
-- 190 GB a year. Battles 0.30 (both sides of every battle, the most it can
-- be), standings changes 0.18, reads 0.04, finals and Monday comparison
-- 0.01 each. Archiving each changed answer the way other responses are
-- archived adds rows outside these tables.
BEGIN;

-- found_tag is the member whose profile named the group: the game answers a
-- group only when asked with one of its members' tags. Profiles name a week
-- by its Monday Reset in Unix seconds (currentLeagueSeasonId 1792386000 was
-- Monday 19 October 2026 05:00 UTC), and a group is asked for with it.
CREATE TABLE league_groups (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    week_start timestamptz NOT NULL CHECK (week_start = clashlens_week_start(week_start)),
    league_tier_id integer NOT NULL CHECK (league_tier_id IN (105000034, 105000035)),
    found_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    group_tag text NOT NULL,
    found_tag text NOT NULL,
    UNIQUE (week_start, group_tag)
);

-- One row per answer: the light record that stands in for the five generic
-- rows a saved profile gets. The raw bytes go to the archive under their
-- hash like every other response; archive_reference stays NULL until that
-- upload is verified, and can then name only an archived copy of these
-- exact bytes.
CREATE TABLE league_group_reads (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    group_id bigint NOT NULL REFERENCES league_groups (id),
    read_at timestamptz NOT NULL,
    asked_tag text NOT NULL,
    response_hash text NOT NULL CHECK (response_hash ~ '^[0-9a-f]{64}$'),
    archive_reference text,
    FOREIGN KEY (response_hash, archive_reference)
        REFERENCES archive_catalogue (response_hash, archive_reference)
);
CREATE INDEX league_group_reads_group ON league_group_reads (group_id, read_at);
CREATE INDEX league_group_reads_unarchived ON league_group_reads (response_hash)
    WHERE archive_reference IS NULL;

-- A member's numbers in a read where they differ from that member's last
-- saved ones; a group's first read saves all of them. place is the member's
-- position in the answer's member list, the game's own order: for 10 tied
-- players of a finished Legend II week it matched their official place 10
-- times out of 10. tied: another member had the same trophies in that read.
CREATE TABLE league_group_standings (
    read_id bigint NOT NULL REFERENCES league_group_reads (id),
    trophies integer NOT NULL CHECK (trophies >= 0),
    place smallint NOT NULL CHECK (place > 0),
    attack_wins smallint NOT NULL CHECK (attack_wins >= 0),
    attack_losses smallint NOT NULL CHECK (attack_losses >= 0),
    defense_wins smallint NOT NULL CHECK (defense_wins >= 0),
    defense_losses smallint NOT NULL CHECK (defense_losses >= 0),
    tied boolean NOT NULL,
    player_tag text NOT NULL,
    PRIMARY KEY (read_id, player_tag)
);

-- Each member's final standing in a finished week, from the read taken after
-- the week ended that gave it (read_id). Names are kept here because the raw
-- answer they come from expires.
CREATE TABLE league_group_finals (
    group_id bigint NOT NULL REFERENCES league_groups (id),
    read_id bigint NOT NULL REFERENCES league_group_reads (id),
    trophies integer NOT NULL CHECK (trophies >= 0),
    place smallint NOT NULL CHECK (place > 0),
    attack_wins smallint NOT NULL CHECK (attack_wins >= 0),
    attack_losses smallint NOT NULL CHECK (attack_losses >= 0),
    defense_wins smallint NOT NULL CHECK (defense_wins >= 0),
    defense_losses smallint NOT NULL CHECK (defense_losses >= 0),
    tied boolean NOT NULL,
    player_tag text NOT NULL,
    player_name text NOT NULL,
    clan_tag text,
    clan_name text,
    PRIMARY KEY (group_id, player_tag),
    UNIQUE (group_id, place),
    CHECK ((clan_tag IS NULL) = (clan_name IS NULL))
);

-- The battles in an answer's attack and defense logs, which list only the
-- asking member's own (player_tag); attack tells which log. Every later read
-- asked with that member lists them again, so each is kept once, from the
-- first read that returned it. A battle is between two members of one group,
-- so asking with both of them returns it twice, once from each side; both
-- are kept, since the game does not say that the two sides' times match.
-- trophies is the log row's own number for that battle.
CREATE TABLE league_group_battles (
    group_id bigint NOT NULL REFERENCES league_groups (id),
    read_id bigint NOT NULL REFERENCES league_group_reads (id),
    battle_at timestamptz NOT NULL,
    stars smallint NOT NULL CHECK (stars BETWEEN 0 AND 3),
    destruction smallint NOT NULL CHECK (destruction BETWEEN 0 AND 100),
    trophies smallint NOT NULL,
    attack boolean NOT NULL,
    player_tag text NOT NULL,
    opponent_tag text NOT NULL,
    PRIMARY KEY (group_id, player_tag, attack, opponent_tag, battle_at)
);

-- Each Monday, a player's league from that Reset by three answers side by
-- side. The existing per-player profile scan of the promotion list (scan_*)
-- decides promotions; these rows show whether last week's group final tables
-- (finals_*: top 3 of a Legend II group into Legend I) and the finder's own
-- profile read after the Reset (proof_*) would have decided the same. Each
-- is NULL until it is known; not_found: the game had no such player.
CREATE TABLE league_group_promotion_checks (
    monday_at timestamptz NOT NULL CHECK (monday_at = clashlens_week_start(monday_at)),
    finals_group_id bigint REFERENCES league_groups (id),
    finals_at timestamptz,
    proof_at timestamptz,
    scan_at timestamptz,
    player_tag text NOT NULL,
    finals_league text CHECK (finals_league IN (
        'legend_i', 'legend_ii', 'legend_iii', 'below_legend_iii'
    )),
    proof_league text CHECK (proof_league IN (
        'legend_i', 'legend_ii', 'legend_iii', 'below_legend_iii', 'not_found'
    )),
    scan_league text CHECK (scan_league IN (
        'legend_i', 'legend_ii', 'legend_iii', 'below_legend_iii', 'not_found'
    )),
    PRIMARY KEY (monday_at, player_tag),
    CHECK ((finals_league IS NULL) = (finals_group_id IS NULL)
           AND (finals_league IS NULL) = (finals_at IS NULL)),
    CHECK ((proof_league IS NULL) = (proof_at IS NULL)),
    CHECK ((scan_league IS NULL) = (scan_at IS NULL)),
    CHECK (num_nonnulls(finals_league, proof_league, scan_league) > 0)
);

REVOKE ALL ON TABLE league_groups, league_group_reads, league_group_standings,
    league_group_finals, league_group_battles, league_group_promotion_checks
    FROM PUBLIC, clashlens_python_worker, clashlens_python_api, clashlens_collector;
GRANT SELECT, INSERT ON TABLE league_groups, league_group_reads, league_group_standings,
    league_group_finals, league_group_battles, league_group_promotion_checks
    TO clashlens_collector;
GRANT UPDATE (archive_reference) ON TABLE league_group_reads TO clashlens_collector;
GRANT UPDATE (finals_group_id, finals_at, finals_league, proof_at, proof_league,
              scan_at, scan_league)
    ON TABLE league_group_promotion_checks TO clashlens_collector;

INSERT INTO clash_lens_schema_migrations(version) VALUES (149)
ON CONFLICT (version) DO NOTHING;
COMMIT;
