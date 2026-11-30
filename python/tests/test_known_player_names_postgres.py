"""The header search's names copy: searches wait for its first read, and
rereads read only the profiles saved since."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor

import psycopg
from api_db_public_ops_support import NOW, save_profile_version, seed_profile
from api_migration_support import migrated_production_database

from clashlens import api_players
from clashlens.api_db import ApiDatabase


def found(database, names, query):
    return [
        (row["tag"], row["name"])
        for row in api_players.search_known_players(
            database, query, now=NOW, freshness_seconds=900, names=names
        )
    ]


def test_every_search_on_a_fresh_api_waits_for_the_first_names_copy(database_url):
    with migrated_production_database(
        database_url, include_compact_collector=True
    ) as info:
        database = ApiDatabase(info)
        try:
            seed_profile(database, "#2PP", 6000)
            names = api_players.KnownPlayerNames()
            # The first read waits a second behind a lock, as a read with
            # nothing cached waits on the disk; four searches come meanwhile.
            with psycopg.connect(info) as blocker:
                blocker.execute("LOCK TABLE players IN ACCESS EXCLUSIVE MODE")
                with ThreadPoolExecutor(max_workers=4) as pool:
                    searches = [
                        pool.submit(found, database, names, "Player")
                        for _search in range(4)
                    ]
                    time.sleep(1)
                    blocker.commit()
                    answers = [search.result(timeout=10) for search in searches]
            assert answers == [[("#2PP", "Player #2PP")]] * 4
        finally:
            database.close()


def test_a_reread_finds_players_saved_since_the_last_full_read(database_url):
    with migrated_production_database(
        database_url, include_compact_collector=True
    ) as info:
        database = ApiDatabase(info)
        try:
            seed_profile(database, "#2PP", 6000)
            seed_profile(database, "#8PY", 6100)
            clock = [0.0]
            names = api_players.KnownPlayerNames(
                60, clock=lambda: clock[0], start=lambda read: read()
            )
            assert found(database, names, "Player") == [
                ("#8PY", "Player #8PY"), ("#2PP", "Player #2PP")
            ]
            # After that full read a player is added and another renamed.
            seed_profile(database, "#9PY", 6300)
            save_profile_version(database, "#2PP", name="Renamed #2PP")
            # A saved profile version never changes, so a reread reads only
            # the profiles saved since: this edit, which production never
            # makes, is not read again.
            with database.pool.connection() as connection:
                connection.execute(
                    "UPDATE player_profile_versions SET name = 'Edited in place'"
                    " WHERE normalized_tag = '#8PY'"
                )
            clock[0] = 60.0
            # This search starts the reread and still gets the held copy.
            assert found(database, names, "Renamed") == []
            assert found(database, names, "Player") == [
                ("#9PY", "Player #9PY"), ("#8PY", "Player #8PY")
            ]
            assert found(database, names, "Renamed") == [("#2PP", "Renamed #2PP")]
            assert found(database, names, "Edited") == []
        finally:
            database.close()
