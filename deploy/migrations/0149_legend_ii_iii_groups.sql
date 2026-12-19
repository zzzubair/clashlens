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
-- minutes, measured on PostgreSQL 18 with indexes. At the plan's estimate
-- of 6.4 million battles a week, each kept from both sides, and 12.3 million
-- standings changes, two per battle: about 0.55 GB a day, 200 GB a year
-- (battles 0.30, standings changes 0.19, reads 0.04, finals and Monday
-- comparison 0.01 each). Every group as busy as a Legend II group: 0.71 GB
-- a day. Upper bound with every member saved on every read: 1.63 GB a day;
-- places that move only because others moved fall between the two.
-- Archiving each changed answer the way other responses are archived adds
-- rows outside these tables.
BEGIN;

-- found_tag is the member whose profile named the group. Every ask names a
-- player: the game gives a group's standings whoever is named, but lists
-- battles only when that player is a member. Profiles name a week by its
-- Monday Reset in Unix seconds (currentLeagueSeasonId 1792386000 was Monday
-- 19 October 2026 05:00 UTC), and a group is asked for with it.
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
-- exact bytes. The (id, group_id) key lets finals and battles name a read of
-- their own group only.
CREATE TABLE league_group_reads (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    group_id bigint NOT NULL REFERENCES league_groups (id),
    read_at timestamptz NOT NULL,
    asked_tag text NOT NULL,
    response_hash text NOT NULL CHECK (response_hash ~ '^[0-9a-f]{64}$'),
    archive_reference text,
    UNIQUE (id, group_id),
    FOREIGN KEY (response_hash, archive_reference)
        REFERENCES archive_catalogue (response_hash, archive_reference)
);
CREATE INDEX league_group_reads_group ON league_group_reads (group_id, read_at);
CREATE INDEX league_group_reads_unarchived ON league_group_reads (response_hash)
    WHERE archive_reference IS NULL;

-- The catalogue keeps a copy's row after retention marks it retiring and
-- deletes its bytes, so the foreign key alone would accept a copy that is
-- gone. A pointer is checked when it is set, as saved observations are;
-- retention later retires a linked copy without touching the read. The
-- check locks the copy's row: retention holds it while deciding, so a link
-- set meanwhile waits, then sees the copy's new state and is refused if it
-- is retiring. Without the lock it would read the old verified state.
CREATE FUNCTION clashlens_league_group_read_archived()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.archive_reference IS NULL THEN
        RETURN NEW;
    END IF;
    PERFORM 1 FROM archive_catalogue
    WHERE response_hash = NEW.response_hash
      AND archive_reference = NEW.archive_reference
      AND availability = 'verified'
    FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'a group read can link only a currently verified archive copy'
            USING ERRCODE = 'foreign_key_violation';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION clashlens_league_group_read_archived() FROM PUBLIC;
CREATE TRIGGER league_group_reads_archived
BEFORE INSERT OR UPDATE OF archive_reference ON league_group_reads
FOR EACH ROW EXECUTE FUNCTION clashlens_league_group_read_archived();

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
    group_id bigint NOT NULL,
    read_id bigint NOT NULL,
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
    FOREIGN KEY (read_id, group_id) REFERENCES league_group_reads (id, group_id),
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
    group_id bigint NOT NULL,
    read_id bigint NOT NULL,
    battle_at timestamptz NOT NULL,
    stars smallint NOT NULL CHECK (stars BETWEEN 0 AND 3),
    destruction smallint NOT NULL CHECK (destruction BETWEEN 0 AND 100),
    trophies smallint NOT NULL,
    attack boolean NOT NULL,
    player_tag text NOT NULL,
    opponent_tag text NOT NULL,
    PRIMARY KEY (group_id, player_tag, attack, opponent_tag, battle_at),
    FOREIGN KEY (read_id, group_id) REFERENCES league_group_reads (id, group_id)
);

-- Each Monday, a player's league from that Reset by three answers side by
-- side. The existing per-player profile scan of the promotion list (scan_*)
-- decides promotions; these rows show whether last week's group final tables
-- (finals_*: top 3 of a Legend II group into Legend I) and the finder's own
-- profile read after the Reset (proof_*) would have decided the same. Each
-- is NULL until it is known; not_found: the game had no such player. A
-- finals answer names the group whose saved final table holds the player.
CREATE TABLE league_group_promotion_checks (
    monday_at timestamptz NOT NULL CHECK (monday_at = clashlens_week_start(monday_at)),
    finals_group_id bigint,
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
    FOREIGN KEY (finals_group_id, player_tag)
        REFERENCES league_group_finals (group_id, player_tag),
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
