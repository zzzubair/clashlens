"""New evidence queues the ended days it can change (``queue_refresh``)."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from collector_db_postgres_support import NOW, _handoff, _hash, _player
from collector_db_postgres_support import NOW as _PLAYER_NOW
from domain_test_support import domain_database, store_observation
from first_battle_log_postgres_support import LOSS, WIN, _log
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from reconciliation_postgres_support import _profile
from reset_reading_before_loss_postgres_support import DAY_B, DAY_C, DAY_D
from reset_settlement_state_postgres_support import TAG, _process, _reset_work

from clashlens import claimed_jobs, queue_refresh, reconciliation_db
from clashlens.background_pacing import DAY_RECHECK_PRIORITY
from clashlens.collector_db import CollectorDatabase
from clashlens.db import Database
from clashlens.domain import ranked_day_for
from clashlens.reconciliation import (
    DISPUTED_BATTLE_REASONS,
    RECONCILIATION_RULE_VERSION,
)


def _queued(connection_info: str, prefix: str) -> list[tuple[str, str]]:
    with psycopg.connect(connection_info) as connection:
        return sorted(
            (str(row[0]), str(row[1]))
            for row in connection.execute(
                "SELECT input_json ->> 'player_id', input_json ->> 'ranked_day_start'"
                " FROM python_processing_jobs WHERE deduplication_key LIKE %s",
                (prefix + "%",),
            )
        )


def _rechecked(connection_info: str, observation_id: int) -> list[tuple[str, str]]:
    """The days a saved battle log queued, as a reading or by its reports."""
    return sorted({*_queued(connection_info, f"reconcile:log:{observation_id}:"),
                   *_queued(connection_info, f"reconcile:report:{observation_id}:")})


def test_unchanged_battle_log_check_after_a_profile_read_queues_the_day(
    database_url: str,
) -> None:
    # An unchanged check saves no response, yet covers a profile read since
    # the last check: the day that ended at the latest Reset is queued once.
    with domain_database(database_url) as connection_info:
        player_id = _player(connection_info, now=_PLAYER_NOW)
        database = CollectorDatabase(connection_info)
        for key, response_hash, endpoint, minutes in (
            ("log-1", _hash("a"), "battle_log", 0),
            ("profile-1", _hash("b"), "profile", 5),
            ("log-2", _hash("a"), "battle_log", 10),
            ("log-3", _hash("a"), "battle_log", 15),
        ):
            database.record_response(_handoff(
                occurrence_key=key, response_hash=response_hash, player_id=player_id,
                endpoint=endpoint, completed_at=NOW + timedelta(minutes=minutes),
            ))
        queued = _queued(connection_info, "reconcile:check:")

    assert queued == [(str(player_id), "2020-09-09T05:00:00Z")]


def test_a_check_after_the_reset_recalculates_an_unproven_reset_total_at_once(
    database_url: str,
) -> None:
    # A reading after the Reset can prove the ended day's stored Reset total
    # only once a battle log covers it, and the collector's unchanged check
    # covers it without saving a log. Within an hour of the Reset, each such
    # check of a day whose newest result stores the total unproven
    # recalculates it at the day's own priority, above the day recheck lane,
    # and one while it waits, even for a newer result, joins it; one while
    # that result is still Live, an hour after the Reset, or once the total
    # is proven, queues nothing.
    reset = datetime(2026, 11, 15, 5, tzinfo=UTC)
    day_start = reset - timedelta(days=1)
    with domain_database(database_url) as connection_info:
        player_id = _player(connection_info, now=reset)

        def save(version: int, proven: bool, state: str = "Partial") -> None:
            with psycopg.connect(connection_info) as connection:
                connection.execute("SET LOCAL session_replication_role = replica")
                connection.execute(
                    """
                    INSERT INTO ranked_day_versions (
                        player_id, ranked_day_start, ranked_day_end, official_season_id,
                        season_day_number, season_anchor_rule_version,
                        reconciliation_rule_version, input_hash, result_hash, version,
                        state, confidence, formula_components
                    ) VALUES (%s, %s, %s, %s, 11, 'test', %s, repeat('a', 64),
                              repeat(%s, 64), %s, %s, 'uncertain', %s)
                    """,
                    (player_id, day_start, reset, ranked_day_for(day_start).official_season_id,
                     RECONCILIATION_RULE_VERSION, str(version), version, state,
                     json.dumps({"reset_total": {"value": 5000, "proven": proven}})),
                )

        options = conninfo_to_dict(connection_info).get("options", "")
        collector = CollectorDatabase(
            make_conninfo(connection_info, options=f"{options} -c role=clashlens_collector"))

        def check(key: str, minutes: int) -> None:
            collector.record_response(_handoff(
                occurrence_key=key, response_hash=_hash("a"), player_id=player_id,
                endpoint="battle_log", completed_at=reset + timedelta(minutes=minutes)))

        def queued() -> list[tuple[str, bool]]:
            with psycopg.connect(connection_info) as connection:
                return connection.execute(
                    "SELECT input_json ->> 'ranked_day_start', priority > %s"
                    " FROM python_processing_jobs WHERE input_json ->> 'trigger' = 'reset_proof'",
                    (DAY_RECHECK_PRIORITY,),
                ).fetchall()

        seen = []
        save(1, False, "Live")
        check("log-1", 4)
        check("log-2", 10)
        seen.append(queued())
        save(2, False)
        check("log-3", 24)
        seen.append(queued())
        # A newer unproven result joins the recalculation still waiting.
        save(3, False)
        check("log-4", 26)
        seen.append(queued())
        # A worker ran it, so a later check that queued would add one.
        with psycopg.connect(connection_info) as connection:
            connection.execute(
                "UPDATE python_processing_jobs SET status = 'complete',"
                " completed_at = clock_timestamp() WHERE input_json ->> 'trigger' = 'reset_proof'")
        check("log-5", 61)
        save(4, True)
        check("log-6", 30)
        seen.append(queued())
        collector.close()

    day = "2026-11-14T05:00:00Z"
    assert seen == [[], [(day, True)], [(day, True)], [(day, True)]]


def test_only_new_battle_reports_queue_their_day_and_the_day_before(
    database_url: str, archive_server
) -> None:
    # Days B and C are saved. A log repeating day C's attack unchanged, in
    # the hour after day C's Reset, queues only day C, which it can judge as
    # a reading; one adding a day C defense queues day C and day B. A day's
    # queued recheck covers both.
    day_b = [(DAY_B + timedelta(hours=hour), False) for hour in range(1, 9)]
    attack = (DAY_C + timedelta(hours=1), True)
    late_defense = (DAY_C + timedelta(hours=20), False)
    with domain_database(database_url) as connection_info:
        jobs = _reset_work(
            connection_info, archive_server, DAY_B, profile=_profile(6000), log=_log()
        )
        jobs += _reset_work(
            connection_info, archive_server, DAY_C, profile=_profile(5680),
            log=_log(*day_b),
        )
        jobs += _reset_work(
            connection_info, archive_server, DAY_D, profile=_profile(5720),
            log=_log(attack),
        )
        _process(connection_info, archive_server, jobs)
        queued = []
        for minutes, battles in ((30, (attack,)), (40, (attack, late_defense))):
            observation_id, log_job = store_observation(
                connection_info, archive_server, occurrence_key=f"log-{minutes}",
                endpoint="battle_log", body=_log(*battles),
                observed_at=DAY_D + timedelta(minutes=minutes), normalized_tag=TAG,
            )
            _process(connection_info, archive_server, [log_job])
            queued.append(_rechecked(connection_info, observation_id))
        with psycopg.connect(connection_info) as connection:
            player_id = str(connection.execute(
                "SELECT id FROM players WHERE normalized_tag = %s", (TAG,)
            ).fetchone()[0])

    assert queued[0] == [(player_id, f"{DAY_C:%Y-%m-%dT%H:%M:%SZ}")]
    assert queued[1] == [
        (player_id, f"{DAY_B:%Y-%m-%dT%H:%M:%SZ}"),
        (player_id, f"{DAY_C:%Y-%m-%dT%H:%M:%SZ}"),
    ]


def _day(connection_info: str, tag: str, day_start) -> tuple:
    with psycopg.connect(connection_info) as connection:
        return connection.execute(
            """
            SELECT day.state, day.confidence, day.failure_reasons
            FROM ranked_day_versions AS day
            JOIN players AS player ON player.id = day.player_id
            WHERE player.normalized_tag = %s AND day.ranked_day_start = %s
            ORDER BY day.version DESC LIMIT 1
            """,
            (tag, day_start),
        ).fetchone()


def _calculate(connection_info: str, archive_server, tag: str, day_start) -> None:
    database = Database(connection_info)
    try:
        job = reconciliation_db.enqueue_reconciliation(
            database, player_tag=tag, day_start=day_start, now=DAY_D,
            request_key=f"test-{tag}",
        )
    finally:
        database.close()
    _process(connection_info, archive_server, [job])


def test_unchanged_covering_check_lets_a_later_reading_contradict_the_day(
    database_url: str, archive_server
) -> None:
    # Day B's 05:20 Reset reading proves it. A 05:40 reading 10 more cannot
    # contradict it while no battle log covers it; an unchanged 05:45 check of
    # the Reset log, which saves no log, covers it, and the day is judged.
    day_b = [(DAY_B + timedelta(hours=1), True)] + [
        (DAY_B + timedelta(hours=hour), False) for hour in range(2, 10)
    ]
    end_b = 6000 + WIN - 8 * LOSS
    reset_log = _log(*day_b)
    digest = hashlib.sha256(reset_log).hexdigest()
    with domain_database(database_url) as connection_info:
        jobs = _reset_work(
            connection_info, archive_server, DAY_B, profile=_profile(6000), log=_log()
        )
        jobs += _reset_work(
            connection_info, archive_server, DAY_C, profile=_profile(end_b),
            log=reset_log, profile_at=DAY_C + timedelta(minutes=20),
        )
        jobs.append(store_observation(
            connection_info, archive_server, occurrence_key="later-profile",
            endpoint="profile", body=_profile(end_b + 10),
            observed_at=DAY_C + timedelta(minutes=40), normalized_tag=TAG,
        )[1])
        _process(connection_info, archive_server, jobs)
        _calculate(connection_info, archive_server, TAG, DAY_B)
        before = _day(connection_info, TAG, DAY_B)
        with psycopg.connect(connection_info) as connection:
            player_id, log_id = connection.execute(
                "SELECT player_id, id FROM collector_observations"
                " WHERE endpoint = 'battle_log' AND response_completed_at = %s",
                (DAY_C,),
            ).fetchone()
            connection.execute(
                """
                INSERT INTO collector_response_state (
                    scope, identity_key, endpoint, player_id, normalized_tag,
                    last_response_hash, last_content_fingerprint, last_occurrence_key,
                    last_applied_occurrence_key, last_seen_at, last_observation_id,
                    last_success_at
                ) VALUES ('player', %s, 'battle_log', %s, %s, %s, %s, 'reset-log',
                          'reset-log', %s, %s, %s)
                """,
                (TAG, player_id, TAG, digest, digest, DAY_C, log_id, DAY_C),
            )
        unchanged = CollectorDatabase(connection_info).record_response(_handoff(
            occurrence_key="covering-check", response_hash=digest, player_id=player_id,
            endpoint="battle_log", completed_at=DAY_C + timedelta(minutes=45),
        ))
        _process(connection_info, archive_server, [])
        after = _day(connection_info, TAG, DAY_B)

    assert unchanged.observation_id is None
    assert before[:2] == ("Complete", "exact")
    assert after[:2] == ("Inconsistent", "uncertain")
    assert "trophy_equation_mismatch" in after[2]


def test_a_log_after_the_first_hour_lets_a_reading_inside_it_contradict_the_day(
    database_url: str, archive_server
) -> None:
    # Day B's 05:20 Reset reading proves it, and nothing in the hour after
    # the Reset changes that: it is settled. A 05:55 reading 10 more is
    # inside that hour, but cannot contradict the day while no battle log
    # covers it; the next log, saved at 06:05, covers it, and the day is
    # judged.
    day_b = [(DAY_B + timedelta(hours=1), True)] + [
        (DAY_B + timedelta(hours=hour), False) for hour in range(2, 10)
    ]
    end_b = 6000 + WIN - 8 * LOSS
    reset_log = _log(*day_b)
    with domain_database(database_url) as connection_info:
        jobs = _reset_work(
            connection_info, archive_server, DAY_B, profile=_profile(6000), log=_log()
        )
        jobs += _reset_work(
            connection_info, archive_server, DAY_C, profile=_profile(end_b),
            log=reset_log, profile_at=DAY_C + timedelta(minutes=20),
        )
        jobs.append(store_observation(
            connection_info, archive_server, occurrence_key="later-profile",
            endpoint="profile", body=_profile(end_b + 10),
            observed_at=DAY_C + timedelta(minutes=55), normalized_tag=TAG,
        )[1])
        _process(connection_info, archive_server, jobs)
        _calculate(connection_info, archive_server, TAG, DAY_B)
        before = _day(connection_info, TAG, DAY_B)
        _process(connection_info, archive_server, [store_observation(
            connection_info, archive_server, occurrence_key="covering-log",
            endpoint="battle_log", body=reset_log,
            observed_at=DAY_C + timedelta(minutes=65), normalized_tag=TAG,
        )[1]])
        after = _day(connection_info, TAG, DAY_B)

    assert before[:2] == ("Complete", "exact")
    assert after[:2] == ("Inconsistent", "uncertain")


def test_late_opponent_report_settles_the_battles_day_for_both_players(
    database_url: str, archive_server
) -> None:
    # The player's log reports a 2-star, 60% defense against #GQPP on day B;
    # the attacker's log first reports 3 stars and 100%, so both days hold a
    # disputed battle. The attacker's corrected log, saved after day B ended,
    # agrees, and both players' day B is calculated again without it.
    at = f"{DAY_B + timedelta(hours=3):%Y%m%dT%H%M%S.000Z}"
    defense = {**json.loads(_log((DAY_B, False)))["items"][0],
               "opponentPlayerTag": "#GQPP", "battleTimestamp": at}
    attack = {**json.loads(_log((DAY_B, True)))["items"][0],
              "opponentPlayerTag": TAG, "battleTimestamp": at}
    corrected = {**attack, "stars": 2, "destructionPercentage": 60}
    with domain_database(database_url) as connection_info:
        jobs = _reset_work(
            connection_info, archive_server, DAY_B, profile=_profile(6000), log=_log()
        )
        jobs.append(store_observation(
            connection_info, archive_server, occurrence_key="attacker-log",
            endpoint="battle_log", body=json.dumps({"items": [attack]}).encode(),
            observed_at=DAY_B + timedelta(hours=4), normalized_tag="#GQPP",
        )[1])
        jobs += _reset_work(
            connection_info, archive_server, DAY_C, profile=_profile(6000 - LOSS),
            log=json.dumps({"items": [defense]}).encode(),
        )
        _process(connection_info, archive_server, jobs)
        _calculate(connection_info, archive_server, "#GQPP", DAY_B)
        before = [_day(connection_info, tag, DAY_B)[2] for tag in (TAG, "#GQPP")]
        _, log_job = store_observation(
            connection_info, archive_server, occurrence_key="attacker-corrected",
            endpoint="battle_log", body=json.dumps({"items": [corrected]}).encode(),
            observed_at=DAY_C + timedelta(hours=1), normalized_tag="#GQPP",
        )
        _process(connection_info, archive_server, [log_job])
        after = [_day(connection_info, tag, DAY_B)[2] for tag in (TAG, "#GQPP")]

    assert all(set(reasons) & DISPUTED_BATTLE_REASONS for reasons in before)
    assert not any(set(reasons) & DISPUTED_BATTLE_REASONS for reasons in after)


def test_one_new_battle_in_a_full_log_queues_only_its_two_players(
    database_url: str, archive_server
) -> None:
    # A 50-row log repeats day B's 8 defenses, one against #8PP, whose day B
    # is saved, adds 41 battles of another mode and one new defense against
    # #GQPP: only the player's and #GQPP's days are queued.
    day_b = [(DAY_B + timedelta(hours=hour), False) for hour in range(1, 9)]
    full = json.loads(_log(*day_b, filler=[
        DAY_B - timedelta(hours=9 - index / 10) for index in range(41)
    ]))
    full["items"].append({
        **full["items"][0], "opponentPlayerTag": "#GQPP",
        "battleTimestamp": f"{DAY_B + timedelta(hours=20):%Y%m%dT%H%M%S.000Z}",
    })
    with domain_database(database_url) as connection_info:
        jobs = _reset_work(
            connection_info, archive_server, DAY_B, profile=_profile(6000), log=_log()
        )
        jobs += _reset_work(
            connection_info, archive_server, DAY_C, profile=_profile(6000 - 8 * LOSS),
            log=_log(*day_b),
        )
        _process(connection_info, archive_server, jobs)
        with psycopg.connect(connection_info) as connection:
            connection.execute(
                "INSERT INTO players (normalized_tag, active) VALUES ('#GQPP', true)"
            )
        for tag in ("#8PP", "#GQPP"):
            _calculate(connection_info, archive_server, tag, DAY_B)
        observation_id, log_job = store_observation(
            connection_info, archive_server, occurrence_key="full-log",
            endpoint="battle_log", body=json.dumps(full).encode(),
            observed_at=DAY_C + timedelta(hours=1), normalized_tag=TAG,
        )
        _process(connection_info, archive_server, [log_job])
        with psycopg.connect(connection_info) as connection:
            expected = {
                str(row[0]) for row in connection.execute(
                    "SELECT id FROM players WHERE normalized_tag IN (%s, '#GQPP')",
                    (TAG,),
                )
            }
        queued = {player for player, _ in _rechecked(connection_info, observation_id)}

    assert len(full["items"]) == 50
    assert queued == expected


def test_unchanged_full_log_check_covers_nothing(database_url: str, archive_server) -> None:
    # Day B's Reset reading names Season 0: it confirms day B but cannot
    # start day C. A later full 50-row log of another mode has the short Reset
    # log's fingerprint, so it is recorded unchanged, yet it can hide a
    # new-day battle: a 05:40 reading 40 more cannot contradict day B.
    day_b = [(DAY_B + timedelta(hours=1), True)] + [
        (DAY_B + timedelta(hours=hour), False) for hour in range(2, 10)
    ]
    end_b = 6000 + WIN - 8 * LOSS
    reset_log = _log(*day_b)
    digest = hashlib.sha256(reset_log).hexdigest()
    full = _log(filler=[DAY_C + timedelta(minutes=minute) for minute in range(50)])
    season_zero = json.loads(_profile(end_b))
    season_zero["currentLeagueSeasonId"] = 0
    with domain_database(database_url) as connection_info:
        jobs = _reset_work(
            connection_info, archive_server, DAY_B, profile=_profile(6000), log=_log()
        )
        jobs += _reset_work(
            connection_info, archive_server, DAY_C,
            profile=json.dumps(season_zero).encode(), log=reset_log,
        )
        jobs.append(store_observation(
            connection_info, archive_server, occurrence_key="later-profile",
            endpoint="profile", body=_profile(end_b + 40),
            observed_at=DAY_C + timedelta(minutes=40), normalized_tag=TAG,
        )[1])
        _process(connection_info, archive_server, jobs)
        _calculate(connection_info, archive_server, TAG, DAY_B)
        with psycopg.connect(connection_info) as connection:
            player_id, log_id = connection.execute(
                "SELECT player_id, id FROM collector_observations"
                " WHERE endpoint = 'battle_log' AND response_completed_at = %s",
                (DAY_C,),
            ).fetchone()
            connection.execute(
                """
                INSERT INTO collector_response_state (
                    scope, identity_key, endpoint, player_id, normalized_tag,
                    last_response_hash, last_content_fingerprint, last_occurrence_key,
                    last_applied_occurrence_key, last_seen_at, last_observation_id,
                    last_success_at
                ) VALUES ('player', %s, 'battle_log', %s, %s, %s, %s, 'reset-log',
                          'reset-log', %s, %s, %s)
                """,
                (TAG, player_id, TAG, digest, digest, DAY_C, log_id, DAY_C),
            )
        unchanged = CollectorDatabase(connection_info).record_response(_handoff(
            occurrence_key="full-check", response_hash=hashlib.sha256(full).hexdigest(),
            content_fingerprint=digest, player_id=player_id, endpoint="battle_log",
            completed_at=DAY_C + timedelta(minutes=45),
        ))
        _process(connection_info, archive_server, [])
        queued = _queued(connection_info, "reconcile:check:")
        day = _day(connection_info, TAG, DAY_B)

    assert unchanged.observation_id is None
    assert queued == [(str(player_id), f"{DAY_B:%Y-%m-%dT%H:%M:%SZ}")]
    assert day[0] == "Complete" and "trophy_equation_mismatch" not in day[2]


def test_a_report_changed_back_queues_its_days_again(
    database_url: str, archive_server
) -> None:
    # Day C's attack is reported at 3 stars and 100%, then 2 stars and 60%,
    # then 3 stars and 100% again: each change from the report before it
    # queues day C and day B, the change back included.
    day_b = [(DAY_B + timedelta(hours=hour), False) for hour in range(1, 9)]
    attack = json.loads(_log((DAY_C + timedelta(hours=1), True)))["items"][0]
    with domain_database(database_url) as connection_info:
        jobs = _reset_work(
            connection_info, archive_server, DAY_B, profile=_profile(6000), log=_log()
        )
        jobs += _reset_work(
            connection_info, archive_server, DAY_C, profile=_profile(5680),
            log=_log(*day_b),
        )
        jobs += _reset_work(
            connection_info, archive_server, DAY_D, profile=_profile(5720),
            log=json.dumps({"items": [attack]}).encode(),
        )
        _process(connection_info, archive_server, jobs)
        queued = []
        for minutes, stars, destruction in ((60, 2, 60), (70, 3, 100)):
            observation_id, log_job = store_observation(
                connection_info, archive_server, occurrence_key=f"log-{minutes}",
                endpoint="battle_log", body=json.dumps({"items": [
                    {**attack, "stars": stars, "destructionPercentage": destruction}
                ]}).encode(),
                observed_at=DAY_D + timedelta(minutes=minutes), normalized_tag=TAG,
            )
            _process(connection_info, archive_server, [log_job])
            queued.append(len(_rechecked(connection_info, observation_id)))

    assert queued == [2, 2]


@pytest.mark.parametrize("settled", [True, False])
def test_a_new_battle_after_the_first_hour_leaves_a_settled_day_before_alone(
    database_url: str, archive_server, settled: bool
) -> None:
    # The speed scope for the Reset board plan (December 2026): a battle log
    # first reporting a battle an hour or more into the new day leaves the
    # settled day before alone; 706 of 710 sampled such recalculations saved
    # nothing new, even with a reading after it, taken after the day was
    # saved. A battle inside that hour, even one first reported after
    # it, a changed report, or a day
    # before that is not settled (its Reset total unproven, as its end Reset
    # reading lacks its attack's gain, the attacker's profile lag) still
    # recalculates it.
    day_b = [(DAY_B + timedelta(hours=1), True)] + [
        (DAY_B + timedelta(hours=hour), False) for hour in range(2, 10)
    ]
    end_b = 6000 + WIN - 8 * LOSS
    early, late = (DAY_C + timedelta(minutes=30), False), (DAY_C + timedelta(hours=2), False)
    changed = json.loads(_log(early, late))
    changed["items"][1] = {**changed["items"][1], "stars": 1, "destructionPercentage": 45}
    with domain_database(database_url) as connection_info:
        jobs = _reset_work(
            connection_info, archive_server, DAY_B, profile=_profile(6000), log=_log()
        )
        jobs += _reset_work(
            connection_info, archive_server, DAY_C,
            profile=_profile(end_b if settled else end_b - WIN), log=_log(*day_b),
        )
        _process(connection_info, archive_server, jobs)
        before = _day(connection_info, TAG, DAY_B)
        # Production saves day B minutes after the Reset; this test runs
        # long after its dates. A reading after that, from the late battle
        # on, is none the result rests on.
        with psycopg.connect(connection_info) as connection:
            connection.execute("UPDATE ranked_day_versions SET created_at = %s"
                               " WHERE ranked_day_start = %s",
                               (DAY_C + timedelta(minutes=10), DAY_B))
        store_observation(
            connection_info, archive_server, occurrence_key="late-profile",
            endpoint="profile", body=_profile(end_b), normalized_tag=TAG,
            observed_at=DAY_C + timedelta(minutes=150),
        )
        queued = []
        for minutes, body in ((70, _log(early)), (180, _log(early, late)),
                              (240, json.dumps(changed).encode())):
            observation_id, log_job = store_observation(
                connection_info, archive_server, occurrence_key=f"log-{minutes}",
                endpoint="battle_log", body=body,
                observed_at=DAY_C + timedelta(minutes=minutes), normalized_tag=TAG,
            )
            _process(connection_info, archive_server, [log_job])
            queued.append([day for _, day in _rechecked(connection_info, observation_id)])
        after = _day(connection_info, TAG, DAY_B)

    day = f"{DAY_B:%Y-%m-%dT%H:%M:%SZ}"
    assert before[:2] == (("Complete", "exact") if settled else ("Partial", "partial"))
    assert after == before
    assert queued == [[day], [] if settled else [day], [day]]


def test_a_late_report_queues_the_previous_seasons_days_for_a_week(
    database_url: str,
) -> None:
    # A report of the previous Season's last day, saved 2 days into the new
    # Season, queues that day; saved 8 days in, when the previous Season no
    # longer takes corrections, it queues nothing.
    season_start = datetime(2026, 8, 10, 5, tzinfo=UTC)
    last_day = season_start - timedelta(days=1)
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info) as connection:
            connection.execute("SET LOCAL session_replication_role = replica")
            player, opponent = [row[0] for row in connection.execute(
                "INSERT INTO players (normalized_tag) VALUES ('#2PP'), ('#8QV') RETURNING id"
            ).fetchall()]
            connection.execute(
                """
                INSERT INTO ranked_day_versions (
                    player_id, ranked_day_start, ranked_day_end, official_season_id,
                    season_day_number, season_anchor_rule_version,
                    reconciliation_rule_version, input_hash, result_hash, version,
                    state, confidence
                ) VALUES (%s, %s, %s, %s, 28, 'test', %s, repeat('a', 64),
                          repeat('b', 64), 1, 'Complete', 'exact')
                """,
                (player, last_day, season_start,
                 ranked_day_for(last_day).official_season_id, RECONCILIATION_RULE_VERSION),
            )
            for observation_id in (101, 102):
                connection.execute(
                    """
                    WITH battle AS (
                        INSERT INTO legend_battles (ranked_day_start, attacker_player_id,
                                                    defender_player_id)
                        VALUES (%(day)s, %(player)s, %(opponent)s)
                        ON CONFLICT (ranked_day_start, attacker_player_id, defender_player_id)
                        DO UPDATE SET updated_at = clock_timestamp()
                        RETURNING id
                    )
                    INSERT INTO battle_evidence (
                        battle_id, source_row_id, observation_id, reporting_player_id,
                        perspective, battle_timestamp, stars, destruction_percentage,
                        army_share_code, attacker_gain, defender_loss,
                        trophy_rule_version, source_observed_at, parser_version
                    )
                    SELECT id, -%(observation)s, %(observation)s, %(player)s, 'attacker',
                           %(at)s, 3, 100 - %(observation)s + 101, '', 40, 40, 'test',
                           %(at)s, 'test'
                    FROM battle
                    """,
                    {"day": last_day, "player": player, "opponent": opponent,
                     "observation": observation_id, "at": last_day + timedelta(hours=3)},
                )
            for observation_id, days_in in ((102, 8), (101, 2)):
                queue_refresh.queue_for_battles(
                    connection, observation_id, (), season_start + timedelta(days=days_in)
                )
        queued = [len(_queued(connection_info, f"reconcile:report:{observation_id}:"))
                  for observation_id in (101, 102)]

    assert queued == [1, 0]


def test_a_late_reading_queues_its_own_ended_day_and_the_day_before(
    database_url: str, archive_server
) -> None:
    # A profile read at 05:20 on day C judges day B from its end and day C
    # during it. Processed after day C ended, it queues both.
    with domain_database(database_url) as connection_info:
        jobs = []
        for day in (DAY_B, DAY_C, DAY_D):
            jobs += _reset_work(
                connection_info, archive_server, day, profile=_profile(6000), log=_log()
            )
        _process(connection_info, archive_server, jobs)
        for day in (DAY_B, DAY_C):
            database = Database(connection_info)
            try:
                job = reconciliation_db.enqueue_reconciliation(
                    database, player_tag=TAG, day_start=day, now=DAY_D,
                    request_key=f"test-{day:%d}",
                )
            finally:
                database.close()
            _process(connection_info, archive_server, [job])
        with psycopg.connect(connection_info) as connection:
            player_id = connection.execute(
                "SELECT id FROM players WHERE normalized_tag = %s", (TAG,)
            ).fetchone()[0]
            queue_refresh.queue_for_reading(
                connection, player_id, "late", DAY_C + timedelta(minutes=20)
            )
        queued = _queued(connection_info, "reconcile:late:")

    assert queued == [(str(player_id), f"{day:%Y-%m-%dT%H:%M:%SZ}") for day in (DAY_B, DAY_C)]


def _quiet_days(connection_info: str, archive_server, days: list,
                settled: bool = True) -> int:
    """Save each of ``days`` with no battles and unchanged trophies, a shield
    run, and return the player's id. Each is settled, its Reset total proven
    by its end Reset reading, unless ``settled`` is false: then no profile
    answers after the first Reset, so none is proven."""
    jobs, end = [], days[-1] + timedelta(days=1)
    for day in [*days, end]:
        jobs += _reset_work(
            connection_info, archive_server, day, log=_log(),
            profile=_profile(6000) if settled or day == days[0] else None,
        )
    _process(connection_info, archive_server, jobs)
    for day in days:
        database = Database(connection_info)
        try:
            job = reconciliation_db.enqueue_reconciliation(
                database, player_tag=TAG, day_start=day, now=end,
                request_key=f"quiet-{day:%d}",
            )
        finally:
            database.close()
        _process(connection_info, archive_server, [job])
    # Tracked, as the weekly league record tracks a player in Legend I this
    # week: its clock is not in these August days.
    with psycopg.connect(connection_info) as connection:
        return connection.execute(
            "UPDATE players SET active = true WHERE normalized_tag = %s RETURNING id", (TAG,)
        ).fetchone()[0]


def test_a_third_shielded_day_in_a_row_is_saved(database_url: str, archive_server) -> None:
    # Shields stack, so a 2-day and a 1-day shield make a 3-day run.
    with domain_database(database_url) as connection_info:
        days = [DAY_B, DAY_C, DAY_D]
        _quiet_days(connection_info, archive_server, days)
        with psycopg.connect(connection_info) as connection:
            saved = connection.execute(
                """
                SELECT DISTINCT ON (ranked_day_start) state, shield_state,
                       shield_duration_days
                FROM ranked_day_versions WHERE ranked_day_start = ANY(%s)
                ORDER BY ranked_day_start, version DESC
                """,
                (days,),
            ).fetchall()

    assert [(state, str(shield), run) for state, shield, run in saved] == [
        ("Complete", "inferred_shielded", run) for run in (1, 2, 3)
    ]


def test_the_daily_recheck_queues_the_last_two_ended_days(
    database_url: str, archive_server
) -> None:
    # In the day recheck lane, not backfill's, where about 25,000 at once
    # held Season repair and day-end recalculations back for hours, and due
    # over the next hours, so a recheck for new evidence waits behind only
    # the ones already due.
    with domain_database(database_url) as connection_info:
        player_id = _quiet_days(connection_info, archive_server, [DAY_B, DAY_C], settled=False)
        database = Database(connection_info)
        try:
            count = queue_refresh.queue_recheck(database, "night", DAY_D)
        finally:
            database.close()
        with psycopg.connect(connection_info) as connection:
            queued = connection.execute(
                "SELECT input_json ->> 'player_id', input_json ->> 'ranked_day_start',"
                " priority, due_at <= clock_timestamp(),"
                " extract(epoch FROM due_at - min(due_at) OVER ())"
                " FROM python_processing_jobs WHERE deduplication_key LIKE"
                " 'reconcile:recheck:night:%' ORDER BY due_at"
            ).fetchall()

    assert count == 2
    assert [row[:4] for row in queued] == [
        (str(player_id), f"{day:%Y-%m-%dT%H:%M:%SZ}", DAY_RECHECK_PRIORITY, due)
        for day, due in ((DAY_B, True), (DAY_C, False))
    ]
    assert 1 < float(queued[1][4]) <= queue_refresh.RECHECK_SPREAD.total_seconds()


def test_evidence_merges_only_into_a_daily_recheck_already_due(
    database_url: str, archive_server
) -> None:
    # The pass's first day is due now and reads the evidence when it runs;
    # one due hours later would leave that evidence waiting behind it.
    with domain_database(database_url) as connection_info:
        player_id = _quiet_days(connection_info, archive_server, [DAY_B, DAY_C], settled=False)
        database = Database(connection_info)
        try:
            queue_refresh.queue_recheck(database, "night", DAY_D)
        finally:
            database.close()
        with psycopg.connect(connection_info) as connection:
            queue_refresh.queue_for_reading(
                connection, player_id, "log:1", DAY_C + timedelta(hours=1))
            waiting = connection.execute(
                "SELECT deduplication_key, priority, due_at <= clock_timestamp()"
                " FROM python_processing_jobs"
                " WHERE work_type = 'reconcile_ranked_day' AND status = 'pending'"
            ).fetchall()

    day_b, day_c = (f"{day:%Y-%m-%dT%H:%M:%SZ}" for day in (DAY_B, DAY_C))
    assert sorted(waiting) == [
        (f"reconcile:log:1:{player_id}:{day_c}", DAY_RECHECK_PRIORITY, True),
        (f"reconcile:recheck:night:{player_id}:{day_b}", DAY_RECHECK_PRIORITY, True),
        (f"reconcile:recheck:night:{player_id}:{day_c}", DAY_RECHECK_PRIORITY, False),
    ]


def test_an_evidence_recheck_goes_before_the_daily_pass_due_before_it(
    database_url: str, archive_server
) -> None:
    # From 11:30 to 16:50 UTC on 11 Oct 2026 evidence waited 55 minutes to
    # 2 hours behind pass rechecks due before it. The pass fills what evidence
    # leaves, however many of its rechecks came due first, then goes in the
    # order they came due.
    with domain_database(database_url) as connection_info:
        player_id = _quiet_days(connection_info, archive_server, [DAY_B, DAY_C], settled=False)
        database = Database(connection_info)
        try:
            queue_refresh.queue_recheck(database, "night", DAY_D)
            with psycopg.connect(connection_info) as connection:
                # The rest of the pass: more than a claim looks at in order.
                connection.execute(
                    "INSERT INTO python_processing_jobs (work_type, deduplication_key,"
                    " input_json, status, due_at, created_at, parser_version, processing_version,"
                    " domain_rule_version, analytics_rule_version, priority)"
                    " SELECT work_type, deduplication_key || ':' || other, input_json"
                    " || jsonb_build_object('player_id', other), status, due_at, created_at,"
                    " parser_version, processing_version, domain_rule_version,"
                    " analytics_rule_version, priority FROM python_processing_jobs,"
                    " generate_series(1000, 1039) AS other"
                    " WHERE deduplication_key LIKE 'reconcile:recheck:%'"
                )
                # Evidence before any of the pass is due merges into none of it.
                connection.execute(
                    "UPDATE python_processing_jobs SET due_at = now() + interval '1 hour'"
                    " WHERE deduplication_key LIKE 'reconcile:recheck:%'"
                )
                queue_refresh.queue_for_reading(
                    connection, player_id, "log:1", DAY_C + timedelta(hours=1))
                # The pass came due a second apart from 3 hours ago, the
                # evidence an hour ago, after all of it.
                connection.execute(
                    "UPDATE python_processing_jobs AS job SET due_at = due.at, created_at = due.at"
                    " FROM (SELECT id, now() - interval '3 hours' + interval '1 second'"
                    " * row_number() OVER (ORDER BY id DESC) AS at FROM python_processing_jobs"
                    " WHERE deduplication_key LIKE 'reconcile:recheck:%'"
                    " UNION ALL SELECT id, now() - interval '1 hour' FROM python_processing_jobs"
                    " WHERE deduplication_key LIKE 'reconcile:log:%') AS due WHERE job.id = due.id"
                )
                pass_order = [key for (key,) in connection.execute(
                    "SELECT deduplication_key FROM python_processing_jobs"
                    " WHERE deduplication_key LIKE 'reconcile:recheck:%' ORDER BY due_at, id"
                )]
            claimed = [claim.deduplication_key for _ in range(4)
                       for claim in database.claim_jobs(
                           owner="worker-1", work_types=["reconcile_ranked_day"])]
        finally:
            database.close()

    assert len(pass_order) == 82
    assert set(claimed[:2]) == {f"reconcile:log:1:{player_id}:{day:%Y-%m-%dT%H:%M:%SZ}"
                                for day in (DAY_B, DAY_C)}
    assert claimed[2:] == pass_order[:2]


def test_evidence_merged_into_a_due_daily_recheck_goes_before_the_pass(
    database_url: str, archive_server
) -> None:
    # Evidence for a day whose pass recheck is already due, behind 80 others
    # due before it, adds no job: that recheck runs as one for evidence.
    with domain_database(database_url) as connection_info:
        player_id = _quiet_days(connection_info, archive_server, [DAY_B, DAY_C], settled=False)
        database = Database(connection_info)
        try:
            queue_refresh.queue_recheck(database, "night", DAY_D)
            with psycopg.connect(connection_info) as connection:
                connection.execute(
                    "INSERT INTO python_processing_jobs (work_type, deduplication_key,"
                    " input_json, status, due_at, created_at, parser_version, processing_version,"
                    " domain_rule_version, analytics_rule_version, priority)"
                    " SELECT work_type, deduplication_key || ':' || other, input_json"
                    " || jsonb_build_object('player_id', other), status, due_at, created_at,"
                    " parser_version, processing_version, domain_rule_version,"
                    " analytics_rule_version, priority FROM python_processing_jobs,"
                    " generate_series(1000, 1039) AS other"
                    " WHERE deduplication_key LIKE 'reconcile:recheck:%'"
                )
                connection.execute(
                    "UPDATE python_processing_jobs AS job SET due_at = due.at, created_at = due.at"
                    " FROM (SELECT id, now() - interval '3 hours' + interval '1 second'"
                    " * row_number() OVER (ORDER BY id DESC) AS at FROM python_processing_jobs"
                    " WHERE deduplication_key LIKE 'reconcile:recheck:%') AS due"
                    " WHERE job.id = due.id"
                )
                pass_order = [key for (key,) in connection.execute(
                    "SELECT deduplication_key FROM python_processing_jobs"
                    " WHERE deduplication_key LIKE 'reconcile:recheck:%' ORDER BY due_at, id"
                )]
                queue_refresh.queue_for_reading(
                    connection, player_id, "log:1", DAY_C + timedelta(hours=1))
            claimed = [claim.deduplication_key for _ in range(4)
                       for claim in database.claim_jobs(
                           owner="worker-1", work_types=["reconcile_ranked_day"])]
        finally:
            database.close()

    merged = {f"reconcile:recheck:night:{player_id}:{day:%Y-%m-%dT%H:%M:%SZ}"
              for day in (DAY_B, DAY_C)}
    assert set(pass_order[-2:]) == merged
    assert set(claimed[:2]) == merged
    assert claimed[2:] == pass_order[:2]


def test_evidence_for_a_day_merges_into_its_waiting_recheck(database_url: str) -> None:
    # New evidence for a day whose recheck has not started adds nothing: that
    # recheck reads the newest evidence when it runs. Evidence saved while it
    # runs queues exactly one more, and no worker starts a waiting recheck
    # until evidence merged into it is saved.
    day = ranked_day_for(datetime(2026, 10, 8, 5, tzinfo=UTC))
    read_at = day.end + timedelta(hours=1)
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info) as connection:
            connection.execute("SET LOCAL session_replication_role = replica")
            player = connection.execute(
                "INSERT INTO players (normalized_tag) VALUES ('#2PP') RETURNING id"
            ).fetchone()[0]
            connection.execute(
                """
                INSERT INTO ranked_day_versions (
                    player_id, ranked_day_start, ranked_day_end, official_season_id,
                    season_day_number, season_anchor_rule_version,
                    reconciliation_rule_version, input_hash, result_hash, version,
                    state, confidence
                ) VALUES (%s, %s, %s, %s, %s, 'test', %s, repeat('a', 64),
                          repeat('b', 64), 1, 'Complete', 'exact')
                """,
                (player, day.start, day.end, day.official_season_id, day.day_number,
                 RECONCILIATION_RULE_VERSION),
            )

        def save(log: int) -> None:
            with psycopg.connect(connection_info) as connection:
                queue_refresh.queue_for_reading(connection, player, f"log:{log}", read_at)

        def rechecks() -> list[str]:
            with psycopg.connect(connection_info) as connection:
                return sorted(str(row[0]) for row in connection.execute(
                    "SELECT status FROM python_processing_jobs"
                    " WHERE work_type = 'reconcile_ranked_day'"
                ))

        database = Database(connection_info)
        try:
            save(1)
            save(2)
            waiting = rechecks()
            [running] = database.claim_jobs(owner="worker")
            save(3)
            save(4)
            following = rechecks()
            with psycopg.connect(connection_info) as saving:
                queue_refresh.queue_for_reading(saving, player, "log:5", read_at)
                held = database.claim_jobs(owner="worker")
            [follow_up] = database.claim_jobs(owner="worker")
        finally:
            database.close()

    assert waiting == ["pending"]
    assert following == ["leased", "pending"]
    assert held == []
    assert [claim.input_json["ranked_day_start"] for claim in (running, follow_up)] == [
        f"{day.start:%Y-%m-%dT%H:%M:%SZ}"
    ] * 2


def test_evidence_for_a_day_whose_recheck_failed_queues_another(database_url: str) -> None:
    # A recheck that failed and waits to retry may have read too early, as one
    # running may: evidence queues one more. The twice-daily pass skips the
    # day while either waits.
    day = ranked_day_for(datetime(2026, 10, 8, 5, tzinfo=UTC))
    read_at = day.end + timedelta(hours=1)
    with domain_database(database_url) as connection_info:
        with psycopg.connect(connection_info) as connection:
            connection.execute("SET LOCAL session_replication_role = replica")
            player = connection.execute(
                "INSERT INTO players (normalized_tag, active) VALUES ('#2PP', true) RETURNING id"
            ).fetchone()[0]
            connection.execute(
                """
                INSERT INTO ranked_day_versions (
                    player_id, ranked_day_start, ranked_day_end, official_season_id,
                    season_day_number, season_anchor_rule_version,
                    reconciliation_rule_version, input_hash, result_hash, version,
                    state, confidence
                ) VALUES (%s, %s, %s, %s, %s, 'test', %s, repeat('a', 64),
                          repeat('b', 64), 1, 'Complete', 'exact')
                """,
                (player, day.start, day.end, day.official_season_id, day.day_number,
                 RECONCILIATION_RULE_VERSION),
            )

        def rechecks() -> list[str]:
            with psycopg.connect(connection_info) as connection:
                return sorted(str(row[0]) for row in connection.execute(
                    "SELECT status FROM python_processing_jobs"
                    " WHERE work_type = 'reconcile_ranked_day'"
                ))

        database = Database(connection_info)
        try:
            with psycopg.connect(connection_info) as connection:
                queue_refresh.queue_for_reading(connection, player, "log:1", read_at)
            [claim] = database.claim_jobs(owner="worker")
            assert claimed_jobs.fail_claim(
                database, claim, category="calculation_error", detail="test",
                retryable=True) == "waiting_retry"
            with psycopg.connect(connection_info) as connection:
                queue_refresh.queue_for_reading(connection, player, "log:2", read_at)
            after_failure = rechecks()
            passed = queue_refresh.queue_recheck(database, "night", day.end)
        finally:
            database.close()

    assert after_failure == ["pending", "waiting_retry"]
    assert passed == 0
