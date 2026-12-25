"""A saved battle log lists only the battles an earlier full list does not have."""

from __future__ import annotations

import json
from datetime import timedelta

import psycopg
import pytest
from bookkeeping_storage_postgres_support import _visible
from domain_test_support import as_api_role, domain_database, store_observation
from reconciliation_postgres_support import (
    BATTLE_FIXTURE,
    DAY_END,
    DAY_START,
    _processor,
    _store_baseline_pair,
)

from clashlens import reconciliation_db, season_retirement
from clashlens.api_db import ApiDatabase

ATTACK, HOME = json.loads(BATTLE_FIXTURE.read_bytes())["items"]
LATER = dict(ATTACK, opponentPlayerTag="#9PP", stars=2, destructionPercentage=80,
             battleTimestamp="20260804T130000.000Z")
OLD = [dict(HOME, opponentPlayerTag=f"#9{a}{b}") for a in "289PY" for b in "PYLQG"]
CORRECTED = dict(OLD[4], stars=2)
LOGS = {
    "first": [ATTACK, *OLD[:11]],
    "one new": [LATER, ATTACK, *OLD[:10]],
    "nothing new": [LATER, ATTACK, *OLD[:9]],
    "one corrected": [LATER, ATTACK, *OLD[:4], CORRECTED, *OLD[5:9]],
    "mostly new": [LATER, ATTACK, *OLD[11:23], OLD[0]],
    "after that": [OLD[24], LATER, ATTACK, *OLD[11:20]],
    "the base again": [LATER, ATTACK, *OLD[11:23], OLD[0]],
}
WHOLE = """UPDATE battle_payload_row_lists AS list
           SET saved_row_ids = whole.source_row_ids, base_payload_id = NULL,
               own_before = NULL, base_from = NULL, base_to = NULL
           FROM battle_payload_row_lists_in_full AS whole
           WHERE whole.parsed_payload_id = list.parsed_payload_id"""


def test_short_lists_give_the_same_days_and_board_as_whole_ones(
    database_url: str, archive_server
) -> None:
    with domain_database(database_url) as connection_info:
        jobs = list(_store_baseline_pair(
            connection_info, archive_server, key="lists-start", boundary=DAY_START,
            trophies=6000, empty_battle_log=True)[2:])
        logs = {}
        for hour, (name, items) in enumerate(LOGS.items()):
            logs[name], job = store_observation(
                connection_info, archive_server, occurrence_key=f"lists-{hour}",
                endpoint="battle_log", body=json.dumps({"items": items}).encode(),
                normalized_tag="#2PP", observed_at=DAY_START + timedelta(hours=9 + hour))
            jobs.append(job)
        jobs.extend(_store_baseline_pair(
            connection_info, archive_server, key="lists-end", boundary=DAY_END,
            trophies=6066, empty_battle_log=True)[2:])
        database, processor = _processor(connection_info, archive_server)
        api = ApiDatabase(as_api_role(connection_info))
        try:
            for job in jobs:
                assert processor.process_job(job, owner="lists").outcome == "processed"
            while processor.process_once(owner="lists-follow-up") is not None:
                pass

            with database.pool.connection() as connection:
                connection.autocommit = True

                def ask(query: str, *values: object) -> list[tuple]:
                    return connection.execute(query, values).fetchall()

                def saved() -> dict[str, tuple]:
                    names = {observation: name for name, observation in logs.items()}
                    return {names[row[0]]: row[1:] for row in ask(
                        """SELECT log.observation_id, cardinality(list.saved_row_ids),
                                  base.observation_id, own_before, base_from, base_to
                           FROM battle_log_observations AS log
                           JOIN battle_payload_row_lists AS list USING (parsed_payload_id)
                           LEFT JOIN LATERAL (
                               SELECT min(observation_id) AS observation_id
                               FROM battle_log_observations
                               WHERE parsed_payload_id = list.base_payload_id
                           ) AS base ON true""")
                        if row[0] in names}

                def shown() -> dict[str, list]:
                    return {name: [row[0] for row in ask(
                        """SELECT source.source_json
                           FROM battle_log_observation_source_rows AS source
                           JOIN battle_log_observations AS log
                             ON log.id = source.battle_log_observation_id
                           WHERE log.observation_id = %s ORDER BY source.source_row_index""",
                        observation)] for name, observation in logs.items()}

                def day() -> tuple:
                    return ask(
                        """SELECT id, result_hash, state, final_trophies_before_reset,
                                  attack_count, input_evidence, player_id, parser_version,
                                  processing_version, domain_rule_version, analytics_rule_version
                           FROM ranked_day_versions WHERE ranked_day_start = %s
                           ORDER BY version DESC LIMIT 1""", DAY_START)[0]

                short = {
                    "first": (12, None, None, None, None),
                    "one new": (1, logs["first"], 1, 1, 11),
                    "nothing new": (1, logs["first"], 1, 1, 10),
                    "one corrected": (6, logs["first"], 1, 1, 5),
                    "mostly new": (15, None, None, None, None),
                    "after that": (1, logs["mostly new"], 1, 1, 11),
                    "the base again": (15, None, None, None, None),
                }
                assert saved() == short
                whole = shown()
                assert {name: [(row["opponentPlayerTag"], row["stars"]) for row in rows]
                        for name, rows in whole.items()} == {
                    name: [(row["opponentPlayerTag"], row["stars"]) for row in rows]
                    for name, rows in LOGS.items()}
                ranked, pages = day(), _visible(api)
                assert ranked[2:5] == ("Complete", 6066, 2)
                connection.execute(WHOLE)
                assert {row[0] for row in saved().values()} == {12, 11, 15}
                assert shown() == whole
                reconciliation_db.recalculate_ranked_day(
                    database, connection, player_id=ranked[6], day_start=DAY_START,
                    parser_version=ranked[7], processing_version=ranked[8],
                    domain_rule_version=ranked[9], analytics_rule_version=ranked[10])
                assert (day(), _visible(api)) == (ranked, pages)
                last = 0
                for _batch in range(20):
                    last = ask("SELECT clashlens_shorten_row_lists(%s, 2)", last)[0][0]
                    if last is None:
                        break
                assert last is None and saved() == short and shown() == whole
                battle = ask("SELECT id, source_row_id FROM battle_evidence"
                             " WHERE stars = 3 LIMIT 1")[0][1]
                for refused in (
                    f"DELETE FROM battle_source_rows WHERE id = {battle}",
                    "DELETE FROM battle_payload_row_lists WHERE base_payload_id IS NULL",
                ):
                    with pytest.raises(psycopg.errors.ForeignKeyViolation):
                        connection.execute(refused)
                battle_id = ask("SELECT battle_id FROM battle_evidence"
                                " WHERE source_row_id = %s", battle)[0][0]
                connection.execute("DELETE FROM army_analytics_battle_facts")
                season_retirement._delete_battles(connection, [battle_id])
                assert shown() == {
                    name: [row for row in rows if row["opponentPlayerTag"] != "#8PP"]
                    for name, rows in whole.items()}
                assert ask("SELECT count(*) FROM battle_payload_row_lists_in_full"
                           " WHERE array_position(source_row_ids, NULL) IS NOT NULL") == [(6,)]
        finally:
            api.close()
            database.close()
