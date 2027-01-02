from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from army_analytics_publication_postgres_support import (
    DAY_START,
    SEASON_ID,
    _army_job,
    _event,
    _processor,
    _publish_day,
    _row,
    _selection,
)
from army_analytics_publication_seasons_postgres_support import _seed_frozen_snapshot_at
from army_types_postgres_support import (
    NOON,
)
from domain_test_support import (
    apply_migration,
    as_api_role,
    domain_database,
    keep_own_army_contents,
    store_observation,
    text,
)
from fastapi.testclient import TestClient
from private_api_support import NOW, NOW_SECONDS, TS_CURRENT, signed_headers

from clashlens import api_analytics, army_rank_bands, army_types
from clashlens.api import create_app
from clashlens.api_db import ApiDatabase
from clashlens.army_analytics import ArmyAnalyticsUnavailable, ArmyTypesPreparing
from clashlens.army_season_summaries import materialize_completed_army_season

# A Duke with Revenge Deck and 2 Ice Blocks; a Duke with Rocket Backpack and
# an Earthquake.
THROWER_CODE = "h7p4e60_52u9x132-4x7s2x109"
OTHER_THROWER_CODE = "h7p4e53_52u10x132-2x7s1x10"
# 8 Dragons (160) and 6 Dragon Riders (150): Hydra, though neither leads clearly.
HYDRA_CODE = "u8x8-6x65"
ATTACK_TROPHIES_MIGRATION = (
    Path(__file__).parents[2] / "deploy" / "migrations" / "0114_army_attack_trophies.sql"
)


def _result(api: ApiDatabase, population: str = "top-10", sort: str = "usage-rate") -> dict:
    result = api_analytics.get_army_analytics(
        api_analytics.ArmyAnalyticsReader(api.pool, cache_capacity=0), _selection(category="army-types", population=population, sort=sort)
    )
    assert result is not None
    return result


def _types(api: ApiDatabase, population: str = "top-10") -> dict[str, tuple]:
    return {
        row["label"]: (row["usage_count"], row["usage_denominator"],
                       row["star_counts"], row["average_destruction"],
                       row["average_trophies"], row["average_miss_trophies"])
        for row in _result(api, population)["rows"]
    }


def _left_out(api: ApiDatabase) -> None:
    """The top 10's only day is not counted, so the view is unavailable."""
    with pytest.raises(ArmyAnalyticsUnavailable) as raised:
        _result(api)
    assert type(raised.value) is ArmyAnalyticsUnavailable


def _variants(api: ApiDatabase) -> dict[str, list[tuple]]:
    return {
        row["label"]: [(variant["label"], variant["usage_count"],
                        variant["usage_denominator"])
                       for variant in row["variants"]]
        for row in _result(api)["rows"] if "variants" in row
    }


def test_army_types_from_saved_battles_to_the_armies_page(
    database_url: str, archive_server, monkeypatch
) -> None:
    with domain_database(database_url) as ci:
        ts1, ts2 = DAY_START + timedelta(hours=1), DAY_START + timedelta(hours=3)
        reports = (
            ("t1", "#2PP", _row(True, "#8PP", THROWER_CODE, ts1, 3, 100), ts1),
            ("t2", "#2PP", _row(True, "#9PP", HYDRA_CODE, ts2, 1, 50), ts2),
            ("t3", "#8PP", _row(True, "#2PP", OTHER_THROWER_CODE, ts2, 2, 80), ts2),
        )
        jobs = [
            store_observation(
                ci, archive_server, occurrence_key=key, endpoint="battle_log",
                body=json.dumps({"items": [row]}).encode(),
                observed_at=ts + timedelta(minutes=1), normalized_tag=tag,
            )[1]
            for key, tag, row, ts in reports
        ]
        database, processor = _processor(ci, archive_server, monkeypatch)
        api = ApiDatabase(as_api_role(ci))
        fact_reads: list[str] = []

        def trace(pool):
            """Record each query of ``pool`` that reads attacks."""
            original = pool.connection

            @contextmanager
            def traced(*args, **kwargs):
                with original(*args, **kwargs) as connection:
                    class Traced:
                        def execute(self, query, *args, **kwargs):
                            if "army_analytics_battle_facts" in str(query):
                                fact_reads.append(str(query))
                            return connection.execute(query, *args, **kwargs)

                        def __getattr__(self, name):
                            return getattr(connection, name)

                    yield Traced()

            pool.connection = traced
            return original

        try:
            for index, job in enumerate(jobs):
                assert processor.process_job(job, owner=f"ingest-{index}").outcome in (
                    "processed", "processed_with_gaps",
                )
            with database.pool.connection() as connection:
                battles = {
                    (text(a), text(d)): int(b)
                    for a, d, b in connection.execute(
                        """
                        SELECT atk.normalized_tag, def.normalized_tag, b.id
                        FROM legend_battles b
                        JOIN players atk ON atk.id = b.attacker_player_id
                        JOIN players def ON def.id = b.defender_player_id
                        """
                    ).fetchall()
                }
                ids = {
                    text(tag): int(player_id)
                    for tag, player_id in connection.execute(
                        "SELECT normalized_tag, id FROM players"
                    ).fetchall()
                }
                # Each distinct army got its type as its attack arrived.
                assert connection.execute(
                    "SELECT count(*) FROM army_package_types"
                ).fetchone()[0] == 3
            _publish_day(database, "#2PP", [
                _event(battles[("#2PP", "#8PP")], "offense", ts1, 3, 100, 40),
                _event(battles[("#2PP", "#9PP")], "offense", ts2, 1, 50, 10),
            ])
            _publish_day(database, "#8PP", [
                _event(battles[("#8PP", "#2PP")], "offense", ts2, 2, 80, 25),
            ])
            assert processor.process_job(_army_job(database), owner="army").outcome == "processed"
            _seed_frozen_snapshot_at(
                database, DAY_START + timedelta(days=1),
                [(ids[tag], position, "fresh", "confirmed")
                 for position, tag in enumerate(("#2PP", "#8PP", "#9PP"), start=1)],
            )
            army_rank_bands.refresh_rank_band_totals(database)
            # Thrower won 40 for its 3-star and 26 for its 2-star at 80%,
            # Hydra 10 for its 1-star at 50%, by the game's trophy table.
            expected = {
                "Thrower": (2, 3, [0, 0, 1, 1], 90.0, 33.0, 26.0),
                "Hydra": (1, 3, [0, 1, 0, 0], 50.0, 10.0, 10.0),
            }
            # Each type opens into the variants its attacks used, named by
            # hero equipment.
            variants = {
                "Thrower": [("Revenge Thrower", 1, 2), ("Backpack Thrower", 1, 2)],
                "Hydra": [("Other Hydra", 1, 1)],
            }

            # Nothing is shown until every saved army has its type under
            # these rules, and nothing is counted during the Reset window.
            with pytest.raises(ArmyTypesPreparing):
                _types(api)
            army_types.refresh_army_types(database, now=NOON.replace(hour=5))
            with pytest.raises(ArmyTypesPreparing):
                _types(api)

            # Labelled: the page leaves the day out until it is counted. A
            # trophy range, which saved counts cannot split, adds up its
            # attacks.
            army_types.refresh_army_types(database, now=NOON)
            _left_out(api)
            assert _types(api, "trophies-5000-9000") == expected

            # Counted: the same numbers, from the saved daily counts.
            army_types.refresh_army_types(database, now=NOON)
            untraced = trace(api.pool)
            assert _types(api) == expected
            assert _variants(api) == variants
            assert fact_reads == []
            api.pool.connection = untraced
            with database.pool.connection() as connection:
                assert connection.execute(
                    "SELECT sum(attacks), sum(trophies) FROM army_package_day_counts"
                ).fetchone() == (3, 76)
            assert [row["label"] for row in _result(api, sort="average-trophies")["rows"]] == [
                "Thrower", "Hydra",
            ]

            # Days counted before migration 0114 saved no trophies. The
            # migration forgets they were counted, so the page leaves them out
            # until the worker counts them again.
            with psycopg.connect(ci, autocommit=True) as connection:
                connection.execute("UPDATE army_package_day_counts SET trophies = NULL")
                apply_migration(connection, ATTACK_TROPHIES_MIGRATION.read_text())
            _left_out(api)
            army_types.refresh_army_types(database, now=NOON)
            assert _types(api) == expected
            with database.pool.connection() as connection:
                assert connection.execute(
                    "SELECT sum(attacks), sum(trophies) FROM army_package_day_counts"
                ).fetchone() == (3, 76)

            # A rename changes the name only.
            monkeypatch.setitem(army_types.TYPE_NAMES, army_types.THROWER, "Throwers")
            assert _types(api) == {
                ("Throwers" if name == "Thrower" else name): row
                for name, row in expected.items()
            }
            monkeypatch.setitem(army_types.TYPE_NAMES, army_types.THROWER, "Thrower")

            # An older partly read army, saved with its Revenge Deck unnamed
            # and no distinct army, is typed from its saved home troops and
            # takes its variant from its saved heroes, counted or not.
            thrower_battle = battles[("#2PP", "#8PP")]
            with database.pool.connection() as connection:
                keep_own_army_contents(connection)
                connection.execute(
                    """
                    UPDATE battle_army_decodes
                    SET status = 'partial', exact_army_id = NULL, identity_hash = NULL,
                        heroes = jsonb_set(heroes, '{0,equipment}', '["equipment:52"]'),
                        unresolved_components = '[{"numeric_id": 60, "quantity": 1,
                            "section": "h", "origin": "hero:7:equipment"}]'
                    WHERE id = (SELECT decode_id FROM army_analytics_battle_facts
                                WHERE is_current AND lens = 'offense' AND battle_id = %s)
                    """,
                    (thrower_battle,),
                )
                connection.execute(
                    "UPDATE army_analytics_battle_facts SET army_state = 'partial'"
                    " WHERE is_current AND lens = 'offense' AND battle_id = %s",
                    (thrower_battle,),
                )
                connection.execute("DELETE FROM army_type_counted_days")
            _left_out(api)
            assert _types(api, "trophies-5000-9000") == expected
            army_types.refresh_army_types(database, now=NOON)
            assert _types(api) == expected
            assert _variants(api) == variants
            with database.pool.connection() as connection:
                assert connection.execute(
                    "SELECT count(*) FROM army_package_day_counts WHERE exact_army_id < 0"
                ).fetchone()[0] == 1

            # A rule change relabels the distinct armies only: no attack is
            # read again and the daily counts stay as they were.
            with database.pool.connection() as connection:
                counts = connection.execute(
                    "SELECT * FROM army_package_day_counts ORDER BY 1, 2, 3"
                ).fetchall()
            rules, combinations = army_types.RULES_VERSION, army_types.COMBINATIONS
            listed = army_types.VARIANTS
            monkeypatch.setattr(army_types, "RULES_VERSION", "army-types-test")
            monkeypatch.setattr(army_types, "COMBINATIONS", ())
            # A variant dropped from the list: past days read it as Other.
            monkeypatch.setattr(army_types, "VARIANTS", {
                army_types.THROWER: listed[army_types.THROWER][:3],
            })
            with pytest.raises(ArmyTypesPreparing):
                _types(api)
            untraced = trace(database.pool)
            army_types.refresh_army_types(database, now=NOON)
            assert fact_reads == []
            database.pool.connection = untraced
            with database.pool.connection() as connection:
                assert connection.execute(
                    "SELECT * FROM army_package_day_counts ORDER BY 1, 2, 3"
                ).fetchall() == counts
                assert {
                    (text(version), count) for version, count in connection.execute(
                        "SELECT rules_version, count(*) FROM army_package_types GROUP BY 1"
                    ).fetchall()
                } == {("army-types-test", 3)}
            assert _types(api) == {
                "Thrower": expected["Thrower"],
                "Other": expected["Hydra"],
            }
            assert _variants(api) == {"Thrower": [("Revenge Thrower", 1, 2),
                                                  ("Other Thrower", 1, 2)]}

            # Rolling back relabels them under the earlier rules again.
            monkeypatch.setattr(army_types, "RULES_VERSION", rules)
            monkeypatch.setattr(army_types, "COMBINATIONS", combinations)
            monkeypatch.setattr(army_types, "VARIANTS", listed)
            with pytest.raises(ArmyTypesPreparing):
                _types(api)
            army_types.refresh_army_types(database, now=NOON)
            assert _types(api) == expected
            assert _variants(api) == variants

            # A corrected day is left out until it is counted again, then
            # changes the evidence hash, even with the same numbers.
            evidence = _result(api)["reproducibility"]["source_evidence_hash"]
            with database.pool.connection() as connection:
                connection.execute(
                    "UPDATE army_analytics_completed_days SET fact_input_hash = %s",
                    ("a" * 64,),
                )
            _left_out(api)
            army_types.refresh_army_types(database, now=NOON)
            assert _types(api) == expected
            assert _result(api)["reproducibility"]["source_evidence_hash"] != evidence
        finally:
            api.close()
            database.close()


def test_a_past_seasons_army_types_from_saved_battles_to_its_page(
    database_url: str, archive_server, monkeypatch
) -> None:
    """The July Season's Days 23 and 28, saved and counted while it ran,
    built into its summaries and read back as its Armies view."""
    with domain_database(database_url) as ci:
        day28 = DAY_START + timedelta(days=5)
        ts1, ts2 = DAY_START + timedelta(hours=1), DAY_START + timedelta(hours=3)
        ts3 = day28 + timedelta(hours=2)
        reports = (
            ("t1", "#2PP", _row(True, "#8PP", THROWER_CODE, ts1, 3, 100), ts1),
            ("t2", "#2PP", _row(True, "#9PP", HYDRA_CODE, ts2, 1, 50), ts2),
            ("t3", "#8PP", _row(True, "#2PP", OTHER_THROWER_CODE, ts2, 2, 80), ts2),
            ("t4", "#9PP", _row(True, "#2PP", HYDRA_CODE, ts3, 3, 100), ts3),
        )
        jobs = [
            store_observation(
                ci, archive_server, occurrence_key=key, endpoint="battle_log",
                body=json.dumps({"items": [row]}).encode(),
                observed_at=ts + timedelta(minutes=1), normalized_tag=tag,
            )[1]
            for key, tag, row, ts in reports
        ]
        database, processor = _processor(ci, archive_server, monkeypatch)
        api = ApiDatabase(as_api_role(ci))
        app = create_app(
            database=api,
            keys={("typescript-website", "current"): TS_CURRENT},
            clock=lambda: NOW_SECONDS,
            now=lambda: NOW,
        )

        def page(population: str, sort: str = "usage-rate"):
            target = (
                f"/v1/analytics/armies/seasons/{SEASON_ID}"
                f"?category=army-types&population={population}&sort={sort}"
            )
            # Without its start and stop, the app leaves ``api`` open.
            return TestClient(app).get(target, headers=signed_headers(target))

        def types(population: str) -> dict[str, tuple]:
            response = page(population)
            assert response.status_code == 200
            return {
                row["label"]: (row["usage_count"], row["star_counts"],
                               [(variant["label"], variant["usage_count"])
                                for variant in row.get("variants", [])])
                for row in response.json()["rows"]
            }

        try:
            for index, job in enumerate(jobs):
                assert processor.process_job(job, owner=f"ingest-{index}").outcome in (
                    "processed", "processed_with_gaps",
                )
            with database.pool.connection() as connection:
                battles = {
                    (text(a), text(d)): int(b)
                    for a, d, b in connection.execute(
                        """
                        SELECT atk.normalized_tag, def.normalized_tag, b.id
                        FROM legend_battles b
                        JOIN players atk ON atk.id = b.attacker_player_id
                        JOIN players def ON def.id = b.defender_player_id
                        """
                    ).fetchall()
                }
                ids = {
                    text(tag): int(player_id)
                    for tag, player_id in connection.execute(
                        "SELECT normalized_tag, id FROM players"
                    ).fetchall()
                }
            _publish_day(database, "#2PP", [
                _event(battles[("#2PP", "#8PP")], "offense", ts1, 3, 100, 40),
                _event(battles[("#2PP", "#9PP")], "offense", ts2, 1, 50, 10),
            ])
            _publish_day(database, "#8PP", [
                _event(battles[("#8PP", "#2PP")], "offense", ts2, 2, 80, 25),
            ])
            assert processor.process_job(_army_job(database), owner="army").outcome == "processed"
            # Day 28 ends the Season.
            _publish_day(database, "#9PP", [
                _event(battles[("#9PP", "#2PP")], "offense", ts3, 3, 100, 40),
            ], day_start=day28, day_number=28)
            assert processor.process_job(_army_job(database), owner="army").outcome == "processed"
            _seed_frozen_snapshot_at(
                database, DAY_START + timedelta(days=1),
                [(ids["#2PP"], 1, "fresh", "confirmed"),
                 (ids["#8PP"], 6, "fresh", "confirmed"),
                 (ids["#9PP"], 7, "fresh", "confirmed")],
            )
            _seed_frozen_snapshot_at(
                database, day28 + timedelta(days=1),
                [(ids["#9PP"], 1, "fresh", "confirmed"),
                 (ids["#2PP"], 6, "fresh", "confirmed"),
                 (ids["#8PP"], 7, "fresh", "confirmed")],
            )
            # While the Season ran the worker counted Day 28 only: its rank
            # band totals and its army type counts. Day 23 is added up from
            # its attacks and its newest board.
            army_rank_bands.refresh_rank_band_totals(database)
            army_types.refresh_army_types(database, now=NOON)
            army_types.refresh_army_types(database, now=NOON)
            with database.pool.connection() as connection:
                assert [row[0] for row in connection.execute(
                    "SELECT ranked_day_start FROM army_type_counted_days"
                ).fetchall()] == [day28]

            # Nothing is saved for the Season yet.
            assert page("top-10").status_code == 404

            # A preview writes nothing; the applied build saves its Armies.
            with psycopg.connect(ci) as connection:
                report = materialize_completed_army_season(
                    connection, season_id=SEASON_ID, now=datetime.now(UTC)
                )
                connection.rollback()
            assert report["season_completed"] is True
            assert report["lenses"]["offense"]["army_types"] == {
                "status": "partial", "materialized": 12, "unchanged": 0,
                "covered_days": [23, 28],
            }
            assert page("top-10").status_code == 404
            with psycopg.connect(ci) as connection:
                materialize_completed_army_season(
                    connection, season_id=SEASON_ID, now=datetime.now(UTC)
                )
                connection.commit()

            served = page("top-10").json()
            assert served["selection"] == {
                "lens": "offense", "season": SEASON_ID, "start_day": 23,
                "end_day": 28, "population": "top-10", "category": "army-types",
                "sort": "usage-rate",
            }
            assert served["collection_coverage"] == {
                "state": "partial", "completed_days": 2, "covered_days": [23, 28],
            }
            assert served["total_attacks"] == 4
            assert types("top-10") == {
                "Thrower": (2, [0, 0, 1, 1],
                            [("Revenge Thrower", 1), ("Backpack Thrower", 1)]),
                "Hydra": (2, [0, 1, 0, 1], [("Other Hydra", 2)]),
            }
            # Each day counts its own board's top: #2PP on Day 23, #9PP on
            # Day 28.
            assert types("top-5") == {
                "Thrower": (1, [0, 0, 0, 1], [("Revenge Thrower", 1)]),
                "Hydra": (2, [0, 1, 0, 1], [("Other Hydra", 2)]),
            }
            assert [row["label"] for row in page("top-5", "usage-count").json()["rows"]] == [
                "Hydra", "Thrower",
            ]

            # The page reads the saved Season only, and takes today's names.
            with database.pool.connection() as connection:
                connection.execute("DELETE FROM army_package_day_counts")
                connection.execute("DELETE FROM army_analytics_rank_band_totals")
            monkeypatch.setitem(army_types.TYPE_NAMES, army_types.HYDRA, "Hydras")
            assert set(types("top-10")) == {"Thrower", "Hydras"}
            # A Top N the page does not offer is refused.
            assert page("top-7").status_code == 422
        finally:
            api.close()
            database.close()
