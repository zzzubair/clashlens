"""From answers the collector saves side by side to the published board."""

from __future__ import annotations

import asyncio
import hashlib
import os
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
import reset_scenarios_postgres_support as scenarios
from collector_support import _collector
from domain_test_support import domain_database, store_observation
from reset_scenarios_postgres_support import (
    READ_AFTER,
    SEASON,
    Story,
    _ranked,
    _story,
    attacks,
    day,
    defenses,
)

from clashlens.archive import SpoolFirstReader
from clashlens.collector_db import CollectorDatabase, CollectorWork
from clashlens.collector_http import FetchedResponse
from clashlens.spool import Spool

PLAYERS = ("#2PP", "#8PP", "#9PP", "#2QQ")
BODY = 4 << 20


class _Game:
    """Answers each request with the body and time given for it."""

    def __init__(self) -> None:
        self.answers: dict[tuple[str, str], tuple[bytes, datetime]] = {}

    async def fetch_player(self, _pool: object, tag: str, endpoint: str) -> FetchedResponse:
        body, at = self.answers.pop((tag, endpoint))
        return FetchedResponse(endpoint, body, 200, at - timedelta(seconds=1), at, "regular-1",
                               {"content-type": "application/json"})


class _Collected:
    """Saves a story's answers with the real collector, for the real worker to
    read from the same spool."""

    def __init__(self, connection_info: str, root: Path) -> None:
        self.connection_info = connection_info
        self.database = CollectorDatabase(connection_info)
        self.spool = Spool(root, max_body_bytes=BODY)
        self.game = _Game()
        self.saved: set[tuple[str, str, datetime]] = set()

    def close(self) -> None:
        self.database.close()
        self.spool.close()

    def _player(self, tag: str) -> int:
        with psycopg.connect(self.connection_info) as connection:
            return connection.execute(
                "INSERT INTO players (normalized_tag, active, next_due_at) VALUES (%s, false, NULL)"
                " ON CONFLICT (normalized_tag) DO UPDATE SET normalized_tag = EXCLUDED.normalized_tag"
                " RETURNING id", (tag,)).fetchone()[0]

    def save(self, answers: list[tuple[str, str, bytes, datetime]],
             stuck: threading.Event, moves: threading.Event) -> None:
        """Save the first answer until it is ``stuck``, then every other at
        once. The disk ``moves`` again once all other players' are saved."""
        players = {tag: self._player(tag) for tag, *_rest in answers}

        async def collect() -> None:
            collector = _collector(self.spool, self.database, self.game)  # type: ignore[arg-type]
            tasks = {}
            for tag, endpoint, body, at in answers:
                self.game.answers[tag, endpoint] = body, at
                tasks[tag, endpoint] = asyncio.create_task(collector.collect_player(
                    CollectorWork(players[tag], tag, datetime.now(UTC)),
                    lane="ordinary", endpoints=(endpoint,)))
                if len(tasks) == 1:
                    assert await asyncio.to_thread(stuck.wait, 20)
            others = [task for (tag, _), task in tasks.items() if tag != answers[0][0]]
            _done, waiting = await asyncio.wait(others, timeout=20)
            finished = tasks[answers[0][:2]].done()
            moves.set()
            await asyncio.gather(*tasks.values())
            assert not waiting, "a stuck save held up other players' saves"
            assert not finished
            assert [await task for task in tasks.values()] == [["recorded"]] * len(tasks)

        asyncio.run(collect())
        self.saved.update((tag, endpoint, at) for tag, endpoint, _body, at in answers)

    def store(self, connection_info: str, archive_server: object, *, endpoint: str, body: bytes,
              observed_at: datetime, normalized_tag: str, **more: object) -> tuple[int, int]:
        """``store_observation`` for a story: the collector's own observation
        and job for every answer given to it, the fixture's for any other."""
        with psycopg.connect(self.connection_info) as connection:
            saved = connection.execute(
                "SELECT observation.id, job.id FROM collector_observations AS observation"
                " JOIN python_processing_jobs AS job ON job.observation_id = observation.id"
                " WHERE observation.normalized_tag = %s AND observation.endpoint = %s"
                " AND response_completed_at = %s AND observation.response_hash = %s",
                (normalized_tag, endpoint, observed_at, hashlib.sha256(body).hexdigest()),
            ).fetchone()
        if (normalized_tag, endpoint, observed_at) in self.saved:
            assert saved is not None, f"the collector's {endpoint} of {normalized_tag} is missing"
            return saved
        return store_observation(
            connection_info, archive_server, endpoint=endpoint, body=body,
            observed_at=observed_at, normalized_tag=normalized_tag, **more)


def test_a_stuck_save_holds_up_no_other_player_and_every_day_reaches_the_board(
    database_url: str, archive_server, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """At the Reset ending Day 9 the disk stops on one player's first answer.
    Everyone else's answers are saved meanwhile, and once it moves again all
    four finished days are on the board with the right trophies."""
    start, end = day(9), day(10)
    gains = dict(zip(PLAYERS, (40, 32, 24, 16), strict=True))
    with domain_database(database_url) as connection_info:
        collected = _Collected(connection_info, tmp_path / "spool")
        monkeypatch.setattr(scenarios, "store_observation", collected.store)
        worker = Story._worker

        def worker_reading_the_spool(self: Story):
            database, processor = worker(self)
            processor.archive = SpoolFirstReader(
                processor.archive, spool_root=str(tmp_path / "spool"), max_body_bytes=BODY)
            return database, processor

        monkeypatch.setattr(Story, "_worker", worker_reading_the_spool)
        story = _story(connection_info, archive_server, monkeypatch, *PLAYERS)
        for tag, player in story.players.items():
            player.battles = attacks(start + timedelta(hours=8), *[gains[tag]] * 8) + defenses(
                start, *[16] * 8)
        story.reset(day(8), dict.fromkeys(PLAYERS, (5300, SEASON)))
        story.reset(start, dict.fromkeys(PLAYERS, (5300, SEASON)))
        ends = {tag: 5300 + 8 * (gain - 16) for tag, gain in gains.items()}
        at = end + READ_AFTER

        stuck, moves = threading.Event(), threading.Event()
        first = hashlib.sha256(story.players[PLAYERS[0]].profile(ends[PLAYERS[0]], SEASON)).hexdigest()
        link = os.link

        def link_when_the_disk_moves(source, target, **kwargs) -> None:
            if target == first:
                stuck.set()
                moves.wait()
            link(source, target, **kwargs)

        monkeypatch.setattr(os, "link", link_when_the_disk_moves)
        collected.save([
            answer for tag, player in story.players.items() for answer in (
                (tag, "profile", player.profile(ends[tag], SEASON), at),
                (tag, "battle_log", player.log(at), at))
        ], stuck, moves)
        assert collected.saved == {(tag, endpoint, at) for tag in PLAYERS
                                   for endpoint in ("profile", "battle_log")}
        story.reset(end, {tag: (total, SEASON) for tag, total in ends.items()})

        board = _ranked(story.served_board(end))
        days = {tag: story.saved_day(tag, start) for tag in PLAYERS}
        unfinished = story.unfinished_jobs()
        collected.close()

    assert unfinished == []
    assert board == ends
    assert {saved["state"] for saved in days.values()} == {"Complete"}
    assert {tag: saved["end"] for tag, saved in days.items()} == ends
