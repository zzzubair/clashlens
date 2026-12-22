from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from . import api_db, api_leaderboard, api_requests, live_board, missing_profiles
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


def _off_board_profile(
    newest_eligibility: Any, name: Any, clan: Any, trophies: Any, league: Any, clan_tag: Any
) -> dict[str, Any]:
    profile = {
        "name": text_value(name),
        "clan": text_value(clan),
        "clan_tag": text_value(clan_tag),
        "trophies": trophies,
    }
    if text_value(newest_eligibility) == "ineligible" and league is not None:
        profile["league"] = text_value(league)
    return profile


def read_lookup(
    connection: Any, tag: str, now: datetime | None = None
) -> dict[str, Any]:
    row = connection.execute(
        f"""
        SELECT player.id, {missing_profiles.TRACKED}, player.eligibility_state,
               EXISTS (SELECT 1 FROM player_profile_versions AS profile
                       WHERE profile.player_id = player.id),
               player.current_profile_version_id IS NULL,
               EXISTS (SELECT 1 FROM league_week_dirty AS mark
                       WHERE mark.player_id = player.id AND mark.failed_at IS NULL)
        FROM players AS player
        WHERE player.normalized_tag = %s
        """,
        (tag,),
    ).fetchone()
    state = LookupState.UNKNOWN
    if row is not None:
        player_id, active, eligibility, confirmed, no_current_profile, deciding = row
        if not active and confirmed and deciding:
            state = LookupState.CHECKING
        elif active:
            effective_now = now or datetime.now(UTC)
            profile_row = _newest_profile(connection, player_id, effective_now)
            if profile_row is None:
                why: dict[str, Any] = {"reason": "pending"}
            else:
                (
                    season, reason, prof_elig, contract, name, clan,
                    trophies, battles, league, clan_tag,
                ) = profile_row
                why = _why_no_results_from_profile(
                    connection,
                    tag,
                    (season, reason, prof_elig, contract, name, clan, trophies, league, clan_tag),
                    bool(battles),
                    effective_now,
                )
            if no_current_profile or why.get("reason", "pending") != "pending":
                return {"tag": tag, "state": LookupState.TRACKING, **why}
            state = LookupState.TRACKING
        elif confirmed:
            state = (
                LookupState.NOT_IN_LEGEND
                if text_value(eligibility) == "ineligible"
                else LookupState.UNCERTAIN
            )
            _, _, newest, _, name, clan, trophies, _, league, clan_tag = (
                _newest_profile(connection, player_id)
            )
            return {
                "tag": tag,
                "state": state,
                "profile": _off_board_profile(
                    newest, name, clan, trophies, league, clan_tag
                ),
            }
        else:
            work_row = connection.execute(
                """
                SELECT work.status, work.failure_category,
                       COALESCE(processing.status, CASE
                           WHEN work.profile_observation_id IS NOT NULL THEN 'complete'
                       END),
                       EXISTS (SELECT 1 FROM player_profile_versions AS profile
                               WHERE profile.player_id = %s)
                FROM (
                    SELECT status, failure_category, profile_observation_id
                    FROM collector_work
                    WHERE player_id = %s
                      AND kind IN ('initial_collection', 'live_refresh', 'discovery_profile')
                    ORDER BY id DESC LIMIT 1
                ) AS work
                LEFT JOIN LATERAL (
                    SELECT status FROM python_processing_jobs
                    WHERE observation_id = work.profile_observation_id
                      AND work_type = 'process_observation'
                    ORDER BY id DESC LIMIT 1
                ) AS processing ON true
                """,
                (player_id, player_id),
            ).fetchone()
            if work_row is not None:
                work, failure, processing, saved_since = work_row
                if saved_since:
                    return read_lookup(connection, tag, now)
                state = _check_progress(
                    text_value(work), text_value(failure), text_value(processing)
                )
    return {"tag": tag, "state": state}


def _newest_profile(
    connection: Any, player_id: int, now: datetime | None = None
) -> Any:
    return connection.execute(
        """
        SELECT profile.current_league_season_id, profile.eligibility_reason,
               profile.eligibility_state, profile.source_contract_state,
               profile.name, profile.clan_name, profile.trophies,
               CASE WHEN profile.current_league_season_id = '0'
                     AND profile.eligibility_reason = 'confirmed_legend_i'
                     AND profile.source_contract_state = 'conflict'
                    THEN EXISTS (SELECT 1 FROM api_player_daily_logs AS day
                                 WHERE day.player_id = profile.player_id
                                   AND day.ranked_day_start >= %s
                                   AND jsonb_array_length(day.battles) > 0
                                   AND NOT EXISTS (
                                       SELECT 1 FROM api_player_daily_logs AS newer
                                       WHERE newer.player_id = day.player_id
                                         AND newer.ranked_day_start = day.ranked_day_start
                                         AND newer.version > day.version))
                    ELSE false END,
               profile.league_tier_name, profile.clan_tag
        FROM (
            SELECT profile.player_id, profile.current_league_season_id,
                   profile.eligibility_reason, profile.eligibility_state,
                   profile.source_contract_state, profile.name,
                   profile.profile_json->'clan'->>'name' AS clan_name,
                   profile.profile_json->'clan'->>'tag' AS clan_tag,
                   profile.trophies, profile.league_tier_name
            FROM player_profile_versions AS profile
            CROSS JOIN LATERAL (
                SELECT max(observed_at) AS observed_at FROM player_profile_effects
                WHERE profile_version_id = profile.id
            ) AS effect
            WHERE profile.player_id = %s
            ORDER BY COALESCE(effect.observed_at, profile.observed_at) DESC,
                     profile.id DESC
            LIMIT 1
        ) AS profile
        """,
        (ranked_day_for(now or datetime.now(UTC)).season_start, player_id),
    ).fetchone()


def read_lookups(
    connection: Any, tags: list[str], now: datetime | None = None
) -> dict[str, dict[str, Any]]:
    unique_tags = list(dict.fromkeys(tags))
    if not unique_tags:
        return {}
    effective_now = now or datetime.now(UTC)
    player_rows = {
        text_value(row[0]): row[1:]
        for row in connection.execute(
            """
            SELECT player.normalized_tag, player.id, player.active,
                   player.eligibility_state,
                   EXISTS (SELECT 1 FROM player_profile_versions AS profile
                           WHERE profile.player_id = player.id),
                   player.current_profile_version_id IS NULL,
                   EXISTS (SELECT 1 FROM league_week_dirty AS mark
                           WHERE mark.player_id = player.id AND mark.failed_at IS NULL)
            FROM players AS player
            WHERE player.normalized_tag = ANY(%s)
            """,
            (unique_tags,),
        ).fetchall()
    }
    results: dict[str, dict[str, Any]] = {}
    active_entries: list[tuple[str, int, bool]] = []
    off_board_entries: list[tuple[str, int, str | None]] = []
    work_entries: list[tuple[str, int]] = []
    for tag in unique_tags:
        row = player_rows.get(tag)
        if row is None:
            results[tag] = {"tag": tag, "state": LookupState.UNKNOWN}
            continue
        player_id, active, eligibility, confirmed, no_current_profile, deciding = row
        if not active and confirmed and deciding:
            # The weekly league record decides within seconds whether a
            # player whose profile was just saved is tracked.
            results[tag] = {"tag": tag, "state": LookupState.CHECKING}
        elif active:
            active_entries.append((tag, int(player_id), bool(no_current_profile)))
        elif confirmed:
            off_board_entries.append((tag, int(player_id), text_value(eligibility)))
        else:
            work_entries.append((tag, int(player_id)))

    profile_ids = [pid for _, pid, _ in active_entries] + [
        pid for _, pid, _ in off_board_entries
    ]
    profiles = _newest_profiles(connection, profile_ids) if profile_ids else {}

    season_zero_ids = [
        pid
        for _, pid, _ in active_entries
        if (profile := profiles.get(pid)) is not None
        and text_value(profile[0]) == "0"
        and text_value(profile[1]) == "confirmed_legend_i"
        and text_value(profile[3]) == "conflict"
    ]
    players_with_battles = (
        _players_with_season_battles(connection, season_zero_ids, effective_now)
        if season_zero_ids
        else set()
    )

    for tag, player_id, no_current_profile in active_entries:
        why = _why_no_results_from_profile(
            connection,
            tag,
            profiles.get(player_id),
            player_id in players_with_battles,
            effective_now,
        )
        # A newest rejected profile is explained even after accepted ones.
        if no_current_profile or why.get("reason", "pending") != "pending":
            results[tag] = {"tag": tag, "state": LookupState.TRACKING, **why}
        else:
            results[tag] = {"tag": tag, "state": LookupState.TRACKING}

    for tag, player_id, eligibility in off_board_entries:
        state = (
            LookupState.NOT_IN_LEGEND
            if eligibility == "ineligible"
            else LookupState.UNCERTAIN
        )
        # Off the board, the newest saved profile still names the player,
        # and its league when that profile is itself outside Legend I.
        _, _, newest, _, name, clan, trophies, league, clan_tag = profiles[player_id]
        results[tag] = {
            "tag": tag,
            "state": state,
            "profile": _off_board_profile(
                newest, name, clan, trophies, league, clan_tag
            ),
        }

    if work_entries:
        work_rows = {
            int(row[0]): row[1:]
            for row in connection.execute(
                """
                -- Cleanup deletes only finished jobs, so a saved profile
                -- response whose job is gone was processed.
                SELECT want.player_id,
                       work.status, work.failure_category,
                       COALESCE(processing.status, CASE
                           WHEN work.profile_observation_id IS NOT NULL THEN 'complete'
                       END),
                       -- A profile saved since the read above, committed with its job.
                       EXISTS (SELECT 1 FROM player_profile_versions AS profile
                               WHERE profile.player_id = want.player_id)
                FROM unnest(%s::bigint[]) AS want(player_id)
                JOIN LATERAL (
                    SELECT status, failure_category, profile_observation_id
                    FROM collector_work
                    WHERE player_id = want.player_id
                      AND kind IN ('initial_collection', 'live_refresh', 'discovery_profile')
                    ORDER BY id DESC LIMIT 1
                ) AS work ON true
                LEFT JOIN LATERAL (
                    SELECT status FROM python_processing_jobs
                    WHERE observation_id = work.profile_observation_id
                      AND work_type = 'process_observation'
                    ORDER BY id DESC LIMIT 1
                ) AS processing ON true
                """,
                ([pid for _, pid in work_entries],),
            ).fetchall()
        }
        for tag, player_id in work_entries:
            work_row = work_rows.get(player_id)
            if work_row is None:
                results[tag] = {"tag": tag, "state": LookupState.UNKNOWN}
                continue
            work, failure, processing, saved_since = work_row
            if saved_since:
                results[tag] = read_lookup(connection, tag, effective_now)
            else:
                results[tag] = {
                    "tag": tag,
                    "state": _check_progress(
                        text_value(work), text_value(failure), text_value(processing)
                    ),
                }
    return results


def _newest_profiles(connection: Any, player_ids: list[int]) -> dict[int, Any]:
    """Each player's newest processed profile, read without accepting it."""
    return {
        int(row[0]): row[1:]
        for row in connection.execute(
            """
            SELECT want.player_id,
                   profile.current_league_season_id, profile.eligibility_reason,
                   profile.eligibility_state, profile.source_contract_state,
                   profile.name, profile.clan_name, profile.trophies,
                   profile.league_tier_name, profile.clan_tag
            FROM unnest(%s::bigint[]) AS want(player_id)
            JOIN LATERAL (
                SELECT profile.current_league_season_id,
                       profile.eligibility_reason, profile.eligibility_state,
                       profile.source_contract_state, profile.name,
                       profile.profile_json->'clan'->>'name' AS clan_name,
                       profile.profile_json->'clan'->>'tag' AS clan_tag,
                       profile.trophies, profile.league_tier_name
                FROM player_profile_versions AS profile
                CROSS JOIN LATERAL (
                    SELECT max(observed_at) AS observed_at FROM player_profile_effects
                    WHERE profile_version_id = profile.id
                ) AS effect
                WHERE profile.player_id = want.player_id
                ORDER BY COALESCE(effect.observed_at, profile.observed_at) DESC,
                         profile.id DESC
                LIMIT 1
            ) AS profile ON true
            """,
            (player_ids,),
        ).fetchall()
    }


def _players_with_season_battles(
    connection: Any, player_ids: list[int], now: datetime
) -> set[int]:
    return {
        int(row[0])
        for row in connection.execute(
            """
            SELECT DISTINCT day.player_id
            FROM api_player_daily_logs AS day
            WHERE day.player_id = ANY(%s)
              AND day.ranked_day_start >= %s
              AND jsonb_array_length(day.battles) > 0
              AND NOT EXISTS (
                  SELECT 1 FROM api_player_daily_logs AS newer
                  WHERE newer.player_id = day.player_id
                    AND newer.ranked_day_start = day.ranked_day_start
                    AND newer.version > day.version)
            """,
            (player_ids, ranked_day_for(now).season_start),
        ).fetchall()
    }


def _why_no_results_from_profile(
    connection: Any, tag: str, row: Any, battles: bool, now: datetime
) -> dict[str, Any]:
    """Explain why a tracked player's newest processed profile gives no
    current results.

    Among tracked players, only a Legend I profile whose Season ID is 0 shows
    its name, clan and trophies, and only on the player's own page. One the
    Live Leaderboard ranks at 5,000 needs none: the player has not played
    yet, and their page shows them at 5,000.
    """
    if row is None:
        return {"reason": "pending"}
    season, reason, eligibility, contract, name, clan, trophies, _, clan_tag = row
    if (
        text_value(season) == "0"
        and text_value(reason) == "confirmed_legend_i"
        and text_value(contract) == "conflict"
    ):
        if not battles and connection.execute(
            api_leaderboard.UNPLAYED_PROFILE_SQL,
            {**live_board.season_params(now), "tag": tag},
        ).fetchone():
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
