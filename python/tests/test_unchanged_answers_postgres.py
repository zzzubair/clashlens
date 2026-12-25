"""Unchanged answers confirmed together leave what confirming each alone does."""

from __future__ import annotations

import asyncio
import json
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

import psycopg
import pytest
from collector_db_postgres_support import _player
from collector_uploads_postgres_support import (
    _archive_instance,
    _handoff,
    upload_database,
)
from domain_test_support import domain_database

from clashlens import league_week, unchanged_answers
from clashlens.collector_db import CollectorDatabase, ResponseHandoff
from clashlens.collector_uploads import claim_upload, complete_upload
from clashlens.domain import ranked_day_for
from clashlens.reconciliation import RECONCILIATION_RULE_VERSION

THURSDAY = datetime.fromisoformat("2026-10-15T12:00:00+00:00")
TAGS = ("#2PP", "#2PY", "#2PL", "#2PQ", "#2PG")


class _Counted:
    """The collector's database, counting the answers confirmed alone."""

    def __init__(self, database: CollectorDatabase) -> None:
        self.pool = database.pool
        self.alone: list[str] = []
        self.counts: Counter[str] = Counter()
        self._database = database

    def record_unchanged_response(self, answer: ResponseHandoff) -> bool:
        self.alone.append(answer.identity_key)
        return self._database.record_unchanged_response(answer)

    def count(self, name: str) -> None:
        self.counts[name] += 1


def _confirm(database: _Counted, answers: list[ResponseHandoff]) -> list[bool]:
    async def gathered() -> list[bool]:
        waiting = unchanged_answers.UnchangedAnswers(database, database.count)
        return list(await asyncio.gather(*map(waiting.confirm, answers)))

    return asyncio.run(gathered())


@contextmanager
def _saved(
    database_url: str, at: datetime = THURSDAY, tags: tuple[str, ...] = TAGS
) -> Iterator[tuple[str, CollectorDatabase, Callable[..., ResponseHandoff]]]:
    """Each player's first profile and battle log, saved at ``at``."""
    with domain_database(database_url) as connection_info:
        database = CollectorDatabase(connection_info)
        players = {tag: _player(connection_info, tag, now=at) for tag in tags}

        def answer(
            tag: str, minutes: float, endpoint: str = "profile", body: str = "", fields: str = "",
        ) -> ResponseHandoff:
            number = tags.index(tag)
            digest = f"{number}{'a' if endpoint == 'profile' else 'b'}"
            return replace(
                _handoff(
                    occurrence_key=f"{tag}|{endpoint}|{minutes}", player_id=players[tag], tag=tag,
                    response_hash=(body or digest).ljust(64, "0"), endpoint=endpoint,
                    completed_at=at + timedelta(minutes=minutes),
                    content_fingerprint=(fields or digest).ljust(64, "f"),
                ),
                profile_extras=json.dumps({"clan": {"clanLevel": number + 1}})
                if endpoint == "profile" else None,
            )

        try:
            for tag in tags:
                database.record_response(answer(tag, 0))
                database.record_response(answer(tag, 0, "battle_log"))
            yield connection_info, database, answer
        finally:
            database.close()


def _rows(connection_info: str) -> dict[str, list[Any]]:
    with psycopg.connect(connection_info) as connection:
        return {
            table: sorted(
                (row[0] for row in connection.execute(
                    f"SELECT to_jsonb(kept) - %s::text[] FROM {table} AS kept",
                    (["updated_at", "created_at", "due_at", "next_attempt_at"],),
                )),
                key=lambda row: json.dumps(row, sort_keys=True),
            )
            for table in (
                "collector_response_state", "collector_observations", "collector_response_uploads",
                "python_processing_jobs", "players", "player_profile_extras",
            )
        }


def _save_an_unproven_reset_total(connection_info: str, reset: datetime) -> None:
    day = reset - timedelta(days=1)
    with psycopg.connect(connection_info) as connection:
        connection.execute("SET LOCAL session_replication_role = replica")
        connection.execute(
            """
            INSERT INTO ranked_day_versions (
                player_id, ranked_day_start, ranked_day_end, official_season_id,
                season_day_number, season_anchor_rule_version, reconciliation_rule_version,
                input_hash, result_hash, version, state, confidence, formula_components)
            SELECT id, %s, %s, %s, 11, 'test', %s, repeat('a', 64), repeat('b', 64), 1,
                   'Partial', 'uncertain', '{"reset_total": {"value": 5000, "proven": false}}'
            FROM players
            """,
            (day, reset, ranked_day_for(day).official_season_id, RECONCILIATION_RULE_VERSION),
        )


def test_answers_confirmed_together_leave_what_each_alone_does(database_url: str) -> None:
    """One player's profile changes before each round, so their next battle
    log check covers it and queues the day the Reset ended."""
    left = []
    for together in (True, False):
        with _saved(database_url) as (connection_info, database, answer):
            counted = _Counted(database)
            for minutes in (5, 10):
                database.record_response(
                    answer(TAGS[minutes % 4], minutes - 1, body=f"c{minutes}", fields=f"c{minutes}")
                )
                changed_in_round_one = (TAGS[1], "a", 10)
                answers = [
                    answer(tag, minutes, endpoint, body=f"{number}{minutes}{body}",
                           fields=f"c{minutes}" if tag == TAGS[minutes % 4] and body == "a" else "")
                    for number, tag in enumerate(TAGS)
                    for endpoint, body in (("profile", "a"), ("battle_log", "b"))
                    if (tag, body, minutes) != changed_in_round_one
                ]
                if together:
                    assert _confirm(counted, answers) == [True] * len(answers)
                else:
                    assert all(map(database.record_unchanged_response, answers))
            assert counted.alone == []
            left.append(_rows(connection_info))
    assert left[0] == left[1]
    assert [
        job["input_json"]["ranked_day_start"] for job in left[0]["python_processing_jobs"]
        if job["work_type"] == "reconcile_ranked_day"
    ] == ["2026-10-14T05:00:00Z"] * 2


def test_a_log_from_the_hour_after_a_reset_proves_it_beside_answers_from_after_that_hour(
    database_url: str,
) -> None:
    """Only a log checked within an hour of the Reset may prove its total."""
    reset = datetime.fromisoformat("2026-10-15T05:00:00+00:00")
    within_the_hour = TAGS[:3]
    left = []
    for together in (True, False):
        with _saved(database_url, reset - timedelta(hours=1)) as (info, database, answer):
            counted = _Counted(database)
            _save_an_unproven_reset_total(info, reset)
            answers = [
                answer(tag, 119 if tag in within_the_hour else 121, "battle_log") for tag in TAGS
            ]
            if together:
                assert _confirm(counted, answers) == [True] * len(TAGS)
            else:
                assert all(map(database.record_unchanged_response, answers))
            left.append(_rows(info))
    assert left[0] == left[1]
    assert [
        job["input_json"].get("trigger") for job in left[0]["python_processing_jobs"]
    ].count("reset_proof") == len(within_the_hour)


@pytest.mark.parametrize("boundary", ["2026-10-15T00:00:00+00:00", "2026-10-15T05:00:00+00:00"])
def test_answers_from_before_a_boundary_the_batch_crosses_are_confirmed_alone(
    database_url: str, boundary: str
) -> None:
    before, after = TAGS[:2], TAGS[2:]
    with _saved(database_url, datetime.fromisoformat(boundary) - timedelta(minutes=5)) as (
        connection_info, collector, answer
    ):
        database = _Counted(collector)
        for tag in after:
            collector.record_response(answer(tag, 5.01))
        _confirm(database, [answer(tag, 4.99) for tag in before] + [answer(tag, 5.02) for tag in after])
        assert sorted(database.alone) == sorted(before)
        with psycopg.connect(connection_info) as connection:
            assert connection.execute(
                "SELECT count(*) FROM collector_response_state"
                " WHERE endpoint = 'profile' AND request_count > 1"
            ).fetchone() == (len(TAGS),)


def test_players_the_game_no_longer_finds_are_confirmed_together_as_not_found(
    database_url: str,
) -> None:
    left = []
    for together in (True, False):
        with _saved(database_url) as (connection_info, database, answer):
            counted = _Counted(database)
            missing = [
                [replace(answer(tag, minutes, body="d", fields="d"), http_status=404,
                         profile_extras=None) for tag in TAGS]
                for minutes in (5, 10)
            ]
            assert all(map(database.record_response, missing[0]))
            if together:
                assert _confirm(counted, missing[1]) == [True] * len(TAGS)
                assert counted.alone == []
            else:
                assert all(map(database.record_unchanged_response, missing[1]))
            left.append(_rows(connection_info))
    assert left[0] == left[1]
    assert {
        datetime.fromisoformat(row["last_not_found_at"])
        for row in left[0]["collector_response_state"] if row["endpoint"] == "profile"
    } == {THURSDAY + timedelta(minutes=10)}


def test_only_the_plain_answers_are_confirmed_together(database_url: str) -> None:
    held, changed, older, waiting, plain = TAGS
    with _saved(database_url) as (connection_info, database, answer):
        counted = _Counted(database)
        assert database.record_unchanged_response(answer(older, 9))
        with psycopg.connect(connection_info) as holder:
            holder.execute("UPDATE players SET first_battle_pending = true WHERE normalized_tag = %s",
                           (waiting,))
            holder.commit()
            holder.execute("SELECT 1 FROM players WHERE normalized_tag = %s FOR UPDATE", (held,))
            must_be_saved_from_the_spool = False
            assert _confirm(counted, [
                answer(held, 5),
                answer(changed, 5, fields="c"),
                answer(older, 5),
                answer(waiting, 5, "battle_log"),
                answer(plain, 5),
            ]) == [must_be_saved_from_the_spool] * 2 + [True] * 3
        assert sorted(counted.alone) == sorted([held, changed, older, waiting])
        with psycopg.connect(connection_info) as connection:
            assert dict(connection.execute(
                "SELECT normalized_tag, last_occurrence_key FROM collector_response_state"
                " WHERE endpoint = 'profile'",
            ).fetchall()) == {
                held: f"{held}|profile|0", changed: f"{changed}|profile|0",
                older: f"{older}|profile|9", waiting: f"{waiting}|profile|0",
                plain: f"{plain}|profile|5",
            }
            assert connection.execute(
                "SELECT first_battle_pending FROM players WHERE normalized_tag = %s", (waiting,)
            ).fetchone() == (False,)


def test_a_failed_batch_confirms_each_answer_alone(
    database_url: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The connection dies after the batch counted its answers and before it
    committed: none was counted, and each is then counted once, alone."""
    with _saved(database_url) as (connection_info, database, answer):
        counted = _Counted(database)
        store = unchanged_answers.profile_extras.store

        def dies(connection: Any, answers: list[Any]) -> None:
            if len(answers) > 1:
                with psycopg.connect(connection_info, autocommit=True) as admin:
                    admin.execute(
                        "SELECT pg_terminate_backend(%s)", (connection.info.backend_pid,)
                    )
            store(connection, answers)

        monkeypatch.setattr(unchanged_answers.profile_extras, "store", dies)
        assert _confirm(counted, [answer(tag, 5) for tag in TAGS]) == [True] * len(TAGS)
        assert counted.counts == {"confirm_together_failed": 1}
        assert json.loads(capsys.readouterr().out)["event"] == "confirm_together"
        assert sorted(counted.alone) == sorted(TAGS)
        with psycopg.connect(connection_info) as connection:
            assert connection.execute(
                "SELECT DISTINCT request_count FROM collector_response_state"
                " WHERE endpoint = 'profile'"
            ).fetchall() == [(2,)]


def test_a_mondays_first_answers_after_the_league_display_window_are_not_confirmed(
    database_url: str,
) -> None:
    monday = datetime.fromisoformat("2026-10-12T05:00:00+00:00")
    after = (league_week.LEAGUE_DISPLAY_WINDOW + timedelta(hours=1)) / timedelta(minutes=1)
    with _saved(database_url, monday - timedelta(minutes=30)) as (_info, collector, answer):
        database = _Counted(collector)
        profiles = [answer(tag, after) for tag in TAGS]
        assert _confirm(database, profiles) == [False] * len(TAGS)
        assert all(collector.record_response(profile).changed for profile in profiles)
        assert _confirm(database, [answer(tag, after + 5) for tag in TAGS]) == [True] * len(TAGS)


def test_a_retiring_body_or_its_first_sighting_of_a_day_is_not_confirmed_together(
    database_url: str,
) -> None:
    with upload_database(database_url) as connection_info:
        database = CollectorDatabase(connection_info)
        counted = _Counted(database)
        _archive_instance(connection_info)
        players = {tag: _player(connection_info, tag, now=THURSDAY) for tag in TAGS[:3]}
        retiring, next_day, archived = TAGS[:3]

        def answer(tag: str, minutes: float) -> ResponseHandoff:
            return _handoff(
                occurrence_key=f"{tag}|{minutes}", player_id=players[tag], tag=tag,
                response_hash=str(TAGS.index(tag)) * 64,
                completed_at=THURSDAY + timedelta(minutes=minutes),
            )

        try:
            for tag in players:
                database.record_response(answer(tag, 0 if tag != next_day else -24 * 60))
                claim = claim_upload(database, owner="uploader", now=THURSDAY)
                assert claim is not None
                complete_upload(
                    database, claim, archive_reference=f"s3://evidence/{TAGS.index(tag)}",
                    archive_instance_id="fixture-instance", now=THURSDAY,
                )
            with psycopg.connect(connection_info) as connection:
                connection.execute(
                    "UPDATE archive_catalogue SET availability = 'retiring', retiring_since = %s"
                    " WHERE archive_reference = 's3://evidence/0'", (THURSDAY,),
                )
            assert _confirm(counted, [answer(tag, 5) for tag in players]) == [False, True, True]
            assert counted.alone == [retiring, next_day]
            with psycopg.connect(connection_info) as connection:
                deadlines_after_todays_first_sighting = connection.execute(
                    "SELECT retire_after FROM archive_catalogue"
                    " WHERE archive_reference <> 's3://evidence/0'"
                ).fetchall()
            assert len(set(deadlines_after_todays_first_sighting)) == 1
            assert archived not in counted.alone
        finally:
            database.close()
