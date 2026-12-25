from __future__ import annotations

import psycopg
import pytest
from domain_test_support import domain_database

from clashlens.db import Database


def _text(value: object) -> object:
    return value.decode("utf-8") if isinstance(value, bytes) else value


def test_worker_requires_the_production_queue_view(database_url: str) -> None:
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info, autocommit=True) as connection:
            connection.execute("DROP VIEW python_processing_jobs_worker")
        with pytest.raises(RuntimeError, match="python_processing_jobs_worker view"):
            Database(connection_info)


def test_worker_role_uses_only_the_production_queue_view(database_url: str) -> None:
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info, autocommit=True) as connection:
            connection.execute("SET ROLE clashlens_python_worker")
            current_user = connection.execute("SELECT current_user").fetchone()
            view_count = connection.execute(
                "SELECT count(*) FROM python_processing_jobs_worker"
            ).fetchone()
            assert current_user is not None
            assert _text(current_user[0]) == "clashlens_python_worker"
            assert view_count == (0,)
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                connection.execute("SELECT status FROM python_processing_jobs LIMIT 1")
