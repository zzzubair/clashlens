"""The newest saved profile behind every player page, Crew, Watchlist and bot
card: the answer the full search over a player's history gives, without it."""

from __future__ import annotations

import hashlib
import json
import random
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

from clashlens import api_player_lookup
from clashlens.collector_db import CollectorDatabase
from clashlens.profile import PROFILE_PARSER_VERSION
from clashlens.response_fields import content_fingerprint

FULL_SEARCH = """
    SELECT player.normalized_tag, (
        SELECT profile.name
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


def test_a_long_history_reads_a_few_sightings_and_still_finds_a_late_repeat(
    database_url, archive_server
):
    """A Legend II player is read 40 times, each a different trophy count, and
    a check then finds the last unchanged. A response from between the two
    arrives late, repeating the fourth reading, so that old profile is the
    newest sighted. Production read every profile's sightings to say so, 715
    for the average player someone refreshed on 1 January 2027."""
    readings = 40
    body = json.loads(
        (Path(__file__).parents[1] / "testdata/legend_i_profile_v1.json").read_bytes())
    body.update(tag="#8PY", leagueTier={"id": 105000035, "name": "Legend II"})
    with migrated_production_database(database_url, include_compact_collector=True) as info:
        worker, processor = _processor(info, archive_server)
        collector = CollectorDatabase(info)

        def process(key: str, at: datetime, trophies: int) -> None:
            raw = json.dumps({**body, "trophies": trophies}).encode()
            _, job = store_observation(
                info, archive_server, occurrence_key=key, endpoint="profile", body=raw,
                observed_at=at, normalized_tag="#8PY", parser_version=PROFILE_PARSER_VERSION,
            )
            with psycopg.connect(info) as connection:
                player = connection.execute(
                    "SELECT id FROM players WHERE normalized_tag = '#8PY'").fetchone()[0]
            _checked(collector, player, "#8PY", key, at, raw)
            result = processor.process_job(job, owner="newest-test")
            assert result is not None and result.outcome == "processed"

        def shown() -> tuple[int, int]:
            """The trophies the player's page shows, and the sightings read for
            them, as the website's database account with a saved plan."""
            queries = []

            class Recorded:
                def execute(self, query, params=None):
                    if "player_profile_effects" in str(query):
                        queries.append((str(query), params))
                    return connection.execute(query, params)

            with psycopg.connect(as_api_role(info)) as connection:
                connection.execute("SET enable_seqscan = off")
                connection.execute("SET plan_cache_mode = force_generic_plan")
                lookup = api_player_lookup.read_lookup(Recorded(), "#8PY", NOW)
                read = sum(
                    _rows_read(
                        connection.execute(
                            "EXPLAIN (ANALYZE, FORMAT JSON) " + query, params
                        ).fetchone()[0][0]["Plan"],
                        "player_profile_effects",
                    )
                    for query, params in queries
                )
            assert queries
            return lookup["profile"]["trophies"], read

        try:
            start = NOW - timedelta(hours=2)
            for reading in range(readings):
                process(f"reading-{reading}", start + timedelta(minutes=reading), 4000 + reading)
            decide_leagues(processor.database, NOW)
            with psycopg.connect(info, autocommit=True) as connection:
                connection.execute("ANALYZE")
                player = connection.execute(
                    "SELECT id FROM players WHERE normalized_tag = '#8PY'").fetchone()[0]
            _checked(
                collector, player, "#8PY", "unchanged", start + timedelta(hours=1),
                json.dumps({**body, "trophies": 4000 + readings - 1}).encode(),
            )
            settled, settled_read = shown()
            process("late", start + timedelta(minutes=50), 4003)
            decide_leagues(processor.database, NOW)
            late, late_read = shown()
        finally:
            collector.close()
            worker.close()

    assert (settled, late) == (4000 + readings - 1, 4003)
    assert max(settled_read, late_read) <= 10, (settled_read, late_read)


@pytest.mark.parametrize("seed", range(3))
def test_every_generated_history_gives_the_full_search_answer(database_url, seed):
    """90 players' histories, saved by the real collector in a random order:
    repeats, late and tied responses, not found, rejected and unprocessed
    ones, a second parser's corrected profile, a profile with no sighting, and
    the named response deleted. One player has 1,100 profiles. The website's
    and the bot's database accounts give the full search's answer for each,
    with saved plans and without."""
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
                           %(at)s, 200, %(name)s, 5000, 1, 'Legend I', 'eligible', '{}'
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
                 "parser": parser, "at": at, "name": name, "effect": effect},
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
                            assert (row and row[4]) == expected[tag], (seed, role, mode, tag)
            return owner.execute(
                f"""
                SELECT count(*) FROM players AS player
                JOIN collector_response_state AS checked
                  ON checked.identity_key = player.normalized_tag
                WHERE EXISTS (
                    SELECT FROM player_profile_effects AS effect
                    WHERE effect.observation_id = checked.last_observation_id
                      AND effect.observation_id + {api_player_lookup.LATE_IDS} * (
                          SELECT count(*) FROM player_profile_versions AS version
                          WHERE version.player_id = player.id)
                      >= (SELECT max(observation_id) FROM player_profile_effects))
                """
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
                if event % 400 == 0:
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

    assert 20 < bounded < 4 * len(tags) - 20
