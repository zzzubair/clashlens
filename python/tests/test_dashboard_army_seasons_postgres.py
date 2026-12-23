"""A player's own attack armies this Season beside last Season, from saved
battle logs to the private API.

Asked for as a data read before anything is shown: each side has to say which
Legend days it covers, because on 23 December 2026 the worker's saved counts
covered only 20 of last Season's 28. The other 8 had been rebuilt after the
new Season began, when the worker no longer counted them again.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import psycopg
from api_security_support import KEY, _signed_headers
from api_security_support import NOW as SIGNED_AT
from army_analytics_publication_postgres_support import (
    DAY_START,
    _army_job,
    _event,
    _play_days,
    _processor,
    _publish_day_correction,
)
from domain_test_support import as_api_role, domain_database
from fastapi.testclient import TestClient

from clashlens import army_types
from clashlens.api import create_app
from clashlens.api_db import ApiDatabase

THROWER = "u9x132-4x7"
HYDRA = "u8x8-6x65"
UNNAMED = "u1x51"
HOUR, DAY = timedelta(hours=1), timedelta(days=1)
# Last Season's Days 23 and 24, then this Season's Days 1 and 8.
LAST_23, LAST_24 = DAY_START, DAY_START + DAY
THIS_1, THIS_8 = DAY_START + 6 * DAY, DAY_START + 13 * DAY
# Noon on this Season's Day 9.
NOW = THIS_8 + DAY + 7 * HOUR
OTHERS = 40


def _client(api: ApiDatabase, now: list[datetime]) -> TestClient:
    """The private API at the last time in ``now``."""
    return TestClient(create_app(
        api, keys={("typescript-website", "current"): KEY},
        clock=lambda: SIGNED_AT, now=lambda: now[-1], dashboard_enabled=True,
    ))


def _read(client: TestClient, tag: str = "#2PP", status: int = 200) -> dict:
    target = f"/v1/players/{tag.replace('#', '%23')}/armies/seasons"
    response = client.get(target, headers=_signed_headers(target))
    assert response.status_code == status, response.text
    return response.json()


def _counts(battles: int, three_stars: int, trophies: int) -> dict:
    return {"battles": battles, "three_stars": three_stars, "trophies": trophies}


def _side(result: dict, side: str) -> tuple:
    return (result[side]["season"]["start"][:10], result[side]["days"],
            result[side]["covered_days"], result[side]["total"])


def _rows(result: dict) -> list[tuple]:
    return [(row["name"], row["this_season"], row["last_season"]) for row in result["rows"]]


def test_own_armies_this_season_beside_last_season(
    database_url: str, archive_server, monkeypatch
) -> None:
    thrower, hydra, defended = (LAST_23 + hour * HOUR for hour in (1, 2, 3))
    with domain_database(database_url) as ci:
        database, processor = _processor(ci, archive_server, monkeypatch)
        api = ApiDatabase(as_api_role(ci))
        try:
            # #9PP's first saved Legend day is this Season's Day 1.
            ids = _play_days(ci, archive_server, database, processor, [
                ("#2PP", "#8PP", THROWER, thrower, 3, 100),
                ("#2PP", "#9PP", HYDRA, hydra, 2, 80),
                ("#9PP", "#2PP", THROWER, defended, 3, 100),
                ("#2PP", "#8PP", THROWER, LAST_24 + HOUR, 2, 90),
                ("#2PP", "#8PP", HYDRA, THIS_1 + HOUR, 3, 100),
                ("#2PP", "#9PP", HYDRA, THIS_1 + 2 * HOUR, 1, 50),
                ("#2PP", "#8PP", UNNAMED, THIS_8 + HOUR, 3, 100),
            ], {
                LAST_23: ("#2PP",), LAST_24: ("#2PP",),
                THIS_1: ("#2PP", "#9PP"), THIS_8: ("#2PP",),
            })

            now = [NOW]
            with _client(api, now) as client:
                # Nothing counts until every saved army has its type, which the
                # worker's next run gives them.
                waiting = _read(client)
                assert _side(waiting, "this_season") == ("2026-08-10", 8, [], None)
                assert _side(waiting, "last_season") == ("2026-07-13", 28, [], None)
                assert waiting["rows"] == []
                army_types.refresh_army_types(database, now=NOW)

                # Every day is covered, though the worker has saved no day's
                # counts. Attacks only, most used this Season first; the army
                # without a name is only in the total.
                result = _read(client)
                assert (result["calendar"]["season_id"], result["calendar"]["day_number"]) == (
                    "1786338000", 9)
                this_season = ("2026-08-10", 8, [THIS_1.isoformat(), THIS_8.isoformat()],
                               _counts(3, 2, 90))
                both = [LAST_23.isoformat(), LAST_24.isoformat()]
                assert _side(result, "this_season") == this_season
                assert _side(result, "last_season") == ("2026-07-13", 28, both, _counts(3, 1, 95))
                assert _rows(result) == [
                    ("Hydra", _counts(2, 1, 50), _counts(1, 0, 26)),
                    ("Thrower", _counts(0, 0, 0), _counts(2, 1, 69)),
                ]

                # Day 23 rebuilt this Season, the Thrower triple corrected to a
                # two-star of 90%: covered, with the corrected attack.
                _publish_day_correction(database, "#2PP", [
                    _event(ids[("#2PP", "#8PP", LAST_23)], "offense", thrower, 2, 90, 0),
                    _event(ids[("#2PP", "#9PP", LAST_23)], "offense", hydra, 2, 80, 0),
                    _event(ids[("#9PP", "#2PP", LAST_23)], "defense", defended, 3, 100, 0),
                ])
                assert processor.process_job(
                    _army_job(database), owner="rebuild"
                ).outcome == "processed"
                result = _read(client)
                assert _side(result, "this_season") == this_season
                assert _side(result, "last_season") == ("2026-07-13", 28, both, _counts(3, 0, 84))
                assert _rows(result)[1] == ("Thrower", _counts(0, 0, 0), _counts(2, 0, 58))

                # Day 23's newest result turns Partial: the day no longer counts,
                # though its older results are Complete. Hydra was then not used
                # on a covered day of last Season.
                with database.pool.connection() as connection:
                    connection.execute(
                        """
                        INSERT INTO api_player_daily_logs (
                            player_id, ranked_day_start, version, state, coverage
                        )
                        SELECT id, %s, 3, 'Partial', 'partial'
                        FROM players WHERE normalized_tag = '#2PP'
                        """,
                        (LAST_23,),
                    )
                result = _read(client)
                assert _side(result, "last_season") == (
                    "2026-07-13", 28, [LAST_24.isoformat()], _counts(1, 0, 29))
                assert _rows(result) == [
                    ("Hydra", _counts(2, 1, 50), _counts(0, 0, 0)),
                    ("Thrower", _counts(0, 0, 0), _counts(1, 0, 29)),
                ]

                # A player with no saved day last Season has nothing there, not
                # zeros; the covered day without attacks has zeros.
                result = _read(client, "#9PP")
                assert _side(result, "this_season") == (
                    "2026-08-10", 8, [THIS_1.isoformat()], _counts(0, 0, 0))
                assert _side(result, "last_season") == ("2026-07-13", 28, [], None)

                # Day 1 of the next Season: no finished day yet, and last Season
                # is now the August one, without July's attacks.
                now.append(THIS_1 + 28 * DAY + 7 * HOUR)
                result = _read(client)
                assert _side(result, "this_season") == ("2026-09-07", 0, [], None)
                assert _side(result, "last_season") == ("2026-08-10", 28, *this_season[2:])
                assert _rows(result) == [("Hydra", None, _counts(2, 1, 50))]

                assert _read(client, "#QQQ", 404) == {"error": "player_not_found"}
        finally:
            api.close()
            database.close()


def test_reads_only_the_players_attacks_while_statistics_predate_the_season(
    database_url: str, archive_server, monkeypatch
) -> None:
    """The comparison must not slow the dashboard. On 23 December 2026
    production's statistics about these records were older than the Season,
    and PostgreSQL read every player's attacks in it to find one player's:
    over 5 s instead of 0.2 s."""
    def two_attacks(day):
        return [("#2PP", "#8PP", THROWER, day + HOUR, 3, 100),
                ("#2PP", "#9PP", HYDRA, day + 2 * HOUR, 2, 80)]

    read = []
    read_outcomes = army_types.read_type_outcomes

    def counted(connection, **query):
        before = _facts_read(connection)
        rows = read_outcomes(connection, **query)
        read.append(_facts_read(connection) - before)
        return rows

    monkeypatch.setattr(army_types, "read_type_outcomes", counted)
    with domain_database(database_url) as ci:
        database, processor = _processor(ci, archive_server, monkeypatch)
        api = ApiDatabase(as_api_role(ci))
        try:
            _play_days(ci, archive_server, database, processor,
                       two_attacks(LAST_23), {LAST_23: ("#2PP",)})
            army_types.refresh_army_types(database, now=NOW)
            _copy_to_others(ci, LAST_23, 28)
            with psycopg.connect(ci, autocommit=True) as connection:
                connection.execute("ANALYZE army_analytics_battle_facts")
            _play_days(ci, archive_server, database, processor,
                       two_attacks(THIS_1), {THIS_1: ("#2PP",)})
            _copy_to_others(ci, THIS_1, 1)
            with _client(api, [NOW]) as client:
                result = _read(client)
        finally:
            api.close()
            database.close()
    assert result["this_season"]["total"] == result["last_season"]["total"] == _counts(2, 1, 66)
    assert read == [2, 2]


def _facts_read(connection) -> int:
    """Records read so far, whether the query kept them or filtered them out."""
    return connection.execute(
        "SELECT seq_tup_read + idx_tup_fetch FROM pg_stat_xact_user_tables"
        " WHERE relname = 'army_analytics_battle_facts'"
    ).fetchone()[0]


def _copy_to_others(ci: str, day_start, days: int) -> None:
    """Give OTHERS players 8 attacks a day on the Season's first ``days``
    days, copied from ``day_start``'s, and keep the table's statistics as they
    are."""
    with psycopg.connect(ci, autocommit=True) as connection:
        connection.execute(
            "ALTER TABLE army_analytics_battle_facts SET (autovacuum_enabled = false)")
        connection.execute("SET session_replication_role = replica")
        connection.execute(
            """
            INSERT INTO army_analytics_battle_facts (
                battle_id, evidence_id, decode_id, source_ranked_day_version_id,
                ranked_day_start, official_season_id, season_day_number, lens,
                population_player_id, battle_time_trophies, stars,
                destruction_percentage, army_state, perspective_disagreement,
                input_hash, version
            )
            SELECT (SELECT min(battle_id) FROM army_analytics_battle_facts)
                       - row_number() OVER (),
                   evidence_id, decode_id, source_ranked_day_version_id,
                   ranked_day_start + (day - season_day_number) * interval '1 day',
                   official_season_id, day, lens, 1000 + other,
                   battle_time_trophies, stars, destruction_percentage,
                   army_state, perspective_disagreement, input_hash, 1
            FROM army_analytics_battle_facts,
                 generate_series(1, %s) AS other, generate_series(1, %s) AS day,
                 generate_series(1, 4)
            WHERE ranked_day_start = %s AND lens = 'offense' AND is_current
            """,
            (OTHERS, days, day_start),
        )
