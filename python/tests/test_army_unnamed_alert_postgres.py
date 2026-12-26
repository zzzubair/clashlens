"""Players must find the armies they use by name, so the alert check says when
one without a name passes 1% of a Legend day's attacks or Other passes 3%: with
every army above 0.2% named, both stayed under a third of that in December 2026.

``ARMIES`` are real armies saved that month: a named one, then ones left in Other.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import psycopg
from army_types_postgres_support import NOON
from domain_test_support import domain_database
from psycopg.types.json import Jsonb
from reset_acceptance_postgres_support import _as_worker

from clashlens import army_types
from clashlens.db import Database

ARMIES = {
    "titan": {109: 2, 200: 1, 28: 2, 58: 1, 204: 4, 203: 1, 97: 1},
    "electro titan + witch": {200: 2, 203: 1, 204: 3, 28: 2, 6: 1, 97: 1},
    "the same with a headhunter": {1: 3, 197: 1, 200: 2, 203: 1, 204: 3, 28: 1, 58: 1, 82: 1},
    "furnace": {1: 1, 10: 2, 109: 2, 150: 8, 197: 1, 200: 1, 55: 1, 58: 1, 7: 5},
    "root rider": {1: 3, 10: 2, 109: 1, 110: 4, 12: 2, 199: 1, 26: 4, 57: 8, 58: 1, 7: 5,
                   82: 3, 97: 1},
    "super minion": {0: 1, 1: 2, 123: 1, 150: 1, 195: 4, 197: 2, 199: 1, 5: 2, 53: 1, 57: 4,
                     58: 3, 7: 5, 82: 2, 84: 3},
}
FIRST_DAY = datetime(2026, 12, 18, 5, tzinfo=UTC)
TOP, OUTSIDE = 1000, 1001


def test_an_army_without_a_name_alerts_once_and_recovers(
    database_url, tmp_path, monkeypatch, capsys, runtime
):
    """In order: two versions of one army add up to 79 of the Top 1,000's 7,895
    attacks, silent while older rules' answers, all Other, are being replaced;
    exactly 1% and 3% are fine; a corrected day's old counts say nothing; Other
    passes 3% with 237 of 7,895 and no army over 1%; and an army popular only
    outside the Top 1,000. Each day's counts are saved without the players,
    readings and battles behind them."""
    with domain_database(database_url) as info:
        url_file = tmp_path / "database-url"
        url_file.write_text(_as_worker(info))
        monkeypatch.setenv("CLASHLENS_DATABASE_URL_FILE", str(url_file))
        with psycopg.connect(info, autocommit=True) as owner:
            owner.execute("SET session_replication_role = replica")
            armies = {
                name: owner.execute(
                    """
                    INSERT INTO exact_armies (identity_hash, decoder_version, catalog_version,
                                              catalog_hash, home_troops, spells, heroes)
                    VALUES (%s, 'test', 'test', repeat('a', 64), %s, '[]', '[]') RETURNING id
                    """,
                    (f"{index:064x}",
                     Jsonb([[f"troop:{troop}", count] for troop, count in troops.items()])),
                ).fetchone()[0]
                for index, (name, troops) in enumerate(ARMIES.items())
            }
            owner.execute(
                "INSERT INTO army_package_types (exact_army_id, type_id, rules_version)"
                " SELECT id, %s, 'army-types-v8' FROM exact_armies", (army_types.OTHER,))
            days = iter(FIRST_DAY + timedelta(days=index) for index in range(9))

            def count_day(counted: str = "b", **attacks: dict[str, int]) -> None:
                """Save one completed Legend day and the counts made from its
                battles, or from older ones when ``counted`` is not "b": attacks
                by army for the player in 1,000th place and the one just outside."""
                start = next(days)
                owner.execute(
                    """
                    INSERT INTO army_analytics_completed_days (
                        ranked_day_start, official_season_id, season_day_number, fact_input_hash)
                    VALUES (%s, '2026-12', %s, repeat('b', 64))
                    """,
                    (start, (start - FIRST_DAY).days + 19),
                )
                owner.execute(
                    "INSERT INTO army_type_counted_days VALUES (%s, repeat(%s, 64))",
                    (start, counted))
                snapshot = owner.execute(
                    """
                    INSERT INTO leaderboard_snapshots (
                        snapshot_kind, boundary_at, version, ordering_rule_version,
                        freshness_rule_version, state, measured_coverage, stale_entry_count)
                    VALUES ('frozen', %s, 1, 'test', 'test', 'published', 1, 0) RETURNING id
                    """,
                    (start + timedelta(days=1),),
                ).fetchone()[0]
                for position in (TOP, OUTSIDE):
                    owner.execute(
                        """
                        INSERT INTO leaderboard_snapshot_entries (
                            snapshot_id, position, player_id, trophies, trophy_observation_id,
                            trophy_observed_at, observation_age_seconds, freshness, confidence,
                            tie_hash)
                        VALUES (%s, %s, %s, 6000, 1, %s, 10, 'fresh', 'confirmed',
                                repeat('c', 64))
                        """,
                        (snapshot, position, position, start),
                    )
                for player, used in ((TOP, attacks["top"]), (OUTSIDE, attacks["outside"])):
                    for name, count in used.items():
                        owner.execute(
                            """
                            INSERT INTO army_package_day_counts (
                                ranked_day_start, population_player_id, exact_army_id, attacks,
                                one_star, two_star, three_star, destruction)
                            VALUES (%s, %s, %s, %s, 0, 0, 0, 0)
                            """,
                            (start, player, armies[name], count),
                        )

            def check() -> list[str]:
                """One alert check, a quarter hour after the last; its new posts."""
                sent = len(runtime.posts)
                capsys.readouterr()
                army_types.unnamed_armies_probe()
                runtime.unnamed_armies = capsys.readouterr().out
                runtime.now += 900
                assert runtime.run() == 0
                return [post["content"] for post in runtime.posts[sent:]]

            def alerted(*facts: str) -> None:
                """The check posted one alert, and it gives these facts."""
                [post] = check()
                assert post.startswith("Clash Lens alert")
                assert [fact for fact in facts if fact not in post] == []

            def recovered() -> None:
                [post] = check()
                assert post.startswith("Clash Lens recovered")

            count_day(top={"titan": 7816, "electro titan + witch": 40,
                           "the same with a headhunter": 39}, outside={"titan": 9000})
            assert check() == []
            database = Database(_as_worker(info))
            try:
                army_types.refresh_army_types(database, NOON)
            finally:
                database.close()
            alerted("Top 1,000", "79 of 7,895", "All tracked players", "79 of 16,895",
                    "Electro Titan + Witch")
            assert check() == []

            fine = {"titan": 970, "electro titan + witch": 10, "furnace": 10, "root rider": 10}
            count_day(counted="a", top=fine, outside={"titan": 1000})
            assert check() == []
            count_day(top=fine, outside={"titan": 1000})
            recovered()

            count_day(counted="a", top={"furnace": 1000}, outside={"titan": 1000})
            assert check() == []

            count_day(top={"titan": 7658, "electro titan + witch": 78, "furnace": 78,
                           "root rider": 78, "super minion": 3}, outside={"titan": 9000})
            alerted("237 of 7,895", "237 of 16,895")

            count_day(top=fine, outside={"titan": 1000})
            recovered()

            count_day(top={"titan": 1000}, outside={"titan": 900, "furnace": 100})
            [post] = check()
            top, everyone = post.split("All tracked players")
            assert "0 of 1,000" in top and "Furnace + Ruin Witch" not in top
            assert "100 of 2,000" in everyone and "Furnace + Ruin Witch" in everyone
