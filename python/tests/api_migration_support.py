"""Shared setup for api migration tests."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from domain_test_support import domain_database

ROOT = Path(__file__).parents[2]


def text(value: object) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8")
    assert isinstance(value, str)
    return value


@contextmanager
def migrated_production_database(
    database_url: str, *, include_compact_collector: bool = False
) -> Iterator[str]:
    """A database as the first eight migrations left it, or with every one."""
    with domain_database(
        database_url, through=None if include_compact_collector else 8
    ) as connection_info:
        yield connection_info
