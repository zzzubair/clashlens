"""The newest saved profile behind every player page, Crew, Watchlist and bot
card: the answer the full search over a player's history gives, without it."""

from __future__ import annotations

import hashlib
import json
import random
import re
from datetime import datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from api_db_public_ops_support import NOW
from api_migration_support import migrated_production_database
from collector_db_postgres_support import _handoff
from domain_test_support import (
    _processor,
    as_api_role,
    as_bot_role,
    decide_leagues,
    store_observation,
)
from frozen_board_locator_postgres_support import _rows_read
from psycopg import sql

from clashlens import api_player_lookup
from clashlens.collector_db import CollectorDatabase
from clashlens.profile import PROFILE_PARSER_VERSION
from clashlens.response_fields import content_fingerprint

FULL_SEARCH = """
    SELECT player.normalized_tag, (
        SELECT profile.trophies
        FROM player_profile_versions AS profile
        CROSS JOIN LATERAL (
            SELECT max(observed_at) AS observed_at FROM player_profile_effects
            WHERE profile_version_id = profile.id
        ) AS effect
        WHERE profile.player_id = player.id
        ORDER BY COALESCE(effect.observed_at, profile.observed_at) DESC, profile.id DESC
        LIMIT 1)
    FROM players AS player
"""


def _checked(collector, player_id: int, tag: str, key: str, at: datetime, body: bytes) -> None:
    """The collector records this response to a profile check, or only its
    time when it repeats the last one."""
    digest = hashlib.sha256(body).hexdigest()
    collector.record_response(_handoff(
        occurrence_key=key, response_hash=digest, player_id=player_id, tag=tag,
        completed_at=at,
        content_fingerprint=content_fingerprint(
            "profile", body, http_status=200, response_hash=digest),
    ))


def _searches(plan: dict, relation: str) -> int:
    """Index searches of this table, those that found nothing included."""
    own = plan.get("Index Searches", 0) if plan.get("Relation Name") == relation else 0
    return own + sum(_searches(child, relation) for child in plan.get("Plans", []))


def _saved_plan(connection, query: str, params) -> dict:
    """Run a query the code sent as a prepared statement with one saved plan
    for every player, as PostgreSQL does after a few calls, and return it."""
    if isinstance(params, dict):
        values = list(params.values())
        for number, name in enumerate(params, 1):
            query = query.replace(f"%({name})s", f"${number}")
    else:
        values, numbers = list(params), iter(range(1, len(params) + 1))
        query = re.sub("%s", lambda _: f"${next(numbers)}", query)
    connection.execute("SET plan_cache_mode = force_generic_plan")
    connection.execute("PREPARE looked_up AS " + query)
    plan = connection.execute(
        sql.SQL("EXPLAIN (ANALYZE, FORMAT JSON) EXECUTE looked_up ({})").format(
            sql.SQL(", ").join(map(sql.Literal, values)))
    ).fetchone()[0][0]["Plan"]
    connection.execute("DEALLOCATE looked_up")
    assert "$1" in json.dumps(plan)
    return plan


def test_a_long_history_costs_a_few_searches_or_no_more_than_the_full_search(
    database_url, archive_server
):
    """A Legend II player is read 60 times, each a different trophy count, and
    a check finds the last unchanged. Then, with other players' sightings in
    between: a response from before that check arrives late, repeating the
    fourth reading; the first reading is seen again; a new reading is followed
    by more sightings than the lookup may read; and a reading is processed
    only after that many later responses, just before a newer one that arrived
    late. Each time the page shows the newest sighted. The first two cost a
    few index searches, where production searched every profile, 715 for the
    average player refreshed on 1 January 2027. The next two cost one search a
    profile, as before, and read none of the others' sightings. The backlog
    reads them only up to its limit. Last, with 400 older profiles the player
    has room for 6,500 others, but the limit for everyone stops the lookup
    from reading them."""
    readings = 60
    body = json.loads(
        (Path(__file__).parents[1] / "testdata/legend_i_profile_v1.json").read_bytes())
    body.update(tag="#8PY", leagueTier={"id": 105000035, "name": "Legend II"})
    start = NOW - timedelta(hours=2)
    with migrated_production_database(database_url, include_compact_collector=True) as info:
        worker, processor = _processor(info, archive_server)
        collector = CollectorDatabase(info)

        def check(key: str, minute: int, trophies: int) -> None:
            raw = json.dumps({**body, "trophies": trophies}).encode()
            with psycopg.connect(info) as connection:
                player = connection.execute(
                    "SELECT id FROM players WHERE normalized_tag = '#8PY'").fetchone()[0]
            _checked(collector, player, "#8PY", key, start + timedelta(minutes=minute), raw)

        def save(minute: int, trophies: int) -> int:
            _, job = store_observation(
                info, archive_server, occurrence_key=f"minute-{minute}", endpoint="profile",
                body=json.dumps({**body, "trophies": trophies}).encode(),
                observed_at=start + timedelta(minutes=minute), normalized_tag="#8PY",
                parser_version=PROFILE_PARSER_VERSION,
            )
            check(f"minute-{minute}", minute, trophies)
            return job

        def process(job: int) -> None:
            result = processor.process_job(job, owner="newest-test")
            assert result is not None and result.outcome == "processed"

        def others(count: int) -> None:
            """This many sightings of other players, saved after all so far."""
            with psycopg.connect(info) as connection:
                connection.execute("SET LOCAL session_replication_role = replica")
                connection.execute(
                    """
                    INSERT INTO player_profile_effects (
                        profile_version_id, observation_id, effect_kind, observed_at,
                        source_http_status, endpoint_version, schema_version, parser_version)
                    SELECT 1000000 + number,
                           nextval(pg_get_serial_sequence('collector_observations', 'id')),
                           'current_profile', %s, 200, 'v1', 'v1', 'v1'
                    FROM generate_series(1, %s) AS number
                    """, (NOW, count))

        def older(count: int) -> None:
            """This many older profiles of the player, each sighted once."""
            with psycopg.connect(info) as connection:
                connection.execute("SET LOCAL session_replication_role = replica")
                connection.execute(
                    """
                    WITH made AS (
                        INSERT INTO player_profile_versions (
                            player_id, observation_id, normalized_tag, endpoint_version,
                            schema_version, parser_version, observed_at, source_http_status,
                            name, trophies, league_tier_id, league_tier_name,
                            eligibility_state, profile_json, semantic_projection)
                        SELECT player.id,
                               nextval(pg_get_serial_sequence('collector_observations', 'id')),
                               '#8PY', 'v1', 'v1', 'v1', %s - number * interval '1 minute', 200,
                               'Older', number, 105000035, 'Legend II', 'ineligible', '{}',
                               jsonb_build_object('trophies', number)
                        FROM players AS player, generate_series(1, %s) AS number
                        WHERE player.normalized_tag = '#8PY'
                        RETURNING id, observation_id, observed_at
                    )
                    INSERT INTO player_profile_effects (
                        profile_version_id, observation_id, effect_kind, observed_at,
                        source_http_status, endpoint_version, schema_version, parser_version)
                    SELECT id, observation_id, 'current_profile', observed_at, 200, 'v1', 'v1', 'v1'
                    FROM made
                    """, (start, count))

        def shown() -> tuple[int, int, int]:
            """The trophies the player's page shows, and the sightings read and
            index searches made for them, as the website's database account.
            The other players' collector notes, never analyzed, are not read."""
            queries = []

            class Recorded:
                def execute(self, query, params=None):
                    if "player_profile_effects" in str(query):
                        queries.append((str(query), params))
                    return connection.execute(query, params)

            decide_leagues(processor.database, NOW)
            with psycopg.connect(info, autocommit=True) as connection:
                connection.execute(
                    "ANALYZE players, player_profile_versions, player_profile_effects")
            with psycopg.connect(as_api_role(info)) as connection:
                connection.execute("SET enable_seqscan = off")
                lookup = api_player_lookup.read_lookup(Recorded(), "#8PY", NOW)
                (query, params), = queries
                plan = _saved_plan(connection, query, params)
            assert _rows_read(plan, "collector_response_state") <= 1, plan
            return (
                lookup["profile"]["trophies"],
                _rows_read(plan, "player_profile_effects"),
                _searches(plan, "player_profile_effects"),
            )

        with psycopg.connect(info) as connection:
            connection.execute("SET LOCAL session_replication_role = replica")
            connection.execute(
                """
                INSERT INTO collector_response_state (
                    scope, identity_key, endpoint, player_id, normalized_tag,
                    last_response_hash, last_content_fingerprint, last_occurrence_key,
                    last_applied_occurrence_key, last_seen_at, last_observation_id)
                SELECT 'player', '#0' || number, 'profile', 1000000 + number, '#0' || number,
                       repeat('a', 64), repeat('a', 64), 'other', 'other', %s, 1000000 + number
                FROM generate_series(1, 5000) AS number
                """, (NOW,))
        try:
            for reading in range(readings):
                process(save(reading, 4000 + reading))
            check("unchanged", 70, 4000 + readings - 1)
            others(300)
            settled = shown()
            process(save(65, 4003))
            late = shown()
            process(save(75, 4000))
            others(300)
            repeated = shown()
            process(save(80, 4100))
            others(1000)
            distant = shown()
            waiting = save(85, 4200)
            check("unchanged-again", 95, 4200)
            others(1000)
            newer = save(90, 4007)
            process(waiting)
            process(newer)
            backlog = shown()
            older(400)
            process(save(100, 4300))
            others(6500)
            capped = shown()
        finally:
            collector.close()
            worker.close()

    found = (settled, late, repeated, distant, backlog, capped)
    assert [trophies for trophies, _, _ in found] == [4059, 4003, 4000, 4100, 4007, 4300]
    for _, rows, searches in (settled, late):
        assert rows <= 310 and searches <= 10, found
    for _, rows, searches in (repeated, distant):
        assert rows <= readings + 10 and searches <= readings + 10, found
    assert backlog[1] <= 1010 and backlog[2] <= readings + 10, found
    assert capped[1] <= 400 + readings + 10 and capped[2] <= 400 + readings + 10, found


@pytest.mark.parametrize("seed", range(3))
def test_every_generated_history_gives_the_full_search_answer(database_url, seed):
    """90 players' histories, saved by the real collector in a random order:
    repeats, late and tied responses, not found, rejected and unprocessed
    ones, a second parser's corrected profile, a profile with no sighting, and
    the named response deleted. One player has 1,100 profiles. The website's
    and the bot's database accounts give the full search's answer for each,
    with saved plans and without. Different profiles share names, so each has
    trophies of its own to tell them apart."""
    rng = random.Random(seed)
    tags = [f"#2{letters}" for letters in ("P" * i + "Y" * j for i in range(1, 11) for j in range(9))]
    with migrated_production_database(database_url, include_compact_collector=True) as info:
        collector = CollectorDatabase(info)
        owner = psycopg.connect(info, autocommit=True)
        players = {tag: player for player, tag in owner.execute(
            "INSERT INTO players (normalized_tag) SELECT unnest(%s::text[])"
            " RETURNING id, normalized_tag", (tags,)).fetchall()}

        def save(tag: str, observation: int, at: datetime, name: str, parser: str, effect: bool):
            """As the worker saves a profile: the one already saved under this
            content, or a new one, and its sighting."""
            owner.execute(
                """
                WITH kept AS (
                    SELECT id FROM player_profile_versions
                    WHERE player_id = %(player)s AND name = %(name)s
                    ORDER BY id DESC LIMIT 1
                ), made AS (
                    INSERT INTO player_profile_versions (
                        player_id, observation_id, normalized_tag, endpoint_version,
                        schema_version, parser_version, observed_at, source_http_status,
                        name, trophies, league_tier_id, league_tier_name,
                        eligibility_state, profile_json)
                    SELECT %(player)s, %(observation)s, %(tag)s, 'v1', 'v1', %(parser)s,
                           %(at)s, 200, %(name)s, %(own)s, 1, 'Legend I', 'eligible', '{}'
                    WHERE NOT %(effect)s OR NOT EXISTS (SELECT FROM kept)
                    ON CONFLICT DO NOTHING
                    RETURNING id
                )
                INSERT INTO player_profile_effects (
                    profile_version_id, observation_id, effect_kind, observed_at,
                    source_http_status, endpoint_version, schema_version, parser_version)
                SELECT id, %(observation)s, 'current_profile', %(at)s, 200, 'v1', 'v1',
                       %(parser)s
                FROM (SELECT id FROM made UNION ALL SELECT id FROM kept LIMIT 1) AS saved
                WHERE %(effect)s
                ON CONFLICT DO NOTHING
                """,
                {"player": players[tag], "observation": observation, "tag": tag,
                 "parser": parser, "at": at, "name": name, "effect": effect,
                 "own": observation * 10 + int(parser[1:])},
            )

        def compare() -> int:
            """Every player's newest profile, old search against new; the
            number the bounded route answered."""
            expected = dict(owner.execute(FULL_SEARCH).fetchall())
            for role in (as_api_role, as_bot_role):
                for mode in ("force_generic_plan", "force_custom_plan"):
                    with psycopg.connect(role(info)) as reader:
                        reader.execute(f"SET plan_cache_mode = {mode}")
                        for tag, player in players.items():
                            row = api_player_lookup._newest_profile(reader, player, NOW)
                            assert (row and row[6]) == expected[tag], (seed, role, mode, tag)
            return owner.execute(
                """
                SELECT count(*) FROM players AS player
                JOIN collector_response_state AS checked
                  ON checked.identity_key = player.normalized_tag
                WHERE EXISTS (
                    SELECT FROM player_profile_effects AS effect
                    WHERE effect.observation_id = checked.last_observation_id
                      AND effect.id + %s * (
                          SELECT count(*) FROM player_profile_versions AS version
                          WHERE version.player_id = player.id)
                      >= (SELECT max(id) FROM player_profile_effects))
                """, (api_player_lookup.LATE_PER_PROFILE,)
            ).fetchone()[0]

        try:
            waiting = []
            bounded = 0
            for event in range(1, 1201):
                tag = rng.choice(tags[:20] if rng.random() < 0.6 else tags)
                at = NOW - timedelta(days=1) + timedelta(
                    minutes=event // 20 - rng.choice((0, 0, 1, 3, 5, 20)))
                name = f"{rng.randrange(6)}"
                status = rng.choice((200,) * 9 + (404,))
                digest = hashlib.sha256(f"{status}{name}".encode()).hexdigest()
                result = collector.record_response(_handoff(
                    occurrence_key=f"{event}", response_hash=digest, player_id=players[tag],
                    tag=tag, completed_at=at, http_status=status))
                if result.observation_id is not None and status == 200:
                    waiting.append((tag, result.observation_id, at, name))
                while waiting and rng.random() < 0.6:
                    saved = waiting.pop(rng.randrange(len(waiting)))
                    outcome = rng.random()
                    if outcome > 0.1:
                        save(*saved, "v1", outcome > 0.2)
                    if outcome > 0.9:
                        save(*saved[:3], f"{rng.randrange(6)}", "v2", True)
                if rng.random() < 0.01:
                    owner.execute(
                        """
                        DELETE FROM collector_observations AS named
                        USING collector_response_state AS checked
                        WHERE checked.identity_key = %s AND named.id = checked.last_observation_id
                          AND named.id <> ALL (%s::bigint[])
                          AND NOT EXISTS (SELECT FROM player_profile_versions AS version
                                          WHERE version.observation_id = named.id)
                        """, (tag, [saved[1] for saved in waiting]))
                if event % 200 == 0:
                    bounded += compare()
            for reading in range(1100):
                at = NOW - timedelta(hours=20) + timedelta(minutes=reading)
                digest = hashlib.sha256(f"long{reading}".encode()).hexdigest()
                result = collector.record_response(_handoff(
                    occurrence_key=f"long{reading}", response_hash=digest,
                    player_id=players[tags[0]], tag=tags[0], completed_at=at))
                save(tags[0], result.observation_id, at, f"long{reading}", "v1", True)
            owner.execute("ANALYZE")
            bounded += compare()
        finally:
            owner.close()
            collector.close()

    assert 40 < bounded < 7 * len(tags) - 40
