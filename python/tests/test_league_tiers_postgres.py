"""Daily league names: replay the game's list and the November rename through a published board."""

from __future__ import annotations

import asyncio
import json
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from collector_db_postgres_support import _player
from discord_bot_postgres_support import DISCORD_ID, _account, _verify
from domain_test_support import as_api_role, domain_database, store_observation
from reconciliation_postgres_support import PROFILE_FIXTURE, _processor
from reset_scenarios_postgres_support import SEASON, _even, _story, day
from reset_settlement_collection_postgres_support import _collector
from test_game_rankings_postgres import (
    LOCATIONS,
    MORNINGS,
    _country,
    _database,
    _day,
    _Game,
    _game,
    _saved,
)

from clashlens import (
    api_overlays,
    collector_http,
    game_rankings,
    league_tiers,
    profile,
    promotion_recheck,
)
from clashlens.api_db import ApiDatabase
from clashlens.collector_db import CollectorWork

LIST = "/v1/leaguetiers"
SWITCH = "CLASHLENS_LEAGUE_TIERS_ENABLED"
MORNING = day(15) + timedelta(hours=3)
FALLBACK = day(16) - timedelta(minutes=90)
RENAME = day(15) + timedelta(hours=7, minutes=31)
TAG = "#9PP"
PLAYER = "/v1/players/%239PP"


@pytest.fixture
def catalogue(monkeypatch):
    class Clock(datetime):
        offset = datetime.now(UTC) - MORNING

        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) - cls.offset

    monkeypatch.setattr(collector_http, "datetime", Clock)
    monkeypatch.setattr(league_tiers, "datetime", Clock)
    monkeypatch.setenv(SWITCH, "true")
    return PROFILE_FIXTURE.with_name("league_tiers.json").read_bytes()


@contextmanager
def _reader(info, origin, tmp_path):
    with closing(_database(info)) as database:
        collector = _collector(origin, database, tmp_path)
        collector.client.max_body_bytes = 262144
        with closing(collector.spool):
            yield collector


def test_one_request_per_legend_day_without_a_waiting_name_even_after_restart_or_failure(
    database_url, tmp_path, monkeypatch, catalogue, capsys
):
    """The normal daily read has no retries. Only a pending rename can request more."""
    answers = {LIST: (200, catalogue)}
    expected = {(item["id"], item["name"]) for item in json.loads(catalogue)["items"]}
    with domain_database(database_url) as info, _game(answers) as origin:
        with _reader(info, origin, tmp_path) as first:
            asyncio.run(league_tiers.refresh(first, MORNING - timedelta(hours=2)))
            asyncio.run(league_tiers.refresh(first, MORNING))
            assert not _Game.asked
            asyncio.run(league_tiers.refresh(first, FALLBACK))
        with _reader(info, origin, tmp_path) as restarted:
            async def days():
                await league_tiers.refresh(restarted, FALLBACK + timedelta(minutes=10))
                assert _Game.asked == [LIST]
                await league_tiers.refresh(restarted, FALLBACK + timedelta(days=1))
                assert _Game.asked == [LIST] * 2
                partial = json.loads(catalogue)
                partial["items"].pop()
                partial["items"][0]["name"] = "Legend League"
                answers[LIST] = 200, json.dumps(partial).encode()
                await league_tiers.check(restarted, FALLBACK + timedelta(days=2))
                assert json.loads(capsys.readouterr().out.splitlines()[-1])["error"] == "invalid_list"
                answers[LIST] = 503, b"{}"
                await league_tiers.check(restarted, FALLBACK + timedelta(days=3))
                assert json.loads(capsys.readouterr().out)["http_status"] == 503
                await league_tiers.refresh(restarted, FALLBACK + timedelta(days=3, minutes=5))
                assert _Game.asked == [LIST] * 4
                finish_headers = _Game.end_headers

                def redirect(handler):
                    handler.send_header("Location", LIST)
                    finish_headers(handler)

                monkeypatch.setattr(_Game, "end_headers", redirect)
                answers[LIST] = 302, b""
                await league_tiers.check(restarted, FALLBACK + timedelta(days=4))
                assert json.loads(capsys.readouterr().out)["error"] == "redirect_rejected"
                assert _Game.asked == [LIST] * 5
                monkeypatch.setenv(SWITCH, "false")
                await league_tiers.refresh(restarted, FALLBACK + timedelta(days=5))
                assert _Game.asked == [LIST] * 5

            asyncio.run(days())
        with psycopg.connect(info) as connection:
            assert set(connection.execute("SELECT tier_id, name FROM league_tiers")) == expected
            assert connection.execute("SELECT body FROM league_tier_lists").fetchall() == [(catalogue,)]


def _old_list(catalogue):
    before = json.loads(catalogue)
    for item in before["items"]:
        if item["id"] == 105000036:
            item["name"] = "Legend I"
    return json.dumps(before).encode()


@pytest.mark.parametrize("minutes_after_fallback", [15, 75, 110], ids=["0345", "0445", "0520"])
def test_a_late_rename_can_still_be_proven_on_either_side_of_reset(
    database_url, tmp_path, monkeypatch, catalogue, minutes_after_fallback
):
    """A new name after the ordinary read cannot wait until the board deadlines pass."""
    monkeypatch.setattr(profile, "RENAMED_LEGEND_TIERS", {})
    answers = {LIST: (200, _old_list(catalogue)), PLAYER: (200, _profile(105000036, "Legend League I"))}
    with domain_database(database_url) as info, _game(answers) as origin, _reader(info, origin, tmp_path) as reader:
        async def late():
            await league_tiers.refresh(reader, FALLBACK)
            answers[LIST] = 200, catalogue
            at = FALLBACK + timedelta(minutes=minutes_after_fallback)
            assert await promotion_recheck._ask(reader, TAG) is None
            await league_tiers.refresh(reader, at)
            assert (await promotion_recheck._ask(reader, TAG)).outcome == promotion_recheck.Outcome.PROMOTED
            await league_tiers.refresh(reader, at + timedelta(minutes=30))
            assert _Game.asked.count(LIST) == 2

        asyncio.run(late())


@pytest.mark.parametrize("fault", ["unavailable", "outdated", "save"])
def test_a_waiting_name_recovers_after_half_an_hour_even_across_restart(
    database_url, tmp_path, monkeypatch, catalogue, fault
):
    """The game can fail or return yesterday's name, or the database can reject the save."""
    monkeypatch.setattr(profile, "RENAMED_LEGEND_TIERS", {})
    answers = {LIST: (200, catalogue), PLAYER: (200, _profile(105000036, "Legend League I"))}
    with domain_database(database_url) as info, _game(answers) as origin:
        if fault == "unavailable":
            answers[LIST] = 503, b"{}"
        elif fault == "outdated":
            answers[LIST] = 200, _old_list(catalogue)
        else:
            with psycopg.connect(info) as connection:
                connection.execute("REVOKE INSERT ON league_tier_lists FROM clashlens_collector")
        with _reader(info, origin, tmp_path) as first:
            assert asyncio.run(promotion_recheck._ask(first, TAG)) is None
            asyncio.run(league_tiers.check(first, RENAME))
        answers[LIST] = 200, catalogue
        if fault == "save":
            with psycopg.connect(info) as connection:
                connection.execute("GRANT INSERT ON league_tier_lists TO clashlens_collector")
        with _reader(info, origin, tmp_path) as restarted:
            async def recover():
                await league_tiers.refresh(restarted, RENAME + timedelta(minutes=29))
                assert _Game.asked == [PLAYER, LIST]
                failed = (await restarted.health_response("/metrics"))[2].splitlines()
                assert b"clashlens_collector_league_tiers_last_read_ok 0" in failed
                await league_tiers.refresh(restarted, RENAME + timedelta(minutes=30))
                recovered = (await restarted.health_response("/metrics"))[2].splitlines()
                assert b"clashlens_collector_league_tiers_last_read_ok 1" in recovered
                assert (await promotion_recheck._ask(restarted, TAG)).outcome == promotion_recheck.Outcome.PROMOTED
                await league_tiers.refresh(restarted, FALLBACK)
                assert _Game.asked == [PLAYER, LIST, LIST, PLAYER]

            asyncio.run(recover())


def test_unconfirmed_names_cannot_exceed_six_requests_between_resets(
    database_url, tmp_path, catalogue, monkeypatch
):
    """One bad pair gets one retry over Reset, not six more each day at later names' expense."""
    monkeypatch.setattr(profile, "RENAMED_LEGEND_TIERS", {})
    answers = {LIST: (200, _old_list(catalogue)), PLAYER: (200, _profile(105000035, "Legend League I"))}
    with domain_database(database_url) as info, _game(answers) as origin:
        with _reader(info, origin, tmp_path) as first:
            async def retries():
                assert await promotion_recheck._ask(first, TAG) is None
                for n in range(6):
                    await league_tiers.refresh(first, RENAME + timedelta(minutes=30 * n))
                assert _Game.asked.count(LIST) == 5

            asyncio.run(retries())
        with _reader(info, origin, tmp_path) as restarted:
            asyncio.run(league_tiers.refresh(restarted, FALLBACK))
            asyncio.run(league_tiers.refresh(restarted, FALLBACK + timedelta(minutes=30)))
            assert _Game.asked.count(LIST) == 6
            asyncio.run(league_tiers.refresh(restarted, day(16)))
            assert _Game.asked.count(LIST) == 7
        with _reader(info, origin, tmp_path) as later:
            async def midday():
                await league_tiers.refresh(later, MORNING + timedelta(days=1))
                assert _Game.asked.count(LIST) == 7
                answers[LIST] = 200, catalogue
                answers[PLAYER] = 200, _profile(105000036, "Legend League I")
                assert await promotion_recheck._ask(later, TAG) is None
                await league_tiers.refresh(later, RENAME + timedelta(days=1))
                assert (await promotion_recheck._ask(later, TAG)).outcome == promotion_recheck.Outcome.PROMOTED
                assert _Game.asked.count(LIST) == 8

            asyncio.run(midday())


@pytest.mark.parametrize("fault", ["unavailable", "outdated", "wrong-number"])
def test_sixth_read_is_kept_for_the_last_hour_before_the_quiet_period(
    database_url, tmp_path, catalogue, monkeypatch, fault
):
    """A three-hour outage or a persistent wrong pair must not block proof before Reset."""
    monkeypatch.setattr(profile, "RENAMED_LEGEND_TIERS", {})
    tier = 105000035 if fault == "wrong-number" else 105000036
    answers = {LIST: (200, _old_list(catalogue)), PLAYER: (200, _profile(tier, "Legend League I"))}
    if fault == "unavailable":
        answers[LIST] = 503, b"{}"
    with domain_database(database_url) as info, _game(answers) as origin, _reader(info, origin, tmp_path) as reader:
        async def recover():
            for n in range(6):
                assert await promotion_recheck._ask(reader, TAG) is None
                await league_tiers.check(reader, RENAME + timedelta(minutes=30 * n))
            assert _Game.asked.count(LIST) == 5
            answers[LIST] = 200, catalogue
            answers[PLAYER] = 200, _profile(105000036, "Legend League I")
            assert await promotion_recheck._ask(reader, TAG) is None
            await league_tiers.refresh(reader, FALLBACK)
            assert _Game.asked.count(LIST) == 6
            assert (await promotion_recheck._ask(reader, TAG)).outcome == promotion_recheck.Outcome.PROMOTED

        asyncio.run(recover())


def test_a_claim_waiting_for_a_key_cannot_send_in_the_next_legend_day(
    database_url, tmp_path, catalogue, monkeypatch
):
    """The daily limit counts actual sends, not just when the collector queued them."""
    monkeypatch.setattr(profile, "RENAMED_LEGEND_TIERS", {})
    answers = {LIST: (200, catalogue), PLAYER: (200, _profile(105000036, "Legend League I"))}
    with domain_database(database_url) as info, _game(answers) as origin, _reader(info, origin, tmp_path) as reader:
        async def crosses_reset():
            collector_http.datetime.offset = datetime.now(UTC) - day(16)

        async def delayed():
            assert await promotion_recheck._ask(reader, TAG) is None
            reader.regular_keys = collector_http.KeyPool(
                [collector_http.ApiKey("regular", "fixture")], starts_per_second=25,
                concurrency_per_key=1, before_start=crosses_reset,
            )
            with pytest.raises(collector_http.CollectionWindowClosed):
                await league_tiers.refresh(reader, day(16) - timedelta(seconds=1))
            assert _Game.asked == [PLAYER]
            await league_tiers.refresh(reader, day(16) + timedelta(minutes=30))
            assert _Game.asked == [PLAYER, LIST]

        asyncio.run(delayed())


@pytest.mark.parametrize("initial_failure", [False, True])
def test_saved_spellings_load_before_polling_or_recover_without_stopping_collection(
    database_url, tmp_path, monkeypatch, catalogue, initial_failure, capsys
):
    """A failed preload must not take the collector down. A healthy one precedes the first poll."""
    monkeypatch.setattr(profile, "RENAMED_LEGEND_TIERS", {})
    with domain_database(database_url) as info, _game({LIST: (200, catalogue)}) as origin:
        with _reader(info, origin, tmp_path) as first:
            asyncio.run(league_tiers.refresh(first, FALLBACK))
        if initial_failure:
            with psycopg.connect(info) as connection:
                connection.execute("REVOKE SELECT ON league_tiers FROM clashlens_collector")
        with _reader(info, origin, tmp_path) as restarted:
            results = []

            def poll(name):
                parsed = profile.parse_profile(
                    _profile(105000036, name), expected_tag=TAG, observed_at=MORNING,
                    endpoint_version="profile", tier_names=restarted.tier_names,
                )
                results.append(parsed.eligibility_state)

            async def first_poll(stop, _idle):
                if initial_failure:
                    poll("Legend I")
                    with psycopg.connect(info) as connection:
                        connection.execute("GRANT SELECT ON league_tiers TO clashlens_collector")
                    await stop.wait()
                else:
                    poll("Legend League I")
                    stop.set()

            async def after_reload(stop, _delay):
                poll("Legend League I")
                stop.set()

            monkeypatch.setattr(restarted, "_regular_loop", first_poll)
            monkeypatch.setattr(league_tiers, "wait_or_stop", after_reload)
            asyncio.run(restarted.run(asyncio.Event(), health_host="127.0.0.1", health_port=0))
            if initial_failure:
                assert '"InsufficientPrivilege"' in capsys.readouterr().out
                assert results == ["eligible", "eligible"]
            else:
                assert results == ["eligible"]
            assert _Game.asked == [LIST]


def test_renamed_tier_proves_the_reset_and_keeps_the_overlay_label(
    database_url, tmp_path, archive_server, monkeypatch, catalogue
):
    """On 16 November the installed reader knew only Legend I, not Legend League I."""
    monkeypatch.setattr(profile, "RENAMED_LEGEND_TIERS", {})
    monkeypatch.setattr(game_rankings, "REQUEST_SECONDS", 0.0)
    totals = {"#8PP": 5110, TAG: 5100, "#2QQ": 5080, "#2PP": 5070}
    readings = {tag: (value, SEASON) for tag, value in totals.items()}
    answers = {
        LIST: (200, catalogue),
        PLAYER: (200, _profile(105000036, "Legend League I", 5100)),
        "/v1/locations": (200, LOCATIONS),
        "/v1/locations/global/rankings/players": (200, _saved(MORNINGS["2026-11-19"][0])),
        "/v1/locations/32000087/rankings/players": (200, _country(["#8PP", TAG], 5110, [1, 2])),
        "/v1/locations/32000249/rankings/players": (200, _country(["#2QQ", "#2PP"], 5080, [1, 2])),
    }
    with domain_database(database_url) as info, _game(answers) as origin:
        story = _story(info, archive_server, monkeypatch, *totals)
        sunday, monday, tuesday = day(14), day(15), day(16)
        for player in story.players.values():
            player.battles = _even(sunday) + _even(monday)
        story.reset(sunday, readings)
        story.reset(monday, readings)
        with _reader(info, origin, tmp_path) as reader:
            async def rename():
                await league_tiers.refresh(reader, MORNING)
                assert not _Game.asked
                assert await promotion_recheck._ask(reader, TAG) is None
                await league_tiers.refresh(reader, RENAME)
                assert _Game.asked == [PLAYER, LIST]

            asyncio.run(rename())
        for player in story.players.values():
            player.renamed = True
        story.reads(RENAME + timedelta(minutes=5), totals)
        story.reads(tuesday - timedelta(minutes=10), totals)
        story.reset(tuesday, readings)
        story.reads(tuesday + timedelta(minutes=20), totals)
        story.wait(timedelta(hours=1))
        board = story.served_board(tuesday)
        assert [(row["tag"], row["trophies"], row["confidence"]) for row in board["entries"]] == [
            (tag, value, "confirmed") for tag, value in totals.items()
        ]
        assert story.saved_day(TAG, monday)["state"] == "Complete"
        _day(info, origin, tmp_path, [timedelta(seconds=36)], tuesday)
        with closing(_database(info)) as database:
            assert game_rankings.score_day(database, tuesday)["status"] == "scored"
        with psycopg.connect(info) as connection:
            score, = connection.execute(
                "SELECT score FROM game_ranking_scores WHERE boundary_at = %s", (tuesday,)
            ).fetchone()
            assert (score["countries_expected"], score["countries_pulled"]) == (2, 2)
            assert (score["global_ranked"], score["global_on_board"]) == (200, 0)
            assert (score["daily_trophies_compared"], score["daily_trophies_equal"]) == (4, 4)
            assert (score["country_pairs"], score["country_order_breaks"]) == (2, 0)
        with closing(ApiDatabase(info)) as owner, closing(ApiDatabase(as_api_role(info))) as api:
            account = _account(owner, "discord", DISCORD_ID, "drift")
            _verify(owner, account, TAG)
            assert api_overlays.get_overlay(api, account)["players"][0]["league"] == "Legend I"


def _profile(tier, name, trophies=5000):
    payload = json.loads(PROFILE_FIXTURE.read_bytes())
    payload.update(tag=TAG, leagueTier={"id": tier, "name": name}, trophies=trophies,
                   currentLeagueSeasonId=int(SEASON.timestamp()), attackWins=0, defenseWins=0)
    return json.dumps(payload).encode()


def test_listed_names_stay_valid_only_for_their_own_number_and_only_while_enabled(
    database_url, tmp_path, archive_server, monkeypatch, catalogue
):
    """Replays after a second rename accept earlier names, not new numbers or mismatched pairs."""
    renamed = json.loads(catalogue)
    for item in renamed["items"]:
        if item["id"] == 105000036:
            item["name"] = "Legend League"
    renamed["items"].append({"id": 105000037, "name": "Legend 0"})
    answers = {LIST: (200, json.dumps(renamed).encode())}
    with domain_database(database_url) as info, _game(answers) as origin:
        with _reader(info, origin, tmp_path) as reader:
            asyncio.run(league_tiers.refresh(reader, FALLBACK))
            answers[LIST] = 200, catalogue
            asyncio.run(league_tiers.refresh(reader, FALLBACK + timedelta(days=1)))
        database, worker = _processor(info, archive_server)
        with closing(database), psycopg.connect(info, autocommit=True) as connection:
            def read(n, number, name):
                observation, job = store_observation(
                    info, archive_server, occurrence_key=f"tier-{n}", endpoint="profile",
                    body=_profile(number, name), normalized_tag=TAG,
                    observed_at=MORNING + timedelta(minutes=n),
                )
                worker.process_job(job, owner="league-names")
                return connection.execute(
                    "SELECT v.eligibility_state, v.eligibility_reason FROM player_profile_effects e "
                    "JOIN player_profile_versions v ON v.id = e.profile_version_id "
                    "WHERE e.observation_id = %s", (observation,),
                ).fetchone()

            assert read(1, 105000036, "Legend League") == ("eligible", "confirmed_legend_i")
            assert read(2, 105000035, "Legend League") == ("uncertain", "known_tier_name_conflict")
            assert read(3, 105000037, "Legend 0") == ("uncertain", "unknown_tier_id")
            assert read(4, 105000000, "Unranked") == ("uncertain", "unknown_tier_id")
            monkeypatch.setenv(SWITCH, "false")
            assert read(5, 105000036, "Legend League") == ("uncertain", "known_tier_name_conflict")
            assert read(6, 105000036, "Legend I") == ("eligible", "confirmed_legend_i")
            assert read(7, 105000036, "Legend League I") == ("eligible", "confirmed_legend_i")


def test_collector_reconsiders_unchanged_profiles_and_checks_promotions_after_a_rename(
    database_url, tmp_path, monkeypatch, catalogue
):
    """A new name can reach the player endpoint before the daily list catches up."""
    monkeypatch.setattr(profile, "RENAMED_LEGEND_TIERS", {})
    body = _profile(105000036, "Legend League I")
    answers = {LIST: (200, catalogue), PLAYER: (200, body)}
    with domain_database(database_url) as info, _game(answers) as origin:
        work = CollectorWork(_player(info, TAG, now=MORNING), TAG, MORNING)
        with _reader(info, origin, tmp_path) as reader:
            async def poll():
                assert await reader.collect_player(work, lane="ordinary", endpoints=("profile",)) == ["recorded"]

            async def check():
                await league_tiers.refresh(reader, MORNING)
                await poll()
                await league_tiers.refresh(reader, RENAME)
                await poll()
                await poll()
                assert _Game.asked == [PLAYER, LIST, PLAYER, PLAYER]
                with psycopg.connect(info) as connection:
                    assert connection.execute("SELECT count(*) FROM collector_observations").fetchone() == (2,)
                promoted = await promotion_recheck._ask(reader, TAG)
                assert promoted.outcome == promotion_recheck.Outcome.PROMOTED
                answers[PLAYER] = 200, _profile(105000035, "Legend League II", -179)
                listed = await promotion_recheck._ask(reader, TAG)
                assert (listed.outcome, listed.tier, listed.trophies) == (promotion_recheck.Outcome.LISTED, 105000035, None)
                idle = json.loads(body)
                idle.update(tag="#2PP", currentLeagueSeasonId=0)
                for at in (MORNING, MORNING + timedelta(days=1)):
                    reader.battle_logs.note_response(
                        "#2PP", "profile", json.dumps(idle).encode(), started_at=at, completed_at=at
                    )
                assert not reader.battle_logs.profile_due("#2PP", now=at + timedelta(minutes=1))
                assert reader.battle_logs.profile_due("#2PP", now=at + timedelta(minutes=15))

            asyncio.run(check())


def test_unranked_is_unchanged_when_the_list_arrives(database_url, tmp_path, catalogue):
    """Unranked is not proof of a ranked tier and should not trigger a second job."""
    answers = {LIST: (200, catalogue), PLAYER: (200, _profile(105000000, "Unranked"))}
    with domain_database(database_url) as info, _game(answers) as origin:
        work = CollectorWork(_player(info, TAG, now=MORNING), TAG, MORNING)
        with _reader(info, origin, tmp_path) as reader:
            async def poll():
                for at in (MORNING, FALLBACK):
                    await league_tiers.refresh(reader, at)
                    await reader.collect_player(work, lane="ordinary", endpoints=("profile",))
                assert _Game.asked == [PLAYER, LIST, PLAYER]

            asyncio.run(poll())
        with psycopg.connect(info) as connection:
            assert connection.execute("SELECT count(*) FROM collector_observations").fetchone() == (1,)
