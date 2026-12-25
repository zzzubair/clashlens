"""Jobs run in step get the rows each would get alone, in fewer statements."""

from __future__ import annotations

from datetime import UTC, datetime

import psycopg
import pytest
from domain_test_support import domain_database

from clashlens.in_step import Ask, Save, in_step, stepped, steps_of

NAMES = ["plain", 'quo"ted', "back\\slash", "comma, {brace}", ""]


class Counting:
    """A connection that counts the statements sent over it."""

    def __init__(self, connection: psycopg.Connection) -> None:
        self.connection, self.sent = connection, 0

    def execute(self, *statement):
        self.sent += 1
        return self.connection.execute(*statement)

    def cursor(self):
        self.sent += 1
        return self.connection.cursor()


@stepped
def _notes(connection, player: int, names: list[str]):
    """Save a note per name, then read them back every way a job asks."""
    [[(first,)]] = yield [Save(
        "INSERT INTO notes (player, name) VALUES (%s, %s) RETURNING id",
        (player, names[0]), returns=True)]
    for name in names[1:]:
        yield [Save("INSERT INTO notes (player, name) VALUES (%s, %s)", (player, name))]
    by_name, by_list, nothing, bare, shared = yield [
        Ask("SELECT name FROM notes WHERE player = %(player)s AND at > %(at)s"
            " AND name LIKE '%%' ORDER BY id", "bigint, timestamptz",
            {"player": player, "at": datetime(2026, 1, 1, tzinfo=UTC)}),
        Ask("SELECT name FROM notes WHERE name = ANY(%s) AND player = %s ORDER BY id",
            "text[], bigint", (names, player)),
        None,
        Ask("SELECT FROM notes WHERE player = %s", "bigint", (player,)),
        Ask("SELECT count(*) > 0 FROM notes WHERE at > %s", "timestamptz",
            (datetime(2026, 1, 1, tzinfo=UTC),)),
    ]
    inner = yield from steps_of(_plain, connection, player)
    return first > 0, by_name, by_list, nothing, len(bare), shared, inner


def _plain(connection, player: int) -> int:
    return connection.execute("SELECT count(*) FROM notes WHERE player = %s", (player,)).fetchone()[0]


@pytest.fixture
def notes(database_url: str):
    with domain_database(database_url) as connection_info, psycopg.connect(connection_info) as found:
        found.execute("CREATE TEMP TABLE notes (id bigint GENERATED ALWAYS AS IDENTITY,"
                      " player bigint, name text, at timestamptz DEFAULT now())")
        yield Counting(found)


def test_each_job_gets_the_rows_it_gets_alone(notes) -> None:
    """Three jobs, one shorter than the rest, with lists of awkward names."""
    asked = {1: NAMES, 2: NAMES[:2], 3: NAMES[::-1]}
    alone = {player: _notes(notes, player, names) for player, names in asked.items()}
    one_by_one, notes.sent = notes.sent, 0
    notes.connection.execute("TRUNCATE notes")
    together = in_step(notes, [_notes.steps(notes, player, names) for player, names in asked.items()])

    assert dict(zip(asked, together, strict=True)) == alone
    assert alone[2] == (True, [("plain",), ('quo"ted',)], [("plain",), ('quo"ted',)], [], 2, [(True,)], 2)
    assert (one_by_one, notes.sent) == (27, 16)


def test_an_error_in_one_job_stops_them_all(notes) -> None:
    with pytest.raises(psycopg.errors.InvalidTextRepresentation):
        in_step(notes, [_notes.steps(notes, player, ["a", "b"]) for player in (1, "none")])


def test_a_shared_read_is_planned_once_not_every_time(notes) -> None:
    """PostgreSQL plans a statement anew for its first five runs, then keeps a
    plan if that costs no more, as it must for a read of any size."""
    notes.connection.execute(
        "INSERT INTO notes (player, name) SELECT number, 'x' FROM generate_series(1, 5000) AS number")
    notes.connection.prepare_threshold = 0
    for _ in range(12):
        in_step(notes, [_names(notes, player) for player in range(3)])
    plans = notes.connection.execute(
        "SELECT generic_plans, custom_plans FROM pg_prepared_statements"
        " WHERE statement LIKE 'SELECT asked.%'").fetchall()

    assert plans == [(7, 5)]


def _names(connection, player: int):
    return (yield [Ask("SELECT name FROM notes WHERE player = %s ORDER BY id LIMIT 1", "bigint", (player,))])
