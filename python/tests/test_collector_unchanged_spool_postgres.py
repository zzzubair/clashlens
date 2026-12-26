from __future__ import annotations

import asyncio
import hashlib
import json
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from collector_db_postgres_support import _player
from collector_support import _collector
from collector_uploads_postgres_support import (
    NOW,
    _archive_instance,
    _handoff,
    upload_database,
)
from collector_uploads_postgres_support import NOW as _PLAYER_NOW
from domain_test_support import domain_database

from clashlens import league_week, response_novelty
from clashlens.collector_db import CollectorDatabase, CollectorWork, ResponseHandoff
from clashlens.collector_http import FetchedResponse, KeyPool
from clashlens.collector_uploads import claim_upload, complete_upload
from clashlens.spool import Spool


def _profile(rank: int, trophies: int = 5000) -> bytes:
    season = {"rank": rank, "trophies": trophies}
    return json.dumps(
        {"tag": "#2PP", "trophies": trophies, "legendStatistics": {"currentSeason": season}}
    ).encode()


class _Profiles:
    def __init__(self, bodies: list[bytes]) -> None:
        self.bodies = bodies

    async def fetch_player(
        self, _pool: KeyPool, _tag: str, endpoint: str
    ) -> FetchedResponse:
        now = datetime.now(UTC)
        return FetchedResponse(
            endpoint, self.bodies.pop(0), 200, now, now, "regular-1",
            {"content-type": "application/json"},
        )


def _sightings(connection_info: str) -> tuple[int, datetime, int]:
    """Polls counted, the kept body's latest sighting, and observations."""
    with psycopg.connect(connection_info) as connection:
        row = connection.execute(
            """
            SELECT state.request_count, upload.latest_sighting_at,
                   (SELECT count(*) FROM collector_observations)
            FROM collector_response_state AS state
            JOIN collector_observations AS observation
              ON observation.id = state.last_observation_id
            JOIN collector_response_uploads AS upload
              ON upload.response_hash = observation.response_hash
            """
        ).fetchone()
    assert row is not None
    return int(row[0]), row[1], int(row[2])


def test_unchanged_profile_is_recorded_without_saving_its_bytes(
    database_url: str, tmp_path: Path
) -> None:
    # Only the ignored rank differs, so the second body is an unchanged poll.
    first, ignored, changed = _profile(1), _profile(2), _profile(2, trophies=5032)
    with domain_database(database_url) as connection_info:
        player_id = _player(connection_info, now=_PLAYER_NOW)
        database = CollectorDatabase(connection_info)
        spool = Spool(tmp_path / "spool", max_body_bytes=4 << 20)
        client = _Profiles([first, ignored, changed])
        collector = _collector(spool, database, client)  # type: ignore[arg-type]
        work = CollectorWork(player_id, "#2PP", datetime.now(UTC))

        async def scenario() -> None:
            async def poll() -> list[str]:
                return await collector.collect_player(
                    work, lane="ordinary", endpoints=("profile",)
                )

            assert await poll() == ["recorded"]
            first_sighting = _sightings(connection_info)[1]
            assert await poll() == ["recorded"]
            polls, sighting, observations = _sightings(connection_info)
            assert (polls, observations) == (2, 1)
            # Under 10 minutes later, the shared body's sighting time stays put.
            assert sighting == first_sighting
            assert hashlib.sha256(ignored).hexdigest() not in spool.final_hashes()
            assert spool.iter_handoffs() == []

            assert await poll() == ["recorded"]
            assert _sightings(connection_info)[2] == 2
            assert hashlib.sha256(changed).hexdigest() in spool.final_hashes()

        try:
            asyncio.run(scenario())
        finally:
            database.close()
            spool.close()


def test_timed_out_unchanged_check_still_saves_the_response(
    database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, ignored = _profile(1), _profile(2)
    with domain_database(database_url) as connection_info:
        player_id = _player(connection_info, now=_PLAYER_NOW)
        database = CollectorDatabase(connection_info)
        spool = Spool(tmp_path / "spool", max_body_bytes=4 << 20)
        collector = _collector(spool, database, _Profiles([first, ignored]))  # type: ignore[arg-type]
        work = CollectorWork(player_id, "#2PP", datetime.now(UTC))
        errors: list[Exception] = []
        check = database.record_unchanged_response

        def timed(handoff: ResponseHandoff) -> bool:
            try:
                return check(handoff)
            except psycopg.Error as error:
                errors.append(error)
                raise

        monkeypatch.setattr(database, "record_unchanged_response", timed)

        async def scenario() -> None:
            def poll() -> asyncio.Future[list[str]]:
                return asyncio.ensure_future(
                    collector.collect_player(work, lane="ordinary", endpoints=("profile",))
                )

            assert await poll() == ["recorded"]
            # A lock held past the fast path's two-second limit makes
            # PostgreSQL end its transaction; the response is then saved.
            with psycopg.connect(connection_info) as holder:
                holder.execute("SELECT 1 FROM collector_response_state FOR UPDATE")
                second = poll()
                await asyncio.sleep(3)
            assert await second == ["recorded"]

        try:
            asyncio.run(scenario())
            assert [type(error) for error in errors] == [
                psycopg.errors.TransactionTimeout
            ]
            polls, _, observations = _sightings(connection_info)
            assert (polls, observations) == (2, 1)
            assert hashlib.sha256(ignored).hexdigest() in spool.final_hashes()
            assert spool.iter_handoffs() == []
        finally:
            database.close()
            spool.close()


def test_saving_never_waits_on_worker_rows_that_point_at_the_observation(
    database_url: str,
) -> None:
    # On 2026-10-03 one worker transaction held such rows for 14 minutes while
    # it built a Reset publication, and collection stopped for 4 minutes.
    with domain_database(database_url) as connection_info:
        database = CollectorDatabase(connection_info)
        player_id = _player(connection_info, now=_PLAYER_NOW)

        def poll(key: str, days: int) -> ResponseHandoff:
            return _handoff(
                occurrence_key=key, response_hash="a" * 64,
                player_id=player_id, completed_at=NOW + timedelta(days=days),
            )

        try:
            database.record_response(poll("first", 0))
            with ThreadPoolExecutor(1) as pool, psycopg.connect(connection_info) as worker:
                # Rows a worker inserts that point at an observation key-share
                # it until the worker commits.
                worker.execute("SELECT 1 FROM collector_observations FOR KEY SHARE")
                saved = pool.submit(database.record_response, poll("saved", 1))
                assert saved.result(timeout=5).changed is False
                unsaved = pool.submit(database.record_unchanged_response, poll("unsaved", 3))
                assert unsaved.result(timeout=5) is True
                assert _sightings(connection_info)[:2] == (3, NOW + timedelta(days=3))
        finally:
            database.close()


def test_collection_moves_on_while_the_worker_holds_its_player(
    database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The worker locks the player it ingests, as the 0040 trigger would.
    hold = "SELECT 1 FROM players FOR NO KEY UPDATE"
    first, ignored = _profile(1), _profile(2)
    with domain_database(database_url) as connection_info:
        player_id = _player(connection_info, now=_PLAYER_NOW)
        database = CollectorDatabase(connection_info)
        spool = Spool(tmp_path / "spool", max_body_bytes=4 << 20)
        collector = _collector(spool, database, _Profiles([first, ignored]))  # type: ignore[arg-type]
        work = CollectorWork(player_id, "#2PP", datetime.now(UTC))
        checks: list[tuple[bool | None, float]] = []
        check = database.record_unchanged_response

        def timed(handoff: ResponseHandoff) -> bool:
            started, result = time.monotonic(), None
            try:
                result = check(handoff)
                return result
            finally:
                checks.append((result, time.monotonic() - started))

        monkeypatch.setattr(database, "record_unchanged_response", timed)

        async def scenario() -> None:
            def poll() -> asyncio.Future[list[str]]:
                return asyncio.ensure_future(
                    collector.collect_player(work, lane="ordinary", endpoints=("profile",))
                )

            assert await poll() == ["recorded"]
            with psycopg.connect(connection_info) as holder:
                holder.execute(hold)
                started = time.monotonic()
                # The saved response's database update gives up on the lock
                # after 3 seconds, so the check returns while it is held.
                assert await asyncio.wait_for(poll(), 10) == ["recorded"]
                assert time.monotonic() - started < 5
                assert len(spool.iter_handoffs()) == 1
                assert _sightings(connection_info)[0] == 1
            await asyncio.wait_for(asyncio.gather(*collector.commits._later), 15)

        try:
            asyncio.run(scenario())
            assert len(checks) == 1
            assert checks[0][0] is False
            assert checks[0][1] < 1
            assert collector.outcomes["commit_deferred"] == 1
            assert not collector.spool_health.recovery_required
            polls, _, observations = _sightings(connection_info)
            assert (polls, observations) == (2, 1)
            assert hashlib.sha256(ignored).hexdigest() in spool.final_hashes()
            assert spool.iter_handoffs() == []
        finally:
            database.close()
            spool.close()


def test_full_regular_check_moves_on_while_the_worker_holds_its_player(
    database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A Clasher who finished the Legend day is checked less often; that
    # scheduling update must not wait for the worker either.
    with domain_database(database_url) as connection_info:
        player_id = _player(connection_info, now=_PLAYER_NOW)
        database = CollectorDatabase(connection_info)
        spool = Spool(tmp_path / "spool", max_body_bytes=4 << 20)
        collector = _collector(spool, database, _Profiles([_profile(1), _profile(2)]))  # type: ignore[arg-type]
        work = CollectorWork(player_id, "#2PP", datetime.now(UTC))
        defer = database.defer_regular_check

        def late(player: int, until: datetime) -> None:
            # Reach the scheduling update only once the saved response's
            # background retry is queued for the player ahead of it.
            waiting = (
                "SELECT count(*) FROM pg_stat_activity"
                " WHERE datname = current_database() AND wait_event_type = 'Lock'"
            )
            with psycopg.connect(connection_info, autocommit=True) as watcher:
                for _ in range(100):
                    if watcher.execute(waiting).fetchone()[0]:  # type: ignore[index]
                        break
                    time.sleep(0.05)
            defer(player, until)

        monkeypatch.setattr(database, "defer_regular_check", late)

        async def scenario() -> None:
            first = collector.collect_player(work, lane="ordinary", endpoints=("profile",))
            assert await first == ["recorded"]
            schedule = collector.battle_logs
            schedule.due = lambda *_args, **_kwargs: False  # type: ignore[method-assign]
            schedule.finished_recheck_at = (  # type: ignore[method-assign]
                lambda *_args, **_kwargs: datetime.now(UTC) + timedelta(hours=1)
            )
            with psycopg.connect(connection_info) as holder:
                holder.execute("SELECT 1 FROM players FOR NO KEY UPDATE")
                started = time.monotonic()
                check = collector.collect_player(work, lane="ordinary")
                assert await asyncio.wait_for(check, 15) == ["recorded"]
                assert time.monotonic() - started < 9
            await asyncio.wait_for(asyncio.gather(*collector.commits._later), 15)

        try:
            asyncio.run(scenario())
            assert collector.outcomes["commit_deferred"] == 1
            assert _sightings(connection_info)[0] == 2
            assert spool.iter_handoffs() == []
        finally:
            database.close()
            spool.close()


@pytest.mark.parametrize(
    ("first_at", "again_at", "recorded_while_held"),
    [
        # Sighted 5 minutes ago: its shared rows are left alone, so a held
        # upload row does not matter.
        (NOW, NOW + timedelta(minutes=5), True),
        # A day later the sighting time moves, so the held row is skipped.
        (NOW, NOW + timedelta(days=1), False),
    ],
)
def test_unchanged_check_skips_a_shared_body_another_sighting_holds(
    database_url: str,
    first_at: datetime,
    again_at: datetime,
    recorded_while_held: bool,
) -> None:
    # Players can share one body (hundreds get the same not-found profile),
    # so a held upload row must never make the sighting wait.
    with domain_database(database_url) as connection_info:
        database = CollectorDatabase(connection_info)
        player_id = _player(connection_info, now=_PLAYER_NOW)

        def poll(key: str, at: datetime) -> ResponseHandoff:
            return _handoff(
                occurrence_key=key, response_hash="a" * 64,
                player_id=player_id, completed_at=at,
            )

        try:
            database.record_response(poll("first", first_at))
            with psycopg.connect(connection_info) as holder:
                holder.execute("SELECT 1 FROM collector_response_uploads FOR UPDATE")
                started = time.monotonic()
                recorded = database.record_unchanged_response(poll("again", again_at))
                assert time.monotonic() - started < 1
                assert recorded is recorded_while_held
                assert _sightings(connection_info)[0] == (2 if recorded else 1)
            if not recorded:
                assert database.record_unchanged_response(poll("again", again_at))
            polls, sighting, _ = _sightings(connection_info)
            assert polls == 2
            assert sighting == (first_at if recorded_while_held else again_at)
        finally:
            database.close()


def test_a_mondays_first_answer_after_the_league_display_window_is_saved(
    database_url: str,
) -> None:
    """An idle player's profile does not change at a Monday Reset, and the
    answers always saved then are read before the game shows the new week's
    league. The first answer after the window is saved anyway, so the weekly
    league record has one for the week; later ones that day, and Tuesday's,
    are not, and next Monday saves one again."""
    monday, window = datetime(2026, 10, 12, 5, tzinfo=UTC), league_week.LEAGUE_DISPLAY_WINDOW
    with domain_database(database_url) as connection_info:
        database = CollectorDatabase(connection_info)
        player_id = _player(connection_info, now=_PLAYER_NOW)

        def saved(key: str, at: datetime) -> bool:
            return database.record_response(_handoff(
                occurrence_key=key, response_hash="a" * 64, player_id=player_id, completed_at=at,
            )).changed

        try:
            assert [saved(key, at) for key, at in (
                ("sunday", monday - timedelta(hours=1)),
                ("inside", monday + window - timedelta(minutes=1)),
                ("after", monday + window),
                ("again", monday + window + timedelta(minutes=2)),
                ("tuesday", monday + timedelta(days=1, hours=1)),
                ("next monday", monday + league_week.WEEK + window + timedelta(minutes=1)),
            )] == [True, False, True, False, False, True]
        finally:
            database.close()


@pytest.mark.parametrize(("availability", "recorded"), [("verified", True), ("retiring", False)])
def test_recent_sighting_of_a_marked_response_is_not_recorded_unchanged(
    database_url: str, availability: str, recorded: bool
) -> None:
    with upload_database(database_url) as connection_info:
        database = CollectorDatabase(connection_info)
        player_id = _player(connection_info, now=_PLAYER_NOW)
        _archive_instance(connection_info)

        def poll(key: str, at: datetime) -> ResponseHandoff:
            return _handoff(
                occurrence_key=key, response_hash="a" * 64,
                player_id=player_id, completed_at=at,
            )

        try:
            database.record_response(poll("first", NOW))
            claim = claim_upload(database, owner="uploader", now=NOW)
            assert claim is not None
            complete_upload(
                database, claim, archive_reference="s3://evidence/marked",
                archive_instance_id="fixture-instance", now=NOW,
            )
            with psycopg.connect(connection_info) as connection:
                connection.execute(
                    "UPDATE archive_catalogue SET availability = %s, retiring_since = %s",
                    (availability, NOW if availability == "retiring" else None),
                )
            # Sighted 5 minutes ago, but a marked response must be saved again.
            again = database.record_unchanged_response(poll("again", NOW + timedelta(minutes=5)))
            assert again is recorded
            assert _sightings(connection_info)[0] == (2 if recorded else 1)
        finally:
            database.close()


def test_unsaved_sighting_keeps_a_saved_refresh_recoverable(database_url: str) -> None:
    with domain_database(database_url) as connection_info:
        database = CollectorDatabase(connection_info)
        first = _handoff(
            occurrence_key="first",
            response_hash="a" * 64,
            player_id=_player(connection_info, now=_PLAYER_NOW),
            content_fingerprint="f" * 64,
        )

        def poll(key: str, digest: str, minutes: int) -> ResponseHandoff:
            return replace(
                first,
                occurrence_key=key,
                response_hash=digest * 64,
                spool_key=f"sha256/{digest * 2}/{digest * 64}",
                response_completed_at=NOW + timedelta(minutes=minutes),
            )

        try:
            database.record_response(first)
            # A saved Refresh with the same used fields commits, then an
            # overlapping unsaved sighting commits before the Refresh's saved
            # record is removed, and the collector crashes.
            refresh = poll("refresh", "b", 1)
            database.record_response(refresh)
            assert database.record_unchanged_response(poll("unsaved", "c", 2))
            with psycopg.connect(connection_info) as connection:
                marker = connection.execute(
                    "SELECT last_applied_occurrence_key FROM collector_response_state"
                ).fetchone()
            assert marker == ("refresh",)
            database.record_recovered_response(refresh, serialized=True)
            assert _sightings(connection_info)[0] == 3
        finally:
            database.close()


def test_a_response_is_new_needs_its_own_proof_or_confirms_the_saved_one(
    database_url: str,
) -> None:
    new, own_proof, unchanged = (
        response_novelty.ResponseNovelty.NEW,
        response_novelty.ResponseNovelty.NEEDS_OWN_PROOF,
        response_novelty.ResponseNovelty.UNCHANGED,
    )
    with domain_database(database_url) as connection_info:
        database = CollectorDatabase(connection_info)
        first = _handoff(
            occurrence_key="first", response_hash="a" * 64,
            player_id=_player(connection_info, now=_PLAYER_NOW), content_fingerprint="f" * 64,
        )

        def poll(key: str, digest: str, minutes: int, fields: str = "f") -> ResponseHandoff:
            return replace(
                first, occurrence_key=key, response_hash=digest * 64,
                spool_key=f"sha256/{digest * 2}/{digest * 64}", content_fingerprint=fields * 64,
                response_completed_at=NOW + timedelta(minutes=minutes),
            )

        def novelty(handoff: ResponseHandoff, work_kind: str | None = None) -> object:
            with psycopg.connect(connection_info) as connection:
                saved = response_novelty.lock_saved_response(connection, handoff)
                return response_novelty.response_novelty(connection, handoff, saved, work_kind)

        def observations() -> int:
            with psycopg.connect(connection_info) as connection:
                return connection.execute("SELECT count(*) FROM collector_observations").fetchone()[0]

        try:
            assert novelty(first) is new
            assert database.record_response(first).changed and observations() == 1
            same = poll("same", "b", 1)
            assert novelty(same) is unchanged
            # Reset evidence stands on its own even when nothing changed.
            assert novelty(same, "reset_baseline") is own_proof
            assert novelty(same, "reset_settlement") is own_proof
            assert database.record_response(same).changed is False
            assert database.record_unchanged_response(poll("skipped", "c", 2))
            assert observations() == 1 and _sightings(connection_info)[0] == 3
            changed = poll("changed", "d", 3, fields="e")
            assert novelty(changed) is new
            assert database.record_response(changed).changed and observations() == 2
            # Once the saved observation is pruned, the same fields are new again.
            with psycopg.connect(connection_info) as connection:
                connection.execute("UPDATE collector_response_state SET last_observation_id = NULL")
            assert novelty(poll("after-prune", "e", 4, fields="e")) is new
            assert database.record_unchanged_response(poll("not-skipped", "e", 5, fields="e")) is False
        finally:
            database.close()



def test_a_body_confirmed_for_its_day_is_not_checked_again_until_a_later_day(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The uploads-and-archive check ran 100.8 million times in 13 days (Dec
    2026). Now it runs once a day per kept body: again once its upload gives it
    an archive reference, and again on the next day, whose deadline is midnight
    after 14 Sep 2020 plus 86 days (migration 0087). Every poll still counts."""
    with upload_database(database_url) as connection_info:
        database = CollectorDatabase(connection_info)
        player_id = _player(connection_info, now=_PLAYER_NOW)
        _archive_instance(connection_info)
        checked: list[datetime] = []
        check = CollectorDatabase._sighting

        def counted(connection: object, retained: object, at: datetime) -> object:
            checked.append(at)
            return check(connection, retained, at)

        monkeypatch.setattr(CollectorDatabase, "_sighting", staticmethod(counted))

        def poll(minutes: int, day: int = 0) -> bool:
            at = NOW + timedelta(days=day, minutes=minutes)
            return database.record_unchanged_response(_handoff(
                occurrence_key=f"poll-{day}-{minutes}", response_hash="a" * 64,
                player_id=player_id, completed_at=at,
            ))

        def last_seen() -> datetime:
            with psycopg.connect(connection_info) as connection:
                return connection.execute(
                    "SELECT last_seen_at FROM collector_response_state"
                ).fetchone()[0]

        try:
            database.record_response(_handoff(
                occurrence_key="first", response_hash="a" * 64,
                player_id=player_id, completed_at=NOW,
            ))
            assert poll(1) and poll(2)
            claim = claim_upload(database, owner="uploader", now=NOW)
            assert claim is not None
            complete_upload(
                database, claim, archive_reference="s3://evidence/kept",
                archive_instance_id="fixture-instance", now=NOW,
            )
            assert poll(5) and poll(10) and poll(15)
            assert checked == [NOW + timedelta(minutes=1), NOW + timedelta(minutes=5)]
            assert (_sightings(connection_info)[0], last_seen()) == (6, NOW + timedelta(minutes=15))

            assert poll(0, day=1) and poll(5, day=1)
            later = NOW + timedelta(days=1)
            assert checked[2:] == [later]
            polls, sighting, _observations = _sightings(connection_info)
            assert (polls, sighting, last_seen()) == (8, later, later + timedelta(minutes=5))
            with psycopg.connect(connection_info) as connection:
                deadline = connection.execute("SELECT retire_after FROM archive_catalogue").fetchone()
            assert deadline == (datetime(2020, 12, 10, tzinfo=UTC),)
        finally:
            database.close()
