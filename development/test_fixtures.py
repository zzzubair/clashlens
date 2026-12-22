from __future__ import annotations

import hashlib
import json
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote

import pytest

from development.fixtures import (
    ARCHIVE_MARKER_BODY,
    ARCHIVE_MARKER_KEY,
    ArchiveHandler,
    ClashHandler,
    group_member_tags,
    group_tag_for,
    legend_trophies,
    profile_payload,
    ranking_payload,
    season_opening_attack_time,
    tags_for,
)


def test_synthetic_populations_are_unique_and_feed_a_complete_ranking() -> None:
    small = tags_for(200)
    capacity = tags_for(12_500)

    assert small[0] == "#2PP"
    assert len(set(capacity)) == 12_500
    assert capacity[:200] == small
    ranking = ranking_payload(small)
    assert len(ranking["items"]) == 200  # type: ignore[arg-type]


def test_profiles_keep_the_weekly_previous_id_regression_case() -> None:
    profile = profile_payload("#2PP", 0)

    assert profile["leagueTier"] == {"id": 105000036, "name": "Legend I"}
    assert profile["currentLeagueSeasonId"] - profile["previousLeagueSeasonId"] == (
        7 * 24 * 60 * 60
    )


def test_fake_profiles_carry_the_counts_the_collector_watches() -> None:
    # The collector fetches a battle log only when trophies, attackWins,
    # defenseWins or the Unbreakable achievement change, or a profile lacks
    # them, so the fake API must send them and keep them still between battles.
    population = tags_for(200)
    handler = type(
        "TestClashHandler",
        (ClashHandler,),
        {
            "population": population,
            "tag_indexes": {tag: i for i, tag in enumerate(population)},
            "trial_mutations": {},
            "trial_mutation_ticks": {},
        },
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    origin = f"http://127.0.0.1:{server.server_port}"
    authorization = {"Authorization": "Bearer synthetic-key"}

    def counts(modes: dict[str, str] | None = None) -> tuple[object, ...]:
        if modes:
            mutate = urllib.request.Request(
                f"{origin}/_trial/mutate",
                data=json.dumps({"tag": "#2PP", "modes": modes}).encode(),
                headers=authorization,
                method="POST",
            )
            urllib.request.urlopen(mutate).close()
        request = urllib.request.Request(
            f"{origin}/v1/players/%232PP", headers=authorization
        )
        with urllib.request.urlopen(request) as response:
            profile = json.load(response)
        return (
            profile["trophies"],
            profile["attackWins"],
            profile["defenseWins"],
            [
                item["value"]
                for item in profile["achievements"]
                if item["name"] == "Unbreakable" and item["village"] == "home"
            ],
        )

    try:
        quiet = counts()
        expected = profile_payload("#2PP", 0)
        assert quiet == (expected["trophies"], expected["attackWins"], 0, [1_767])
        assert counts({"profile": "ignored"}) == quiet
        assert counts({"profile": "relevant"}) == (quiet[0] + 1, *quiet[1:])
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()


def test_season_opening_day_trophies_are_ones_its_attack_explains() -> None:
    # Clash Lens hides first-day trophies that are not 5,000 plus at most 40
    # per battle recorded that day, so the fake players must follow suit.
    opening = datetime(2026, 10, 5, 5, tzinfo=UTC)
    ordinary = datetime(2026, 10, 6, 12, tzinfo=UTC)

    assert legend_trophies(0, opening) == 5_000
    assert season_opening_attack_time(opening) is None
    later = opening.replace(hour=12)
    attack_at = season_opening_attack_time(later)
    assert attack_at is not None and opening < attack_at < later
    assert [legend_trophies(index, later) for index in (0, 1, 40, 199)] == [
        5_040, 5_039, 5_000, 5_000
    ]
    assert season_opening_attack_time(ordinary) is None
    assert legend_trophies(0, ordinary) == 7_000


def test_clash_fixture_serves_rankings_profiles_and_verification() -> None:
    population = tags_for(200)
    handler = type(
        "TestClashHandler",
        (ClashHandler,),
        {
            "population": population,
            "tag_indexes": {tag: i for i, tag in enumerate(population)},
        },
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    origin = f"http://127.0.0.1:{server.server_port}"
    authorization = {"Authorization": "Bearer synthetic-key"}
    try:
        ranking_request = urllib.request.Request(
            f"{origin}/v1/locations/global/rankings/players", headers=authorization
        )
        with urllib.request.urlopen(ranking_request) as response:
            ranking = json.load(response)
        assert len(ranking["items"]) == 200

        profile_request = urllib.request.Request(
            f"{origin}/v1/players/%232PP", headers=authorization
        )
        with urllib.request.urlopen(profile_request) as response:
            profile = json.load(response)
        assert profile["name"] == "Synthetic Clasher 001"

        reset_request = urllib.request.Request(
            f"{origin}/_trial/reset",
            data=b"",
            headers=authorization,
            method="POST",
        )
        with urllib.request.urlopen(reset_request) as response:
            assert json.load(response)["generation"] == 1
        for _request in range(2):
            with urllib.request.urlopen(profile_request) as response:
                assert json.load(response)["_trialGeneration"] == 1
        stats_request = urllib.request.Request(
            f"{origin}/_trial/stats", headers=authorization
        )
        with urllib.request.urlopen(stats_request) as response:
            stats = json.load(response)
        assert stats["profile"]["requests"] == 2
        assert stats["profile"]["revisited_players"] == 1

        verification_request = urllib.request.Request(
            f"{origin}/v1/players/%232PP/verifytoken",
            data=b'{"token":"VERIFY-2PP"}',
            headers={**authorization, "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(verification_request) as response:
            assert json.load(response) == {
                "tag": "#2PP", "token": "VERIFY-2PP", "status": "ok"
            }
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()


def test_fake_game_serves_league_groups_the_reader_can_save() -> None:
    """The fake game service answers /v1/leaguegroup the way the game does, so
    the Legend II and III group reader runs against it locally (spec part 6)."""
    handler = type("TestClashHandler", (ClashHandler,), {"population": tags_for(10)})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    group = group_tag_for(4321)
    members = group_member_tags(group)
    now = datetime.now(UTC)
    monday_reset = (now - timedelta(days=now.weekday())).replace(
        hour=5, minute=0, second=0, microsecond=0
    )
    if monday_reset > now:
        monday_reset -= timedelta(days=7)
    last_week = int((monday_reset - timedelta(days=7)).timestamp())

    def ask(week: int, player: str | None) -> tuple[int, bytes]:
        query = "" if player is None else f"?playerTag={quote(player)}"
        request = urllib.request.Request(
            f"{handler_origin}/v1/leaguegroup/{quote(group)}/{week}{query}",
            headers={"Authorization": "Bearer synthetic-key"},
        )
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as error:
            return error.code, error.read()

    handler_origin = f"http://127.0.0.1:{server.server_port}"
    try:
        status, body = ask(last_week, members[17])
        assert status == 200
        answer = json.loads(body)
        assert {member["playerTag"] for member in answer["members"]} == set(members)
        trophies = [member["leagueTrophies"] for member in answer["members"]]
        assert trophies == sorted(trophies, reverse=True)
        assert [entry["opponentPlayerTag"] for entry in answer["attackLogs"]] == [members[18]]
        assert [entry["opponentPlayerTag"] for entry in answer["defenseLogs"]] == [members[16]]
        assert ask(last_week, members[17]) == (status, body)

        assert ask(last_week, None)[0] == 400
        assert ask(last_week + 24 * 60 * 60, members[17])[0] == 500
        assert ask(int(monday_reset.timestamp()) + 7 * 24 * 60 * 60, members[17])[0] == 500
        status, body = ask(last_week, group_member_tags(group_tag_for(4322))[0])
        assert status == 200
        outside = json.loads(body)
        assert [member["playerTag"] for member in outside["members"]] == [
            member["playerTag"] for member in answer["members"]
        ]
        assert outside["attackLogs"] == outside["defenseLogs"] == []
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()


def test_disk_archive_persists_bytes_and_refuses_an_overwrite(tmp_path: Path) -> None:
    marker = tmp_path / ARCHIVE_MARKER_KEY
    marker.parent.mkdir(parents=True)
    marker.write_bytes(ARCHIVE_MARKER_BODY)
    handler = type("TestArchiveHandler", (ArchiveHandler,), {"root": tmp_path})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    body = b'{"synthetic":true}'
    digest = hashlib.sha256(body).hexdigest()
    url = f"http://127.0.0.1:{server.server_port}/evidence/sha256/{digest[:2]}/{digest}"
    try:
        request = urllib.request.Request(
            url,
            data=body,
            method="PUT",
            headers={"If-None-Match": "*"},
        )
        with urllib.request.urlopen(request) as response:
            assert response.status == 200
        with urllib.request.urlopen(url) as response:
            assert response.read() == body
            assert response.headers["X-Amz-Meta-Sha256"] == digest
            assert parsedate_to_datetime(response.headers["Last-Modified"])
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(request)
        assert error.value.code == 412
        overwrite = urllib.request.Request(url, data=b"different", method="PUT")
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(overwrite)
        assert error.value.code == 412
        with urllib.request.urlopen(url) as response:
            assert response.read() == body
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()


@pytest.mark.parametrize("duplicate_body", [b"", b"different"])
@pytest.mark.parametrize("headers", [{}, {"If-None-Match": "*"}])
def test_refused_archive_upload_keeps_connection_usable(
    tmp_path: Path, duplicate_body: bytes, headers: dict[str, str]
) -> None:
    handler = type("TestArchiveHandler", (ArchiveHandler,), {"root": tmp_path})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    connection = HTTPConnection("127.0.0.1", server.server_port, timeout=2)
    original = b'{"synthetic":true}'
    try:
        connection.request("PUT", "/evidence/original", body=original)
        response = connection.getresponse()
        assert response.status == 200
        response.read()
        socket = connection.sock

        connection.request(
            "PUT", "/evidence/original", body=duplicate_body, headers=headers
        )
        response = connection.getresponse()
        assert response.status == 412
        response.read()
        assert connection.sock is socket

        connection.request("GET", "/evidence/original")
        response = connection.getresponse()
        assert response.status == 200, response.reason
        assert response.read() == original
        assert connection.sock is socket

        connection.request("PUT", "/evidence/next", body=b"next upload")
        response = connection.getresponse()
        assert response.status == 200
        response.read()
        assert (tmp_path / "next").read_bytes() == b"next upload"
        assert connection.sock is socket
    finally:
        connection.close()
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()


def test_fixture_service_exits_cleanly_on_stop_signal() -> None:
    # Unhandled, SIGTERM is ignored by a container's first process, so podman
    # waited 30s and then killed every fake service.
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    service = subprocess.Popen(
        [sys.executable, Path(__file__).with_name("fixtures.py"), "clash"]
        + ["--port", str(port), "--players", "1"]
    )
    try:
        deadline = time.monotonic() + 10
        while True:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=1).close()
                break
            except OSError:
                assert service.poll() is None and time.monotonic() < deadline
                time.sleep(0.05)
        service.send_signal(signal.SIGTERM)
        assert service.wait(timeout=5) == 0
    finally:
        service.kill()
        service.wait()
