"""Jobs of one kind worked out in step, so the database answers them together.

After a Reset the same few dozen statements run for each of about 14,000
players, one player at a time, and sending and answering each costs more than
the rows it reads. A ``stepped`` function is a generator: it yields the
statements it needs next and is sent their rows. Called as usual it runs them
one by one. Several run ``in_step`` stop at each yield, and each statement
they share runs once for all of them, in the callers' one transaction. A job
yields ``None`` for a statement it does not need, and gets no rows for it.
"""

from __future__ import annotations

import inspect
import re
from collections.abc import Callable, Generator, Sequence
from functools import lru_cache, wraps
from typing import Any, NamedTuple


class Ask(NamedTuple):
    """A read, or a lock: ``types`` are its parameters' PostgreSQL types."""

    sql: str
    types: str = ""
    params: tuple[Any, ...] | dict[str, Any] = ()


class Save(NamedTuple):
    """A write; ``returns`` is whether it gives rows back."""

    sql: str
    params: tuple[Any, ...] | dict[str, Any]
    returns: bool = False


Wanted = Sequence[Ask | Save | None]
Steps = Generator[Wanted, list[list[Any]], Any]


def stepped(function: Callable[..., Steps]) -> Any:
    """``function`` called as usual runs alone; ``.steps`` gives the generator."""
    place = list(inspect.signature(function).parameters).index("connection")

    @wraps(function)
    def alone(*args: Any, **options: Any) -> Any:
        connection = args[place] if len(args) > place else options["connection"]
        steps = function(*args, **options)
        try:
            wanted = next(steps)
            while True:
                wanted = steps.send([_run(connection, one) for one in wanted])
        except StopIteration as done:
            return done.value

    alone.steps = function  # type: ignore[attr-defined]
    return alone


def steps_of(function: Callable[..., Any], *args: Any, **options: Any) -> Steps:
    """``function``'s steps; one that is not ``stepped`` is one step, run whole."""
    steps = getattr(function, "steps", None)
    return function(*args, **options) if steps is None else (
        yield from steps(*args, **options))


def in_step(connection: Any, jobs: Sequence[Steps]) -> list[Any]:
    """Run every job to its end, answering at each stop what they all need."""
    results: list[Any] = [None] * len(jobs)
    waiting: dict[int, Wanted] = {}

    def move(number: int, rows: Any) -> None:
        try:
            waiting[number] = jobs[number].send(rows)
        except StopIteration as done:
            waiting.pop(number, None)
            results[number] = done.value

    for number in range(len(jobs)):
        move(number, None)
    while waiting:
        answers = iter(_together(connection, [one for wanted in waiting.values() for one in wanted]))
        for number, wanted in list(waiting.items()):
            move(number, [next(answers) for _ in wanted])
    return results


def _run(connection: Any, one: Ask | Save | None) -> list[Any]:
    if one is None:
        return []
    cursor = connection.execute(one.sql, one.params)
    return cursor.fetchall() if isinstance(one, Ask) or one.returns else []


def _together(connection: Any, wanted: list[Ask | Save | None]) -> list[list[Any]]:
    answers: list[list[Any]] = [[]] * len(wanted)
    kinds: dict[str, list[int]] = {}
    for number, one in enumerate(wanted):
        if one is not None:
            kinds.setdefault(one.sql, []).append(number)
    for sql, numbers in kinds.items():
        first = wanted[numbers[0]]
        if isinstance(first, Save):
            if len(numbers) == 1:
                answers[numbers[0]] = _run(connection, first)
                continue
            with connection.cursor() as cursor:
                cursor.executemany(sql, [wanted[number].params for number in numbers],
                                   returning=first.returns)
                for number in numbers if first.returns else ():
                    answers[number] = cursor.fetchall()
                    cursor.nextset()
            continue
        same: dict[tuple[Any, ...], list[int]] = {}
        for number in numbers:
            params = wanted[number].params
            values = params.values() if isinstance(params, dict) else params
            same.setdefault(tuple(map(_value, values)), []).append(number)
        if len(same) == 1:
            found = [_run(connection, first)]
        else:
            found = [[] for _ in same]
            names = tuple(first.params) if isinstance(first.params, dict) else None
            for row in connection.execute(
                _for_each(sql, first.types, names), [list(column) for column in zip(*same, strict=True)]
            ).fetchall():
                found[row[0] - 1].append(row[1:])
        for rows, askers in zip(found, same.values(), strict=True):
            for number in askers:
                answers[number] = rows
    return answers


def _value(value: Any) -> Any:
    """A list as PostgreSQL writes it: arrays of arrays must be rectangular."""
    if not isinstance(value, list):
        return value
    return "{" + ",".join(
        '"' + item.replace("\\", "\\\\").replace('"', '\\"') + '"' if isinstance(item, str)
        else str(item) for item in value) + "}"


@lru_cache(maxsize=256)
def _for_each(sql: str, types: str, names: tuple[str, ...] | None) -> str:
    """``sql`` answered for each row of parameters, with that row's number.

    Each list is a ``SELECT``, so PostgreSQL expects as many rows whether or
    not it sees the list, and keeps one plan. Seeing 8 of them it expected 8,
    called that cheaper than its kept plan's 10, and planned every read anew."""
    kinds = [kind.strip() for kind in types.split(",")]
    positions = iter(range(len(kinds)))

    def column(match: re.Match[str]) -> str:
        if match[0] == "%%":
            return "%%"
        position = names.index(match[1]) if names else next(positions)
        listed = kinds[position].endswith("[]")
        return f"asked.p{position}" + (f"::{kinds[position]}" if listed else "")

    body = re.sub(r"%%|%s|%\((\w+)\)s", column, sql)
    lists = ", ".join(f"(SELECT %s::{'text' if kind.endswith('[]') else kind}[])" for kind in kinds)
    columns = ", ".join(f"p{position}" for position in range(len(kinds)))
    return (f"SELECT asked.number, answer.* FROM unnest({lists}) WITH ORDINALITY"
            f" AS asked ({columns}, number) CROSS JOIN LATERAL ({body}) AS answer")
