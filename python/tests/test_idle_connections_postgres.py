"""The collector and worker give back database connections they stop using.

Their pools close one each time ``IDLE_CONNECTION_SECONDS`` pass without all
of them in use at once. The library's own 10 minutes kept the connections of
one busy minute open for hours. Much less than a minute would not pay: a new
connection plans every statement again, about 2 seconds of PostgreSQL's
processor time for a worker's.
"""

from __future__ import annotations

import time
from contextlib import ExitStack

import psycopg
import pytest
from domain_test_support import domain_database

from clashlens import collector_db, db

APPLICATION = "idle-connections-test"


def _held(connection_info: str) -> int:
    """How many connections PostgreSQL itself counts for the pool."""
    with psycopg.connect(connection_info) as connection:
        return connection.execute(
            "SELECT count(*) FROM pg_stat_activity"
            " WHERE application_name = %s AND datname = current_database()",
            (APPLICATION,),
        ).fetchone()[0]


def _use_together(database: object, count: int, connection_info: str) -> int:
    """How many the pool holds while ``count`` are in use."""
    with ExitStack() as held:
        for _ in range(count):
            held.enter_context(database.connection()).execute("SELECT 1")
        return _held(connection_info)


@pytest.mark.parametrize(
    ("module", "open_database"),
    [(db, db.Database), (collector_db, collector_db.CollectorDatabase)],
    ids=["worker", "collector"],
)
def test_connections_of_a_busy_moment_are_given_back(
    database_url: str, monkeypatch: pytest.MonkeyPatch, module: object,
    open_database: type,
) -> None:
    monkeypatch.setattr(module, "IDLE_CONNECTION_SECONDS", 0.05, raising=False)
    with domain_database(database_url) as connection_info:
        database = open_database(
            psycopg.conninfo.make_conninfo(connection_info, application_name=APPLICATION),
            max_size=6,
        )
        try:
            assert _use_together(database, 6, connection_info) == 6

            deadline = time.monotonic() + 10
            while _held(connection_info) > 1 and time.monotonic() < deadline:
                time.sleep(0.05)
            assert _held(connection_info) == 1

            next_busy_moment = 6
            assert _use_together(database, next_busy_moment, connection_info) == 6
        finally:
            database.close()
