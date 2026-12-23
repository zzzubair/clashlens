-- Clash Lens deployment migration 0159.
-- The Discord bot may read the army that hit each defense it alerts on, for
-- the Copy army and View army buttons of an attack alert.
--
-- The bot cannot read battles itself (migration 0146). This owner-run
-- function gives it one thing more: the attacker's army code of the battles
-- it names, and only of defenses by a player whose attack alerts are on.
-- The code comes from the report the alert's numbers come from: the
-- defender's when saved, else the attacker's. The bot calls it only while
-- CLASHLENS_DISCORD_ALERT_ARMY_ENABLED is true; the function that lists due
-- alerts (migration 0139) is unchanged.
-- Nothing is stored, rewritten or indexed: each battle is read by its id.
BEGIN;

CREATE OR REPLACE FUNCTION clashlens_discord_attack_alert_armies(battle_ids bigint[])
RETURNS TABLE (battle_id bigint, army_share_code text)
LANGUAGE sql STABLE SECURITY DEFINER
AS $$
    SELECT battle.id, evidence.army_share_code
    FROM legend_battles AS battle
    JOIN LATERAL (
        SELECT report.army_share_code
        FROM battle_perspectives AS side
        JOIN battle_evidence AS report ON report.id = side.evidence_id
        WHERE side.battle_id = battle.id
        ORDER BY side.perspective = 'defender' DESC
        LIMIT 1
    ) AS evidence ON true
    WHERE battle.id = ANY(battle_ids)
      AND EXISTS (
          SELECT 1 FROM discord_attack_alerts AS alert
          WHERE alert.player_id = battle.defender_player_id
      );
$$;

DO $$
BEGIN
    EXECUTE format(
        'ALTER FUNCTION %I.clashlens_discord_attack_alert_armies(bigint[]) SET search_path TO pg_catalog, %I, pg_temp',
        current_schema(), current_schema()
    );
END $$;
REVOKE ALL ON FUNCTION clashlens_discord_attack_alert_armies(bigint[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION clashlens_discord_attack_alert_armies(bigint[])
    TO clashlens_discord_bot;

INSERT INTO clash_lens_schema_migrations(version) VALUES (159)
ON CONFLICT (version) DO NOTHING;
COMMIT;
