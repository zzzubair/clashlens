"""Finding each week's Legend II and III groups, and Monday's group answers.

Intent, from the plan part that asked for it (l23-finding): find a week's
groups by reading candidates' profiles, last week's group members first,
skipping every member of a group already found and every candidate whose
profile shows no group or a league below Legend III, until no candidate is
left or 75,000 reads; on Mondays save each player's league by last week's
final tables beside the promotion scan's answer, proving the tables'
promotions with a profile read, while the scan stays in charge; and an
off-by-default switch that hands promotions to these answers instead.

The collector's code runs under its own database role against a fake game
API. Group reads and final tables are saved here as the group reader saves
them. Tags, group tags and places are real readings from 25 October 2026:
#QL9RVYJLY finished 41st in Legend II group #8V92PYG and was in group
#8VRCL8P the week after; #29JCRU8UY and #2JLLRC9UJ tied 34th and 35th in
#8V92PYG; #Y0UR8PRPQ finished 3rd in a Legend II group. The weeks are moved
to a recent one because the fake API's answers carry the real time.

``WEEK`` is the newest week whose finding has started, so answers read now
come after its sign-ups, unless a Season ends on its Monday, when the reader
stays quiet until that Daily board is published and the week before is used.
``THIS_GROUP`` and ``LAST_GROUP`` are real group tags, used for whichever
group a test needs.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Callable
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, unquote, urlsplit

import psycopg
import pytest
from domain_test_support import DOMAIN_SCHEMA, domain_database
from psycopg.conninfo import make_conninfo
from reset_settlement_collection_postgres_support import _collector, _players
from test_promotion_recheck_postgres import PROFILE, _Provider, _provider

from clashlens import (
    league_group_api,
    league_group_finding,
    league_group_reader,
    league_group_store,
    league_tiers,
    promotion_recheck,
)
from clashlens.collector_db import CollectorDatabase, CollectorWork
from clashlens.collector_http import ApiKey, KeyPool, OfficialApiClient
from clashlens.domain import is_season_boundary
from clashlens.league_group_finding import (
    FINDING_FROM,
    IDLE_SECONDS,
    POLL_SECONDS,
    Finder,
)
from clashlens.league_group_store import GroupRead
from clashlens.spool import Spool

WEEK = promotion_recheck.week_start(datetime.now(UTC) - FINDING_FROM)
if is_season_boundary(WEEK):
    WEEK -= timedelta(days=7)
LAST_WEEK = WEEK - timedelta(days=7)
FINDING = WEEK + timedelta(hours=20)
LEGEND_I, LEGEND_II, LEGEND_III, ELECTRO_33 = 105000036, 105000035, 105000034, 105000033
TIER_NAMES = {
    LEGEND_I: "Legend I", LEGEND_II: "Legend II", LEGEND_III: "Legend III",
    ELECTRO_33: "Electro League 33",
}
THIS_GROUP, LAST_GROUP = "#8VRCL8P", "#8V92PYG"


def _profile(tag: str, tier: int, group: str | None = None) -> tuple[int, bytes]:
    """A profile as the game words it: Legend I names group #0 and its Season;
    a Legend II or III player not yet in a group names week 0."""
    payload = {**PROFILE, "tag": tag, "trophies": 5000 if tier == LEGEND_I else 621,
               "leagueTier": {"id": tier, "name": TIER_NAMES[tier]}}
    if tier == LEGEND_I:
        payload["currentLeagueGroupTag"] = "#0"
    elif group is None:
        payload["currentLeagueSeasonId"] = 0
    else:
        payload["currentLeagueGroupTag"] = group
        payload["currentLeagueSeasonId"] = int(WEEK.timestamp())
    return 200, json.dumps(payload).encode()


def _as_collector(connection_info: str) -> str:
    return make_conninfo(
        connection_info, options=f"-c search_path={DOMAIN_SCHEMA} -c role=clashlens_collector"
    )


@contextmanager
def _collector_with_groups(origin: str, connection_info: str, tmp_path: Path, groups: bool = True):
    """A collector with two regular keys, so the scan's two requests leave a
    key's worth idle, and with ``groups`` the group key and a client with
    room for the game's own profiles and group answers, which run to tens of
    kilobytes."""
    database = CollectorDatabase(_as_collector(connection_info))
    collector = _collector(origin, database, tmp_path)
    collector.regular_keys = KeyPool(
        [ApiKey("regular-1", "secret"), ApiKey("regular-2", "secret")],
        starts_per_second=25, concurrency_per_key=6,
    )
    collector.group_keys = KeyPool(
        [ApiKey("normal-6", "group-secret")], starts_per_second=10, concurrency_per_key=4
    ) if groups else None
    collector.group_client = OfficialApiClient(
        origin, allow_insecure_test_origin=True, max_body_bytes=1 << 20
    ) if groups else None
    try:
        yield collector
    finally:
        database.close()


def _steps(finder: Finder, count: int) -> list[float]:
    async def scenario() -> list[float]:
        return [await finder.step() for _ in range(count)]

    return asyncio.run(scenario())


def _list(connection_info: str, *entries: tuple[str, int]) -> None:
    """Listed players, last checked last week."""
    with psycopg.connect(connection_info) as connection:
        for tag, tier in entries:
            connection.execute(
                "INSERT INTO promotion_candidates (normalized_tag, league_tier_id, trophies,"
                " checked_at) VALUES (%s, %s, 621, %s)",
                (tag, tier, LAST_WEEK + timedelta(hours=1)),
            )


def _first_read(connection_info: str, group_tag: str, members: list[str]) -> None:
    """The reader's first read of a group found this week: every member's standing."""
    with psycopg.connect(connection_info) as connection:
        read_id = connection.execute(
            """
            INSERT INTO league_group_reads (group_id, read_at, asked_tag, response_hash)
            SELECT id, now(), found_tag, %s FROM league_groups
            WHERE week_start = %s AND group_tag = %s
            RETURNING id
            """,
            (hashlib.sha256(group_tag.encode()).hexdigest(), WEEK, group_tag),
        ).fetchone()[0]
        for place, tag in enumerate(members, 1):
            connection.execute(
                "INSERT INTO league_group_standings (read_id, trophies, place, attack_wins,"
                " attack_losses, defense_wins, defense_losses, tied, player_tag)"
                " VALUES (%s, 621, %s, 0, 0, 0, 0, false, %s)",
                (read_id, place, tag),
            )


def _final_table(connection_info: str, group_tag: str, tier: int, places: dict[str, int]) -> None:
    """Last week's group and its final table, as the reader saves them."""
    with psycopg.connect(connection_info) as connection:
        group_id = connection.execute(
            "INSERT INTO league_groups (week_start, league_tier_id, group_tag, found_tag)"
            " VALUES (%s, %s, %s, %s) RETURNING id",
            (LAST_WEEK, tier, group_tag, next(iter(places))),
        ).fetchone()[0]
        read_id = connection.execute(
            "INSERT INTO league_group_reads (group_id, read_at, asked_tag, response_hash)"
            " VALUES (%s, %s, %s, %s) RETURNING id",
            (group_id, WEEK + timedelta(hours=2), next(iter(places)),
             hashlib.sha256(group_tag.encode()).hexdigest()),
        ).fetchone()[0]
        for tag, place in places.items():
            connection.execute(
                "INSERT INTO league_group_finals (group_id, read_id, trophies, place, attack_wins,"
                " attack_losses, defense_wins, defense_losses, tied, player_tag, player_name)"
                " VALUES (%s, %s, %s, %s, 30, 0, 29, 0, false, %s, 'Clasher')",
                (group_id, read_id, 1300 - place * 2, place, tag),
            )


def _found(connection_info: str, week: datetime = WEEK) -> list[tuple[str, int, str]]:
    with psycopg.connect(connection_info) as connection:
        return connection.execute(
            "SELECT group_tag, league_tier_id, found_tag FROM league_groups"
            " WHERE week_start = %s ORDER BY group_tag",
            (week,),
        ).fetchall()


def _checks(connection_info: str, week: datetime = WEEK) -> list[tuple]:
    with psycopg.connect(connection_info) as connection:
        return connection.execute(
            "SELECT player_tag, finals_league, proof_league, scan_league"
            " FROM league_group_promotion_checks WHERE monday_at = %s ORDER BY player_tag",
            (week,),
        ).fetchall()


def _clock(start: datetime) -> tuple[Callable[[], datetime], Callable[[timedelta], None]]:
    now = [start]

    def advance(by: timedelta) -> None:
        now[0] += by

    return lambda: now[0], advance


def test_finding_reads_last_weeks_members_first_and_skips_each_found_groups_members(
    database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One read at a time: last week's final table, the proof of its
    promotion, then its other member. Nothing more is read until the reader
    has read the group found. Its member #29JCRU8UY is skipped; then no
    group, below Legend III, and Legend III last, and the week is done. A
    restarted collector asks nobody again."""
    monkeypatch.setattr(league_group_finding, "BATCH_SIZE", 1)
    answers = {
        "#Y0UR8PRPQ": _profile("#Y0UR8PRPQ", LEGEND_I),
        "#QL9RVYJLY": _profile("#QL9RVYJLY", LEGEND_II, THIS_GROUP),
        "#29JCRU8UY": _profile("#29JCRU8UY", LEGEND_II, THIS_GROUP),
        "#2JLLRC9UJ": _profile("#2JLLRC9UJ", LEGEND_II),
        "#2VQ02CCV9": _profile("#2VQ02CCV9", ELECTRO_33),
        "#2YL2R0QLU": _profile("#2YL2R0QLU", LEGEND_III),
    }
    with domain_database(database_url) as connection_info, _provider(answers) as origin:
        _final_table(connection_info, LAST_GROUP, LEGEND_II, {"#Y0UR8PRPQ": 3, "#QL9RVYJLY": 41})
        _list(connection_info, ("#29JCRU8UY", LEGEND_II), ("#2JLLRC9UJ", LEGEND_II),
              ("#2VQ02CCV9", LEGEND_II), ("#2YL2R0QLU", LEGEND_III))
        clock, advance = _clock(FINDING)
        with _collector_with_groups(origin, connection_info, tmp_path) as collector:
            finder = Finder(collector, hand_on=False, clock=clock)
            assert _steps(finder, 3) == [0, 0, 0]
            assert _Provider.asked == ["#Y0UR8PRPQ", "#QL9RVYJLY"]
            assert _found(connection_info) == [(THIS_GROUP, LEGEND_II, "#QL9RVYJLY")]
            assert _steps(finder, 1) == [POLL_SECONDS]
            assert len(_Provider.asked) == 2
            _first_read(connection_info, THIS_GROUP, ["#QL9RVYJLY", "#29JCRU8UY"])
            advance(timedelta(seconds=5))
            assert _steps(finder, 4) == [0, 0, 0, IDLE_SECONDS]
            assert _Provider.asked[2:] == ["#2JLLRC9UJ", "#2VQ02CCV9", "#2YL2R0QLU"]
        with _collector_with_groups(origin, connection_info, tmp_path) as collector:
            assert _steps(Finder(collector, hand_on=False, clock=clock), 3)[-1] == IDLE_SECONDS
        assert len(_Provider.asked) == 5
        assert _found(connection_info) == [(THIS_GROUP, LEGEND_II, "#QL9RVYJLY")]
        assert _checks(connection_info) == [
            ("#2JLLRC9UJ", None, "legend_ii", None),
            ("#2VQ02CCV9", None, "below_legend_iii", None),
            ("#2YL2R0QLU", None, "legend_iii", None),
            ("#QL9RVYJLY", "legend_ii", "legend_ii", None),
            ("#Y0UR8PRPQ", "legend_i", "legend_i", None),
        ]


def test_finding_waits_for_sign_ups_and_stops_at_the_read_cap_across_a_restart(
    database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With a cap of three finding reads. At 17:59 the finder sends only the
    proof of last week's promotion, which is no finding read: finding waits
    for 18:00, though #29JCRU8UY's answer would name a group of the week.
    When the reader never reads the group found, the finder goes on after two
    minutes and does not wait for it again. The third finding read reaches
    the cap; after a restart the finder compares last week's final table
    again, asking nothing, and stays at the cap: #QL9RVYJLY, last in order,
    is never read."""
    monkeypatch.setattr(league_group_finding, "BATCH_SIZE", 1)
    monkeypatch.setattr(league_group_finding, "READ_CAP", 3)
    answers = {
        "#Y0UR8PRPQ": _profile("#Y0UR8PRPQ", LEGEND_I),
        "#29JCRU8UY": _profile("#29JCRU8UY", LEGEND_II, THIS_GROUP),
        "#2JLLRC9UJ": _profile("#2JLLRC9UJ", LEGEND_II),
        "#QL9RVYJLY": _profile("#QL9RVYJLY", LEGEND_II),
        "#2YL2R0QLU": _profile("#2YL2R0QLU", LEGEND_II),
    }
    with domain_database(database_url) as connection_info, _provider(answers) as origin:
        _final_table(connection_info, LAST_GROUP, LEGEND_II, {"#Y0UR8PRPQ": 3})
        _list(connection_info, *((tag, LEGEND_II) for tag in list(answers)[1:]))
        clock, advance = _clock(WEEK + FINDING_FROM - timedelta(minutes=1))
        with _collector_with_groups(origin, connection_info, tmp_path) as collector:
            finder = Finder(collector, hand_on=False, clock=clock)
            assert _steps(finder, 3) == [0, 0, IDLE_SECONDS]
            advance(timedelta(minutes=1))
            assert _steps(finder, 2) == [0, POLL_SECONDS]
            advance(league_group_finding.GROUP_READ_WAIT)
            assert _steps(finder, 3) == [0, 0, IDLE_SECONDS]
        with _collector_with_groups(origin, connection_info, tmp_path) as collector:
            assert _steps(Finder(collector, hand_on=False, clock=clock), 2) == [0, IDLE_SECONDS]
        assert _Provider.asked == ["#Y0UR8PRPQ", "#29JCRU8UY", "#2JLLRC9UJ", "#2YL2R0QLU"]


@pytest.mark.parametrize("fault", ["the game failed", "the answer could not be saved"])
def test_a_restart_keeps_the_weeks_read_count_and_each_players_two_tries(
    database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    """The week's 75,000 reads and each player's two tries are a firm limit:
    a read counts even when it failed or its answer could not be saved, while
    last week's tries are neither counted nor kept. After a restart following
    each of #29JCRU8UY's two tries, it is skipped and the next candidate takes
    the third and last read."""
    monkeypatch.setattr(league_group_finding, "BATCH_SIZE", 1)
    monkeypatch.setattr(league_group_finding, "READ_CAP", 3)
    monkeypatch.setattr("clashlens.async_runtime.retry_delay", lambda _attempt: 0.0)
    answers = {tag: _profile(tag, LEGEND_II) for tag in ("#29JCRU8UY", "#2JLLRC9UJ", "#QL9RVYJLY")}
    if fault == "the game failed":
        answers["#29JCRU8UY"] = (503, b'{"reason":"inMaintenance"}')
    else:
        save = league_group_finding.record_readings

        def database_refuses(database, week, answers, at):
            if any(answer.tag == "#29JCRU8UY" for answer in answers):
                raise psycopg.OperationalError("the database refused the save")
            return save(database, week, answers, at)

        monkeypatch.setattr(league_group_finding, "record_readings", database_refuses)
    with domain_database(database_url) as connection_info, _provider(answers) as origin:
        _list(connection_info, *((tag, LEGEND_II) for tag in answers))
        with psycopg.connect(connection_info) as connection:
            connection.execute(
                "INSERT INTO league_group_finding_attempts VALUES (%s, '#QL9RVYJLY', 2)",
                (LAST_WEEK,),
            )
        clock, _advance = _clock(FINDING)
        for _try in range(2):
            with _collector_with_groups(origin, connection_info, tmp_path) as collector:
                finder = Finder(collector, hand_on=False, clock=clock)
                if fault == "the game failed":
                    assert _steps(finder, 1) == [0]
                else:
                    with pytest.raises(psycopg.OperationalError):
                        _steps(finder, 1)
        with _collector_with_groups(origin, connection_info, tmp_path) as collector:
            assert _steps(Finder(collector, hand_on=False, clock=clock), 2) == [0, IDLE_SECONDS]
        with _collector_with_groups(origin, connection_info, tmp_path) as collector:
            assert _steps(Finder(collector, hand_on=False, clock=clock), 1) == [IDLE_SECONDS]
        assert _Provider.asked == ["#29JCRU8UY", "#29JCRU8UY", "#2JLLRC9UJ"]
        assert _checks(connection_info) == [("#2JLLRC9UJ", None, "legend_ii", None)]
        with psycopg.connect(connection_info) as connection:
            assert connection.execute(
                "SELECT week_start, player_tag, tries FROM league_group_finding_attempts"
                " ORDER BY player_tag"
            ).fetchall() == [(WEEK, "#29JCRU8UY", 2), (WEEK, "#2JLLRC9UJ", 1)]


def test_a_promotion_whose_proof_read_fails_is_asked_again_after_each_pause(
    database_url: str, tmp_path: Path
) -> None:
    answers = {"#Y0UR8PRPQ": (503, b'{"reason":"inMaintenance"}')}
    with domain_database(database_url) as connection_info, _provider(answers) as origin:
        _final_table(connection_info, LAST_GROUP, LEGEND_II, {"#Y0UR8PRPQ": 3})
        clock, _advance = _clock(WEEK + timedelta(hours=3))
        with _collector_with_groups(origin, connection_info, tmp_path) as collector:
            finder = Finder(collector, hand_on=True, clock=clock)
            assert _steps(finder, 5) == [0, 0, IDLE_SECONDS, 0, IDLE_SECONDS]
            answers["#Y0UR8PRPQ"] = _profile("#Y0UR8PRPQ", LEGEND_I)
            assert _steps(finder, 2) == [0, IDLE_SECONDS]
        assert _Provider.asked == ["#Y0UR8PRPQ"] * 3
        assert _checks(connection_info) == [("#Y0UR8PRPQ", "legend_i", "legend_i", None)]


def test_a_try_is_saved_once_before_its_request_when_the_database_reply_is_lost(
    database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The two tries are a firm limit: a write the database runs again after
    its reply was lost still saves one try, and giving back the second try,
    on a key the game refused, gives back only that one. After a restart the
    second try goes out, then the player is skipped."""
    monkeypatch.setattr("clashlens.async_runtime.retry_delay", lambda _attempt: 0.0)

    def reply_lost_once(write):
        calls = []

        def replayed(*args):
            write(*args)
            calls.append(args)
            if len(calls) % 2:
                raise psycopg.OperationalError("the database's reply was lost")

        return replayed

    for name in ("reserve_read", "release_read"):
        monkeypatch.setattr(
            league_group_finding, name, reply_lost_once(getattr(league_group_finding, name))
        )
    answers = {"#29JCRU8UY": (503, b'{"reason":"inMaintenance"}')}
    with domain_database(database_url) as connection_info, _provider(answers) as origin:
        saved_when_asked = []
        answer = _Provider.do_GET

        def do_get(handler: _Provider) -> None:
            with psycopg.connect(connection_info) as connection:
                saved_when_asked.append(connection.execute(
                    "SELECT tries FROM league_group_finding_attempts WHERE player_tag = %s",
                    (unquote(handler.path.rsplit("/", 1)[-1]),),
                ).fetchone())
            answer(handler)

        monkeypatch.setattr(_Provider, "do_GET", do_get)
        _list(connection_info, ("#29JCRU8UY", LEGEND_II))
        clock, _advance = _clock(FINDING)
        with _collector_with_groups(origin, connection_info, tmp_path) as collector:
            finder = Finder(collector, hand_on=False, clock=clock)
            assert _steps(finder, 1) == [0]
            working = collector.group_keys
            collector.group_keys = KeyPool(
                [ApiKey("normal-6", "group-secret")], starts_per_second=10, concurrency_per_key=4
            )
            collector.group_keys.quarantine("normal-6")
            assert _steps(finder, 1) == [IDLE_SECONDS]
            collector.group_keys = working
        with _collector_with_groups(origin, connection_info, tmp_path) as collector:
            assert _steps(Finder(collector, hand_on=False, clock=clock), 2) == [0, IDLE_SECONDS]
        assert _Provider.asked == ["#29JCRU8UY", "#29JCRU8UY"]
        assert saved_when_asked == [(1,), (2,)]


def test_a_late_promotion_whose_proof_fails_leaves_the_last_read_to_another_candidate(
    database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With one finding read left for the week, after sign-ups: last week's
    table, its promotion's failed proof, then the other candidate takes the
    read. After the pause the proof is asked again, outside the cap."""
    monkeypatch.setattr(league_group_finding, "READ_CAP", 1)
    answers = {
        "#Y0UR8PRPQ": (503, b'{"reason":"inMaintenance"}'),
        "#2JLLRC9UJ": _profile("#2JLLRC9UJ", LEGEND_II),
    }
    with domain_database(database_url) as connection_info, _provider(answers) as origin:
        _final_table(connection_info, LAST_GROUP, LEGEND_II, {"#Y0UR8PRPQ": 3})
        _list(connection_info, ("#2JLLRC9UJ", LEGEND_II))
        clock, _advance = _clock(FINDING)
        with _collector_with_groups(origin, connection_info, tmp_path) as collector:
            finder = Finder(collector, hand_on=False, clock=clock)
            assert _steps(finder, 4) == [0, 0, 0, IDLE_SECONDS]
            assert _Provider.asked == ["#Y0UR8PRPQ", "#2JLLRC9UJ"]
            answers["#Y0UR8PRPQ"] = _profile("#Y0UR8PRPQ", LEGEND_I)
            assert _steps(finder, 2) == [0, IDLE_SECONDS]
        assert _Provider.asked == ["#Y0UR8PRPQ", "#2JLLRC9UJ", "#Y0UR8PRPQ"]
        assert _checks(connection_info) == [
            ("#2JLLRC9UJ", None, "legend_ii", None),
            ("#Y0UR8PRPQ", "legend_i", "legend_i", None),
        ]


@pytest.mark.parametrize(
    ("scan_at", "last_read", "checks"),
    [
        (
            WEEK + FINDING_FROM - timedelta(minutes=1),
            "#2YL2R0QLU",
            [("#2YL2R0QLU", None, "legend_iii", "legend_iii"), ("#Y0UR8PRPQ", None, None, "legend_i")],
        ),
        (
            WEEK + FINDING_FROM,
            "#QL9RVYJLY",
            [
                ("#2YL2R0QLU", None, None, "legend_iii"),
                ("#QL9RVYJLY", None, "legend_iii", None),
                ("#Y0UR8PRPQ", None, None, "legend_i"),
            ],
        ),
    ],
    ids=["scan-before-finding-starts", "scan-once-finding-starts"],
)
def test_players_the_scan_showed_with_no_group_leave_the_last_read_to_another_candidate(
    database_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scan_at: datetime,
    last_read: str,
    checks: list[tuple],
) -> None:
    """With no final table saved, Monday's scan showed a listed Legend II
    player in Legend I, which has no group all week, and the scan stays in
    charge of handing it on; it showed a listed Legend III player in no group.
    The week's last finding read never goes to the Legend I player. It goes to
    the Legend III one only when the scan read it before finding started,
    since before then no group may only mean not signed up yet; from then on
    the scan's answer counts as that player's finding read, so the last read
    goes to the next Legend III player listed. The scan saves the time the
    stand-in game answered, which is now, so the test sets when its answers
    came in."""
    monkeypatch.setattr(league_group_finding, "READ_CAP", 1)
    answers = {
        "#Y0UR8PRPQ": _profile("#Y0UR8PRPQ", LEGEND_I),
        "#2YL2R0QLU": _profile("#2YL2R0QLU", LEGEND_III),
    }
    with domain_database(database_url) as connection_info, _provider(answers) as origin:
        _list(connection_info, ("#Y0UR8PRPQ", LEGEND_II), ("#2YL2R0QLU", LEGEND_III))
        with psycopg.connect(connection_info) as connection:
            connection.execute(
                "INSERT INTO collector_reset_sweeps (boundary_at, member_ids) VALUES (%s, '{}')",
                (WEEK,),
            )
        with _collector_with_groups(origin, connection_info, tmp_path) as collector:
            _scan(collector)
            with psycopg.connect(connection_info) as connection:
                connection.execute(
                    "UPDATE league_group_promotion_checks SET scan_at = %s WHERE monday_at = %s",
                    (scan_at, WEEK),
                )
            _list(connection_info, ("#QL9RVYJLY", LEGEND_III))
            answers["#2YL2R0QLU"] = _profile("#2YL2R0QLU", LEGEND_III, THIS_GROUP)
            answers["#QL9RVYJLY"] = _profile("#QL9RVYJLY", LEGEND_III, THIS_GROUP)
            clock, _advance = _clock(FINDING)
            assert _steps(Finder(collector, hand_on=False, clock=clock), 2) == [0, IDLE_SECONDS]
        assert _Provider.asked == ["#Y0UR8PRPQ", "#2YL2R0QLU", last_read]
        assert _found(connection_info) == [(THIS_GROUP, LEGEND_III, last_read)]
        assert _checks(connection_info) == checks
        with psycopg.connect(connection_info) as connection:
            assert connection.execute(
                "SELECT player_tag, tries FROM league_group_finding_attempts"
            ).fetchall() == [(last_read, 1)]


def test_a_promotion_another_job_holds_is_handed_on_after_the_next_pause(
    database_url: str, tmp_path: Path
) -> None:
    answers = {"#Y0UR8PRPQ": _profile("#Y0UR8PRPQ", LEGEND_I)}
    with domain_database(database_url) as connection_info, _provider(answers) as origin:
        _final_table(connection_info, LAST_GROUP, LEGEND_II, {"#Y0UR8PRPQ": 3})
        clock, _advance = _clock(WEEK + timedelta(hours=3))
        with psycopg.connect(connection_info) as other_job:
            other_job.execute(
                "INSERT INTO players (normalized_tag, active, eligibility_state)"
                " VALUES ('#Y0UR8PRPQ', false, 'unknown')"
            )
            other_job.commit()
            other_job.execute("SELECT 1 FROM players WHERE normalized_tag = '#Y0UR8PRPQ' FOR UPDATE")
            with _collector_with_groups(origin, connection_info, tmp_path) as collector:
                finder = Finder(collector, hand_on=True, clock=clock)
                assert _steps(finder, 3) == [0, 0, IDLE_SECONDS]
                assert _checks(connection_info) == [("#Y0UR8PRPQ", "legend_i", None, None)]
                other_job.commit()
                assert _steps(finder, 2) == [0, IDLE_SECONDS]
            handed = other_job.execute(
                "SELECT normalized_tag FROM players WHERE eligibility_due_at IS NOT NULL"
            ).fetchall()
        assert _Provider.asked == ["#Y0UR8PRPQ"] * 2
        assert _checks(connection_info) == [("#Y0UR8PRPQ", "legend_i", "legend_i", None)]
        assert handed == [("#Y0UR8PRPQ",)]


def test_a_group_a_scan_answer_names_costs_no_finding_read(
    database_url: str, tmp_path: Path
) -> None:
    """A scan that runs after sign-ups reads profiles that name this week's
    group, so the finder needs no read for it."""
    answers = {
        "#29JCRU8UY": _profile("#29JCRU8UY", LEGEND_II, THIS_GROUP),
        "#QL9RVYJLY": _profile("#QL9RVYJLY", LEGEND_II, THIS_GROUP),
    }
    with domain_database(database_url) as connection_info, _provider(answers) as origin:
        _list(connection_info, ("#29JCRU8UY", LEGEND_II), ("#QL9RVYJLY", LEGEND_II))
        with psycopg.connect(connection_info) as connection:
            connection.execute(
                "INSERT INTO collector_reset_sweeps (boundary_at, member_ids) VALUES (%s, '{}')",
                (WEEK,),
            )
        with _collector_with_groups(origin, connection_info, tmp_path) as collector:
            _scan(collector, FINDING)
            assert sorted(_Provider.asked) == ["#29JCRU8UY", "#QL9RVYJLY"]
            assert _found(connection_info) == [(THIS_GROUP, LEGEND_II, "#29JCRU8UY")]
            _first_read(connection_info, THIS_GROUP, ["#29JCRU8UY", "#QL9RVYJLY"])
            clock, _advance = _clock(FINDING)
            assert _steps(Finder(collector, hand_on=False, clock=clock), 1) == [IDLE_SECONDS]
        assert len(_Provider.asked) == 2


def test_a_group_a_profile_collected_for_tracking_names_costs_no_finding_read(
    database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A profile the collector downloads anyway names its player's group, so
    that group needs no finding read. A stale profile naming last week's
    group never takes its place; past the bound a profile is still
    collected, and its group is left to finding reads. The finder saves the
    group, then waits for the reader's first read; only the tracking reads
    reach the game."""
    monkeypatch.setattr(league_group_finding, "NOTED_GROUPS", 2)
    status, body = _profile("#QL9RVYJLY", LEGEND_II, THIS_GROUP)
    stale = {**json.loads(body), "currentLeagueSeasonId": int(LAST_WEEK.timestamp())}
    answers = {
        "#QL9RVYJLY": (status, json.dumps(stale).encode()),
        "#29JCRU8UY": _profile("#29JCRU8UY", LEGEND_II, THIS_GROUP),
        "#2JLLRC9UJ": _profile("#2JLLRC9UJ", LEGEND_II, LAST_GROUP),
    }
    with domain_database(database_url) as connection_info, _provider(answers) as origin:
        _list(connection_info, ("#29JCRU8UY", LEGEND_II), ("#QL9RVYJLY", LEGEND_II))
        players = zip(_players(connection_info, *answers), answers, strict=True)
        clock, advance = _clock(FINDING)
        with _collector_with_groups(origin, connection_info, tmp_path) as collector:

            async def collect() -> list[list[str]]:
                return [
                    await collector.collect_player(
                        CollectorWork(player_id, tag, datetime.now(UTC)),
                        lane="ordinary", endpoints=("profile",),
                    )
                    for player_id, tag in players
                ]

            assert asyncio.run(collect()) == [["recorded"]] * 3
            finder = Finder(collector, hand_on=False, clock=clock)
            assert _steps(finder, 1) == [POLL_SECONDS]
            assert _found(connection_info) == [(THIS_GROUP, LEGEND_II, "#29JCRU8UY")]
            _first_read(connection_info, THIS_GROUP, ["#29JCRU8UY", "#QL9RVYJLY"])
            advance(timedelta(seconds=5))
            assert _steps(finder, 1) == [IDLE_SECONDS]
        assert _Provider.asked == list(answers)


def test_a_league_name_the_collector_learned_from_the_game_still_names_groups(
    database_url: str, tmp_path: Path
) -> None:
    """The game can rename a league. Once the collector has saved the new name
    from the game's league list, a profile using it names its group as
    before, whether collected for tracking or read to find a group: two real
    group tags, both of this week here. The finding read finds the second
    group, and the next step waits for its standings."""
    new_name = "Legend II League"

    def renamed(tag: str, group: str) -> tuple[int, bytes]:
        status, body = _profile(tag, LEGEND_II, group)
        tier = {"id": LEGEND_II, "name": new_name}
        return status, json.dumps({**json.loads(body), "leagueTier": tier}).encode()

    answers = {
        "#QL9RVYJLY": renamed("#QL9RVYJLY", THIS_GROUP),
        "#29JCRU8UY": renamed("#29JCRU8UY", LAST_GROUP),
    }
    with domain_database(database_url) as connection_info, _provider(answers) as origin:
        _list(connection_info, ("#29JCRU8UY", LEGEND_II))
        [tracked] = _players(connection_info, "#QL9RVYJLY")
        with psycopg.connect(connection_info) as connection:
            connection.execute(
                "INSERT INTO league_tier_lists (received_at, body) VALUES (%s, %s)", (WEEK, b"{}")
            )
            connection.execute(
                "INSERT INTO league_tiers (tier_id, name, first_list_at) VALUES (%s, %s, %s)",
                (LEGEND_II, new_name, WEEK),
            )
        clock, advance = _clock(FINDING)
        with _collector_with_groups(origin, connection_info, tmp_path) as collector:
            asyncio.run(league_tiers.load(collector))
            work = CollectorWork(tracked, "#QL9RVYJLY", datetime.now(UTC))
            assert asyncio.run(
                collector.collect_player(work, lane="ordinary", endpoints=("profile",))
            ) == ["recorded"]
            finder = Finder(collector, hand_on=False, clock=clock)
            assert _steps(finder, 1) == [POLL_SECONDS]
            assert _found(connection_info) == [(THIS_GROUP, LEGEND_II, "#QL9RVYJLY")]
            _first_read(connection_info, THIS_GROUP, ["#QL9RVYJLY"])
            advance(timedelta(seconds=5))
            assert _steps(finder, 2) == [0, POLL_SECONDS]
        assert _Provider.asked == ["#QL9RVYJLY", "#29JCRU8UY"]
        assert _found(connection_info) == [
            (LAST_GROUP, LEGEND_II, "#29JCRU8UY"), (THIS_GROUP, LEGEND_II, "#QL9RVYJLY"),
        ]


def _monday_world(connection_info: str) -> None:
    """Last week's Legend II and III final tables and the promotion list,
    once Monday's Reset collection has finished, so the scan may run."""
    _final_table(connection_info, LAST_GROUP, LEGEND_II,
                 {"#Y0UR8PRPQ": 3, "#29JCRU8UY": 4, "#QL9RVYJLY": 86})
    _final_table(connection_info, THIS_GROUP, LEGEND_III,
                 {"#2YL2R0QLU": 5, "#2JLLRC9UJ": 6, "#2VQ02CCV9": 86})
    _list(connection_info, ("#Y0UR8PRPQ", LEGEND_II), ("#29JCRU8UY", LEGEND_II),
          ("#2YL2R0QLU", LEGEND_III))
    with psycopg.connect(connection_info) as connection:
        connection.execute(
            "INSERT INTO collector_reset_sweeps (boundary_at, member_ids) VALUES (%s, '{}')",
            (WEEK,),
        )


MONDAY_ANSWERS = {
    "#Y0UR8PRPQ": _profile("#Y0UR8PRPQ", LEGEND_I),
    "#29JCRU8UY": _profile("#29JCRU8UY", LEGEND_II),
    "#2YL2R0QLU": _profile("#2YL2R0QLU", LEGEND_II),
}


def _scan(collector, now: datetime = WEEK + timedelta(minutes=70)) -> None:
    """The scan's batches, by default Monday's at 06:10: the old way of
    finding promotions. One batch for Legend II, one for Legend III, and a
    third finds nobody due."""
    admit = promotion_recheck.Admission(collector, 1000.0, clock=lambda: now)

    async def scenario() -> None:
        for _ in range(3):
            if not await promotion_recheck.check_batch(collector, admit, set()):
                return
        raise AssertionError("the scan's answers were not saved, so it asks again")

    asyncio.run(scenario())


def _tracking(connection_info: str) -> dict[str, list[tuple]]:
    """What decides Legend I tracking: players, their collection work and the list."""
    with psycopg.connect(connection_info) as connection:
        return {
            "players": connection.execute(
                "SELECT normalized_tag, active, eligibility_state, eligibility_due_at IS NOT NULL"
                " FROM players ORDER BY normalized_tag"
            ).fetchall(),
            "work": connection.execute(
                "SELECT kind, normalized_tag, status FROM collector_work ORDER BY normalized_tag"
            ).fetchall(),
            "list": connection.execute(
                "SELECT normalized_tag, league_tier_id, trophies, checked_at > %s"
                " FROM promotion_candidates ORDER BY normalized_tag",
                (WEEK,),
            ).fetchall(),
        }


def test_monday_saves_the_final_tables_and_proof_beside_the_scan_which_stays_in_charge(
    database_url: str, tmp_path: Path
) -> None:
    """Monday's final tables, the proof of their one promotion, then nothing
    before 18:00; the scan's answers sit beside them, and the scan hands its
    promoted player on."""
    with domain_database(database_url) as connection_info, _provider(MONDAY_ANSWERS) as origin:
        _monday_world(connection_info)
        with _collector_with_groups(origin, connection_info, tmp_path) as collector:
            _scan(collector)
            clock, _advance = _clock(WEEK + timedelta(hours=3))
            assert _steps(Finder(collector, hand_on=False, clock=clock), 3) == [0, 0, IDLE_SECONDS]
        assert _Provider.asked.count("#Y0UR8PRPQ") == 2
        assert _checks(connection_info) == [
            ("#29JCRU8UY", "legend_ii", None, "legend_ii"),
            ("#2JLLRC9UJ", "legend_iii", None, None),
            ("#2VQ02CCV9", "below_legend_iii", None, None),
            ("#2YL2R0QLU", "legend_ii", None, "legend_ii"),
            ("#QL9RVYJLY", "legend_iii", None, None),
            ("#Y0UR8PRPQ", "legend_i", "legend_i", "legend_i"),
        ]
        with psycopg.connect(connection_info) as connection:
            assert connection.execute(
                "SELECT normalized_tag FROM players WHERE eligibility_due_at IS NOT NULL"
            ).fetchall() == [("#Y0UR8PRPQ",)]


TESTDATA = Path(__file__).parents[1] / "testdata"
CAPTURED = {
    answer["name"]: answer for answer in json.loads(
        (TESTDATA / "league_group_answers_v1.json").read_text()
    )["answers"]
}
PROFILES = {
    profile["body"]["tag"]: (profile["status"], json.dumps(profile["body"]).encode())
    for profile in json.loads(
        (TESTDATA / "league_group_profiles_v1.json").read_text()
    )["profiles"]
}


def _save_captured(collector, connection_info: str, tmp_path: Path, name: str,
                   final: bool) -> list[str]:
    """One of the game's own group answers (``testdata/league_group_answers_v1.json``,
    the group reader's capture), saved for its group and week through the
    reader's own parsing and storage, with a spool that holds a whole group
    answer as the reader's does; returns the members it lists, in place
    order."""
    captured = CAPTURED[name]
    body = json.dumps(captured["body"]).encode()
    path = urlsplit(captured["path"])
    group, _, week = unquote(path.path).removeprefix("/v1/leaguegroup/").partition("/")
    asked = parse_qs(path.query)["playerTag"][0]
    with psycopg.connect(connection_info) as connection:
        group_id = connection.execute(
            "INSERT INTO league_groups (week_start, league_tier_id, group_tag, found_tag)"
            " VALUES (%s, %s, %s, %s) RETURNING id",
            (datetime.fromtimestamp(int(week), UTC), LEGEND_II, group, asked),
        ).fetchone()[0]
    spool = Spool(tmp_path / "group-spool", max_body_bytes=1 << 20)
    league_group_store.save_read(collector.database, spool, GroupRead(
        group_id, asked,
        datetime.strptime(captured["at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC),
        body, hashlib.sha256(body).hexdigest(), league_group_api.parse_group(body), final,
    ), None)
    return [member["playerTag"] for member in captured["body"]["members"]]


def _captured_week(name: str) -> datetime:
    week = unquote(urlsplit(CAPTURED[name]["path"]).path).rsplit("/", 1)[-1]
    return datetime.fromtimestamp(int(week), UTC)


def test_the_games_own_final_table_gives_each_member_the_league_their_place_gives(
    database_url: str, tmp_path: Path
) -> None:
    """A finished Legend II week's final table as the game wrote it: on
    Monday each of its 100 members gets the league their place gives, its
    top 3 get a profile read, and nothing more goes out before 18:00."""
    monday = _captured_week("group-legend-ii-last-week") + timedelta(days=7)
    members = [
        member["playerTag"] for member in CAPTURED["group-legend-ii-last-week"]["body"]["members"]
    ]
    answers = {tag: _profile(tag, LEGEND_I) for tag in members[:3]}
    with domain_database(database_url) as connection_info, _provider(answers) as origin:
        with _collector_with_groups(origin, connection_info, tmp_path) as collector:
            _save_captured(collector, connection_info, tmp_path, "group-legend-ii-last-week", True)
            clock, _advance = _clock(monday + timedelta(hours=3))
            assert _steps(Finder(collector, hand_on=False, clock=clock), 3) == [0, 0, IDLE_SECONDS]
        assert sorted(_Provider.asked) == sorted(members[:3])
        with psycopg.connect(connection_info) as connection:
            assert connection.execute(
                "SELECT player_tag, finals_league, proof_league FROM league_group_promotion_checks"
                " WHERE monday_at = %s ORDER BY player_tag",
                (monday,),
            ).fetchall() == sorted(
                (tag, "legend_i" if place <= 3 else "legend_ii" if place <= 85 else "legend_iii",
                 "legend_i" if place <= 3 else None)
                for place, tag in enumerate(members, 1)
            )


def test_the_games_own_group_answer_spares_a_finding_read_for_every_member_it_lists(
    database_url: str, tmp_path: Path
) -> None:
    """A Legend II group's first read as the game wrote it lists 100
    members: once it is saved, the finder reads none of them, though all
    are listed, and reads only a listed player outside the group (the
    capture's own non-member)."""
    name = "group-legend-ii-asked-by-own-member"
    outside = parse_qs(urlsplit(CAPTURED["group-legend-ii-asked-by-non-member"]["path"]).query)[
        "playerTag"
    ][0]
    answers = {outside: PROFILES[outside]}
    with domain_database(database_url) as connection_info, _provider(answers) as origin:
        with _collector_with_groups(origin, connection_info, tmp_path) as collector:
            members = _save_captured(collector, connection_info, tmp_path, name, False)
            assert outside not in members
            assert len(members) == 100
            _list(connection_info, *((tag, LEGEND_II) for tag in [*members, outside]))
            clock, _advance = _clock(_captured_week(name) + timedelta(hours=20))
            assert _steps(Finder(collector, hand_on=False, clock=clock), 2) == [0, IDLE_SECONDS]
        assert _Provider.asked == [outside]


def test_the_games_own_profiles_name_the_groups_the_finder_saves(
    database_url: str, tmp_path: Path
) -> None:
    """Four listed players' profiles as the game wrote them, with every
    number that could identify a player invented (the file's ``source`` says
    which): each Legend II or III profile names its group of the week, saved
    with its league; the Legend I profile, of a player promoted since the
    list was made, names none; and each read saves the league it proves. One
    batch reads all four, then the finder waits for the reader's first reads
    of #G0002 and #G0009, the groups the saved group answers read."""
    week = _captured_week("group-legend-ii-asked-by-own-member")
    with domain_database(database_url) as connection_info, _provider(PROFILES) as origin:
        _list(connection_info, ("#Q0000", LEGEND_II), ("#Q02LG", LEGEND_II),
              ("#Q0208", LEGEND_III), ("#Q02LC", LEGEND_II))
        with _collector_with_groups(origin, connection_info, tmp_path) as collector:
            clock, _advance = _clock(week + timedelta(hours=20))
            assert _steps(Finder(collector, hand_on=False, clock=clock), 2) == [0, POLL_SECONDS]
        assert sorted(_Provider.asked) == ["#Q0000", "#Q0208", "#Q02LC", "#Q02LG"]
        assert _found(connection_info, week) == [
            ("#G0002", LEGEND_II, "#Q0000"),
            ("#G0009", LEGEND_III, "#Q0208"),
            ("#G000C", LEGEND_II, "#Q02LG"),
        ]
        assert _checks(connection_info, week) == [
            ("#Q0000", None, "legend_ii", None),
            ("#Q0208", None, "legend_iii", None),
            ("#Q02LC", None, "legend_i", None),
            ("#Q02LG", None, "legend_ii", None),
        ]


def test_legend_i_tracking_is_unchanged_while_the_switch_is_off(
    database_url: str, tmp_path: Path
) -> None:
    """The finder reads #QL9RVYJLY, a member of last week's table off the
    promotion list, and finds it in Legend I; only the scan hands players on."""
    answers = {**MONDAY_ANSWERS, "#QL9RVYJLY": _profile("#QL9RVYJLY", LEGEND_I)}
    states = []
    for groups in (False, True):
        with domain_database(database_url) as connection_info, _provider(answers) as origin:
            _monday_world(connection_info)
            with _collector_with_groups(origin, connection_info, tmp_path, groups) as collector:
                _scan(collector)
                if groups:
                    clock, _advance = _clock(FINDING)
                    assert _steps(Finder(collector, hand_on=False, clock=clock), 4)[-1] == IDLE_SECONDS
                    assert "#QL9RVYJLY" in _Provider.asked
            states.append(_tracking(connection_info))
    assert states[0] == states[1]
    assert [row[0] for row in states[1]["players"]] == ["#Y0UR8PRPQ"]


@pytest.mark.parametrize("setup", ["switch on without a group key", "switch off", "switch on"])
def test_with_the_switch_on_the_finder_hands_on_promotions_and_the_scan_stops(
    database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str], setup: str,
) -> None:
    """Started as the collector starts them: the group key from its settings
    (``league_group_api.attach``), the scan, then the finder with the
    reader's quiet check. With the switch off, the scan in charge has asked
    everyone, which the finder waits for. Without a group key the scan stays
    in charge and hands its promoted player on."""
    now = WEEK + timedelta(hours=3)
    admission = promotion_recheck.Admission
    monkeypatch.setattr(
        promotion_recheck, "Admission",
        lambda collector, rate: admission(collector, rate, clock=lambda: now),
    )
    monkeypatch.setattr(promotion_recheck, "IDLE_SECONDS", 0.05)
    monkeypatch.setattr(league_group_finding, "IDLE_SECONDS", 0.05)
    monkeypatch.delenv("CLASHLENS_PROMOTION_RECHECK_PER_SECOND", raising=False)
    monkeypatch.delenv("CLASHLENS_LEAGUE_GROUPS_PER_SECOND", raising=False)
    monkeypatch.setenv(
        "CLASHLENS_LEAGUE_GROUP_API_KEY", "" if setup.endswith("key") else "normal-6=group-secret"
    )
    monkeypatch.setenv(
        "CLASHLENS_GROUP_PROMOTIONS_ENABLED", "false" if setup == "switch off" else "true"
    )
    with domain_database(database_url) as connection_info, _provider(MONDAY_ANSWERS) as origin:
        _monday_world(connection_info)
        if setup == "switch off":
            with psycopg.connect(connection_info) as connection:
                connection.execute(
                    "UPDATE promotion_candidates SET checked_at = %s", (WEEK + timedelta(hours=2),)
                )
        with _collector_with_groups(origin, connection_info, tmp_path, groups=False) as collector:
            league_group_api.attach(collector, lambda: now)
            retired = promotion_recheck.groups_decide(collector)

            async def scenario() -> None:
                stop = asyncio.Event()
                tasks = [
                    asyncio.create_task(promotion_recheck.run(collector, stop)),
                    asyncio.create_task(league_group_finding.run(
                        collector, stop, league_group_reader.quiet, clock=lambda: now
                    )),
                ]
                await asyncio.sleep(0.5)
                stop.set()
                await asyncio.wait_for(asyncio.gather(*tasks), timeout=2)

            asyncio.run(scenario())
        with psycopg.connect(connection_info) as connection:
            handed = connection.execute(
                "SELECT normalized_tag FROM players WHERE eligibility_due_at IS NOT NULL"
            ).fetchall()
            refreshed = connection.execute(
                "SELECT checked_at > %s FROM promotion_candidates WHERE normalized_tag = '#Y0UR8PRPQ'",
                (WEEK + timedelta(hours=2),),
            ).fetchone()
    scan_lines = [
        json.loads(line)["status"] for line in capsys.readouterr().out.splitlines()
        if json.loads(line)["event"] == "promotion_recheck"
    ]
    if setup == "switch on without a group key":
        assert (retired, sorted(_Provider.asked), handed) == (
            False, ["#29JCRU8UY", "#2YL2R0QLU", "#Y0UR8PRPQ"], [("#Y0UR8PRPQ",)]
        )
    elif setup == "switch off":
        assert (retired, _Provider.asked, handed, refreshed) == (
            False, ["#Y0UR8PRPQ"], [], (False,)
        )
    else:
        assert (scan_lines, _Provider.asked, handed, refreshed) == (
            ["retired"], ["#Y0UR8PRPQ"], [("#Y0UR8PRPQ",)], (True,)
        )


def _restarted_finder_asks(
    collector, start: datetime, *steps: datetime | Callable[[], None]
) -> list[str]:
    """Starts the finder with the reader's quiet check as a restarted
    collector does, forgetting the waits it remembered as done, at ``start``;
    then each step in turn, a moment its clock moves to or a change made while
    it runs; and returns what the game was asked."""
    collector.group_settled.clear()
    now = [start]
    idle = [0]
    report = league_group_finding.Finder.report

    async def counted(self) -> None:
        idle[0] += 1
        await report(self)

    async def settle() -> None:
        seen = idle[0]
        while idle[0] < seen + 2:
            await asyncio.sleep(0.01)

    async def scenario() -> None:
        stop = asyncio.Event()
        finder = asyncio.create_task(league_group_finding.run(
            collector, stop, league_group_reader.quiet, clock=lambda: now[0]
        ))
        await asyncio.wait_for(settle(), timeout=5)
        for step in steps:
            if isinstance(step, datetime):
                now[0] = step
            else:
                step()
            await asyncio.wait_for(settle(), timeout=5)
        stop.set()
        await asyncio.wait_for(finder, timeout=2)

    with mock.patch.object(league_group_finding.Finder, "report", counted):
        asyncio.run(scenario())
    return sorted(_Provider.asked)


MONDAY_AND_FINDING_READS = [
    "#29JCRU8UY", "#2JLLRC9UJ", "#2VQ02CCV9", "#2YL2R0QLU", "#QL9RVYJLY", "#Y0UR8PRPQ"
]


@pytest.mark.parametrize("groups_decide", [False, True])
def test_the_finder_keeps_the_readers_quiet_hours_and_the_scans_wait_unless_groups_decide(
    database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, groups_decide: bool
) -> None:
    """The reader's quiet check: nothing from 04:30 to 07:30 UTC, and from a
    Monday's 04:30 until the scan has asked everyone, past midnight, the next
    day's 07:30 and a restart, unless the scan is retired. The list is not
    yet asked this Monday, and a promotion waits for its proof. Each check
    reads every request the game has had so far in the test, repeats
    included. With the scan retired, Monday 08:00 sends the proof of last
    week's third place, Tuesday's run adds one finding read of each other
    member of last week's two groups, the listed players among them, and the
    restart at Tuesday 08:00 adds none. With the scan in charge, nothing goes
    out until the test marks everyone asked by the scan; the finder then
    starts in that run and sends the same requests."""
    monkeypatch.setattr(league_group_finding, "IDLE_SECONDS", 0.05)
    monkeypatch.delenv("CLASHLENS_PROMOTION_RECHECK_PER_SECOND", raising=False)
    if groups_decide:
        monkeypatch.setenv("CLASHLENS_GROUP_PROMOTIONS_ENABLED", "true")
    tuesday = WEEK + timedelta(days=1)
    with domain_database(database_url) as connection_info, _provider(MONDAY_ANSWERS) as origin:
        _monday_world(connection_info)
        with _collector_with_groups(origin, connection_info, tmp_path) as collector:
            assert _restarted_finder_asks(collector, WEEK + timedelta(hours=1)) == []
            assert _restarted_finder_asks(collector, WEEK + timedelta(hours=3)) == (
                ["#Y0UR8PRPQ"] if groups_decide else []
            )
            assert _restarted_finder_asks(
                collector, tuesday - timedelta(hours=4, minutes=30), tuesday + timedelta(hours=3)
            ) == (MONDAY_AND_FINDING_READS if groups_decide else [])
            assert _restarted_finder_asks(collector, tuesday + timedelta(hours=3)) == (
                MONDAY_AND_FINDING_READS if groups_decide else []
            )

            def scan_done() -> None:
                with psycopg.connect(connection_info) as connection:
                    connection.execute(
                        "UPDATE promotion_candidates SET checked_at = %s",
                        (tuesday + timedelta(hours=3),),
                    )

            assert _restarted_finder_asks(
                collector, tuesday + timedelta(hours=3), scan_done
            ) == MONDAY_AND_FINDING_READS


SEASON_END = datetime(2026, 11, 30, 5, tzinfo=UTC)


def test_the_finder_waits_through_the_next_day_until_a_season_end_board_is_final(
    database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reader's quiet check after a Season's last Reset, also with the
    scan retired: nothing until that Daily board is final, with no correction
    waiting for its next rebuild, past midnight, the next day's 07:30 and a
    restart. Legend I collected that Reset, so its board is awaited; it is
    published with none of its Reset's work left, but a day saved after its
    deadline queued a correction for the next rebuild. When the correction
    finishes while the finder waits, it reads in that run."""
    assert is_season_boundary(SEASON_END)
    monkeypatch.setattr(league_group_finding, "IDLE_SECONDS", 0.05)
    monkeypatch.setenv("CLASHLENS_GROUP_PROMOTIONS_ENABLED", "true")
    tuesday = SEASON_END + timedelta(days=1)
    with domain_database(database_url) as connection_info, _provider(MONDAY_ANSWERS) as origin:
        _list(connection_info, ("#29JCRU8UY", LEGEND_II))
        with psycopg.connect(connection_info) as connection:
            connection.execute(
                "INSERT INTO collector_reset_sweeps (boundary_at, member_ids) VALUES (%s, '{}')",
                (SEASON_END,),
            )
            connection.execute(
                """
                WITH board AS (
                    INSERT INTO leaderboard_snapshots (
                        snapshot_kind, boundary_at, version, ordering_rule_version,
                        freshness_rule_version, state, measured_coverage, stale_entry_count
                    ) VALUES ('frozen', %s, 1, 'ordering-v1', 'freshness-v1', 'published', 1.0, 0)
                    RETURNING id, boundary_at
                ), generation AS (
                    INSERT INTO boundary_publication_generations (
                        boundary_at, generation, ordering_rule_version, freshness_rule_version,
                        expected_population_count, expected_population_hash, target_at,
                        snapshot_id, snapshot_state
                    )
                    SELECT boundary_at, 1, 'ordering-v1', 'freshness-v1', 1, repeat('c', 64),
                           boundary_at, id, 'published'
                    FROM board
                    RETURNING id, boundary_at
                )
                INSERT INTO boundary_publication_corrections
                    (boundary_at, source_generation_id, affected_artifacts)
                SELECT boundary_at, id, ARRAY['snapshot'] FROM generation
                """,
                (SEASON_END,),
            )
        with _collector_with_groups(origin, connection_info, tmp_path) as collector:
            assert _restarted_finder_asks(
                collector, tuesday - timedelta(hours=4, minutes=30), tuesday + timedelta(hours=3)
            ) == []

            def correction_done() -> None:
                with psycopg.connect(connection_info) as connection:
                    connection.execute(
                        "UPDATE boundary_publication_corrections"
                        " SET state = 'finalized', finalized_at = clock_timestamp()"
                    )

            assert _restarted_finder_asks(collector, tuesday + timedelta(hours=3)) == []
            assert _restarted_finder_asks(
                collector, tuesday + timedelta(hours=3), correction_done
            ) == ["#29JCRU8UY"]


@pytest.mark.parametrize(
    "held_back_by", ["Legend I's outage pause", "a key the game refused", "no start in time"]
)
def test_a_request_no_key_started_costs_no_read_and_pauses_finding(
    database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, held_back_by: str
) -> None:
    """With a cap of one read, a charged or failed request would end the
    week's finding. Held back by Legend I's outage pause, a key the game
    refused, or the reader's requests holding the key past the client's wait
    for a start, the finder asks nothing and pauses; a restarted finder still
    has the read and the player's tries."""
    monkeypatch.setattr(league_group_finding, "READ_CAP", 1)
    with domain_database(database_url) as connection_info, _provider(MONDAY_ANSWERS) as origin:
        _list(connection_info, ("#29JCRU8UY", LEGEND_II))
        clock, _advance = _clock(FINDING)
        with _collector_with_groups(origin, connection_info, tmp_path) as collector:
            working = collector.group_keys, collector.group_client
            outage = collector.client.provider_outage
            if held_back_by == "Legend I's outage pause":
                collector.group_keys = KeyPool(
                    [ApiKey("normal-6", "group-secret")], starts_per_second=10,
                    concurrency_per_key=4, before_start=league_group_api.gate(collector, clock),
                )
                for _failure in range(outage.threshold):
                    outage.record(failed=True, probe=False)
            elif held_back_by == "a key the game refused":
                collector.group_keys = KeyPool(
                    [ApiKey("normal-6", "group-secret")], starts_per_second=10,
                    concurrency_per_key=4,
                )
                collector.group_keys.quarantine("normal-6")
            else:
                collector.group_keys = KeyPool(
                    [ApiKey("normal-6", "group-secret")], starts_per_second=10,
                    concurrency_per_key=4, before_start=lambda: asyncio.sleep(1),
                )
                collector.group_client = OfficialApiClient(
                    origin, allow_insecure_test_origin=True, max_body_bytes=4096,
                    total_timeout_seconds=0.2,
                )
            finder = Finder(collector, hand_on=False, clock=clock)
            assert _steps(finder, 3) == [IDLE_SECONDS] * 3
            assert _Provider.asked == []
            if outage.active:
                outage.record(failed=False, probe=False)
            collector.group_keys, collector.group_client = working
            assert _steps(Finder(collector, hand_on=False, clock=clock), 2) == [0, IDLE_SECONDS]
        assert _Provider.asked == ["#29JCRU8UY"]


@pytest.mark.parametrize("groups", [False, True])
def test_a_profile_week_no_date_can_hold_costs_the_group_not_the_scan_answer(
    database_url: str, tmp_path: Path, groups: bool
) -> None:
    """A profile's week in milliseconds, not seconds, a year past any date's
    range, saves no group, and the scan still lists its answer."""
    status, body = _profile("#29JCRU8UY", LEGEND_II, THIS_GROUP)
    profile = {**json.loads(body), "currentLeagueSeasonId": int(WEEK.timestamp()) * 1000}
    answers = {"#29JCRU8UY": (status, json.dumps(profile).encode())}
    with domain_database(database_url) as connection_info, _provider(answers) as origin:
        _list(connection_info, ("#29JCRU8UY", LEGEND_II))
        with psycopg.connect(connection_info) as connection:
            connection.execute(
                "INSERT INTO collector_reset_sweeps (boundary_at, member_ids) VALUES (%s, '{}')",
                (WEEK,),
            )
        with _collector_with_groups(origin, connection_info, tmp_path, groups) as collector:
            _scan(collector, FINDING)
        with psycopg.connect(connection_info) as connection:
            listed = connection.execute(
                "SELECT league_tier_id, checked_at > %s FROM promotion_candidates", (WEEK,)
            ).fetchall()
        assert listed == [(LEGEND_II, True)]
        assert _found(connection_info) == []
        assert _checks(connection_info) == (
            [("#29JCRU8UY", None, None, "legend_ii")] if groups else []
        )
