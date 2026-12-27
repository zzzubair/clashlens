"""The collector saving change groups repeats without losing proof or recovery."""

from __future__ import annotations

import asyncio
import json
from contextlib import closing
from datetime import datetime, timedelta

import psycopg
import pytest
from collector_db_postgres_support import _player
from collector_support import _collector
from domain_test_support import _as_role, domain_database
from reset_scenarios_postgres_support import (
    SEASON,
    Battle,
    Player,
    _even,
    _ranked,
    _story,
    day,
)

from clashlens import game_rankings, league_week, unchanged_answers
from clashlens.collector_commits import HandoffRecoveryRequired
from clashlens.collector_db import CollectorDatabase, CollectorWork
from clashlens.collector_http import FetchedResponse
from clashlens.collector_uploads import claim_upload, complete_upload
from clashlens.spool import Spool

LATE, STEADY = TAGS = ("#2PP", "#8PP")


class _Game:
    at: datetime
    bodies: dict[str, bytes]

    async def fetch_player(self, pool, tag, endpoint):
        return FetchedResponse(endpoint, self.bodies[tag], 200, self.at, self.at, "regular-1", {})


def _poll(collector, ids, at, bodies, endpoint="profile"):
    collector.client.at, collector.client.bodies = at, bodies

    async def run():
        return await asyncio.gather(*(
            collector.collect_player(CollectorWork(ids[tag], tag, at),
                                     lane="ordinary", endpoints=(endpoint,))
            for tag in bodies
        ))

    assert asyncio.run(run()) == [["recorded"]] * len(bodies)


def _transactions(info):
    """PostgreSQL marks each written row with the transaction that wrote it."""
    with psycopg.connect(info) as connection:
        return connection.execute(
            "SELECT count(DISTINCT xmin::text), sum(request_count),"
            " (SELECT count(*) FROM collector_observations WHERE collector_version = 'test')"
            " FROM collector_response_state"
        ).fetchone()


def _archive(database, spool, archive_server):
    """Upload what is saved, as production does: only an archived answer groups."""
    while claim := claim_upload(database, owner="uploader"):
        archive_server[3].objects[claim.spool_key] = spool.verify(claim.response_hash, claim.byte_size)
        complete_upload(database, claim, archive_reference=f"s3://evidence/{claim.spool_key}",
                        archive_instance_id="fixture-instance")


def _country_lists(database, reset):
    """The game's own French and US lists, saved and read back as {tag: trophies}."""
    for tag, total, wins, location in (
        (LATE, 5212, 7, (32000087, "FR")), (STEADY, 5200, 6, (32000249, "US")),
    ):
        body = json.dumps({"items": [{"tag": tag, "trophies": total, "attackWins": wins,
                                      "previousRank": 1}]}).encode()
        response = FetchedResponse("rankings", body, 200, reset, reset, "regular-1", {})
        game_rankings.save_pull(database, reset, "country", location, reset, response, None)
    countries = game_rankings.previous_lists(database, reset + timedelta(days=1))
    assert len(countries) == 2
    return {r.tag: r.trophies for rows in countries.values() for r in rows[:200]}


def test_grouped_logs_prove_the_reset_on_the_published_board(
    database_url, tmp_path, archive_server, monkeypatch,
):
    """A repeat must cover the reading which finally includes Tuesday's last attack."""
    reset = day(10)
    with (
        domain_database(database_url) as info,
        closing(Spool(tmp_path / "spool", max_body_bytes=4 << 20)) as spool,
        closing(CollectorDatabase(_as_role(info, "clashlens_collector"))) as database,
    ):
        story = _story(info, archive_server, monkeypatch, *TAGS)
        for player in story.players.values():
            player.battles = _even(day(8)) + _even(day(9))
        story.players[LATE].battles.append(Battle(reset - timedelta(hours=3), 12, True))
        for boundary in (day(8), day(9), reset):
            story.reset(boundary, dict.fromkeys(TAGS, (5200, SEASON)))
        first = story.served_board(reset)
        assert {e["tag"]: e["confidence"] for e in first["entries"]}[LATE] == "uncertain"
        with psycopg.connect(info) as connection:
            ids = dict(connection.execute("SELECT normalized_tag, id FROM players"))
        collector = _collector(spool, database, _Game())
        logs = {tag: player.log(reset) for tag, player in story.players.items()}
        _poll(collector, ids, reset + timedelta(minutes=6), logs, "battle_log")
        _archive(database, spool, archive_server)
        _poll(collector, ids, reset + timedelta(minutes=8), logs, "battle_log")
        story.run_worker()
        story.read(LATE, reset + timedelta(minutes=10), 5212)
        _poll(collector, ids, reset + timedelta(minutes=11), logs, "battle_log")
        grouped = _transactions(info)
        with psycopg.connect(info) as connection:
            pending = {row[0] for row in connection.execute(
                "SELECT input_json->>'trigger' FROM python_processing_jobs"
                " WHERE input_json->>'player_id' = %s AND status = 'pending'", (str(ids[LATE]),))}
        assert {"battle_log_check", "reset_proof"} <= pending
        story.wait(timedelta(hours=1))
        assert story.unfinished_jobs() == []
        board = story.served_board(reset)
        assert {entry["confidence"] for entry in board["entries"]} == {"confirmed"}
        countries = _country_lists(database, reset)
        assert _ranked(board) == countries
        print("Reset: uncertain to confirmed", _ranked(board), "countries", countries,
              "pending", sorted(pending), "transactions, polls, first logs", grouped)
        assert grouped == (1, 6, 2)


def test_a_repeated_log_is_not_read_again_and_its_next_battle_reaches_the_board(
    database_url, tmp_path, archive_server, monkeypatch,
):
    """The ask: stop decoding a battle log identical to the last one saved.
    Tuesday's last attack is missing from two repeats, then has to count."""
    reset = day(10)
    with (
        domain_database(database_url) as info,
        closing(Spool(tmp_path / "spool", max_body_bytes=4 << 20)) as spool,
        closing(CollectorDatabase(_as_role(info, "clashlens_collector"))) as database,
    ):
        story = _story(info, archive_server, monkeypatch, *TAGS)
        for player in story.players.values():
            player.battles = _even(day(8)) + _even(day(9))
        for boundary in (day(8), day(9)):
            story.reset(boundary, dict.fromkeys(TAGS, (5200, SEASON)))
        story.reset(reset, {LATE: (5212, SEASON), STEADY: (5200, SEASON)})
        with psycopg.connect(info) as connection:
            ids = dict(connection.execute("SELECT normalized_tag, id FROM players"))
        collector = _collector(spool, database, _Game())
        logs = {tag: player.log(reset) for tag, player in story.players.items()}
        _poll(collector, ids, reset + timedelta(minutes=6), logs, "battle_log")
        _archive(database, spool, archive_server)
        story.wait(timedelta(hours=1))
        before = {e["tag"]: e["confidence"] for e in story.served_board(reset)["entries"]}
        decoded, loads = [], json.loads
        with monkeypatch.context() as watched:
            watched.setattr(json, "loads",
                            lambda body, **options: decoded.append(body) or loads(body, **options))
            for minutes in (8, 10):
                _poll(collector, ids, reset + timedelta(minutes=minutes), logs, "battle_log")
            repeats = sum(body in logs.values() for body in decoded)
            story.players[LATE].battles.append(Battle(reset - timedelta(hours=3), 12, True))
            newer = {LATE: story.players[LATE].log(reset)}
            _poll(collector, ids, reset + timedelta(minutes=12), newer, "battle_log")
        _archive(database, spool, archive_server)
        story.wait(timedelta(hours=1))
        assert story.unfinished_jobs() == []
        board = story.served_board(reset)
        after = {e["tag"]: e["confidence"] for e in board["entries"]}
        print("Repeats decoded", repeats, "new log decoded", newer[LATE] in decoded,
              "polls and logs", _transactions(info)[1:], "board", before, after, _ranked(board))
        assert (repeats, newer[LATE] in decoded) == (0, True)
        assert _transactions(info)[1:] == (7, 3)
        assert (before[LATE], set(after.values())) == ("uncertain", {"confirmed"})
        assert _ranked(board) == _country_lists(database, reset) == {LATE: 5212, STEADY: 5200}


def test_first_day_and_monday_answers_are_not_ordinary_repeats(database_url, tmp_path, monkeypatch):
    """Each new day extends retention and the first clear Monday profile stands alone."""
    monkeypatch.setenv("CLASHLENS_PROFILE_EXTRAS_ENABLED", "true")
    monday = day(8)
    before = monday - timedelta(hours=6)
    with (
        domain_database(database_url) as info,
        closing(Spool(tmp_path / "spool", max_body_bytes=4 << 20)) as spool,
        closing(CollectorDatabase(_as_role(info, "clashlens_collector"))) as database,
    ):
        ids = {tag: _player(info, tag, now=before) for tag in TAGS}
        collector = _collector(spool, database, _Game())
        profiles = {tag: Player(tag).profile(5200, SEASON) for tag in TAGS}
        _poll(collector, ids, before, profiles)
        _poll(collector, ids, before + timedelta(minutes=2), profiles)
        assert _transactions(info) == (2, 4, 2)
        _poll(collector, ids, monday, profiles)
        with psycopg.connect(info) as connection:
            assert connection.execute(
                "SELECT DISTINCT latest_sighting_at FROM collector_response_uploads"
            ).fetchall() == [(monday,)]
        after = monday + league_week.LEAGUE_DISPLAY_WINDOW
        _poll(collector, ids, after, profiles)
        assert _transactions(info) == (2, 8, 4)
        details = {tag: json.dumps({**json.loads(body), "townHallLevel": 18}).encode()
                   for tag, body in profiles.items()}
        _poll(collector, ids, after + timedelta(minutes=2), details)
        with psycopg.connect(info) as connection:
            assert connection.execute(
                "SELECT count(*) FROM player_profile_extras WHERE details->>'townHallLevel' = '18'"
            ).fetchone() == (2,)
        assert _transactions(info) == (1, 10, 4)
        details[LATE] = Player(LATE).profile(5240, SEASON)
        _poll(collector, ids, after + timedelta(minutes=4), details)
        print("Monday: two original profiles, two weekly proofs, one trophy change", _transactions(info))
        assert _transactions(info) == (2, 12, 5)


def test_failed_group_falls_back_and_a_saved_retry_survives_restart(database_url, tmp_path, monkeypatch):
    """Reject the group after writing both rows. Interrupt a disk retry after commit."""
    at = day(10) + timedelta(hours=3)
    profiles = {tag: Player(tag).profile(5200, SEASON) for tag in TAGS}
    with domain_database(database_url) as info:
        ids = {tag: _player(info, tag, now=at) for tag in TAGS}
        with (
            closing(Spool(tmp_path / "spool", max_body_bytes=4 << 20)) as spool,
            closing(CollectorDatabase(info)) as database,
        ):
            collector = _collector(spool, database, _Game())
            _poll(collector, ids, at, profiles)
            _poll(collector, ids, at + timedelta(minutes=2), profiles)
            commit_group = unchanged_answers._confirm_together

            def disconnect(database, answers):
                commit_group(database, answers)
                raise psycopg.OperationalError("connection lost after commit")

            with monkeypatch.context() as lost:
                lost.setattr(unchanged_answers, "_confirm_together", disconnect)
                _poll(collector, ids, at + timedelta(minutes=3), profiles)
            assert _transactions(info) == (1, 6, 2)
            with psycopg.connect(info) as connection:
                connection.execute("""
                    CREATE FUNCTION reject_group() RETURNS trigger LANGUAGE plpgsql AS $$
                    BEGIN
                        IF (SELECT count(*) FROM counted) > 1 THEN RAISE EXCEPTION 'group failed'; END IF;
                        RETURN NULL;
                    END $$;
                    CREATE TRIGGER reject_group AFTER UPDATE ON collector_response_state
                    REFERENCING NEW TABLE AS counted FOR EACH STATEMENT EXECUTE FUNCTION reject_group()
                """)
            _poll(collector, ids, at + timedelta(minutes=4), profiles)
            assert collector.outcomes.get("confirm_together_failed") == 2
            assert _transactions(info) == (2, 8, 2)
            save = database.record_response

            def interrupted(handoff):
                save(handoff)
                raise OSError("lost acknowledgment")

            monkeypatch.setattr(database, "record_unchanged_response", lambda answer: False)
            monkeypatch.setattr(database, "record_response", interrupted)
            with pytest.raises(HandoffRecoveryRequired):
                _poll(collector, ids, at + timedelta(minutes=6), {LATE: profiles[LATE]})
            assert len(spool.iter_handoffs()) == 1
        with (
            closing(Spool(tmp_path / "spool", max_body_bytes=4 << 20)) as spool,
            closing(CollectorDatabase(info)) as database,
        ):
            restarted = _collector(spool, database, _Game())
            assert asyncio.run(restarted.commits.recover()) == 1
            assert asyncio.run(restarted.commits.recover()) == 0
            assert spool.iter_handoffs() == []
            assert _transactions(info) == (2, 9, 2)
            _poll(restarted, ids, at + timedelta(minutes=8), profiles)
            print("Lost reply: counted once; rejected group: two saves; restart: replayed once, pending 0;",
                  "transactions, polls, originals", _transactions(info))
            assert _transactions(info) == (2, 11, 2)
