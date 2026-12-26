"""Season Wrapped, from saved battles to the page the website reads.

The July 2026 Season (13 Jul to 10 Aug): the worker saves #2PP's Day 23 and
Day 28 battles from their battle logs and counts their armies, the Season's
days and summaries are saved, and the private API serves Wrapped as the
website asks for it, then again after the Season's battle detail is retired.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta

import psycopg
from api_db_public_ops_support import seed_league_history
from army_analytics_publication_postgres_support import (
    DAY_START,
    SEASON_ID,
    _processor,
    _row,
)
from army_analytics_publication_seasons_postgres_support import _seed_frozen_snapshot_at
from army_types_postgres_support import NOON
from domain_test_support import as_api_role, domain_database, store_observation, text
from fastapi.testclient import TestClient
from player_season_summaries_postgres_support import _log, _player, _ranked
from private_api_support import NOW, NOW_SECONDS, TS_CURRENT, signed_headers
from reset_scenarios_postgres_support import (
    PREVIOUS_SEASON,
    SEASON,
    _saturday,
    _story,
    attacks,
    day,
    defenses,
)
from reset_scenarios_postgres_support import (
    _ranked as _board_totals,
)
from season_detail_retirement_postgres_support import (
    _assume_expanded_history,  # noqa: F401 - pytest fixture registration
    _ensure_canonical_anchor,
)
from test_army_types_postgres import HYDRA_CODE, OTHER_THROWER_CODE, THROWER_CODE
from test_season_lists_postgres import AUGUST, SWITCH, _reader

from clashlens import army_rank_bands, army_types, boundary_publication, season_lists
from clashlens.api import create_app
from clashlens.api_db import ApiDatabase
from clashlens.api_players import get_player_season_summary
from clashlens.army_season_summaries import materialize_completed_army_season
from clashlens.domain import allocate_trophies
from clashlens.season_retirement import finalize_season_detail, retire_season_detail
from clashlens.season_summaries import (
    materialize_completed_seasons,
    materialize_player_season,
)

SEASON_START = datetime.fromtimestamp(int(SEASON_ID), UTC)
SEASON_END = SEASON_START + timedelta(days=28)
DAY28 = SEASON_START + timedelta(days=27)
CLOSE_AT = SEASON_END + timedelta(days=7, hours=1)
LEAGUE = {
    "#PQ2": (5100, 2, 7), "#PQ8": (5200, 3, 6), "#PQ9": (5300, 4, 6),
    "#PQY": (5400, 4, 5), "#PQL": (5500, 5, 5), "#PQG": (5600, 5, 5),
    "#PQR": (5700, 6, 4), "#PQJ": (5800, 7, 4), "#PQC": (6100, 8, 4),
}
ATTACK_OFFSETS = (15, 15, 16, 16, 16, 17, 21, 22)


def _start(day: int) -> datetime:
    return SEASON_START + timedelta(days=day - 1)


def _gain(stars: int, destruction: int) -> int:
    return allocate_trophies(stars, destruction).attacker_gain


def _loss(stars: int, destruction: int) -> int:
    return allocate_trophies(stars, destruction).defender_loss


def _event(battle_id, lens, at, stars, destruction, opponent):
    change = _gain(stars, destruction) if lens == "offense" else -_loss(stars, destruction)
    return {
        "battle_id": str(battle_id), "lens": lens, "included": True,
        "battle_timestamp": at.isoformat().replace("+00:00", "Z"),
        "stars": stars, "destruction_percentage": destruction,
        "trophy_change": change, "opponent": {"tag": opponent, "name": f"Name {opponent}"},
    }


def _publish(connection, tag, day, start_trophies, events, *, army=None):
    """Save one Complete Legend day as the worker publishes it."""
    player_id = connection.execute(
        "SELECT id FROM players WHERE normalized_tag = %s", (tag,)
    ).fetchone()[0]
    attacks = [event for event in events if event["lens"] == "offense"]
    defenses = [event for event in events if event["lens"] == "defense"]
    gain = sum(event["trophy_change"] for event in attacks)
    loss = -sum(event["trophy_change"] for event in defenses)
    end = start_trophies + gain - loss
    version_id = connection.execute(
        """
        INSERT INTO ranked_day_versions (
            player_id, ranked_day_start, ranked_day_end, official_season_id,
            season_day_number, season_anchor_rule_version,
            reconciliation_rule_version, result_hash, version, state, confidence,
            input_hash, evidence_complete, coverage_complete, start_trophies,
            final_trophies_before_reset, attack_count, defense_count,
            attack_gain, observed_defense_loss
        ) VALUES (
            %s, %s, %s, %s, %s, 'legend-season-anchor-v1', 'legend-ranked-day-v1',
            repeat('a', 64), 1, 'Complete', 'exact', repeat('b', 64), true, true,
            %s, %s, %s, %s, %s, %s
        ) RETURNING id
        """,
        (player_id, _start(day), _start(day + 1), SEASON_ID, day, start_trophies, end,
         len(attacks), len(defenses), gain, loss),
    ).fetchone()[0]
    connection.execute(
        """
        INSERT INTO api_player_daily_logs (
            player_id, ranked_day_start, ranked_day_version_id, version, state,
            coverage, ranked_day_end, official_season_id, season_day_number,
            confidence, attack_count, attack_three_star_count, attack_gain,
            defense_count, defense_three_star_count, defense_loss,
            net_trophy_change, adjustments, battles, partial_reasons
        ) VALUES (%s, %s, %s, 1, 'Complete', 'complete', %s, %s, %s, 'exact',
                  %s, %s, %s, %s, %s, %s, %s, '[]'::jsonb, %s::jsonb, '[]'::jsonb)
        """,
        (player_id, _start(day), version_id, _start(day + 1), SEASON_ID, day,
         len(attacks), sum(event["stars"] == 3 for event in attacks), gain,
         len(defenses), sum(event["stars"] == 3 for event in defenses), loss,
         gain - loss, json.dumps(events)),
    )
    if army is not None:
        boundary_publication._enqueue_army_analytics(army, connection, ranked_day_start=_start(day))
    return end


def _usual_day(day: int) -> list[dict]:
    """Six three-star attacks and two 2-star ones, and eight defenses, most
    in the evening; day 5 is a perfect +320, day 15 a bad one, day 20 holds
    every defense."""
    start = _start(day)
    base = 900_000 + day * 100
    attack_stars = {5: [3] * 8, 15: [3, 1, 1, 1, 1, 0, 0, 0]}.get(day, [3] * 6 + [2, 2])
    defense_stars = {15: [3] * 8, 20: [0] * 8}.get(day, [3, 2, 2, 1, 1, 1, 0, 0])
    events = []
    for index, stars in enumerate(attack_stars):
        opponent = "#9PP" if (day, index) == (5, 0) else "#LLL"
        events.append(_event(base + index, "offense",
                             start + timedelta(hours=ATTACK_OFFSETS[index]),
                             stars, 100 if stars == 3 else 90 if stars == 2 else 60, opponent))
    for index, stars in enumerate(defense_stars):
        events.append(_event(base + 50 + index, "defense",
                             start + timedelta(hours=index + 1),
                             stars, 100 if stars == 3 else 80 if stars == 2 else 55
                             if stars == 1 else 30, "#LLL"))
    return events


def _season(ci: str, archive_server, monkeypatch) -> dict[str, int]:
    """Save the whole Season and its summaries; returns #2PP's days' EODs."""
    ts1, ts2 = DAY_START + timedelta(hours=1), DAY_START + timedelta(hours=3)
    ts3 = DAY28 + timedelta(hours=2)
    reports = (
        ("t1", "#2PP", _row(True, "#8PP", THROWER_CODE, ts1, 3, 100), ts1),
        ("t2", "#2PP", _row(True, "#9PP", HYDRA_CODE, ts2, 1, 50), ts2),
        ("t3", "#8PP", _row(True, "#2PP", OTHER_THROWER_CODE, ts2, 2, 80), ts2),
        ("t4", "#9PP", _row(True, "#2PP", HYDRA_CODE, ts3, 3, 100), ts3),
        ("t5", "#2PP", _row(False, "#8PP", OTHER_THROWER_CODE, ts2, 2, 80), ts2),
        ("t6", "#2PP", _row(False, "#9PP", HYDRA_CODE, ts3, 3, 100), ts3),
    )
    jobs = [
        store_observation(
            ci, archive_server, occurrence_key=key, endpoint="battle_log",
            body=json.dumps({"items": [row]}).encode(),
            observed_at=ts + timedelta(minutes=1), normalized_tag=tag,
        )[1]
        for key, tag, row, ts in reports
    ]
    database, processor = _processor(ci, archive_server, monkeypatch)
    try:
        for index, job in enumerate(jobs):
            assert processor.process_job(job, owner=f"ingest-{index}").outcome in (
                "processed", "processed_with_gaps",
            )
        with database.pool.connection() as connection:
            battles = {
                (text(a), text(d)): int(b)
                for a, d, b in connection.execute(
                    """
                    SELECT atk.normalized_tag, def.normalized_tag, b.id FROM legend_battles b
                    JOIN players atk ON atk.id = b.attacker_player_id
                    JOIN players def ON def.id = b.defender_player_id
                    """
                ).fetchall()
            }
            for tag in LEAGUE:
                connection.execute(
                    "INSERT INTO players (normalized_tag, active, eligibility_state) "
                    "VALUES (%s, true, 'eligible')", (tag,),
                )
            ids = {
                text(tag): int(player_id)
                for tag, player_id in connection.execute(
                    "SELECT normalized_tag, id FROM players"
                ).fetchall()
            }
            day23 = [
                _event(battles[("#2PP", "#8PP")], "offense", ts1, 3, 100, "#8PP"),
                _event(battles[("#2PP", "#9PP")], "offense", ts2, 1, 50, "#9PP"),
                _event(battles[("#8PP", "#2PP")], "defense", ts2, 2, 80, "#8PP"),
            ]
            _publish(connection, "#8PP", 23, 6000, [
                _event(battles[("#8PP", "#2PP")], "offense", ts2, 2, 80, "#2PP"),
            ])
            eods = {}
            start = 5000
            for day in range(1, 29):
                if day == 12:
                    continue
                events = (
                    [] if day == 9 else day23 if day == 23
                    else [_event(battles[("#9PP", "#2PP")], "defense", ts3, 3, 100, "#9PP")]
                    if day == 28 else _usual_day(day)
                )
                eods[day] = start = _publish(
                    connection, "#2PP", day, start, events,
                    army=database if day == 23 else None,
                )
            connection.commit()
        _count_armies(database, processor)
        with database.pool.connection() as connection:
            _publish(connection, "#9PP", 28, 6000, [
                _event(battles[("#9PP", "#2PP")], "offense", ts3, 3, 100, "#2PP"),
            ], army=database)
            connection.commit()
        _count_armies(database, processor)
        with database.pool.connection() as connection:
            for tag, (_final, triples, held) in LEAGUE.items():
                events = [
                    _event(800_000 + index, "offense", DAY28 + timedelta(hours=1),
                           3 if index < triples else 2, 100 if index < triples else 90, "#LLL")
                    for index in range(8)
                ] + [
                    _event(810_000 + index, "defense", DAY28 + timedelta(hours=2),
                           3 if index < held else 0, 100 if index < held else 30, "#LLL")
                    for index in range(8)
                ]
                _publish(connection, tag, 28, 5000, events)
            connection.commit()
        _seed_frozen_snapshot_at(database, DAY_START + timedelta(days=1), [
            (ids["#2PP"], 1, "fresh", "confirmed"), (ids["#8PP"], 6, "fresh", "confirmed"),
            (ids["#9PP"], 7, "fresh", "confirmed"),
        ])
        _seed_frozen_snapshot_at(database, SEASON_END, [
            (ids["#9PP"], 1, "fresh", "confirmed"), (ids["#2PP"], 4, "fresh", "confirmed"),
            (ids["#8PP"], 7, "fresh", "confirmed"),
        ])
        army_rank_bands.refresh_rank_band_totals(database)
        army_types.refresh_army_types(database, now=NOON)
        army_types.refresh_army_types(database, now=NOON)
        with psycopg.connect(ci) as connection:
            _ensure_canonical_anchor(connection, SEASON_ID, SEASON_START)
            materialize_completed_army_season(connection, season_id=SEASON_ID, now=datetime.now(UTC))
            for player_id in ids.values():
                materialize_player_season(connection, player_id, SEASON_ID)
            connection.commit()
        for tag in ("#2PP", *LEAGUE):
            seed_league_history(
                database, tag, str(int(SEASON_END.timestamp())),
                observed_at=SEASON_END + timedelta(hours=7),
            )
        with database.pool.connection() as connection:
            for tag, official in ({"#2PP": (eods[28] + 7, 1234)} | {
                tag: (final, None) for tag, (final, _t, _l) in LEAGUE.items()
            }).items():
                connection.execute(
                    """
                    UPDATE player_league_history_entries SET league_trophies = %s, placement = %s
                    WHERE player_id = (SELECT id FROM players WHERE normalized_tag = %s)
                    """,
                    (*official, tag),
                )
            connection.execute(
                """
                INSERT INTO observation_processing_outcomes (
                    observation_id, parser_version, processing_version, endpoint,
                    response_hash, source_http_status, source_observed_at, outcome
                )
                SELECT id, 'supercell-league-history-parser-v1', 'test', endpoint,
                       response_hash, 200, response_completed_at, 'processed'
                FROM collector_observations WHERE endpoint = 'league_history'
                """
            )
            connection.commit()
        return eods
    finally:
        database.close()


def _count_armies(database, processor) -> None:
    """Run every army job waiting, as the worker would."""
    with database.pool.connection() as connection:
        jobs = [row[0] for row in connection.execute(
            """
            SELECT id FROM python_processing_jobs
            WHERE work_type = 'build_army_analytics' AND status <> 'complete' ORDER BY id
            """
        ).fetchall()]
    assert jobs
    for job in jobs:
        assert processor.process_job(job, owner="army").outcome == "processed"


def _wrapped(ci: str, query: str = "", tag: str = "%232PP"):
    app = create_app(
        ApiDatabase(as_api_role(ci)),
        keys={("typescript-website", "current"): TS_CURRENT},
        clock=lambda: NOW_SECONDS, now=lambda: NOW,
    )
    target = f"/v1/players/{tag}/wrapped{query}"
    with TestClient(app) as client:
        return client.get(target, headers=signed_headers(target))


def test_a_finished_season_with_its_battles_still_kept(
    database_url: str, archive_server, monkeypatch
) -> None:
    with domain_database(database_url) as ci:
        eods = _season(ci, archive_server, monkeypatch)
        response = _wrapped(ci)
        assert response.status_code == 200, response.text
        page = response.json()
        assert page["seasons"] == [{
            "official_season_id": SEASON_ID,
            "season_start": SEASON_START.isoformat(),
            "season_end": SEASON_END.isoformat(),
        }]
        assert page["waiting"] == []
        season = page["season"]
        assert season["final_trophies"] == eods[28] + 7
        assert season["tracked_end_trophies"] == eods[28]
        assert season["official_final_rank"] == 1234
        assert season["tracked_final_rank"] == 4

        days = {day["day"]: day for day in season["days"]}
        assert days[9]["state"] == "unplayed" and days[9]["net_change"] == 0
        assert days[12] == {**days[12], "state": "missing", "net_change": None, "eod": None}
        assert days[5]["attack_gain"] == 320
        rhythm = season["rhythm"]
        assert rhythm["perfect_days"] == [5]
        assert rhythm["best_day"] == {"day": 20, "net_change": 298}
        assert rhythm["worst_day"] == {"day": 15, "net_change": -224}
        assert rhythm["unplayed_days"] == 1 and rhythm["missing_days"] == 1
        assert rhythm["partial"] is True
        assert rhythm["best_defense_day"] == {
            "day": 20, "defenses": 8, "trophies_lost": 8 * _loss(0, 30),
        }
        assert rhythm["longest_positive_streak"] == 12

        league = page["league"]
        assert league["final_trophies"]["players"] == 11
        below = sum(final < eods[28] + 7 for final in [6040, *(f for f, _t, _l in LEAGUE.values())])
        assert below == 10
        assert league["final_trophies"]["beats_percent"] == 90
        offense = league["offense"]
        attacks = 22 * 8 + 8 + 8 + 2
        tripled = 22 * 6 + 8 + 1 + 1
        assert abs(offense["yours"] - tripled / attacks) < 1e-9
        assert offense["players"] == 10
        assert offense["beats_percent"] == 60
        defense = league["defense"]
        assert defense["players"] == 10
        assert abs(defense["yours"] - 3136 / 194) < 1e-9
        assert defense["beats_percent"] == 90

        detail = page["detail"]
        assert detail["attack_count"] == attacks
        times = [datetime.fromtimestamp(at, UTC) for at in detail["attack_times"]]
        assert len(times) == attacks and times == sorted(times)
        assert times[0] == SEASON_START + timedelta(hours=15)
        assert sum(at.hour == 21 for at in times) == 22 * 3 + 3 + 3
        armies = page["armies"]
        assert [(row["name"], row["attacks"], row["share"]) for row in armies["offense"]] == [
            ("Thrower", 1, 0.5), ("Hydra", 1, 0.5),
        ]
        thrower = armies["offense"][0]
        assert thrower["three_star_rate"] == 1.0
        assert thrower["variant"] == {"name": "Revenge Thrower", "attacks": 1}
        assert thrower["league_three_star_rate"] == 0.5
        assert armies["toughest_defense"] == {
            "type_id": army_types.HYDRA, "name": "Hydra", "defenses": 1,
            "trophies_lost": 40, "three_stars": 1,
        }
        assert page["persona"] == {
            "key": "brick_wall", "name": "Brick Wall",
            "reason": "You lost 16.2 trophies a recorded defense, fewer than 90% of players.",
        }


def test_a_top_10000_rate_saved_under_older_army_rules_is_left_out(
    database_url: str, archive_server, monkeypatch
) -> None:
    """Newer rules can move a player's attacks to a name the saved Season
    counted under Other, so only rates from the same rules are compared."""
    with domain_database(database_url) as ci:
        _season(ci, archive_server, monkeypatch)
        same_rules = _wrapped(ci).json()["armies"]
        assert [row["league_three_star_rate"] for row in same_rules["offense"]] == [0.5, 0.5]
        with psycopg.connect(ci) as connection:
            connection.execute("UPDATE army_type_season_summaries SET rules_version = 'army-types-v9'")
        older_rules = _wrapped(ci).json()["armies"]
        for row in same_rules["offense"]:
            row["league_three_star_rate"] = None
        assert older_rules == same_rules


def test_a_finished_season_after_its_battle_detail_is_retired(
    database_url: str, archive_server, monkeypatch
) -> None:
    with domain_database(database_url) as ci:
        _season(ci, archive_server, monkeypatch)
        before = _wrapped(ci).json()
        with psycopg.connect(ci) as connection:
            report = finalize_season_detail(connection, SEASON_ID, CLOSE_AT, apply=True)
            assert report["status"] == "finalized", json.dumps(report, default=str)
            connection.commit()
            for _ in range(20):
                batch = retire_season_detail(connection, SEASON_ID, apply=True)
                connection.commit()
                if batch["status"] == "retired":
                    break
            assert batch["status"] == "retired", batch
            assert connection.execute(
                "SELECT count(*) FROM api_player_daily_logs WHERE official_season_id = %s",
                (SEASON_ID,),
            ).fetchone()[0] == 0
        response = _wrapped(ci, f"?season={SEASON_ID}")
        assert response.status_code == 200, response.text
        after = response.json()
        assert after["season"] == before["season"]
        assert after["league"] == before["league"]
        assert after["detail"] is None
        assert after["armies"] is None
        assert after["persona"] == before["persona"]


def _tracked_season(database, *tags: str) -> None:
    """Save 28 Complete Legend days ending on 6,280 and their Season summary."""
    with database.pool.connection() as connection:
        for tag in tags:
            player_id = _player(connection, tag)
            for day in range(1, 29):
                version_id = _ranked(
                    connection, player_id, day, _start(day), _start(day + 1), season=SEASON_ID,
                )
                _log(connection, player_id, day, version_id, _start(day), season=SEASON_ID)
            connection.commit()
            materialize_player_season(connection, player_id, SEASON_ID)
        connection.commit()


def test_wrapped_waits_for_the_official_final_rank(database_url: str) -> None:
    """A finished Season opens only once the game's own final rank is saved,
    and the Clash Lens board's rank never stands in for it."""
    with domain_database(database_url) as ci:
        database = ApiDatabase(ci)
        try:
            _tracked_season(database, "#2PP")
            seed_league_history(
                database, "#2PP", str(int(SEASON_END.timestamp())),
                observed_at=SEASON_END + timedelta(hours=7),
            )
            with database.pool.connection() as connection:
                connection.execute("UPDATE player_league_history_entries SET placement = NULL")
                connection.commit()
            season = {
                "official_season_id": SEASON_ID,
                "season_start": SEASON_START.isoformat(),
                "season_end": SEASON_END.isoformat(),
            }
            for query in ("", f"?season={SEASON_ID}"):
                response = _wrapped(ci, query)
                assert response.status_code == 200, response.text
                assert response.json() == {
                    "kind": "season-wrapped", "tag": "#2PP", "name": None, "clan": None,
                    "seasons": [], "waiting": [season], "season": None,
                }
            with database.pool.connection() as connection:
                connection.execute("UPDATE player_league_history_entries SET placement = 77")
                connection.commit()
            page = _wrapped(ci).json()
            assert page["seasons"] == [season] and page["waiting"] == []
            assert page["season"]["official_final_rank"] == 77
            assert page["season"]["tracked_final_rank"] is None
            assert page["detail"]["attack_count"] == 0
        finally:
            database.close()


def _season_history(ci: str, tag: str) -> tuple[int | None, int | None]:
    """The official final rank and trophies the player page shows."""
    database = ApiDatabase(as_api_role(ci))
    try:
        official = get_player_season_summary(database, tag, SEASON_ID)["official_history"]
        return official["final_placement"], official["eod_trophies"]
    finally:
        database.close()


def test_a_history_read_before_the_season_ended_is_no_finish(database_url: str) -> None:
    with domain_database(database_url) as ci:
        database = ApiDatabase(ci)
        try:
            _tracked_season(database, "#2PP", "#8PP")
            for tag, read_after in (("#2PP", timedelta(hours=7)), ("#8PP", timedelta(hours=-1))):
                seed_league_history(
                    database, tag, str(int(SEASON_END.timestamp())),
                    observed_at=SEASON_END + read_after,
                )
            finals = _wrapped(ci).json()["league"]["final_trophies"]
            assert (finals["players"], finals["average"]) == (2, (5812 + 6280) / 2)
        finally:
            database.close()


def test_wrapped_opens_from_the_games_final_list_as_season_history_does(
    database_url: str, tmp_path, monkeypatch
) -> None:
    """Season history fills a missing final rank from the game's published
    list, with the sweep of each player's own history deciding conflicts.
    Wrapped must agree with it, for the player and for everyone compared.
    Last, the game's 3rd place against the list's 2nd leaves no official
    total, and battles missing from Day 28 leave no tracked one."""
    monkeypatch.setenv(SWITCH, "true")
    with domain_database(database_url) as ci, _reader(ci, tmp_path) as (reader, _):
        database = ApiDatabase(ci)
        try:
            _tracked_season(database, "#2PP", "#Q0002")
            page = _wrapped(ci).json()
            assert page["seasons"] == [] and len(page["waiting"]) == 1
            asyncio.run(season_lists.collect(reader, AUGUST))
            assert _season_history(ci, "#2PP") == (1, 5856)

            page = _wrapped(ci).json()
            assert page["season"]["official_final_rank"] == 1
            assert page["season"]["final_trophies"] == 5856
            finals = page["league"]["final_trophies"]
            assert (finals["players"], finals["average"], finals["beats_percent"]) == (
                2, (5856 + 5830) / 2, 50,
            )

            seed_league_history(
                database, "#Q0002", str(int(SEASON_END.timestamp())),
                observed_at=SEASON_END + timedelta(hours=7),
            )
            with database.pool.connection() as connection:
                connection.execute(
                    "UPDATE player_league_history_entries SET league_trophies = 5900, placement = 3"
                )
                connection.commit()
            assert _season_history(ci, "#Q0002") == (3, 5900)
            season = _wrapped(ci, tag="%23Q0002").json()["season"]
            assert (season["official_final_rank"], season["final_trophies"]) == (3, 5900)
            finals = _wrapped(ci).json()["league"]["final_trophies"]
            assert (finals["average"], finals["beats_percent"]) == ((5856 + 5900) / 2, 0)

            with database.pool.connection() as connection:
                player_id = connection.execute(
                    "UPDATE player_league_history_entries SET league_trophies = NULL"
                    " RETURNING player_id"
                ).fetchone()[0]
                connection.commit()
            assert _season_history(ci, "#Q0002") == (3, None)
            finals = _wrapped(ci).json()["league"]["final_trophies"]
            assert (finals["players"], finals["average"]) == (2, (5856 + 6280) / 2)
            with database.pool.connection() as connection:
                connection.execute(
                    """
                    UPDATE api_player_daily_logs SET state = 'Partial', coverage = 'partial',
                           partial_reasons = '["battle_log_overlap_gap"]'::jsonb
                    WHERE player_id = %s AND season_day_number = 28
                    """,
                    (player_id,),
                )
                materialize_player_season(connection, player_id, SEASON_ID)
                connection.commit()
            season = _wrapped(ci, tag="%23Q0002").json()["season"]
            assert (season["official_final_rank"], season["final_trophies"]) == (3, None)
            finals = _wrapped(ci).json()["league"]["final_trophies"]
            assert (finals["players"], finals["average"]) == (1, 5856)
        finally:
            database.close()


PLAYED, RESTED, UNPROVEN = "#2PP", "#8PP", "#9PP"


def test_wrapped_tells_the_finish_the_worker_published_on_the_boards(
    database_url: str, archive_server, monkeypatch
) -> None:
    """Saved game responses in, the real worker's days, summaries and Daily
    boards out: Wrapped's ranks, EODs and comparison match the boards.
    PLAYED ends Day 27 at 5,440 and Day 28 at 5,320; RESTED sits at 5,400.
    UNPROVEN is first read 8 hours into Day 28 and has no official total, so
    their saved Season has no finish and the comparison leaves them out."""
    day_27, day_28 = day(27, PREVIOUS_SEASON), day(28, PREVIOUS_SEASON)
    season_id = str(int(PREVIOUS_SEASON.timestamp()))
    with domain_database(database_url) as ci:
        story = _story(ci, archive_server, monkeypatch, PLAYED, RESTED, UNPROVEN)
        story.players[PLAYED].battles = (
            _saturday(day_27) + attacks(day_28, 40, 40, 40) + defenses(day_28, *[30] * 8)
        )
        story.players[UNPROVEN].battles = (
            attacks(day_28, *[40] * 6) + defenses(day_28, *[30] * 5)
        )
        for reset, played in ((day_27, 5600), (day_28, 5440)):
            story.reset(reset, {PLAYED: (played, PREVIOUS_SEASON), RESTED: (5400, PREVIOUS_SEASON)})
        story.read(UNPROVEN, day_28 + timedelta(hours=8), 5044, PREVIOUS_SEASON)
        story.read(UNPROVEN, day_28 + timedelta(hours=8, minutes=1))
        story.reads(SEASON - timedelta(minutes=10),
                    {PLAYED: 5320, RESTED: 5400, UNPROVEN: 5044}, PREVIOUS_SEASON)
        story.reset(SEASON, {tag: (5000, SEASON) for tag in story.players}, run=False)
        story.history(SEASON + timedelta(minutes=34), SEASON,
                      {PLAYED: 5320, RESTED: 5400}, {PLAYED: 812, RESTED: 700})
        story.run_worker()
        story.reads(SEASON + timedelta(minutes=20), {tag: 5000 for tag in story.players})
        story.wait(timedelta(hours=1))
        assert story.unfinished_jobs() == []
        day_27_board = _board_totals(story.served_board(day_28))
        last_board = _board_totals(story.served_board(SEASON))
        with psycopg.connect(ci) as connection:
            report = materialize_completed_seasons(
                connection, season_id=season_id, max_players=1000, now=datetime.now(UTC),
            )
            connection.commit()
            assert (report["season_completed"], report["failures"]) == (True, [])
            unproven_finish = connection.execute(
                "SELECT end_trophies FROM player_season_summaries AS summary"
                " JOIN players AS player ON player.id = summary.player_id"
                " WHERE player.normalized_tag = %s AND official_season_id = %s",
                (UNPROVEN, season_id),
            ).fetchone()
        pages = {
            tag: _wrapped(ci, tag=tag.replace("#", "%23")).json() for tag in (PLAYED, RESTED)
        }

    assert list(day_27_board.items()) == [(PLAYED, 5440), (RESTED, 5400)]
    assert list(last_board.items())[:2] == [(RESTED, 5400), (PLAYED, 5320)]
    assert unproven_finish == (None,)
    for tag, official_rank, final_rank, before in ((PLAYED, 812, 2, 1), (RESTED, 700, 1, 2)):
        season = pages[tag]["season"]
        assert season["official_season_id"] == season_id
        assert season["official_final_rank"] == official_rank
        assert season["tracked_final_rank"] == final_rank
        assert season["final_trophies"] == season["tracked_end_trophies"] == last_board[tag]
        day_27_shown, day_28_shown = season["days"][26:]
        assert (day_27_shown["reset_rank"], day_27_shown["eod"]) == (before, day_27_board[tag])
        assert (day_28_shown["reset_rank"], day_28_shown["eod"]) == (final_rank, last_board[tag])
        finals = pages[tag]["league"]["final_trophies"]
        assert (finals["players"], finals["average"]) == (2, 5360)
    played = pages[PLAYED]["season"]["days"][27]
    assert (played["state"], played["net_change"]) == ("played", -120)
    assert (played["attack_count"], played["defense_count"]) == (3, 8)
    assert pages[RESTED]["season"]["days"][27]["state"] == "unplayed"
    assert pages[PLAYED]["detail"]["attack_count"] == 5
    assert [pages[tag]["league"]["final_trophies"]["beats_percent"]
            for tag in (PLAYED, RESTED)] == [0, 50]


def test_players_without_a_finished_season(database_url: str) -> None:
    with domain_database(database_url) as ci:
        with psycopg.connect(ci) as connection:
            _player(connection, "#2PP")
            connection.commit()
        response = _wrapped(ci)
        assert response.status_code == 200, response.text
        assert response.json() == {
            "kind": "season-wrapped", "tag": "#2PP", "name": None, "clan": None,
            "seasons": [], "waiting": [], "season": None,
        }
        assert _wrapped(ci, f"?season={SEASON_ID}").json() == {"error": "season_not_found"}
        assert _wrapped(ci, tag="%239QQ").json() == {"error": "player_not_found"}
