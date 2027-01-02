"""Helpers for running a statement and reading its rows."""

from __future__ import annotations

import re
from collections.abc import Mapping
from functools import lru_cache
from typing import Any

from psycopg import ClientCursor, RawCursor


def text_value(value: Any) -> Any:
    if isinstance(value, bytes):
        return value.decode("utf-8")
    return value


@lru_cache(maxsize=32)
def _numbered(statement: str) -> tuple[str, tuple[str, ...]]:
    """``statement`` with PostgreSQL's own $1 for each named value, in the
    order psycopg numbers them, and those names."""
    names: dict[str, int] = {}
    text = re.sub(
        r"%\((\w+)\)s",
        lambda found: f"${names.setdefault(found[1], len(names) + 1)}",
        statement,
    )
    return text.replace("%%", "%"), tuple(names)


def execute_long(
    connection: Any, statement: str, params: Mapping[str, Any], **cursor: Any
) -> RawCursor[Any]:
    """Run a statement of over 4,096 characters with its named values.

    psycopg remembers how it read a shorter one, but finds a longer one's
    values again on every run: for job claims and their background allowance,
    that was 27% of the worker's processor time (Dec 2026)."""
    text, names = _numbered(statement)
    return RawCursor(connection, **cursor).execute(text, [params[name] for name in names])


_written: dict[tuple[str, str], str] = {}


def written(connection: Any, statement: str, params: Mapping[str, Any]) -> str:
    """``statement`` with ``params`` written into it, which PostgreSQL then
    prepares and plans once a connection. This process keeps each one, so
    only for values that never change."""
    key = (statement, repr(params))
    if key not in _written:
        _written[key] = ClientCursor(connection).mogrify(statement, params)
    return _written[key]
