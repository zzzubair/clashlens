"""Each Reset member's newest profile at the Reset, for freezing its board.

A profile's sightings are its effects, or, for a legacy profile with none,
the profile itself. The newest is the latest sighting up to the Reset,
ordered by time and then id, exactly as one player's lookup orders them.

``newest`` reads it from ``player_newest_profiles``: the newest sighting of
each of a player's last ``DAYS`` Legend days with one, which the database
keeps as sightings are saved (migration 0158, whose trigger counts the same
three days). A player's rows hold all their sighted days when there are
fewer than ``DAYS`` of them, so then no row up to the Reset means no
profile. A Reset before all of ``DAYS`` rows, or a player with no rows, is
searched for: on 23 December 2026 the search read about 90 pages a member
and took 119 seconds. ``save_missing`` gives tracked players their first
rows from the same search, and again after a correction emptied them. A
player with a legacy profile among them stays searched for, because its
first sighting would change days already saved. A player whose saved
profile is rejected between ``newest``'s two reads is searched for too.

The search starts from the member's profile responses instead of their
profiles. An effect's time is its response's time, and its response is the
member's: ``ingestion.complete_profile`` saves the effect at the response's
``response_completed_at``, and a response whose profile names another player
fails as ``source_identity_mismatch`` before saving one. So the newest
sighting is at the time of the member's newest profile response up to the
Reset that saved one: migration 0049's index lists the member's responses
newest first, and the walk stops at the first such response. The sightings
of every response at that time, and the legacy profiles no older, then
compete as before.

The query this replaced visited every one of the member's accepted profiles
and each profile's newest sighting. On 4 November 2026 it ran past the
worker's 15-minute limit, took 871 seconds when tried again, and held the
Reset's lock throughout, so the Daily board published at 06:09:31 UTC.

The walk reads each response's sighting and that sighting's profile, about
ten pages a response. For about one member in ten it is long: their newest
responses before the Reset are a profile that is not accepted (a promoted
player still naming Season 0, a lower league) or "player not found". On the
16 November 2026 board, 55 of a sample of 500 members walked 3,739 responses
and the other 445 none past their first, so the 10 percent cost about 85
percent of the reads. The accepted lookup therefore walks only the newest
``NEAR`` responses. Past them, a member with at most ``FEW`` accepted
profiles takes the newest sighting of each, one index entry a profile, by
the same rule as the walk: an effect's time is its response's. Others walk
on. For the whole first boards of 13, 15 and 16 November 2026 that read 41
percent fewer pages (765,312 against 1,294,210 on 13 November), and 2.5
percent more on 17 November, when almost every member's newest responses
were not accepted. The two lookups gave the same profile for all 90,789
members of the 11 to 17 November first boards.
"""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from typing import Any

from psycopg import Rollback

from .domain import RANKED_DAY_DURATION

DAYS = 3
SAVE_SECONDS = 2
SAVE_WAIT_SECONDS = 300

_ACCEPTED_VERSIONS = (
    "version.player_id = member.player_id"
    " AND version.source_contract_state = 'accepted'"
)
_ANY_VERSIONS = """version.normalized_tag = (
            SELECT owner.normalized_tag FROM players AS owner
            WHERE owner.id = member.player_id)"""
NEAR = 4
FEW = 100

_RESPONSES = """collector_observations AS response
        WHERE response.player_id = member.player_id
          AND response.endpoint = 'profile'
          AND response.response_completed_at <= %(boundary)s"""
_NEAR_RESPONSES = f"""(
            SELECT response.id, response.response_completed_at
            FROM {_RESPONSES}
            ORDER BY response.response_completed_at DESC, response.id DESC
            LIMIT {NEAR}) AS response
        WHERE true"""
_WALK = """
        SELECT response.response_completed_at AS observed_at
        FROM {responses}
          AND EXISTS (
              SELECT FROM player_profile_effects AS effect
              JOIN player_profile_versions AS version
                ON version.id = effect.profile_version_id
              WHERE effect.observation_id = response.id AND {versions}
              -- Checked response by response: as a join, PostgreSQL read
              -- every one of the member's profiles and sightings instead.
              OFFSET 0)
        ORDER BY response.response_completed_at DESC, response.id DESC
        LIMIT 1"""
_ANY_SEEN = f"""
    LEFT JOIN LATERAL ({_WALK.format(responses=_RESPONSES, versions="{versions}")}
    ) AS seen ON true"""
_ACCEPTED_SEEN = f"""
    LEFT JOIN LATERAL ({_WALK.format(responses=_NEAR_RESPONSES, versions="{versions}")}
    ) AS near ON true
    CROSS JOIN LATERAL (
        SELECT CASE WHEN near.observed_at IS NULL THEN (
            SELECT count(*) <= {FEW} FROM (
                SELECT FROM player_profile_versions AS version
                WHERE {{versions}} LIMIT {FEW + 1}) AS few) END AS by_profile
        -- Evaluated once, not once for each lookup below.
        OFFSET 0
    ) AS route
    LEFT JOIN LATERAL (
        SELECT max(sighted.observed_at) AS observed_at
        FROM player_profile_versions AS version
        CROSS JOIN LATERAL (
            SELECT effect.observed_at FROM player_profile_effects AS effect
            WHERE effect.profile_version_id = version.id
              AND effect.observed_at <= %(boundary)s
            ORDER BY effect.observed_at DESC LIMIT 1
        ) AS sighted
        WHERE route.by_profile AND {{versions}}
    ) AS looked_up ON true
    LEFT JOIN LATERAL ({_WALK.format(
        responses=_RESPONSES + "\n          AND NOT route.by_profile", versions="{versions}")}
    ) AS walked ON true
    CROSS JOIN LATERAL (
        SELECT COALESCE(near.observed_at, looked_up.observed_at, walked.observed_at)
            AS observed_at
    ) AS seen"""

_NEWEST_PROFILES_SQL = """
    SELECT member.player_id, profile.id,
           COALESCE(effect.observation_id, profile.observation_id),
           newest.observed_at, profile.profile_json,
           profile.normalized_tag, profile.name, profile.trophies,
           profile.eligibility_state, profile.current_league_season_id
    FROM unnest(%(players)s::bigint[]) AS member (player_id){seen}
    CROSS JOIN LATERAL (
        SELECT sighting.* FROM (
            SELECT effect.profile_version_id AS profile_id,
                   effect.id AS effect_id, effect.observed_at
            FROM collector_observations AS response
            JOIN player_profile_effects AS effect
              ON effect.observation_id = response.id
            JOIN player_profile_versions AS version
              ON version.id = effect.profile_version_id
            WHERE response.player_id = member.player_id
              AND response.endpoint = 'profile'
              AND response.response_completed_at = seen.observed_at
              AND effect.observed_at <= %(boundary)s
              AND {versions}
            UNION ALL
            SELECT version.id, NULL, version.observed_at
            FROM player_profile_versions AS version
            WHERE {versions}
              AND version.observed_at <= %(boundary)s
              AND version.observed_at >= COALESCE(seen.observed_at, '-infinity')
              AND NOT EXISTS (
                  SELECT FROM player_profile_effects AS effect
                  WHERE effect.profile_version_id = version.id)
        ) AS sighting
        ORDER BY sighting.observed_at DESC,
                 COALESCE(sighting.effect_id, sighting.profile_id) DESC
        LIMIT 1
    ) AS newest
    JOIN player_profile_versions AS profile ON profile.id = newest.profile_id
    LEFT JOIN player_profile_effects AS effect ON effect.id = newest.effect_id
    """

ACCEPTED_PROFILES_SQL = _NEWEST_PROFILES_SQL.replace("{seen}", _ACCEPTED_SEEN).replace(
    "{versions}", _ACCEPTED_VERSIONS)
ANY_PROFILES_SQL = _NEWEST_PROFILES_SQL.replace("{seen}", _ANY_SEEN).replace(
    "{versions}", _ANY_VERSIONS)

_SAVED_SQL = f"""
    SELECT saved.player_id, reading.profile_version_id, reading.observation_id,
           reading.observed_at
    FROM (
        SELECT player_id, count(*) FILTER (WHERE accepted = %(accepted)s) AS days
        FROM player_newest_profiles
        WHERE player_id = ANY(%(players)s::bigint[])
        GROUP BY player_id
    ) AS saved
    LEFT JOIN LATERAL (
        SELECT day.* FROM player_newest_profiles AS day
        WHERE day.player_id = saved.player_id AND day.accepted = %(accepted)s
          AND day.reset_at <= %(boundary)s
        ORDER BY day.reset_at DESC LIMIT 1
    ) AS reading ON true
    WHERE reading.player_id IS NOT NULL OR saved.days < {DAYS}
    """


def newest(
    connection: Any, boundary_at: datetime, player_ids: list[int], *, accepted: bool
) -> dict[int, tuple[Any, ...]]:
    """Each player's newest profile at the Reset ``boundary_at``, accepted or
    of any state: its id, its sighting's response and time, and its JSON,
    tag, name, trophies, league state and Season.

    The saved ones' profiles are read in one request, which goes through the
    table in its own order: 14,700 of a day's profiles took 1 second on 23
    December 2026, against 0.7 ms a page when each member's was read in turn."""
    saved = {
        int(row[0]): row[1:]
        for row in connection.execute(
            _SAVED_SQL,
            {"players": player_ids, "boundary": boundary_at, "accepted": accepted},
        ).fetchall()
    }
    readings = {player_id: row for player_id, row in saved.items() if row[0] is not None}
    profiles = {
        int(row[0]): row[1:]
        for row in connection.execute(
            """
            SELECT id, profile_json, normalized_tag, name, trophies,
                   eligibility_state, current_league_season_id
            FROM player_profile_versions
            WHERE id = ANY(%s::bigint[]) AND (NOT %s OR source_contract_state = 'accepted')
            """,
            ([reading[0] for reading in readings.values()], accepted),
        ).fetchall()
    }
    found = {
        player_id: (*reading, *profiles[int(reading[0])])
        for player_id, reading in readings.items() if int(reading[0]) in profiles
    }
    searched = [
        player_id for player_id in player_ids
        if player_id not in saved or (player_id in readings and player_id not in found)
    ]
    if searched:
        found.update(
            (int(row[0]), row[1:])
            for row in connection.execute(
                ACCEPTED_PROFILES_SQL if accepted else ANY_PROFILES_SQL,
                {"players": searched, "boundary": boundary_at},
            ).fetchall()
        )
    return found


def _save(connection: Any, player_id: int) -> str:
    """Save a player's rows from their history: ``saved``, or none for a
    player who is ``busy``, or ``unsavable`` with no sighting or with a legacy
    profile among them. The lock is the one migration 0158's triggers take: a
    sighting or correction under way makes the player busy, and a later one
    finds these rows. It is not waited for, as the maintenance turn also holds
    up publication and the queue."""
    with connection.transaction() as saving:
        if connection.execute(
            "SELECT 1 FROM players WHERE id = %s FOR NO KEY UPDATE SKIP LOCKED", (player_id,)
        ).fetchone() is None:
            return "busy"
        saved = False
        for accepted, search in ((False, ANY_PROFILES_SQL), (True, ACCEPTED_PROFILES_SQL)):
            until = datetime.max.replace(tzinfo=UTC)
            for _ in range(DAYS):
                reading = connection.execute(
                    search, {"players": [player_id], "boundary": until}
                ).fetchone()
                if reading is None:
                    break
                row = connection.execute(
                    """
                    INSERT INTO player_newest_profiles (
                        player_id, accepted, reset_at, observed_at, effect_id,
                        profile_version_id, observation_id)
                    SELECT %s, %s, clashlens_reading_reset(effect.observed_at),
                           effect.observed_at, effect.id, effect.profile_version_id,
                           effect.observation_id
                    FROM player_profile_effects AS effect
                    WHERE effect.profile_version_id = %s AND effect.observation_id = %s
                      AND effect.observed_at = %s
                    ORDER BY effect.id DESC LIMIT 1
                    RETURNING reset_at
                    """,
                    (player_id, accepted, *reading[1:4]),
                ).fetchone()
                if row is None:
                    raise Rollback(saving)
                saved, until = True, row[0] - RANKED_DAY_DURATION
        if saved:
            return "saved"
    return "unsavable"


_after_player = 0
_next_save_at = float("-inf")


def save_missing(database: Any) -> None:
    """Save the rows of tracked players who have none, for ``SAVE_SECONDS`` a
    turn, going on from the last player; once through, wait a while and try
    those left again. The event names both: ``left_in_pass`` players this pass
    has not reached, and all still ``without_rows``. The fill is done when a
    pass ends with only ``unsavable`` players without rows."""
    global _after_player, _next_save_at
    started = time.monotonic()
    if started < _next_save_at:
        return
    with database.pool.connection() as connection:
        without_rows = [
            int(row[0])
            for row in connection.execute(
                """
                SELECT player.id FROM players AS player
                WHERE player.active AND NOT EXISTS (
                    SELECT FROM player_newest_profiles AS saved
                    WHERE saved.player_id = player.id)
                ORDER BY player.id
                """
            ).fetchall()
        ]
    waiting = [player_id for player_id in without_rows if player_id > _after_player]
    outcomes = dict.fromkeys(("saved", "busy", "unsavable"), 0)
    while waiting and time.monotonic() - started < SAVE_SECONDS:
        _after_player = waiting.pop(0)
        with database.pool.connection() as connection:
            outcomes[_save(connection, _after_player)] += 1
    if not waiting:
        _after_player, _next_save_at = 0, started + SAVE_WAIT_SECONDS
    if any(outcomes.values()):
        print(json.dumps({"event": "newest_profiles_saved", **outcomes,
                          "left_in_pass": len(waiting),
                          "without_rows": len(without_rows) - outcomes["saved"]}), flush=True)
