-- Clash Lens deployment migration 0159.
-- The Discord bot may read the army that hit each defense it alerts on, for
-- the Copy army and View army buttons of an attack alert.
--
-- The bot cannot read battles themselves (migration 0146), and an alert can go
-- out before its battle is in the published player logs, which the bot reads
-- and which hold army codes. This owner-run function gives it, for one battle,
-- the attacker's army code and the tag of the player whose report it comes
-- from, and only when the defender's attack alerts are on. That report is the
-- one the alert's numbers come from: the defender's when saved, else the
-- attacker's, and only its reporter's page is sure to show the battle. The bot
-- reads both in one statement, so a report saved meanwhile cannot mix two.
-- It does so only while CLASHLENS_DISCORD_ALERT_ARMY_ENABLED is true; the
-- function that lists due alerts (migration 0139) is unchanged.
-- Nothing is stored, rewritten or indexed: the battle is read by its id.
BEGIN;

CREATE OR REPLACE FUNCTION clashlens_discord_attack_alert_army(alerted_battle_id bigint)
RETURNS TABLE (army_share_code text, army_tag text)
LANGUAGE sql STABLE SECURITY DEFINER
AS $$
    SELECT report.army_share_code, reporter.normalized_tag
    FROM legend_battles AS battle
    JOIN battle_perspectives AS side ON side.battle_id = battle.id
    JOIN battle_evidence AS report ON report.id = side.evidence_id
    JOIN players AS reporter ON reporter.id = report.reporting_player_id
    WHERE battle.id = alerted_battle_id
      AND EXISTS (
          SELECT 1 FROM discord_attack_alerts AS alert
          WHERE alert.player_id = battle.defender_player_id
      )
    ORDER BY side.perspective = 'defender' DESC
    LIMIT 1;
$$;

DO $$
BEGIN
    EXECUTE format(
        'ALTER FUNCTION %I.clashlens_discord_attack_alert_army(bigint) SET search_path TO pg_catalog, %I, pg_temp',
        current_schema(), current_schema()
    );
END $$;
REVOKE ALL ON FUNCTION clashlens_discord_attack_alert_army(bigint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION clashlens_discord_attack_alert_army(bigint)
    TO clashlens_discord_bot;

INSERT INTO clash_lens_schema_migrations(version) VALUES (159)
ON CONFLICT (version) DO NOTHING;
COMMIT;
