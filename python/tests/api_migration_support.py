"""Shared setup for api migration tests."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import uuid4

import psycopg
from domain_test_support import apply_migration
from psycopg.conninfo import make_conninfo

from clashlens.api_db import ApiDatabase

ROOT = Path(__file__).parents[2]


def text(value: object) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8")
    assert isinstance(value, str)
    return value


@contextmanager
def migrated_production_database(
    database_url: str,
    *,
    include_migration_0003: bool = True,
    include_migration_0004: bool = True,
    include_compact_collector: bool = False,
) -> Iterator[str]:
    schema = f"python_api_{uuid4().hex}"
    with psycopg.connect(database_url, autocommit=True) as admin:
        admin.execute(f'CREATE SCHEMA "{schema}"')
    connection_info = make_conninfo(database_url, options=f"-c search_path={schema}")
    try:
        with psycopg.connect(connection_info, autocommit=True) as connection:
            migrations_dir = ROOT / "deploy/migrations"
            names = ["0001_collector.sql", "0002_python_layer.sql"]
            # Reapplying the production 0002 must be safe.
            names.append("0002_python_layer.sql")
            if include_migration_0003:
                names.append("0003_regular_poll_dedup.sql")
                if include_migration_0004:
                    names.extend((
                        "0004_source_parser_v2.sql", "0005_army_decoding.sql",
                        "0006_provider_identities.sql", "0007_player_discovery.sql",
                        "0008_public_army_analytics.sql",
                    ))
            for name in names:
                connection.execute((migrations_dir / name).read_text(encoding="utf-8"))
            if include_compact_collector:
                migrations = sorted((ROOT / "deploy/migrations").glob("*.sql"))
                for migration in migrations:
                    version = int(migration.name.split("_", 1)[0])
                    if version >= 9:
                        apply_migration(
                            connection, migration.read_text(encoding="utf-8")
                        )
        yield connection_info
    finally:
        with psycopg.connect(database_url, autocommit=True) as admin:
            admin.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')


@contextmanager
def migrated_api(database_url: str, **pool_sizes: int) -> Iterator[tuple[ApiDatabase, str]]:
    with migrated_production_database(database_url, include_compact_collector=True) as info:
        with closing(ApiDatabase(info, **pool_sizes)) as database:
            yield database, info
