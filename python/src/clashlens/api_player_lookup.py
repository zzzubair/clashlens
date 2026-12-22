from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from . import api_db, api_requests, live_board, missing_profiles
from .api_db import ApiDatabase
from .api_requests import OperationResult, RequestBinding
from .db_rows import text_value
from .domain import ranked_day_for


class LookupState(StrEnum):
    """What Clash Lens can tell a caller about a tag (``read_lookup``'s ``state``).

    - ``UNKNOWN``: no player row, no check yet, or a check the collector
      holds right now with nothing processed.
    - ``CHECKING``: a profile check is waiting, its saved response is still
      being processed, collection finished but nothing is processed yet, or
      a profile was just saved and the weekly league record is deciding.
    - ``TRACKING``: Clash Lens tracks the player.
    - ``NOT_IN_LEGEND``: saved profiles show the player outside Legend I.
    - ``UNCERTAIN``: a profile is saved but its league is not confirmed.
    - ``NOT_FOUND``: the game says the tag has no player.
    - ``FAILED``: the newest check failed or was cancelled, or was
      processed without saving a profile.

    Events: ``admit`` queues a check for a tag in ``RECHECKABLE``, at most
    once per 30 seconds; the collector and worker then move it through
    ``CHECKING`` to an answer. Collection finishing is a separate, earlier
    point than a processed profile, so a Refresh whose collection is
    complete can still read ``CHECKING``. Nothing here is stored: every read
    derives the state again from the player's flags, newest profile, newest
    check and its processing job, so a restart changes nothing.
    """

    UNKNOWN = "unknown"
    CHECKING = "checking"
    TRACKING = "tracking"
    NOT_IN_LEGEND = "not_in_legend"
    UNCERTAIN = "uncertain"
    NOT_FOUND = "not_found"
    FAILED = "failed"


# A visit may start a new check only for these.
RECHECKABLE = frozenset({LookupState.UNKNOWN, LookupState.FAILED, LookupState.NOT_FOUND})
# The game confirmed these players exist.
CONFIRMED = frozenset({LookupState.TRACKING, LookupState.NOT_IN_LEGEND, LookupState.UNCERTAIN})


def _check_progress(
    work: str | None, failure: str | None, processing: str | None
) -> LookupState:
    """The state of a player with no saved profile, from its newest check's
    collection status and failure and that response's processing status."""
    if failure == "player_not_found":
        return LookupState.NOT_FOUND
    if work in ("pending", "waiting_retry") or processing in (
        "pending",
        "leased",
        "waiting_retry",
        "waiting_dependency",
    ):
        return LookupState.CHECKING
    if work in ("failed", "cancelled") or processing in ("failed", "complete"):
        return LookupState.FAILED
    if work == "complete":
        return LookupState.CHECKING
    return LookupState.UNKNOWN


_PLAYERS_SQL = f"""
    SELECT player.id, {missing_profiles.TRACKED}, player.eligibility_state,
           EXISTS (SELECT 1 FROM player_profile_versions AS profile
                   WHERE profile.player_id = player.id),
           player.current_profile_version_id IS NULL,
           EXISTS (SELECT 1 FROM league_week_dirty AS mark
                   WHERE mark.player_id = player.id AND mark.failed_at IS NULL),
           player.normalized_tag
    FROM players AS player
    WHERE player.normalized_tag = ANY(%s)
"""

_CHECKS_SQL = """
    -- Cleanup deletes only finished jobs, so a saved profile
    -- response whose job is gone was processed.
    SELECT work.status, work.failure_category,
           COALESCE(processing.status, CASE
               WHEN work.profile_observation_id IS NOT NULL THEN 'complete'
           END),
           -- A profile saved since the read above, committed with its job.
           EXISTS (SELECT 1 FROM player_profile_versions AS profile
                   WHERE profile.player_id = want.player_id),
           want.player_id
    FROM unnest(%s::bigint[]) AS want(player_id)
    CROSS JOIN LATERAL (
        SELECT status, failure_category, profile_observation_id
        FROM collector_work
        WHERE player_id = want.player_id
          AND kind IN ('initial_collection', 'live_refresh', 'discovery_profile')
        ORDER BY id DESC LIMIT 1
    ) AS work
    LEFT JOIN LATERAL (
        SELECT status FROM python_processing_jobs
        WHERE observation_id = work.profile_observation_id
          AND work_type = 'process_observation'
        ORDER BY id DESC LIMIT 1
    ) AS processing ON true
"""

_NEWEST_PROFILE_SQL = """
    LEFT JOIN LATERAL (
        SELECT response.response_completed_at AS observed_at
        FROM collector_observations AS response
        WHERE response.player_id = player.id AND response.endpoint = 'profile'
          AND EXISTS (
              SELECT FROM player_profile_effects AS effect
              JOIN player_profile_versions AS version
                ON version.id = effect.profile_version_id
              WHERE effect.observation_id = response.id
                AND version.player_id = player.id
              -- Checked response by response, as in newest_profiles.
              OFFSET 0)
        ORDER BY response.response_completed_at DESC, response.id DESC
        LIMIT 1
    ) AS seen ON true
    CROSS JOIN LATERAL (
        SELECT sighting.profile_id FROM (
            SELECT effect.profile_version_id AS profile_id, effect.observed_at
            FROM collector_observations AS response
            JOIN player_profile_effects AS effect
              ON effect.observation_id = response.id
            JOIN player_profile_versions AS version
              ON version.id = effect.profile_version_id
            WHERE response.player_id = player.id
              AND response.endpoint = 'profile'
              AND response.response_completed_at = seen.observed_at
              AND version.player_id = player.id
            UNION ALL
            SELECT version.id, version.observed_at
            FROM (
                SELECT version.id, version.observed_at, version.player_id
                FROM player_profile_versions AS version
                WHERE version.normalized_tag = player.normalized_tag
                  AND version.observed_at >= COALESCE(seen.observed_at, '-infinity')
                -- Found by tag and time alone: given the player's number
                -- too, PostgreSQL also read all of the player's profiles.
                OFFSET 0
            ) AS version
            WHERE version.player_id = player.id
              AND NOT EXISTS (
                  SELECT FROM player_profile_effects AS effect
                  WHERE effect.profile_version_id = version.id)
        ) AS sighting
        ORDER BY sighting.observed_at DESC, sighting.profile_id DESC
        LIMIT 1
    ) AS newest
    CROSS JOIN LATERAL (
        SELECT profile.current_league_season_id,
               profile.eligibility_reason, profile.eligibility_state,
               profile.source_contract_state, profile.name,
               profile.profile_json->'clan'->>'name' AS clan_name,
               profile.trophies, profile.league_tier_name,
               profile.profile_json->'clan'->>'tag' AS clan_tag
        FROM player_profile_versions AS profile
        WHERE profile.id = newest.profile_id
    ) AS profile
"""

_PROFILE_COLUMNS = """
    profile.current_league_season_id, profile.eligibility_reason,
    profile.eligibility_state, profile.source_contract_state,
    profile.name, profile.clan_name, profile.trophies
"""


_PLAYED_DAY_SQL = """
    day.ranked_day_start >= %(season_start)s
    AND jsonb_array_length(day.battles) > 0
    AND NOT EXISTS (
        SELECT 1 FROM api_player_daily_logs AS newer
        WHERE newer.player_id = day.player_id
          AND newer.ranked_day_start = day.ranked_day_start
          AND newer.version > day.version)
"""


def _kind(row: Any) -> str:
    """How a ``_PLAYERS_SQL`` row is answered: ``deciding``, ``tracked``,
    ``off_board`` or ``unsaved``."""
    _, active, _, confirmed, _, deciding = row[:6]
    if not active and confirmed and deciding:
        # The weekly league record decides within seconds whether a
        # player whose profile was just saved is tracked.
        return "deciding"
    if active:
        return "tracked"
    return "off_board" if confirmed else "unsaved"


def read_lookup(
    connection: Any, tag: str, now: datetime | None = None
) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    row = connection.execute(_PLAYERS_SQL, ([tag],)).fetchone()
    if row is None:
        return {"tag": tag, "state": LookupState.UNKNOWN}
    kind = _kind(row)
    if kind == "deciding":
        return {"tag": tag, "state": LookupState.CHECKING}
    if kind == "unsaved":
        check = connection.execute(_CHECKS_SQL, ([int(row[0])],)).fetchone()
        if check is not None and check[3]:
            return read_lookup(connection, tag, now)
        return _checked(tag, check)
    newest = connection.execute(
        f"""
        SELECT {_PROFILE_COLUMNS},
               CASE WHEN profile.current_league_season_id = '0'
                     AND profile.eligibility_reason = 'confirmed_legend_i'
                     AND profile.source_contract_state = 'conflict'
                    THEN EXISTS (SELECT 1 FROM api_player_daily_logs AS day
                                 WHERE day.player_id = player.id AND {_PLAYED_DAY_SQL})
                    ELSE false END,
               profile.league_tier_name, profile.clan_tag
        FROM players AS player
        {_NEWEST_PROFILE_SQL}
        WHERE player.id = %(player)s
        """,
        {"player": int(row[0]), "season_start": ranked_day_for(now).season_start},
    ).fetchone()
    profile = None if newest is None else (*newest[:7], *newest[8:])
    if kind == "tracked":
        battles = bool(newest and newest[7])
        unplayed = (
            _season_unconfirmed(profile) and not battles
            and tag in _unplayed(connection, [tag], now)
        )
        return _tracked(tag, row[4], profile, battles, unplayed)
    return _off_board(tag, row[2], profile)


def read_lookups(
    connection: Any, tags: list[str], now: datetime | None = None
) -> dict[str, dict[str, Any]]:
    """``read_lookup`` for every tag at once, in a fixed number of reads
    however many tags there are, and none for no tags."""
    if not tags:
        return {}
    now = now or datetime.now(UTC)
    players = {
        text_value(row[6]): row
        for row in connection.execute(
            _PLAYERS_SQL, (list(dict.fromkeys(tags)),)
        ).fetchall()
    }
    results: dict[str, dict[str, Any]] = {}
    tracked: dict[str, Any] = {}
    off_board: dict[str, Any] = {}
    unsaved: dict[str, int] = {}
    for tag in tags:
        row = players.get(tag)
        kind = "unknown" if row is None else _kind(row)
        if kind == "unknown":
            results[tag] = {"tag": tag, "state": LookupState.UNKNOWN}
        elif kind == "deciding":
            results[tag] = {"tag": tag, "state": LookupState.CHECKING}
        elif kind == "tracked":
            tracked[tag] = row
        elif kind == "off_board":
            off_board[tag] = row
        else:
            unsaved[tag] = int(row[0])
    newest = _newest_profiles(
        connection, [int(row[0]) for row in [*tracked.values(), *off_board.values()]]
    )
    played = _played_this_season(
        connection,
        [int(row[0]) for row in tracked.values()
         if _season_unconfirmed(newest.get(int(row[0])))],
        now,
    )
    unplayed = _unplayed(
        connection,
        [tag for tag, row in tracked.items()
         if _season_unconfirmed(newest.get(int(row[0]))) and int(row[0]) not in played],
        now,
    )
    for tag, row in tracked.items():
        player_id = int(row[0])
        results[tag] = _tracked(
            tag, row[4], newest.get(player_id), player_id in played, tag in unplayed
        )
    for tag, row in off_board.items():
        results[tag] = _off_board(tag, row[2], newest.get(int(row[0])))
    checks = {
        int(row[4]): row
        for row in connection.execute(_CHECKS_SQL, (list(unsaved.values()),)).fetchall()
    } if unsaved else {}
    saved_since = []
    for tag, player_id in unsaved.items():
        check = checks.get(player_id)
        if check is not None and check[3]:
            saved_since.append(tag)
        else:
            results[tag] = _checked(tag, check)
    if saved_since:
        results.update(read_lookups(connection, saved_since, now))
    return results


def _newest_profiles(connection: Any, player_ids: list[int]) -> dict[int, Any]:
    """Each player's newest processed profile, read without accepting it:
    the one sighted last, then the highest profile number.

    A sighting's time is its profile response's time (``newest_profiles``),
    so the player's newest response that saved a sighting gives the latest
    sighting time. Only the profiles sighted then, and any saved profile
    never sighted from then on, are compared. On production in December
    2026 that read 50 pages for a player with 1,080 saved profiles, against
    6,460 when every profile and each one's sightings were looked up."""
    if not player_ids:
        return {}
    return {
        int(row[0]): row[1:]
        for row in connection.execute(
            f"""
            SELECT player.id, {_PROFILE_COLUMNS},
                   profile.league_tier_name, profile.clan_tag
            FROM players AS player
            {_NEWEST_PROFILE_SQL}
            WHERE player.id = ANY(%s)
            """,
            (player_ids,),
        ).fetchall()
    }


def _season_unconfirmed(profile: Any) -> bool:
    return (
        profile is not None
        and text_value(profile[0]) == "0"
        and text_value(profile[1]) == "confirmed_legend_i"
        and text_value(profile[3]) == "conflict"
    )


def _played_this_season(
    connection: Any, player_ids: list[int], now: datetime
) -> set[int]:
    """The players whose newest saved log of some Legend day this Season has
    a battle. Only a Season 0 profile asks, so no other lookup reads a log."""
    if not player_ids:
        return set()
    return {
        int(row[0])
        for row in connection.execute(
            f"""
            SELECT DISTINCT day.player_id
            FROM api_player_daily_logs AS day
            WHERE day.player_id = ANY(%(players)s) AND {_PLAYED_DAY_SQL}
            """,
            {"players": player_ids, "season_start": ranked_day_for(now).season_start},
        ).fetchall()
    }


def _checked(tag: str, check: Any) -> dict[str, Any]:
    """The answer for a player with no saved profile from its newest check
    (a ``_CHECKS_SQL`` row), or none."""
    if check is None:
        return {"tag": tag, "state": LookupState.UNKNOWN}
    work, failure, processing = check[:3]
    return {
        "tag": tag,
        "state": _check_progress(text_value(work), text_value(failure), text_value(processing)),
    }


def _unplayed(connection: Any, tags: list[str], now: datetime) -> set[str]:
    """The tags whose newest profile the Live Leaderboard ranks at 5,000
    because they have not played this Season, as
    ``api_leaderboard.UNPLAYED_PROFILE_SQL`` finds them, read together."""
    if not tags:
        return set()
    return {
        text_value(row[0])
        for row in connection.execute(
            f"""
            SELECT player.normalized_tag
            FROM players AS player
            {live_board.CURRENT_PROFILE_JOINS}JOIN LATERAL (
                {live_board.UNPLAYED_SEARCH_SQL}) AS unplayed ON true
            WHERE player.normalized_tag = ANY(%(tags)s)
            """,
            {**live_board.season_params(now), "tags": tags},
        ).fetchall()
    }


def _tracked(
    tag: str, no_current_profile: Any, profile: Any, battles: bool, unplayed: bool
) -> dict[str, Any]:
    why = _why_no_results(profile, battles, unplayed)
    # A newest rejected profile is explained even after accepted ones.
    if no_current_profile or why.get("reason", "pending") != "pending":
        return {"tag": tag, "state": LookupState.TRACKING, **why}
    return {"tag": tag, "state": LookupState.TRACKING}


def _off_board(tag: str, eligibility: Any, newest: Any) -> dict[str, Any]:
    # Off the board, the newest saved profile still names the player,
    # and its league when that profile is itself outside Legend I.
    _, _, newest_eligibility, _, name, clan, trophies, league, clan_tag = newest
    profile = {
        "name": text_value(name),
        "clan": text_value(clan),
        "clan_tag": text_value(clan_tag),
        "trophies": trophies,
    }
    if text_value(newest_eligibility) == "ineligible" and league is not None:
        profile["league"] = text_value(league)
    return {
        "tag": tag,
        "state": LookupState.NOT_IN_LEGEND
        if text_value(eligibility) == "ineligible" else LookupState.UNCERTAIN,
        "profile": profile,
    }


def _why_no_results(row: Any, battles: bool, unplayed: bool) -> dict[str, Any]:
    """Explain why a tracked player's newest processed profile gives no
    current results.

    Among tracked players, only a Legend I profile whose Season ID is 0 shows
    its name, clan and trophies, and only on the player's own page. One the
    Live Leaderboard ranks at 5,000 (``unplayed``) needs none: the player has
    not played yet, and their page shows them at 5,000.
    """
    if row is None:
        return {"reason": "pending"}
    season, reason, eligibility, contract, name, clan, trophies, _, clan_tag = row
    if (
        text_value(season) == "0"
        and text_value(reason) == "confirmed_legend_i"
        and text_value(contract) == "conflict"
    ):
        if unplayed:
            return {}
        return {
            # Every such player checked on 2026-10-03 had no Legend battle
            # this Season, so a recorded battle means something else is wrong.
            "reason": "season_unconfirmed" if battles else "no_legend_battles",
            "profile": {
                "name": text_value(name),
                "clan": text_value(clan),
                "clan_tag": text_value(clan_tag),
                "trophies": trophies,
            },
        }
    if text_value(eligibility) == "uncertain":
        return {"reason": "unknown_tier"}
    if text_value(contract) == "conflict":
        return {"reason": "profile_rejected"}
    return {"reason": "pending"}


def get_lookup(database: ApiDatabase, tag: str) -> dict[str, Any]:
    with database.pool.connection() as connection:
        return read_lookup(connection, tag)


def lock_tag(connection: Any, normalized_tag: str) -> None:
    """Take the per-tag lock the existing enqueue function also takes."""
    api_db.execute_without_waiting(
        connection,
        normalized_tag,
        "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
        (normalized_tag,),
    )


def admit(connection: Any, normalized_tag: str) -> dict[str, Any]:
    """Start a profile check for a tag Clash Lens has no answer for yet."""
    # Serialize the evidence read with admission so simultaneous visits
    # reuse work.
    lock_tag(connection, normalized_tag)
    lookup = read_lookup(connection, normalized_tag)
    if lookup["state"] in RECHECKABLE:
        # Failed and negative checks have the same minimum retry interval
        # as Refresh. Known real players are never rechecked by a visit.
        recent = connection.execute(
            """
            SELECT 1 FROM collector_work
            WHERE normalized_tag = %s
              AND kind IN ('initial_collection', 'live_refresh', 'discovery_profile')
              AND updated_at > clock_timestamp() - interval '30 seconds'
            LIMIT 1
            """,
            (normalized_tag,),
        ).fetchone()
        if recent is None:
            api_db.execute_without_waiting(
                connection,
                normalized_tag,
                "SELECT 1 FROM clashlens_enqueue_interactive('initial_collection', %s, 30)",
                (normalized_tag,),
            ).fetchone()
            lookup = read_lookup(connection, normalized_tag)
    return lookup


def submit_lookup(
    database: ApiDatabase, binding: RequestBinding, *, normalized_tag: str
) -> OperationResult:
    with database.pool.connection() as connection:
        with connection.transaction():
            existing = api_requests.reserve_request(connection, binding)
            if existing is not None:
                return existing
            lookup = admit(connection, normalized_tag)
            result = OperationResult(200, lookup)
            api_requests.complete_request(connection, binding.request_id, result)
            return result


def ensure_player(connection: Any, normalized_tag: str) -> int:
    # Read an existing player without locking it. An upsert that updates the
    # row takes its strongest lock, which waits for every worker transaction
    # that saved anything referencing this player.
    query = "SELECT id FROM players WHERE normalized_tag = %s"
    row = connection.execute(query, (normalized_tag,)).fetchone()
    if row is None:
        api_db.execute_without_waiting(
            connection,
            normalized_tag,
            """
            INSERT INTO players (normalized_tag, active)
            VALUES (%s, false)
            ON CONFLICT (normalized_tag) DO NOTHING
            """,
            (normalized_tag,),
        )
        row = connection.execute(query, (normalized_tag,)).fetchone()
    assert row is not None
    return int(row[0])
