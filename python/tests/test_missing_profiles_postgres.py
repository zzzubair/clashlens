"""The worker health report must distinguish a failed check from a saved pause or return."""

from __future__ import annotations

import hashlib
from collections import Counter
from contextlib import closing
from dataclasses import replace
from datetime import timedelta
from threading import Event

import psycopg
from api_db_public_ops_support import seed_profile
from collector_db_postgres_support import _handoff
from domain_test_support import _as_role, decide_leagues, domain_database
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from reconciliation_postgres_support import _profile
from reset_scenarios_postgres_support import SEASON

from clashlens import league_decider
from clashlens.api_db import ApiDatabase
from clashlens.collector_db import CollectorDatabase
from clashlens.db import Database
from clashlens.operating import WorkerMetrics


def test_worker_health_counts_failed_refreshes_and_saved_transitions(database_url, monkeypatch):
    """Count both ways back: a league decision and the five-minute refresh."""
    now = SEASON + timedelta(days=3)
    earlier = now - timedelta(days=31)
    tags = ("#2PP", "#8PP")
    metrics = WorkerMetrics()

    def health():
        snapshot = metrics.snapshot(stages={}, database_pool={}, queue={}, spool={})
        return Counter(snapshot.get("missing_profiles", {}))

    def refresh(url):
        stop = Event()

        def one_pass():
            stop.set()
            return now

        monkeypatch.setattr(league_decider, "_now", one_pass)
        with closing(Database(url)) as worker:
            league_decider.decide_until(worker, stop)

    with domain_database(database_url) as info, closing(CollectorDatabase(info)) as collector:
        with closing(ApiDatabase(info)) as api:
            for tag in tags:
                seed_profile(api, tag, 5100, observed_at=earlier)
        with psycopg.connect(info) as connection:
            ids = dict(connection.execute("SELECT normalized_tag, id FROM players"))

        def record(at, status):
            for tag in tags:
                body = _profile(5100, tag) if status == 200 else b'{"reason":"notFound"}'
                handoff = _handoff(
                    occurrence_key=f"{tag}-{at.isoformat()}", response_hash=hashlib.sha256(body).hexdigest(),
                    player_id=ids[tag], tag=tag, completed_at=at, http_status=status,
                )
                collector.record_response(replace(handoff, byte_size=len(body)))

        def active():
            with psycopg.connect(info) as connection:
                return [row[0] for row in connection.execute(
                    "SELECT normalized_tag FROM players WHERE active ORDER BY normalized_tag")]

        record(earlier, 200)
        record(now, 404)
        worker_url = _as_role(info, "clashlens_python_worker")
        options = conninfo_to_dict(worker_url)["options"]
        before = health()
        refresh(make_conninfo(worker_url, options=options + " -c default_transaction_read_only=on"))
        assert active() == list(tags)
        assert health() - before == {"refresh_failures": 1}
        refresh(worker_url)
        refresh(worker_url)
        assert active() == []
        assert health() - before == {"refresh_failures": 1, "refreshes": 2, "paused": 2}
        now += timedelta(days=1)
        record(now, 200)
        with psycopg.connect(info) as connection:
            connection.execute(
                "INSERT INTO league_week_dirty (player_id, week_start, source) VALUES (%s, %s, 'profile')",
                (ids[tags[0]], SEASON),
            )
        with closing(Database(worker_url)) as worker:
            decide_leagues(worker, now)
        assert active() == [tags[0]]
        assert (health() - before)["restored"] == 1
        refresh(worker_url)
        assert active() == list(tags)
        assert health() - before == {
            "refresh_failures": 1, "refreshes": 3, "paused": 2, "restored": 2,
        }
