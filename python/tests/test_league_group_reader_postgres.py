"""The Legend II and III group reader, end to end: a game service answers on
the group key, and the reader inside the collector saves what it read through
the collector's own database role and spool, as part 6 of the Legend II and
III plan asks, while Legend I collection goes on untouched.

The answers are the development fake game service's (``development/
fixtures.py``), shaped like the game's: 100 members in standing order and the
asking member's own attacks and defenses. The week is the one from Monday
12 October 2026. One test replays the game's own answers, captured once with
made-up tags and names (``testdata/league_group_answers_v1.json``).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import runpy
import threading
import time
from collections import Counter, defaultdict
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import parse_qs, unquote, urlsplit

import psycopg
import pytest
from domain_test_support import domain_database, shared_json
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from clashlens import (
    day_recalculation,
    league_group_api,
    league_group_reader,
    league_group_store,
)
from clashlens.archive import immutable_reference
from clashlens.collector import _CLEANUP_BATCH_SIZE, Collector
from clashlens.collector_db import CollectorDatabase
from clashlens.collector_http import (
    GROUP_CONNECTIONS,
    ApiKey,
    KeyPool,
    OfficialApiClient,
)
from clashlens.collector_uploads import claim_upload, complete_upload
from clashlens.league_history_refresh import schedule_refresh
from clashlens.spool import Spool, SpoolError
from clashlens.spool_health import SpoolState

FIXTURES = runpy.run_path(str(Path(__file__).parents[2] / "development" / "fixtures.py"))
PROFILE = (Path(__file__).parents[1] / "testdata" / "legend_i_profile_v1.json").read_bytes()
WEEK = datetime(2026, 10, 12, 5, tzinfo=UTC)
WEDNESDAY = WEEK + timedelta(days=2, hours=5)
LEGEND_II = 105000035
LEGEND_III = 105000034
MAX_BODY = 1 << 20
GROUP_TABLES = (
    "league_groups", "league_group_reads", "league_group_standings",
    "league_group_finals", "league_group_battles",
)
ARCHIVE_TABLES = ("collector_response_uploads", "archive_catalogue")


class _Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


class _Game(BaseHTTPRequestHandler):
    """The game: each group's answer at the clock's time, as the fake game
    service gives it; ``failing`` groups answer 503, ``dropping`` ones close
    the connection once asked without answering, and ``fixed`` ones give the
    same bytes whoever asks. Profiles answer for Legend I. ``keys`` lists the key
    each request carried, by what it asked for, and ``paths`` each group
    request's path and query as sent."""

    protocol_version = "HTTP/1.1"
    clock: ClassVar[_Clock]
    failing: ClassVar[set[str]] = set()
    dropping: ClassVar[set[str]] = set()
    fixed: ClassVar[dict[str, bytes]] = {}
    asked: ClassVar[list[tuple[str, str, float]]] = []
    paths: ClassVar[list[str]] = []
    sent: ClassVar[dict[tuple[str, str], bytes]] = {}
    open_requests: ClassVar[list[int]] = [0, 0]
    keys: ClassVar[list[tuple[str, str]]] = []
    lock: ClassVar[threading.Lock] = threading.Lock()

    def log_message(self, _format: str, *_args: object) -> None:
        return

    def do_GET(self) -> None:
        parts = urlsplit(self.path)
        path = unquote(parts.path)
        with _Game.lock:
            _Game.keys.append((path.split("/")[2], self.headers["Authorization"]))
        if path.startswith("/v1/players/"):
            self._send(200, PROFILE)
            return
        group, _, week = path.removeprefix("/v1/leaguegroup/").partition("/")
        member = parse_qs(parts.query)["playerTag"][0]
        game = type(self)
        with game.lock:
            game.asked.append((group, member, time.monotonic()))
            game.paths.append(self.path)
            game.open_requests[0] += 1
            game.open_requests[1] = max(game.open_requests)
        try:
            time.sleep(0.05)
            if group in game.dropping:
                self.close_connection = True
                return
            if group in game.failing:
                self._send(503, b'{"reason":"inMaintenance"}')
                return
            body = game.fixed.get(group) or json.dumps(
                FIXTURES["league_group_payload"](
                    FIXTURES["group_member_tags"](group),
                    datetime.fromtimestamp(int(week), UTC), member, game.clock(),
                )
            ).encode()
            game.sent[(group, member)] = body
            self._send(200, body)
        finally:
            with game.lock:
                game.open_requests[0] -= 1

    def _send(self, status: int, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@contextmanager
def _game(clock: _Clock) -> Iterator[str]:
    _Game.clock = clock
    _Game.failing, _Game.fixed, _Game.asked, _Game.sent, _Game.keys = set(), {}, [], {}, []
    _Game.paths, _Game.dropping = [], set()
    _Game.open_requests = [0, 0]
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Game)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


@contextmanager
def _setup(
    database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock: _Clock,
    spool_objects: int = 1_000_000, swept: bool = True,
) -> Iterator[tuple[str, Collector]]:
    """A collector with the group key set as production sets it, connected as
    the collector's database role, that has swept the latest Reset, as a
    running one has, unless ``swept`` is False."""
    monkeypatch.setenv(league_group_api.KEY_SETTING, "normal-6=group-secret")
    monkeypatch.setattr(league_group_reader, "IDLE_SECONDS", 0.05)
    monkeypatch.setattr(league_group_reader, "QUIET_SECONDS", 0.05)
    with domain_database(database_url) as connection_info, _game(clock) as origin:
        with psycopg.connect(connection_info) as connection:
            connection.execute(
                """
                INSERT INTO archive_instances (
                    instance_id, endpoint, region, bucket, marker_key, marker_hash,
                    marker_payload_version
                ) VALUES ('fixture-instance', 'archive.test:443', 'us-east-1', 'evidence',
                          'clashlens/archive-instance.json', repeat('f', 64), 'v1')
                """
            )
            connection.execute(
                "INSERT INTO players (normalized_tag, active, next_due_at) VALUES ('#2PP', true, %s)",
                (WEDNESDAY,),
            )
            if swept:
                latest = clock.now.replace(hour=5, minute=0, second=0, microsecond=0)
                connection.execute(
                    "INSERT INTO collector_reset_sweeps (boundary_at) VALUES (%s)",
                    (latest - timedelta(days=1 if clock.now < latest else 0),),
                )
        options = conninfo_to_dict(connection_info)["options"]
        database = CollectorDatabase(
            make_conninfo(connection_info, options=f"{options} -c role=clashlens_collector")
        )

        def keys(label: str) -> KeyPool:
            return KeyPool(
                [ApiKey(label, f"{label}-secret")], starts_per_second=25, concurrency_per_key=6
            )

        collector = Collector(
            database=database,
            spool=Spool(tmp_path / "spool", max_body_bytes=MAX_BODY, max_objects=spool_objects),
            archive=None,
            client=OfficialApiClient(origin, allow_insecure_test_origin=True, max_body_bytes=MAX_BODY),
            regular_keys=keys("regular-1"),
            interactive_keys=keys("interactive-1"),
            archive_instance_id="fixture-instance",
            collector_version="group-reader-test",
            max_body_bytes=MAX_BODY,
        )
        league_group_api.attach(collector, clock)
        try:
            yield connection_info, collector
        finally:
            database.close()


def _groups(connection_info: str, week: datetime, *numbers: int) -> dict[str, int]:
    """Groups the finder found, each by its sixth member, oldest first."""
    found: dict[str, int] = {}
    with psycopg.connect(connection_info) as connection:
        for order, number in enumerate(numbers):
            tag = FIXTURES["group_tag_for"](number)
            found[tag] = connection.execute(
                """
                INSERT INTO league_groups (week_start, league_tier_id, group_tag, found_tag, found_at)
                VALUES (%s, %s, %s, %s, %s) RETURNING id
                """,
                (week, LEGEND_II, tag, FIXTURES["group_member_tags"](tag)[5],
                 week + timedelta(hours=12, seconds=order)),
            ).fetchone()[0]
    return found


@asynccontextmanager
async def _reading(collector: Collector, clock: _Clock) -> AsyncIterator[None]:
    """The reader running inside the collector until the block ends."""
    stop = asyncio.Event()
    collector.stopping = stop
    task = asyncio.create_task(league_group_reader.run(collector, stop, clock))
    try:
        yield
    finally:
        stop.set()
        await task


def _held_saving(monkeypatch: pytest.MonkeyPatch) -> threading.Event:
    """Holds every answer's save, up to 30 seconds, until the event is set."""
    saving = threading.Event()
    keep_answers = league_group_store.keep_answers

    def held(*args: Any) -> list[str]:
        assert saving.wait(30)
        return keep_answers(*args)

    monkeypatch.setattr(league_group_store, "keep_answers", held)
    return saving


async def _until(done: Callable[[], bool], seconds: float = 30) -> None:
    deadline = time.monotonic() + seconds
    while not await asyncio.to_thread(done):
        assert time.monotonic() < deadline, "the reader did not get there in time"
        await asyncio.sleep(0.05)


async def _read_for(collector: Collector, clock: _Clock, seconds: float) -> None:
    async with _reading(collector, clock):
        await asyncio.sleep(seconds)


def _rows(connection_info: str, query: str, *values: Any) -> list[tuple[Any, ...]]:
    with psycopg.connect(connection_info) as connection:
        return connection.execute(query, values).fetchall()


def _count(connection_info: str, table: str) -> int:
    return _rows(connection_info, f"SELECT count(*) FROM {table}")[0][0]


def _everything_else(connection_info: str) -> dict[str, str]:
    """Each table outside the group and archive tables, as one digest."""
    with psycopg.connect(connection_info) as connection:
        tables = [
            row[0] for row in connection.execute(
                """
                SELECT c.relname FROM pg_class AS c
                WHERE c.relkind IN ('r', 'p') AND c.relnamespace = current_schema()::regnamespace
                  AND NOT c.relname = ANY(%s)
                ORDER BY c.relname
                """,
                ([*GROUP_TABLES, *ARCHIVE_TABLES],),
            )
        ]
        return {
            table: connection.execute(
                f'SELECT md5(coalesce(string_agg(t::text, \',\' ORDER BY t::text), \'\')) FROM "{table}" AS t'
            ).fetchone()[0]
            for table in tables
        }


def _slow_disk(monkeypatch: pytest.MonkeyPatch, seconds: float) -> list[int]:
    """Makes each file flush take ``seconds`` longer; counts those running
    now and the most at once."""
    flush, lock, running = os.fsync, threading.Lock(), [0, 0]

    def slow_flush(descriptor: int) -> None:
        with lock:
            running[0] += 1
            running[1] = max(running)
        try:
            flush(descriptor)
            time.sleep(seconds)
        finally:
            with lock:
                running[0] -= 1

    monkeypatch.setattr(os, "fsync", slow_flush)
    return running


def _reported(capsys: pytest.CaptureFixture[str]) -> dict[str, Any]:
    """The reader's report lines printed since the last call, as one: each
    count summed, each kept answer's hash by its failure."""
    counts: Counter[str] = Counter()
    kept: dict[str, str] = {}
    for line in capsys.readouterr().out.splitlines():
        report = json.loads(line) if line.startswith("{") else {}
        if report.get("event") == "league_group_reader":
            kept |= report.pop("kept", {})
            counts.update({k: v for k, v in report.items() if isinstance(v, int)})
    return defaultdict(int, {**counts, "kept": kept})


def _archived_answers(connection_info: str, spool: Spool, count: int) -> int:
    """Answers archived and processed a day ago, whose spool copies cleanup
    may delete."""
    answers = {hashlib.sha256(body).hexdigest(): body
               for body in (b"an archived answer, %d" % n for n in range(count))}
    for digest, body in answers.items():
        with spool.reserve(len(body)) as reservation:
            spool.publish(body, digest, reservation)
    with psycopg.connect(connection_info) as connection:
        rows = (list(answers), [len(body) for body in answers.values()])
        connection.execute(
            """
            INSERT INTO archive_catalogue (
                response_hash, archive_reference, byte_size, archive_instance_id
            ) SELECT h, 's3://evidence/' || h, b, 'fixture-instance'
            FROM unnest(%s::text[], %s::bigint[]) AS a(h, b)
            """,
            rows,
        )
        connection.execute(
            """
            INSERT INTO collector_response_uploads (
                response_hash, spool_key, byte_size, state, archive_reference,
                archive_instance_id, completed_at, latest_sighting_at
            ) SELECT h, 'sha256/' || left(h, 2) || '/' || h, b, 'complete',
                     's3://evidence/' || h, 'fixture-instance',
                     now() - interval '1 day', now() - interval '1 day'
            FROM unnest(%s::text[], %s::bigint[]) AS a(h, b)
            """,
            rows,
        )
    return count


def _answer(body: bytes) -> list[tuple[Any, ...]]:
    """Each member as a Standings change saves them, worked out from the
    answer: tag, trophies, place in the listed order, wins and losses, tied."""
    members = json.loads(body)["members"]
    trophies = [member["leagueTrophies"] for member in members]
    return [
        (member["playerTag"], member["leagueTrophies"], place,
         member["attackWinCount"], member["attackLoseCount"],
         member["defenseWinCount"], member["defenseLoseCount"],
         trophies.count(member["leagueTrophies"]) > 1)
        for place, member in enumerate(members, start=1)
    ]


def _standings(connection_info: str, read_id: int) -> list[tuple[Any, ...]]:
    return _rows(
        connection_info,
        """
        SELECT player_tag, trophies, place, attack_wins, attack_losses, defense_wins,
               defense_losses, tied
        FROM league_group_standings WHERE read_id = %s ORDER BY place
        """,
        read_id,
    )


def _reads(connection_info: str, group_id: int) -> list[tuple[Any, ...]]:
    return _rows(
        connection_info,
        """
        SELECT id, read_at, asked_tag, response_hash, archive_reference
        FROM league_group_reads WHERE group_id = %s ORDER BY read_at, id
        """,
        group_id,
    )


def test_reader_saves_each_group_every_half_hour_asking_with_the_next_member(
    database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every known group is read every 30 minutes with the next member by tag,
    groups never read go first, each read saves the members whose numbers
    changed and the asking member's battles, its bytes go to the spool and the
    uploader, and each read points at its archived copy once that is verified.
    Nothing outside the group and archive tables changes. The reader has one
    group connection here, so its requests reach the game one at a time in
    the order it starts them."""
    clock = _Clock(WEDNESDAY)
    monkeypatch.setattr(league_group_api, "GROUP_CONNECTIONS", 1)
    with _setup(database_url, tmp_path, monkeypatch, clock) as (connection_info, collector):
        groups = _groups(connection_info, WEEK, 101, 102, 103)
        untouched = _everything_else(connection_info)
        outage = collector.client.provider_outage

        def reads(count: int) -> Callable[[], bool]:
            return lambda: _count(connection_info, "league_group_reads") == count

        quiet_seen: list[bool] = []
        quiet = league_group_reader.quiet

        async def watched_quiet(*args: Any) -> bool:
            """Each answer of the reader's quiet check: once one says quiet,
            no pass begun before the pause is still running."""
            quiet_seen.append(await quiet(*args))
            return quiet_seen[-1]

        monkeypatch.setattr(league_group_reader, "quiet", watched_quiet)

        def asked_after(tag: str, member: str) -> str:
            members = sorted(FIXTURES["group_member_tags"](tag))
            return members[(members.index(member) + 1) % len(members)]

        def check_changes(tag: str, group_id: int, earlier_member: str) -> str:
            """The group's newest read asked the member after ``earlier_member``
            and saved exactly the members whose numbers moved since then."""
            read_id, read_at, asked, _, _ = _reads(connection_info, group_id)[-1]
            assert (read_at, asked) == (clock.now, asked_after(tag, earlier_member))
            earlier = {row[0]: row for row in _answer(_Game.sent[(tag, earlier_member)])}
            changed = [row for row in _answer(_Game.sent[(tag, asked)]) if earlier[row[0]] != row]
            assert 0 < len(changed) < 100
            assert _standings(connection_info, read_id) == changed
            return asked

        async def scenario() -> None:
            async with _reading(collector, clock):
                await _until(reads(3))
                for tag, group_id in groups.items():
                    members = FIXTURES["group_member_tags"](tag)
                    ((read_id, read_at, asked, response_hash, archived),) = _reads(connection_info, group_id)
                    body = _Game.sent[(tag, members[5])]
                    assert (read_at, asked, archived) == (WEDNESDAY, members[5], None)
                    assert response_hash == hashlib.sha256(body).hexdigest()
                    spooled = tmp_path / "spool" / "sha256" / response_hash[:2] / response_hash
                    assert spooled.read_bytes() == body
                    assert _standings(connection_info, read_id) == _answer(body)
                    logs = json.loads(body)
                    assert _rows(
                        connection_info,
                        """
                        SELECT attack, player_tag, opponent_tag, stars, destruction, trophies,
                               to_char(battle_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"')
                        FROM league_group_battles WHERE read_id = %s ORDER BY attack DESC
                        """,
                        read_id,
                    ) == [
                        (attack, members[5], entry["opponentPlayerTag"], entry["stars"],
                         entry["destructionPercentage"], entry["trophies"], entry["creationTime"])
                        for attack, key in ((True, "attackLogs"), (False, "defenseLogs"))
                        for entry in logs[key]
                    ]

                for _failure in range(outage.threshold):
                    outage.record(failed=True, probe=False)
                quiet_before = len(quiet_seen)
                await _until(lambda: True in quiet_seen[quiet_before:])
                new = _groups(connection_info, WEEK, 104)
                clock.now = WEDNESDAY + timedelta(minutes=31)
                asked_before = len(_Game.asked)
                outage.record(failed=False, probe=False)
                await _until(reads(7))
                assert _Game.asked[asked_before][0] == next(iter(new))
                second = {
                    tag: check_changes(tag, group_id, FIXTURES["group_member_tags"](tag)[5])
                    for tag, group_id in groups.items()
                }

            clock.now = WEDNESDAY + timedelta(minutes=62)
            async with _reading(collector, clock):
                await _until(reads(11))
            for tag, group_id in groups.items():
                check_changes(tag, group_id, second[tag])

            while (claim := claim_upload(collector.database, owner="uploader")) is not None:
                complete_upload(
                    collector.database, claim,
                    archive_reference=immutable_reference("evidence", claim.response_hash),
                    archive_instance_id="fixture-instance",
                )
            async with _reading(collector, clock):
                await _until(lambda: not _rows(
                    connection_info, "SELECT FROM league_group_reads WHERE archive_reference IS NULL"
                ))

        asyncio.run(scenario())
        assert _rows(
            connection_info,
            """
            SELECT count(*), count(*) FILTER (WHERE r.archive_reference = u.archive_reference)
            FROM league_group_reads AS r JOIN collector_response_uploads AS u USING (response_hash)
            """,
        ) == [(11, 11)]
        assert _everything_else(connection_info) == untouched


def test_an_answer_seen_before_adds_no_copy_unless_its_copy_is_retiring(
    database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A group whose members never play answers the same bytes, whoever asks,
    with no battles: a repeat on a later day adds a read and moves the
    archived copy's deadline, with no new upload, file or standings; once the
    copy is being retired, a repeat uploads the bytes again, so a read never
    relies on a copy about to go."""
    clock = _Clock(WEDNESDAY)
    with _setup(database_url, tmp_path, monkeypatch, clock) as (connection_info, collector):
        (tag, group_id), = _groups(connection_info, WEEK, 201).items()
        members = FIXTURES["group_member_tags"](tag)
        _Game.fixed[tag] = json.dumps({
            **FIXTURES["league_group_payload"](members, WEEK, members[5], WEDNESDAY),
            "attackLogs": [], "defenseLogs": [],
        }).encode()
        response_hash = hashlib.sha256(_Game.fixed[tag]).hexdigest()

        def reads(count: int) -> Callable[[], bool]:
            return lambda: _count(connection_info, "league_group_reads") == count

        def upload() -> tuple[Any, ...]:
            return _rows(
                connection_info,
                """
                SELECT u.state, u.latest_sighting_at, c.retire_after
                FROM collector_response_uploads AS u
                LEFT JOIN archive_catalogue AS c USING (response_hash, archive_reference)
                """,
            )[0]

        async def scenario() -> None:
            async with _reading(collector, clock):
                await _until(reads(1))
            claim = claim_upload(collector.database, owner="uploader")
            assert claim is not None
            complete_upload(
                collector.database, claim,
                archive_reference=immutable_reference("evidence", response_hash),
                archive_instance_id="fixture-instance",
            )
            (tmp_path / "spool" / "sha256" / response_hash[:2] / response_hash).unlink()

            clock.now = WEDNESDAY + timedelta(days=1)
            async with _reading(collector, clock):
                await _until(reads(2))
            assert upload() == ("complete", clock.now, datetime(2027, 1, 10, tzinfo=UTC))
            assert not (tmp_path / "spool" / "sha256" / response_hash[:2] / response_hash).exists()

            with psycopg.connect(connection_info) as connection:
                connection.execute(
                    "UPDATE archive_catalogue SET availability = 'retiring', retiring_since = %s",
                    (clock.now,),
                )
            clock.now = WEDNESDAY + timedelta(days=1, minutes=31)
            async with _reading(collector, clock):
                await _until(reads(3))
            assert upload()[0] == "pending"
            assert (tmp_path / "spool" / "sha256" / response_hash[:2] / response_hash).read_bytes() == _Game.fixed[tag]

        asyncio.run(scenario())
        assert [read[3] for read in _reads(connection_info, group_id)] == [response_hash] * 3
        assert _count(connection_info, "collector_response_uploads") == 1
        assert _count(connection_info, "league_group_standings") == 100
        assert _count(connection_info, "league_group_battles") == 0


def test_a_finished_week_gets_its_final_table_once(
    database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After a week ends, each of its groups is read once more for its final
    table, up to three weeks on, as long as the game still answers for a
    finished group; one whose final read keeps failing is asked five times,
    then left until the collector restarts. Older groups are left alone."""
    monkeypatch.setattr(league_group_reader, "RETRY_SECONDS", 0.05)
    clock = _Clock(WEEK + timedelta(days=8, hours=5))
    with _setup(database_url, tmp_path, monkeypatch, clock) as (connection_info, collector):
        (tag, group_id), = _groups(connection_info, WEEK, 301).items()
        (oldest, _), = _groups(connection_info, WEEK - timedelta(days=14), 302).items()
        (failing, _), = _groups(connection_info, WEEK - timedelta(days=7), 303).items()
        _groups(connection_info, WEEK - timedelta(days=21), 304)
        _Game.failing.add(failing)

        async def scenario() -> None:
            async with _reading(collector, clock):
                await _until(lambda: _count(connection_info, "league_group_finals") == 200)
                await asyncio.sleep(1)

        asyncio.run(scenario())
        asked = [group for group, _, _ in _Game.asked]
        assert sorted(asked) == sorted([tag, oldest, *[failing] * 5])
        assert [(group, member) for group, member, _ in _Game.asked if group == tag] == [
            (tag, FIXTURES["group_member_tags"](tag)[5])
        ]
        body = _Game.sent[(tag, FIXTURES["group_member_tags"](tag)[5])]
        listed = json.loads(body)["members"]
        assert _rows(
            connection_info,
            """
            SELECT player_tag, trophies, place, attack_wins, attack_losses, defense_wins,
                   defense_losses, tied, player_name, clan_tag, clan_name
            FROM league_group_finals WHERE group_id = %s ORDER BY place
            """,
            group_id,
        ) == [
            (*row, member["playerName"], member.get("clanTag"), member.get("clanName"))
            for row, member in zip(_answer(body), listed, strict=True)
        ]


REAL_ANSWERS = {
    answer["name"]: answer
    for answer in shared_json(
        Path(__file__).parents[1] / "testdata" / "league_group_answers_v1.json"
    )["answers"]
}


def _real(name: str) -> tuple[str, datetime, str, bytes, datetime]:
    """One of the game's own answers: its group, week, asking player, bytes
    and when it was captured."""
    answer = REAL_ANSWERS[name]
    parts = urlsplit(answer["path"])
    group, _, week = unquote(parts.path).removeprefix("/v1/leaguegroup/").partition("/")
    return (
        group, datetime.fromtimestamp(int(week), UTC), parse_qs(parts.query)["playerTag"][0],
        json.dumps(answer["body"]).encode(),
        datetime.strptime(answer["at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC),
    )


def _battle_time(text: str) -> datetime:
    """A battle time as the game writes it in a group answer, to the second
    or to the millisecond."""
    return datetime.strptime(
        text, "%Y-%m-%dT%H:%M:%S.%fZ" if "." in text else "%Y-%m-%dT%H:%M:%SZ"
    ).replace(tzinfo=UTC)


def test_the_games_own_answers_save_standings_battles_and_a_final_table(
    database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The game's own answers (``testdata/league_group_answers_v1.json``),
    each given when the reader asks the member it was captured for: a Legend
    II group read three times, each time with the next member, its finished
    week once for its final table, and a Legend III group read twice, each
    request naming the captured request's group, week and member. Every
    read saves the members whose numbers changed since the group's last saved
    read and the asking member's battles at the times the game gave; the
    final table saves every member's place, trophies, name and clan."""
    legend_ii = [_real(f"group-legend-ii-{name}") for name in (
        "asked-by-own-member", "asked-by-second-member", "31-minutes-later-third-member",
    )]
    legend_iii = [_real(f"group-legend-iii-{name}") for name in (
        "asked-by-own-member", "31-minutes-later-second-member",
    )]
    final = _real("group-legend-ii-last-week")
    clock = _Clock(legend_ii[0][4])
    with _setup(database_url, tmp_path, monkeypatch, clock) as (connection_info, collector):
        group_ids: dict[str, int] = {}

        def found(answer: tuple[str, datetime, str, bytes, datetime], tier: int) -> None:
            group, week, asker, _, _ = answer
            with psycopg.connect(connection_info) as connection:
                group_ids[group] = connection.execute(
                    """
                    INSERT INTO league_groups (week_start, league_tier_id, group_tag, found_tag, found_at)
                    VALUES (%s, %s, %s, %s, %s) RETURNING id
                    """,
                    (week, tier, group, asker, week + timedelta(hours=12)),
                ).fetchone()[0]

        found(legend_ii[0], LEGEND_II)
        found(final, LEGEND_II)
        passes = [
            ["group-legend-ii-asked-by-own-member", "group-legend-ii-last-week"],
            ["group-legend-ii-asked-by-second-member", "group-legend-iii-asked-by-own-member"],
            ["group-legend-ii-31-minutes-later-third-member",
             "group-legend-iii-31-minutes-later-second-member"],
        ]

        async def scenario() -> None:
            for number, names in enumerate(passes):
                answers = [_real(name) for name in names]
                if number:
                    clock.now = max(clock.now + timedelta(minutes=30), *(a[4] for a in answers))
                if number == 1:
                    found(legend_iii[0], LEGEND_III)
                for group, _, _, body, _ in answers:
                    _Game.fixed[group] = body
                before = len(_Game.paths)
                async with _reading(collector, clock):
                    await _until(lambda reads=2 * number + 2: _count(
                        connection_info, "league_group_reads") == reads)
                assert sorted(_Game.paths[before:]) == sorted(
                    REAL_ANSWERS[name]["path"] for name in names
                )

        asyncio.run(scenario())
        read_ids = {
            (group, asker): read_id for read_id, group, asker in _rows(
                connection_info,
                """
                SELECT r.id, g.group_tag, r.asked_tag
                FROM league_group_reads AS r JOIN league_groups AS g ON g.id = r.group_id
                """,
            )
        }
        for answers in (legend_ii, legend_iii, [final]):
            saved: set[tuple[Any, ...]] = set()
            for group, _, asker, body, _ in answers:
                read_id = read_ids[(group, asker)]
                assert _standings(connection_info, read_id) == [
                    row for row in _answer(body) if row not in saved
                ]
                saved = set(_answer(body))
                logs = json.loads(body)
                assert sorted(_rows(
                    connection_info,
                    """
                    SELECT attack, player_tag, opponent_tag, stars, destruction, trophies, battle_at
                    FROM league_group_battles WHERE read_id = %s
                    """,
                    read_id,
                )) == sorted(
                    (attack, asker, entry["opponentPlayerTag"], entry["stars"],
                     entry["destructionPercentage"], entry["trophies"],
                     _battle_time(entry["creationTime"]))
                    for attack, key in ((True, "attackLogs"), (False, "defenseLogs"))
                    for entry in logs[key]
                )
        group, _, _, body, _ = final
        assert _rows(
            connection_info,
            """
            SELECT player_tag, trophies, place, attack_wins, attack_losses, defense_wins,
                   defense_losses, tied, player_name, clan_tag, clan_name
            FROM league_group_finals WHERE group_id = %s ORDER BY place
            """,
            group_ids[group],
        ) == [
            (*row, member["playerName"], member.get("clanTag"), member.get("clanName"))
            for row, member in zip(_answer(body), json.loads(body)["members"], strict=True)
        ]
        assert _count(connection_info, "league_group_finals") == 100


def test_a_final_read_no_key_started_costs_no_try(
    database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A request no key started asked the game nothing: however many a
    finished week's group has, it keeps its five tries and its member, and
    its final table is read once the key works again, asking the member after
    the one its week's read asked."""
    monkeypatch.setattr(league_group_reader, "RETRY_SECONDS", 0.05)
    clock = _Clock(WEDNESDAY)
    with _setup(database_url, tmp_path, monkeypatch, clock) as (connection_info, collector):
        (tag, _group_id), = _groups(connection_info, WEEK, 305).items()
        found = FIXTURES["group_member_tags"](tag)[5]
        members = sorted(FIXTURES["group_member_tags"](tag))
        working = collector.group_keys
        refused = KeyPool(
            [ApiKey("normal-6", "group-secret")], starts_per_second=10, concurrency_per_key=4
        )
        refused.quarantine("normal-6")
        held_back: list[object] = []
        refused_run = refused.run

        async def counted(request: Any) -> Any:
            held_back.append(request)
            return await refused_run(request)

        refused.run = counted

        async def scenario() -> None:
            async with _reading(collector, clock):
                await _until(lambda: _count(connection_info, "league_group_reads") == 1)
            clock.now = WEEK + timedelta(days=8, hours=5)
            collector.group_keys = refused
            async with _reading(collector, clock):
                await _until(lambda: len(held_back) >= league_group_reader.FINAL_TRIES)
                collector.group_keys = working
                await _until(
                    lambda: _count(connection_info, "league_group_finals") == 100, seconds=10
                )

        asyncio.run(scenario())
        assert [(group, member) for group, member, _ in _Game.asked] == [
            (tag, found), (tag, members[(members.index(found) + 1) % len(members)])
        ]


SEASON_END = datetime(2026, 11, 30, 5, tzinfo=UTC)


def _published_board(connection: psycopg.Connection[Any], reset: datetime) -> None:
    """A Daily board published for ``reset``, in its first generation."""
    connection.execute(
        """
        WITH board AS (
            INSERT INTO leaderboard_snapshots (
                snapshot_kind, boundary_at, version, ordering_rule_version,
                freshness_rule_version, state, measured_coverage, stale_entry_count
            ) VALUES ('frozen', %s, 1, 'ordering-v1', 'freshness-v1', 'published', 1.0, 0)
            RETURNING id, boundary_at
        )
        INSERT INTO boundary_publication_generations (
            boundary_at, generation, ordering_rule_version, freshness_rule_version,
            expected_population_count, expected_population_hash, target_at, snapshot_id,
            snapshot_state
        )
        SELECT boundary_at, 1, 'ordering-v1', 'freshness-v1', 1, repeat('c', 64),
               boundary_at, id, 'published'
        FROM board
        """,
        (reset,),
    )


@pytest.mark.parametrize(
    ("name", "at"),
    [
        ("daily", WEDNESDAY.replace(hour=4, minute=30)),
        ("daily", WEDNESDAY.replace(hour=7, minute=29)),
        ("monday_scan", WEEK + timedelta(days=7, hours=3)),
        ("monday_scan", WEEK + timedelta(days=7, hours=19, minutes=30)),
        ("season_end_board", SEASON_END + timedelta(hours=3)),
        ("season_end_unswept", SEASON_END + timedelta(hours=3)),
        ("legend_i_outage", WEDNESDAY),
        ("spool_full", WEDNESDAY),
    ],
)
def test_no_group_request_while_quiet(
    database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, at: datetime
) -> None:
    """Quiet: 04:30 to 07:30 UTC daily; on a Monday until the promotion list's
    re-check has asked everyone; on a Season's last Reset until its Daily
    board is final, published with none of its Reset's work left and no
    correction waiting for the next rebuild, from before a restarted
    collector begins its sweep and while that sweep, begun before midnight,
    is still being saved after it, or, if Legend I never swept that Reset,
    until it sweeps a later one; the last two however long that takes, past
    midnight, the next day's quiet hours and a restart; while Legend I's
    outage pause is on; and while the spool is closed to new answers, until
    the collector's own check finds room again. Once the reason is gone,
    reading starts."""
    clock = _Clock(at)
    spool_objects = 1 if name == "spool_full" else 1_000_000
    with _setup(
        database_url, tmp_path, monkeypatch, clock, spool_objects,
        swept=not name.startswith("season_end"),
    ) as (connection_info, collector):
        week = league_group_store.week_start(at)
        _groups(connection_info, week, 401)
        reset = at.replace(hour=5, minute=0) - timedelta(days=1 if at.hour < 5 else 0)
        with psycopg.connect(connection_info) as connection:
            connection.execute(
                """
                INSERT INTO promotion_candidates (normalized_tag, league_tier_id, trophies, checked_at)
                VALUES ('#8QQ', 105000035, 5300, %s)
                """,
                (reset - timedelta(days=6) if name == "monday_scan" else reset + timedelta(hours=2),),
            )
            if name == "season_end_board":
                schedule_refresh(connection, reset, due_at=reset + timedelta(minutes=20))
                (player_id,) = connection.execute("SELECT id FROM players").fetchone()
                day_recalculation.request(
                    connection, player_id, reset - timedelta(days=1), None,
                    key="reconcile:season-end-test", later_days=False,
                )
        if name == "legend_i_outage":
            for _failure in range(collector.client.provider_outage.threshold):
                collector.client.provider_outage.record(failed=True, probe=False)
        if name == "spool_full":
            filler = b"an answer the uploader has not archived yet"
            filler_hash = hashlib.sha256(filler).hexdigest()
            with collector.spool.reserve(len(filler)) as reservation:
                collector.spool.publish(filler, filler_hash, reservation)
            with pytest.raises(SpoolError) as refused:
                collector.spool.reserve(1)
            collector.spool_health.record_failure(refused.value)

        async def check_quiet() -> None:
            """Wait for a decision and a recheck with the same reader before stopping it."""
            pauses = asyncio.Semaphore(0)
            wait = league_group_reader.wait_or_stop

            async def pause(stop: asyncio.Event, seconds: float) -> None:
                pauses.release()
                await wait(stop, seconds)

            with monkeypatch.context() as patch:
                patch.setattr(league_group_reader, "wait_or_stop", pause)
                async with _reading(collector, clock), asyncio.timeout(30):
                    await pauses.acquire()
                    await pauses.acquire()
            assert _Game.asked == []

        async def still_quiet(later: datetime) -> None:
            """Quiet at ``later``, and after a restart there, which forgets
            what the collector remembered."""
            clock.now = later
            await check_quiet()
            collector.group_settled.clear()
            await check_quiet()

        next_day = reset + timedelta(days=1)

        async def scenario() -> None:
            await check_quiet()
            if name == "daily":
                clock.now = WEDNESDAY.replace(hour=7, minute=30)
            elif name == "monday_scan":
                await still_quiet(next_day.replace(hour=0, minute=30))
                await still_quiet(next_day.replace(hour=7, minute=30))
                with psycopg.connect(connection_info) as connection:
                    connection.execute("UPDATE promotion_candidates SET checked_at = %s", (clock.now,))
            elif name == "season_end_board":
                await still_quiet(clock.now)
                with psycopg.connect(connection_info) as sweep:
                    sweep.execute(
                        "INSERT INTO collector_reset_sweeps (boundary_at) VALUES (%s)", (reset,)
                    )
                    await still_quiet(next_day.replace(hour=0, minute=30))
                await check_quiet()
                with psycopg.connect(connection_info) as connection:
                    _published_board(connection, reset)
                await check_quiet()
                with psycopg.connect(connection_info) as connection:
                    connection.execute(
                        "UPDATE collector_work SET status = 'complete', completed_at = clock_timestamp()"
                    )
                await check_quiet()
                with psycopg.connect(connection_info) as connection:
                    connection.execute(
                        """
                        UPDATE python_processing_jobs SET status = 'complete',
                            outcome = 'processed', completed_at = clock_timestamp()
                        """
                    )
                    connection.execute(
                        """
                        INSERT INTO boundary_publication_corrections
                            (boundary_at, source_generation_id, affected_artifacts)
                        SELECT boundary_at, id, ARRAY['snapshot']
                        FROM boundary_publication_generations
                        """
                    )
                await check_quiet()
                await still_quiet(next_day.replace(hour=0, minute=30))
                await still_quiet(next_day.replace(hour=7, minute=30))
                with psycopg.connect(connection_info) as connection:
                    connection.execute(
                        """
                        UPDATE boundary_publication_corrections
                        SET state = 'finalized', finalized_at = clock_timestamp()
                        """
                    )
            elif name == "season_end_unswept":
                await still_quiet(next_day.replace(hour=7, minute=30))
                with psycopg.connect(connection_info) as connection:
                    connection.execute(
                        "INSERT INTO collector_reset_sweeps (boundary_at) VALUES (%s)", (next_day,)
                    )
            elif name == "spool_full":
                collector.spool.delete(filler_hash)
            else:
                collector.client.provider_outage.record(failed=False, probe=False)
            async with _reading(collector, clock):
                await _until(lambda: _count(connection_info, "league_group_reads") == 1)

        asyncio.run(scenario())
        assert len(_Game.asked) == 1


@pytest.mark.parametrize(
    ("reset", "artifacts", "state", "holds"),
    [
        (SEASON_END, ["snapshot"], "queued", True),
        (SEASON_END, ["army", "snapshot"], "active", True),
        (SEASON_END, [], "pending_inputs", True),
        (SEASON_END, ["snapshot"], "finalized", False),
        (SEASON_END, ["army"], "queued", False),
        (SEASON_END + timedelta(days=1), ["snapshot"], "queued", False),
    ],
)
def test_only_an_open_correction_to_a_season_end_board_holds_the_reader(
    database_url: str, reset: datetime, artifacts: list[str], state: str, holds: bool
) -> None:
    """The collector learns only whether a correction to the Daily board of
    a Reset that ends a Season is still open, the one thing its Season-end
    wait needs: a finished one, one to the army breakdown alone or one to any
    other Reset answers no, and the corrections themselves stay out of its
    reach. An empty list of affected artifacts rebuilds the board too."""
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info) as connection:
            _published_board(connection, reset)
            connection.execute(
                """
                INSERT INTO boundary_publication_corrections
                    (boundary_at, source_generation_id, affected_artifacts, state)
                SELECT boundary_at, id, %s, %s FROM boundary_publication_generations
                """,
                (artifacts, state),
            )
        options = conninfo_to_dict(connection_info)["options"]
        as_collector = make_conninfo(connection_info, options=f"{options} -c role=clashlens_collector")
        with psycopg.connect(as_collector) as collector:
            assert collector.execute(
                "SELECT clashlens_season_end_corrections_open(%s)", (reset,)
            ).fetchone()[0] is holds
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                collector.execute("SELECT FROM boundary_publication_corrections")


@pytest.mark.parametrize(
    ("per_second", "key", "relay_connections"),
    [
        ("0", "normal-6=group-secret", None),
        ("10", "", None),
        ("11", "normal-6=group-secret", None),
        ("10", "normal-6=regular-1-secret", None),
        ("10", "interactive-1=group-secret", None),
        ("10", "normal-5=group-secret", None),
        ("10", "normal-6=group-secret", 61),
    ],
)
def test_reader_stays_off_unless_it_has_its_own_key_rate_and_relay_room(
    database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, per_second: str,
    key: str, relay_connections: int | None,
) -> None:
    """``CLASHLENS_LEAGUE_GROUPS_PER_SECOND=0`` is the freeze fallback; no key,
    a rate above 10 a second, a key Legend I uses or one not labelled
    normal-6 keeps the reader off too, as does a relay share Legend I's
    connections leave no room in for its four. The collector goes on
    without it."""
    monkeypatch.setenv(league_group_api.RATE_SETTING, per_second)
    clock = _Clock(WEDNESDAY)
    with _setup(database_url, tmp_path, monkeypatch, clock) as (connection_info, collector):
        monkeypatch.setenv(league_group_api.KEY_SETTING, key)
        if relay_connections is not None:
            collector.client = OfficialApiClient(
                "https://api.clashofclans.com", proxy_url="http://127.0.0.1:9",
                max_body_bytes=MAX_BODY, max_connections=relay_connections,
            )
        collector.group_keys = collector.group_client = None
        league_group_api.attach(collector, clock)
        _groups(connection_info, WEEK, 501)
        asyncio.run(_read_for(collector, clock, 1))
        assert (collector.group_keys, collector.group_client, _Game.asked) == (None, None, [])


def test_reader_fits_beside_legend_i_in_the_relay_share(
    database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Through the relay, the group client's four connections fit beside
    Legend I's 60, nine regular keys and the interactive one at six each."""
    clock = _Clock(WEDNESDAY)
    with _setup(database_url, tmp_path, monkeypatch, clock) as (_connection_info, collector):
        collector.client = OfficialApiClient(
            "https://api.clashofclans.com", proxy_url="http://127.0.0.1:9",
            max_body_bytes=MAX_BODY, max_connections=60,
        )
        collector.group_keys = collector.group_client = None
        league_group_api.attach(collector, clock)
        assert collector.group_client is not None
        assert collector.group_client.max_connections == GROUP_CONNECTIONS


def test_group_errors_pause_only_group_requests(
    database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When the game keeps failing group requests, the group client pauses on
    its own; Legend I's requests still go out at once, and each failed group
    waits ten minutes before it is asked again. Group requests carry only the
    group key, and Legend I's only its own."""
    clock = _Clock(WEDNESDAY)
    with _setup(database_url, tmp_path, monkeypatch, clock) as (connection_info, collector):
        groups = _groups(connection_info, WEEK, *range(601, 613))
        _Game.failing.update(groups)
        assert collector.group_client is not None
        outage_threshold = collector.group_client.provider_outage.threshold

        async def scenario() -> None:
            group_outage = collector.group_client.provider_outage
            async with _reading(collector, clock):
                await _until(lambda: group_outage.active)
            started = time.monotonic()
            profile = await collector.client.fetch_player(collector.regular_keys, "#2PP", "profile")
            assert (profile.http_status, group_outage.active) == (200, True)
            assert time.monotonic() - started < 1
            assert not collector.client.provider_outage.active

        asyncio.run(scenario())
        asked = [group for group, _, _ in _Game.asked]
        assert len(asked) == len(set(asked)) >= outage_threshold
        assert sorted(set(_Game.keys)) == [
            ("leaguegroup", "Bearer group-secret"), ("players", "Bearer regular-1-secret"),
        ]


def test_reader_keeps_to_ten_starts_a_second_and_fifty_answers_held(
    database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Group requests start at most 10 a second (measured as each starts, since
    a busy machine delivers some late), none reaches the game before it starts,
    and at most 4 are open there; while saving is held up, the reader stops
    asking once it holds as many answers as it may, here 50, and goes on when
    saving does, at most 40 in one save, so each has its own disk thread: timed
    on 29 December 2026, larger saves made the slowest Legend I saves, which
    wait for them, 5 seconds slower."""
    monkeypatch.setattr(league_group_reader, "MAX_HELD", 50)
    clock = _Clock(WEDNESDAY)
    with _setup(database_url, tmp_path, monkeypatch, clock) as (connection_info, collector):
        _groups(connection_info, WEEK, *range(701, 761))
        saving = _held_saving(monkeypatch)
        keep_answers, saves = league_group_store.keep_answers, []
        monkeypatch.setattr(
            league_group_store, "keep_answers",
            lambda *args: (saves.append(len(args[2])), keep_answers(*args))[1])
        starts: list[float] = []
        (key,) = collector.group_keys._states
        started = key.limiter.started
        monkeypatch.setattr(
            key.limiter, "started", lambda: (starts.append(time.monotonic()), started()))

        async def scenario() -> None:
            async with _reading(collector, clock):
                await _until(lambda: len(_Game.asked) >= 50)
                await asyncio.sleep(2)
                assert len(_Game.asked) == 50
                saving.set()
                await _until(lambda: _count(connection_info, "league_group_reads") == 60)

        asyncio.run(scenario())
        arrivals = sorted(arrived for _, _, arrived in _Game.asked)
        assert len(starts) == len(arrivals) == 60
        assert min(later - earlier for earlier, later in zip(starts, starts[10:])) >= 0.99
        assert all(start <= arrival for start, arrival in zip(starts, arrivals))
        assert _Game.open_requests[1] <= GROUP_CONNECTIONS
        assert max(saves) <= 40


def test_stopping_saves_the_answers_already_asked_for(
    database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When the collector stops, no new group request starts, and every
    answer already asked for is saved before the reader ends, even while
    saving is held up."""
    clock = _Clock(WEDNESDAY)
    with _setup(database_url, tmp_path, monkeypatch, clock) as (connection_info, collector):
        _groups(connection_info, WEEK, *range(801, 861))
        saving = _held_saving(monkeypatch)

        async def scenario() -> None:
            stop = asyncio.Event()
            collector.stopping = stop
            reader = asyncio.create_task(league_group_reader.run(collector, stop, clock))
            await _until(lambda: len(_Game.asked) >= 20)
            stop.set()
            asked = len(_Game.asked)
            await asyncio.sleep(1)
            assert len(_Game.asked) <= asked + GROUP_CONNECTIONS
            saving.set()
            await reader

        asyncio.run(scenario())
        assert 20 <= len(_Game.asked) < 60
        assert _count(connection_info, "league_group_reads") == len(_Game.asked)


def test_no_waiting_group_request_starts_while_the_spool_is_closed(
    database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Group requests already waiting for their start when the spool fills
    up do not start until the collector's own check finds room again; then
    every group is read and saved."""
    monkeypatch.setattr(league_group_reader, "RETRY_SECONDS", 0.05)
    clock = _Clock(WEDNESDAY)
    with _setup(
        database_url, tmp_path, monkeypatch, clock, spool_objects=60
    ) as (connection_info, collector):
        _groups(connection_info, WEEK, *range(901, 961))
        saving = _held_saving(monkeypatch)
        fillers = [f"an answer the uploader has not archived yet, {n}".encode() for n in range(60)]

        async def scenario() -> None:
            async with _reading(collector, clock):
                await _until(lambda: len(_Game.asked) >= 20)
                for filler in fillers:
                    with collector.spool.reserve(len(filler)) as reservation:
                        collector.spool.publish(
                            filler, hashlib.sha256(filler).hexdigest(), reservation
                        )
                with pytest.raises(SpoolError) as refused:
                    collector.spool.reserve(1)
                collector.spool_health.record_failure(refused.value)
                asked = len(_Game.asked)
                await asyncio.sleep(1)
                assert len(_Game.asked) <= asked + GROUP_CONNECTIONS
                for filler in fillers:
                    collector.spool.delete(hashlib.sha256(filler).hexdigest())
                await _until(lambda: collector.spool_health.state is SpoolState.WRITABLE)
                saving.set()
                await _until(lambda: _count(connection_info, "league_group_reads") == 60)

        asyncio.run(scenario())
        assert len({group for group, _, _ in _Game.asked}) == 60


@pytest.mark.parametrize("failure", ["answer_503", "connection_dropped"])
def test_a_failing_final_counts_each_try_once_and_is_forgotten_when_too_old(
    database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    """A final read that fails, with an error answer or a connection the game
    dropped after the request went out, is one of its five tries, even when
    keeping its answer's bytes fails too; once its week is too old to be
    read, the reader forgets the group instead of passing it over at every
    database check."""
    monkeypatch.setattr(league_group_reader, "RETRY_SECONDS", 0.05)
    clock = _Clock(WEEK + timedelta(days=8, hours=5))
    with _setup(database_url, tmp_path, monkeypatch, clock) as (connection_info, collector):
        (failing, group_id), = _groups(connection_info, WEEK - timedelta(days=14), 305).items()
        (_Game.failing if failure == "answer_503" else _Game.dropping).add(failing)

        def database_gone(*_args: Any) -> list[str]:
            raise psycopg.OperationalError("the database closed the connection")

        monkeypatch.setattr(league_group_store, "keep_answers", database_gone)
        passed_over: list[tuple[datetime, list[int]]] = []
        due_groups = league_group_store.due_groups

        def watched(
            database: CollectorDatabase, at: datetime, limit: int, skip: list[int]
        ) -> list[league_group_store.DueGroup]:
            passed_over.append((at, list(skip)))
            return due_groups(database, at, limit, skip)

        monkeypatch.setattr(league_group_store, "due_groups", watched)

        async def scenario() -> None:
            async with _reading(collector, clock):
                await _until(lambda: len(_Game.asked) >= league_group_reader.FINAL_TRIES)
                await asyncio.sleep(1)
                assert group_id in passed_over[-1][1]
                clock.now += timedelta(days=7)
                await _until(lambda: passed_over[-1][0] == clock.now)
                assert group_id not in passed_over[-1][1]

        asyncio.run(scenario())
        assert [group for group, _, _ in _Game.asked] == [failing] * league_group_reader.FINAL_TRIES


def test_a_tie_alone_is_a_standings_change(
    database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When second place draws level with first on trophies, first place's
    only change is the tie, and it is saved; so is leaving the tie, after
    the collector restarts."""
    clock = _Clock(WEDNESDAY)
    with _setup(database_url, tmp_path, monkeypatch, clock) as (connection_info, collector):
        (tag, group_id), = _groups(connection_info, WEEK, 901).items()
        members = FIXTURES["group_member_tags"](tag)

        def answer(second: int) -> bytes:
            payload = FIXTURES["league_group_payload"](members, WEEK, members[5], WEDNESDAY)
            payload["members"][0]["leagueTrophies"] = 2_000
            payload["members"][1]["leagueTrophies"] = second
            return json.dumps({**payload, "attackLogs": [], "defenseLogs": []}).encode()

        first, second = (member["playerTag"] for member in json.loads(answer(1_990))["members"][:2])

        def newest() -> list[tuple[Any, ...]]:
            read_id = _reads(connection_info, group_id)[-1][0]
            return [row[:3] + row[7:] for row in _standings(connection_info, read_id)]

        async def scenario() -> None:
            _Game.fixed[tag] = answer(1_990)
            async with _reading(collector, clock):
                await _until(lambda: _count(connection_info, "league_group_reads") == 1)
                _Game.fixed[tag] = answer(2_000)
                clock.now = WEDNESDAY + timedelta(minutes=31)
                await _until(lambda: _count(connection_info, "league_group_reads") == 2)
            assert newest() == [(first, 2_000, 1, True), (second, 2_000, 2, True)]
            _Game.fixed[tag] = answer(1_990)
            clock.now = WEDNESDAY + timedelta(minutes=62)
            async with _reading(collector, clock):
                await _until(lambda: _count(connection_info, "league_group_reads") == 3)
            assert newest() == [(first, 2_000, 1, False), (second, 1_990, 2, False)]

        asyncio.run(scenario())


def test_saving_the_same_read_again_adds_nothing(
    database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A database call is tried again when its reply is lost after the commit,
    so the same read saved twice leaves one read, one upload, and its changed
    standings and battles once."""
    clock = _Clock(WEDNESDAY)
    with _setup(database_url, tmp_path, monkeypatch, clock) as (connection_info, collector):
        (tag, group_id), = _groups(connection_info, WEEK, 1001).items()
        members = FIXTURES["group_member_tags"](tag)

        def read(asker: str, at: datetime) -> league_group_store.GroupRead:
            body = json.dumps(FIXTURES["league_group_payload"](members, WEEK, asker, at)).encode()
            return league_group_store.GroupRead(
                group_id, asker, at, body, hashlib.sha256(body).hexdigest(),
                league_group_api.parse_group(body), False,
            )

        earlier = read(members[5], WEDNESDAY)
        league_group_store.keep_answers(collector.database, collector.spool, [earlier])
        league_group_store.save_read(collector.database, earlier, None)
        assert earlier.answer is not None
        seen = league_group_store.standings_seen(earlier.answer)
        later = read(members[6], WEDNESDAY + timedelta(minutes=31))
        for _attempt in range(2):
            league_group_store.keep_answers(collector.database, collector.spool, [later])
            league_group_store.save_read(collector.database, later, seen)

        reads = _reads(connection_info, group_id)
        assert [row[2] for row in reads] == [members[5], members[6]]
        changed = [row for row in _answer(later.body) if row not in _answer(earlier.body)]
        assert 0 < len(changed) < 100
        assert _standings(connection_info, reads[1][0]) == changed
        assert _count(connection_info, "collector_response_uploads") == 2
        logs = json.loads(later.body)
        assert _count(connection_info, "league_group_battles") == 2 + len(
            logs["attackLogs"] + logs["defenseLogs"]
        )


def test_answers_that_save_no_read_keep_their_bytes(
    database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """An error, an answer the reader cannot read and an answer that does not
    list its asker (the game's own answer to a player outside the group) save
    no read, standings, battles or final; their bytes go
    to the spool and the uploader like any answer, and the reader's report
    names each by its hash."""
    clock = _Clock(WEDNESDAY)
    with _setup(database_url, tmp_path, monkeypatch, clock) as (connection_info, collector):
        failing, unreadable, other = _groups(connection_info, WEEK, 1101, 1102, 1103)
        _Game.failing.add(failing)
        _Game.fixed[unreadable] = b'{"members": "the game changed this field"}'
        _Game.fixed[other] = _real("group-legend-ii-asked-by-non-member")[3]
        bodies = {
            "http_503": b'{"reason":"inMaintenance"}',
            "unreadable_answer": _Game.fixed[unreadable],
            "asker_not_listed": _Game.fixed[other],
        }
        hashes = {reason: hashlib.sha256(body).hexdigest() for reason, body in bodies.items()}

        async def scenario() -> None:
            async with _reading(collector, clock):
                await _until(lambda: _count(connection_info, "collector_response_uploads") == 3)

        asyncio.run(scenario())
        assert [_count(connection_info, table) for table in GROUP_TABLES[1:]] == [0, 0, 0, 0]
        assert sorted(row[0] for row in _rows(
            connection_info, "SELECT response_hash FROM collector_response_uploads"
        )) == sorted(hashes.values())
        for reason, body in bodies.items():
            digest = hashes[reason]
            assert (tmp_path / "spool" / "sha256" / digest[:2] / digest).read_bytes() == body
        assert _reported(capsys)["kept"] == hashes


def test_answers_that_wait_for_spool_cleanup_are_saved_together(
    database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2,800 groups are read every 30 minutes while spool cleanup deletes
    without a break: 30 answers arrive and are saved within eight of its
    turns. On 29 December 2026 one was saved a turn, 57 in 18 minutes. File
    flushes take 0.2 seconds here, as a busy disk's take longer than the
    0.1 seconds between two turns; cleanup and saves together flush at most
    40 files at once, the room Legend I's threads leave in the collector."""
    clock = _Clock(WEDNESDAY)
    with _setup(database_url, tmp_path, monkeypatch, clock) as (connection_info, collector):
        _groups(connection_info, WEEK, *range(1201, 1231))
        archived = _archived_answers(connection_info, collector.spool, 8 * _CLEANUP_BATCH_SIZE)
        flushes = _slow_disk(monkeypatch, 0.2)

        async def scenario() -> None:
            async with _reading(collector, clock):
                assert await asyncio.to_thread(collector.cleanup_uploaded) == (archived, archived)
                assert _count(connection_info, "league_group_reads") == 30

        asyncio.run(scenario())
        assert flushes[1] <= 40


def test_a_read_the_database_refuses_leaves_the_others_saved(
    database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Of answers saved together, one whose group is gone by then fails
    alone, and its bytes are kept: bytes are saved before the reads that
    name them."""
    clock = _Clock(WEDNESDAY)
    with _setup(database_url, tmp_path, monkeypatch, clock) as (connection_info, collector):
        groups = _groups(connection_info, WEEK, *range(1301, 1306))
        gone = list(groups)[2]
        saving = _held_saving(monkeypatch)

        async def scenario() -> None:
            async with _reading(collector, clock):
                await _until(lambda: len(_Game.sent) == 5 and not _Game.open_requests[0])
                with psycopg.connect(connection_info) as connection:
                    connection.execute("DELETE FROM league_groups WHERE id = %s", (groups[gone],))
                saving.set()

        asyncio.run(scenario())
        assert {row[0] for row in _rows(
            connection_info, "SELECT group_id FROM league_group_reads"
        )} == set(groups.values()) - {groups[gone]}
        assert {row[0] for row in _rows(
            connection_info, "SELECT response_hash FROM collector_response_uploads"
        )} == {hashlib.sha256(body).hexdigest() for body in _Game.sent.values()}
        assert _reported(capsys)["failed_ForeignKeyViolation"] == 1


def test_a_busy_reader_reports_its_failures(
    database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A failed read shows in the log while more groups wait than the reader
    may hold, not only once it has caught up, which on 29 December 2026 it
    never did."""
    monkeypatch.setattr(league_group_reader, "REPORT_SECONDS", 0.5)
    clock = _Clock(WEDNESDAY)
    with _setup(database_url, tmp_path, monkeypatch, clock) as (connection_info, collector):
        _Game.failing.add(next(iter(_groups(connection_info, WEEK, *range(1401, 1521)))))

        async def scenario() -> None:
            async with _reading(collector, clock):
                await _until(lambda: _reported(capsys)["failed_http_503"] == 1)
                assert len(_Game.asked) < 60

        asyncio.run(scenario())
