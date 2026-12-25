"""End-to-end: a player's own attack armies this Season beside last Season,
and the Armies cards' day windows early in a Season, from saved battle logs
through the Daily boards to the private API.

The first was asked for as a data read before anything is shown: each side has
to say which Legend days it covers, because on 23 December 2026 the worker's
saved counts covered only 20 of last Season's 28. The other 8 had been rebuilt
after the new Season began, when the worker no longer counted them again.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import psycopg
from api_security_support import KEY, _signed_headers
from api_security_support import NOW as SIGNED_AT
from domain_test_support import as_api_role, domain_database
from fastapi.testclient import TestClient
from reset_scenarios_postgres_support import (
    PREVIOUS_SEASON,
    SEASON,
    THROWER,
    Battle,
    _even,
    _ranked,
    _story,
    attacks,
    day,
    defenses,
)

from clashlens import army_types
from clashlens.api import create_app
from clashlens.api_db import ApiDatabase

A, B, NEW = "#2PP", "#8PP", "#9PP"
HYDRA = "u8x8-6x65"
HOUR, NOON = timedelta(hours=1), timedelta(hours=7)
DAY_23, DAY_24, DAY_25 = (day(number, PREVIOUS_SEASON) for number in (23, 24, 25))
DAY_3, DAY_4 = day(3), day(4)
IN_FLIGHT = timedelta(minutes=4, seconds=30)
OTHERS = 40


def _client(api: ApiDatabase, now: list[datetime]) -> TestClient:
    """The private API at the last time in ``now``."""
    return TestClient(create_app(
        api, keys={("typescript-website", "current"): KEY},
        clock=lambda: SIGNED_AT, now=lambda: now[-1], dashboard_enabled=True,
    ))


def _read(client: TestClient, tag: str = A, status: int = 200,
          path: str = "armies/seasons") -> dict:
    target = f"/v1/players/{tag.replace('#', '%23')}/{path}"
    response = client.get(target, headers=_signed_headers(target))
    assert response.status_code == status, response.text
    return response.json()


def _counts(battles: int, three_stars: int, trophies: int) -> dict:
    return {"battles": battles, "three_stars": three_stars, "trophies": trophies}


def _side(result: dict, side: str) -> tuple:
    return (result[side]["season"]["start"][:10], result[side]["days"],
            result[side]["covered_days"], result[side]["total"])


def _rows(result: dict) -> list[tuple]:
    return [(row["name"], row["this_season"], row["last_season"]) for row in result["rows"]]


def _defended(start: datetime) -> list[Battle]:
    """8 defenses of 30 against Thrower, so no automatic loss."""
    return defenses(start, *[30] * 8, army=THROWER)


def _counted(connection_info: str, start: datetime) -> tuple[str | None, str | None]:
    """Which build of the day the worker's saved counts are of, and which
    build its army records are of now."""
    with psycopg.connect(connection_info) as connection:
        return connection.execute(
            """
            SELECT (SELECT fact_input_hash FROM army_type_counted_days
                    WHERE ranked_day_start = %(day)s),
                   (SELECT fact_input_hash FROM army_analytics_completed_days
                    WHERE ranked_day_start = %(day)s)
            """,
            {"day": start},
        ).fetchone()


def test_own_armies_this_season_beside_last_season(
    database_url: str, archive_server, monkeypatch
) -> None:
    """A attacks on last Season's Days 23 and 24 and this Season's Day 3, and
    defends 8 times a day. Day 24's last attack ends 30 seconds after the Reset
    reads A's battle log, and the next log is read at this Season's Day 3
    Reset: Day 24 is saved again a week later, too late for the worker to count
    its armies again. Day 3's last attack ends the same way and shows at 05:21.
    Each day counts again once its army records hold the late attack, up to 6
    hours after its new result. B shares the boards, which rank by the total at
    05:00, before the late attacks. NEW's first Legend day is Day 3, without
    an attack."""
    old, new = PREVIOUS_SEASON, SEASON
    with domain_database(database_url) as info:
        story = _story(info, archive_server, monkeypatch, A, B, NEW)
        story.players[A].battles = [
            *attacks(DAY_23, 40, army=THROWER), *attacks(DAY_23 + HOUR, 26, army=HYDRA),
            *_defended(DAY_23),
            *attacks(DAY_24, 29, army=THROWER), *_defended(DAY_24),
            Battle(DAY_25 + IN_FLIGHT, 40, True, army=THROWER),
            *attacks(DAY_3, 40, 11, army=HYDRA), *_defended(DAY_3),
            Battle(DAY_4 + IN_FLIGHT, 40, True),
        ]
        story.players[B].battles = [*_even(DAY_23), *_even(DAY_24), *_even(DAY_3)]
        story.players[NEW].battles = _defended(DAY_3)
        story.reset(DAY_23, {A: (5600, old), B: (5500, old)})
        story.reset(DAY_24, {A: (5426, old), B: (5500, old)})
        story.reset(DAY_25, {A: (5215, old), B: (5500, old)})

        now = [DAY_25 + NOON]
        api = ApiDatabase(as_api_role(info))
        try:
            with _client(api, now) as client:
                unlabelled = _read(client)
                story.count_armies(now[-1])
                first_count = _counted(info, DAY_24)
                last_autumn = _read(client)

                story.reset(DAY_3, {A: (5400, new), B: (5500, new), NEW: (5400, new)})
                story.reset(DAY_4, {A: (5211, new), B: (5500, new), NEW: (5160, new)})
                now.append(DAY_4 + NOON)
                story.count_armies(now[-1])
                one_waits, no_attack = _read(client), _read(client, NEW)

                story.reads(DAY_4 + timedelta(minutes=20), {A: 5251})
                story.run_worker()
                saved_again = [story.saved_day(A, start) for start in (DAY_24, DAY_3)]
                both_wait = _read(client)

                story.wait(timedelta(hours=6))
                story.count_armies(now[-1])
                late_count = _counted(info, DAY_24)
                boards = [_ranked(story.served_board(end)) for end in (DAY_25, DAY_4)]
                rebuilt = _read(client)
                unfinished = story.unfinished_jobs()

                now.append(SEASON + timedelta(days=28) + NOON)
                next_season = _read(client)
                unknown = _read(client, "#QQQ", 404)
        finally:
            api.close()

    assert unfinished == []
    assert _side(unlabelled, "this_season") == ("2026-09-07", 24, [], None)
    assert unlabelled["rows"] == []

    day_23, day_24, day_3 = (start.isoformat() for start in (DAY_23, DAY_24, DAY_3))
    assert _side(last_autumn, "this_season") == (
        "2026-09-07", 24, [day_23, day_24], _counts(3, 1, 95))
    assert _side(last_autumn, "last_season") == ("2026-08-10", 28, [], None)

    assert (one_waits["calendar"]["season_id"], one_waits["calendar"]["day_number"]) == (
        str(int(SEASON.timestamp())), 4)
    waiting = ("2026-09-07", 28, [day_23], _counts(2, 1, 66))
    assert _side(one_waits, "this_season") == ("2026-10-05", 3, [day_3], _counts(2, 1, 51))
    assert _side(one_waits, "last_season") == waiting
    assert _side(no_attack, "this_season") == ("2026-10-05", 3, [day_3], _counts(0, 0, 0))
    assert _side(no_attack, "last_season") == ("2026-09-07", 28, [], None)

    assert [(saved["state"], saved["end"], saved["attacks"]) for saved in saved_again] == [
        ("Complete", 5255, 2), ("Complete", 5251, 3)]
    assert _side(both_wait, "this_season") == ("2026-10-05", 3, [], None)
    assert _side(both_wait, "last_season") == waiting

    assert first_count[0] == first_count[1] is not None
    assert late_count[0] == first_count[0] != late_count[1]
    assert boards == [{B: 5500, A: 5215}, {B: 5500, A: 5211, NEW: 5160}]
    this_season = ("2026-10-05", 3, [day_3], _counts(3, 2, 91))
    assert _side(rebuilt, "this_season") == this_season
    assert _side(rebuilt, "last_season") == (
        "2026-09-07", 28, [day_23, day_24], _counts(4, 2, 135))
    assert _rows(rebuilt) == [
        ("Hydra", _counts(2, 1, 51), _counts(1, 0, 26)),
        ("Thrower", _counts(0, 0, 0), _counts(3, 2, 109)),
    ]

    assert _side(next_season, "this_season") == ("2026-11-02", 0, [], None)
    assert _side(next_season, "last_season") == ("2026-10-05", 28, *this_season[2:])
    assert _rows(next_season) == [("Hydra", None, _counts(2, 1, 51))]
    assert unknown == {"error": "player_not_found"}


def test_armies_windows_stop_at_day_1(
    database_url: str, archive_server, monkeypatch
) -> None:
    """Issue 736: early in a Season, the Armies cards' windows counted last
    Season's last days. A plays last Season's Days 27 and 28 and this Season's
    Days 1 to 3, one attack and 8 defenses of 30 a day. B defends the same
    against an army no type names, which only the Legends total counts. Last
    Season's two days stay saved and counted throughout."""
    old, new = PREVIOUS_SEASON, SEASON
    day_27, day_28 = day(27, old), day(28, old)
    day_1, day_2 = day(1), day(2)

    def windows(client, *sizes: int) -> dict:
        return {
            (lens, days): _read(client, path=f"armies?lens={lens}&days={days}")
            for lens, days in (*(("defense", size) for size in sizes),
                               ("offense", 3), ("offense", 7))
        }

    with domain_database(database_url) as info:
        story = _story(info, archive_server, monkeypatch, A, B)
        story.players[A].battles = [
            battle
            for start, gain, army in (
                (day_27, 40, THROWER), (day_28, 26, HYDRA), (day_1, 40, THROWER),
                (day_2, 29, HYDRA), (DAY_3, 40, HYDRA))
            for battle in (*attacks(start, gain, army=army), *_defended(start))
        ]
        story.players[B].battles = [
            battle for start in (day_27, day_28, day_1, day_2, DAY_3)
            for battle in _even(start)
        ]
        story.reset(day_27, {A: (5600, old), B: (5500, old)})
        story.reset(day_28, {A: (5400, old), B: (5500, old)})
        now = [day_28 + NOON]
        api = ApiDatabase(as_api_role(info))
        try:
            with _client(api, now) as client:
                story.count_armies(now[-1])
                on_day_28 = windows(client, 7)

                ends = {A: 5186, B: 5500}
                story.reads(day_1 - timedelta(minutes=10), ends, old)
                story.reset(day_1, {A: (5000, new), B: (5000, new)})
                story.history(day_1 + timedelta(hours=6), day_1, ends)
                story.run_worker()
                now.append(day_1 + NOON)
                story.count_armies(now[-1])
                on_day_1 = windows(client, 1, 3, 7, 28)
                last_season = _read(client)["last_season"]

                story.reset(day_2, {A: (4800, new), B: (5000, new)})
                now.append(day_2 + NOON)
                story.count_armies(now[-1])
                on_day_2 = windows(client, 1, 3, 7, 28)

                story.reset(DAY_3, {A: (4589, new), B: (5000, new)})
                story.reset(DAY_4, {A: (4389, new), B: (5000, new)})
                now.append(DAY_4 + NOON)
                story.count_armies(now[-1])
                on_day_4 = windows(client, 1, 2, 3, 7, 28)
                boards = [_ranked(story.served_board(end)) for end in (day_1, DAY_4)]
                unfinished = story.unfinished_jobs()
        finally:
            api.close()

    assert unfinished == []
    assert boards == [{B: 5500, A: 5186}, {B: 5000, A: 4389}]
    for answers in (on_day_28, on_day_1, on_day_2, on_day_4):
        assert [answer["days"] for answer in answers.values()] == [
            days for _lens, days in answers]

    def covered(answers: dict) -> dict:
        return {window: answer["covered_days"] for window, answer in answers.items()}

    assert covered(on_day_28) == {key: [day_27.isoformat()] for key in on_day_28}

    assert last_season["covered_days"] == [day_27.isoformat(), day_28.isoformat()]
    assert covered(on_day_1) == {key: [] for key in on_day_1}
    for answer in on_day_1.values():
        assert (answer["rows"], answer["total"]) == ([], _counts(0, 0, 0))

    assert covered(on_day_2) == {key: [day_1.isoformat()] for key in on_day_2}
    assert on_day_2["defense", 7]["total"] == _counts(8, 0, 240)
    assert on_day_2["offense", 7]["total"] == _counts(1, 1, 40)

    season = [start.isoformat() for start in (day_1, day_2, DAY_3)]
    assert covered(on_day_4) == {
        ("defense", 1): season[2:], ("defense", 2): season[1:],
        ("defense", 3): season, ("defense", 7): season, ("defense", 28): season,
        ("offense", 3): season, ("offense", 7): season,
    }
    assert on_day_4["defense", 28]["total"] == _counts(24, 0, 720)
    assert on_day_4["defense", 28]["legends_total"] == _counts(48, 0, 1440)
    assert [
        (row["name"], row["battles"], row["three_stars"], row["trophies"])
        for row in on_day_4["offense", 7]["rows"]
    ] == [("Hydra", 2, 1, 69), ("Thrower", 1, 1, 40)]


def test_reads_only_the_players_attacks_while_statistics_predate_the_season(
    database_url: str, archive_server, monkeypatch
) -> None:
    """The comparison must not slow the dashboard. On 23 December 2026
    production's statistics about these records were older than the Season,
    and PostgreSQL read every player's attacks in it to find one player's:
    over 5 s instead of 0.2 s. For each Season's one covered day it reads A's
    two attacks twice: to check them against the log, then to add them up."""
    read = []
    read_outcomes = army_types.read_type_outcomes

    def counted(connection, **query):
        rows = read_outcomes(connection, **query)
        read.append(_facts_read(connection))
        return rows

    with domain_database(database_url) as info:
        story = _story(info, archive_server, monkeypatch, A)
        story.players[A].battles = [
            battle for start in (DAY_23, DAY_3) for battle in (
                *attacks(start, 40, army=THROWER), *attacks(start + HOUR, 26, army=HYDRA),
                *_defended(start))
        ]
        story.reset(DAY_23, {A: (5600, PREVIOUS_SEASON)})
        story.reset(DAY_24, {A: (5426, PREVIOUS_SEASON)})
        story.count_armies(DAY_24 + NOON)
        _copy_to_others(info, DAY_23, list(range(1, 29)))
        with psycopg.connect(info, autocommit=True) as connection:
            connection.execute("ANALYZE army_analytics_battle_facts")
        story.reset(DAY_3, {A: (5400, SEASON)})
        story.reset(DAY_4, {A: (5226, SEASON)})
        _copy_to_others(info, DAY_3, [3])
        monkeypatch.setattr(army_types, "read_type_outcomes", counted)
        api = ApiDatabase(as_api_role(info))
        try:
            with _client(api, [DAY_4 + NOON]) as client:
                result = _read(client)
        finally:
            api.close()
    assert result["this_season"]["total"] == result["last_season"]["total"] == _counts(2, 1, 66)
    assert read == [4, 8]


def _facts_read(connection) -> int:
    """Records this request has read, whether it kept them or filtered them out."""
    return connection.execute(
        "SELECT seq_tup_read + idx_tup_fetch FROM pg_stat_xact_user_tables"
        " WHERE relname = 'army_analytics_battle_facts'"
    ).fetchone()[0]


def _copy_to_others(connection_info: str, start: datetime, days: list[int]) -> None:
    """Give OTHERS players 8 attacks on each of the Season's ``days``, copied
    from the day at ``start``, and keep the table's statistics as they are."""
    with psycopg.connect(connection_info, autocommit=True) as connection:
        connection.execute(
            "ALTER TABLE army_analytics_battle_facts SET (autovacuum_enabled = false)")
        connection.execute("SET session_replication_role = replica")
        connection.execute(
            """
            INSERT INTO army_analytics_battle_facts (
                battle_id, evidence_id, decode_id, source_ranked_day_version_id,
                ranked_day_start, official_season_id, season_day_number, lens,
                population_player_id, battle_time_trophies, stars,
                destruction_percentage, army_state, perspective_disagreement,
                input_hash, version
            )
            SELECT (SELECT min(battle_id) FROM army_analytics_battle_facts)
                       - row_number() OVER (),
                   evidence_id, decode_id, source_ranked_day_version_id,
                   ranked_day_start + (day - season_day_number) * interval '1 day',
                   official_season_id, day, lens, 1000 + other,
                   battle_time_trophies, stars, destruction_percentage,
                   army_state, perspective_disagreement, input_hash, 1
            FROM army_analytics_battle_facts,
                 generate_series(1, %s) AS other, unnest(%s::integer[]) AS day,
                 generate_series(1, 4)
            WHERE ranked_day_start = %s AND lens = 'offense' AND is_current
            """,
            (OTHERS, days, start),
        )
