from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, NamedTuple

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


class PageLookup(NamedTuple):
    """What reading a player's page also says of their lookup. ``explained``
    is whether the page's own profile is the player's newest processed one,
    accepted and in a known league: a tracked player needs no other answer."""

    player_id: int
    active: bool
    eligibility: str
    no_current_profile: bool
    deciding: bool
    explained: bool


_STANDING_SQL = f"""
        player.id, {missing_profiles.TRACKED}, player.eligibility_state,
               EXISTS (SELECT 1 FROM player_profile_versions AS profile
                       WHERE profile.player_id = player.id),
               player.current_profile_version_id IS NULL,
               EXISTS (SELECT 1 FROM league_week_dirty AS mark
                       WHERE mark.player_id = player.id AND mark.failed_at IS NULL)
        FROM players AS player
        WHERE player.normalized_tag"""


def read_lookup(
    connection: Any,
    tag: str,
    now: datetime | None = None,
    page: PageLookup | None = None,
) -> dict[str, Any]:
    if page is not None and page.active and page.explained and not page.no_current_profile:
        return {"tag": tag, "state": LookupState.TRACKING}
    row = (*page[:3], True, *page[3:5]) if page is not None else connection.execute(
        f"SELECT {_STANDING_SQL} = %s", (tag,)
    ).fetchone()
    return _explain(connection, tag, row, now)


def read_lookups(
    connection: Any, tags: list[str], now: datetime | None = None
) -> dict[str, dict[str, Any]]:
    """``read_lookup`` of each tag, by tag. Two reads answer every player the
    game has confirmed, however many; only an unusual one, such as a tag whose
    first check is still running or a Season 0 player, needs one more."""
    rows = {
        text_value(tag): row for tag, *row in connection.execute(
            f"SELECT player.normalized_tag, {_STANDING_SQL} = ANY(%s)", (tags,)
        ).fetchall()
    } if tags else {}
    confirmed = [row[0] for row in rows.values() if row[3]]
    newest = {
        player_id: row for player_id, *row in connection.execute(
            _newest_profile_sql("player.id, "), _newest_profile_params(confirmed, now)
        ).fetchall()
    } if confirmed else {}
    return {tag: _explain(connection, tag, rows.get(tag), now, newest) for tag in tags}


def _explain(
    connection: Any, tag: str, row: Any, now: datetime | None,
    newest: dict[int, Any] | None = None,
) -> dict[str, Any]:
    """The lookup of the player in ``row``. ``newest`` holds the newest
    profiles by player id when they are already read."""
    state = LookupState.UNKNOWN
    if row is not None:
        player_id, active, eligibility, confirmed, no_current_profile, deciding = row
        if not active and confirmed and deciding:
            # The weekly league record decides within seconds whether a
            # player whose profile was just saved is tracked.
            state = LookupState.CHECKING
        elif active:
            why = _why_no_results(connection, player_id, tag, now or datetime.now(UTC), newest)
            # A newest rejected profile is explained even after accepted ones.
            if no_current_profile or why.get("reason", "pending") != "pending":
                return {"tag": tag, "state": LookupState.TRACKING, **why}
            state = LookupState.TRACKING
        elif confirmed:
            state = (
                LookupState.NOT_IN_LEGEND
                if text_value(eligibility) == "ineligible"
                else LookupState.UNCERTAIN
            )
            # Off the board, the newest saved profile still names the player,
            # and its league when that profile is itself outside Legend I.
            _, _, newest_league, _, name, clan, trophies, _, league, clan_tag = (
                _newest_profile(connection, player_id, now, newest)
            )
            profile = {
                "name": text_value(name),
                "clan": text_value(clan),
                "clan_tag": text_value(clan_tag),
                "trophies": trophies,
            }
            if text_value(newest_league) == "ineligible" and league is not None:
                profile["league"] = text_value(league)
            return {"tag": tag, "state": state, "profile": profile}
        else:
            work_row = connection.execute(
                """
                -- Cleanup deletes only finished jobs, so a saved profile
                -- response whose job is gone was processed.
                SELECT work.status, work.failure_category,
                       COALESCE(processing.status, CASE
                           WHEN work.profile_observation_id IS NOT NULL THEN 'complete'
                       END),
                       -- A profile saved since the read above, committed with its job.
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
                state = _check_progress(text_value(work), text_value(failure), text_value(processing))
    return {"tag": tag, "state": state}


LAST_SIGHTED_PROFILE_SQL = """(
        SELECT effect.profile_version_id
        FROM collector_response_state AS checked
        JOIN player_profile_effects AS effect
            ON effect.observation_id = checked.last_observation_id
           AND (effect.observed_at = checked.last_success_at
                OR effect.profile_version_id = player.current_profile_version_id)
        WHERE checked.scope = 'player'
          AND checked.identity_key = player.normalized_tag
          AND checked.endpoint = 'profile'
        ORDER BY effect.observed_at DESC, effect.profile_version_id DESC
        LIMIT 1
    )"""


def newest_profile_id_sql(versions: str) -> str:
    """The id of ``player``'s newest processed profile, by its last sighting
    and then its id.

    ``collector_response_state`` names the response the player's newest
    profile check returned or found unchanged. The profile that response saved
    is the newest, and nothing else is read, when no check has succeeded since,
    or when it is the player's current profile: the worker keeps that one over
    an older response saved late. Otherwise, or when the response saved no
    profile (a "not found" answer) or is not processed yet, every saved profile
    matching ``versions`` is compared, which a player with a long history pays
    for in thousands of reads."""
    return f"""COALESCE({LAST_SIGHTED_PROFILE_SQL}, (
        SELECT version.id
        FROM player_profile_versions AS version
        CROSS JOIN LATERAL (
            SELECT max(observed_at) AS observed_at FROM player_profile_effects
            WHERE profile_version_id = version.id
        ) AS effect
        WHERE {versions}
        ORDER BY COALESCE(effect.observed_at, version.observed_at) DESC,
                 version.id DESC
        LIMIT 1
    ))"""


def _newest_profile_sql(first: str = "") -> str:
    """Only a Season 0 profile of a Legend I player says whether they have a
    battle this Season; reading that for everyone opened every saved day.
    OFFSET 0 keeps one indexed lookup per player: without it, a list of 100 or
    more could read every saved profile and day instead."""
    return f"""
        SELECT {first}profile.current_league_season_id, profile.eligibility_reason,
               profile.eligibility_state, profile.source_contract_state,
               profile.name, profile.profile_json->'clan'->>'name',
               profile.trophies,
               CASE WHEN profile.current_league_season_id = '0'
                     AND profile.eligibility_reason = 'confirmed_legend_i'
                     AND profile.source_contract_state = 'conflict' THEN
               EXISTS (SELECT 1 FROM api_player_daily_logs AS day
                       WHERE day.player_id = profile.player_id
                         AND day.ranked_day_start >= %s
                         AND jsonb_array_length(day.battles) > 0
                         AND NOT EXISTS (
                             SELECT 1 FROM api_player_daily_logs AS newer
                             WHERE newer.player_id = day.player_id
                               AND newer.ranked_day_start = day.ranked_day_start
                               AND newer.version > day.version)
                       OFFSET 0) END,
               profile.league_tier_name, profile.profile_json->'clan'->>'tag'
        FROM players AS player
        CROSS JOIN LATERAL (
            SELECT * FROM player_profile_versions AS version
            WHERE version.id = {newest_profile_id_sql("version.player_id = player.id")}
            OFFSET 0
        ) AS profile
        WHERE player.id = ANY(%s)
        """


def _newest_profile_params(player_ids: list[int], now: datetime | None) -> tuple[Any, ...]:
    return ranked_day_for(now or datetime.now(UTC)).season_start, player_ids


def _newest_profile(
    connection: Any, player_id: int, now: datetime | None = None,
    newest: dict[int, Any] | None = None,
) -> Any:
    """The player's newest processed profile, read without accepting it, or
    from ``newest`` when several players' are already read."""
    if newest is not None:
        return newest.get(player_id)
    return connection.execute(
        _newest_profile_sql(), _newest_profile_params([player_id], now)
    ).fetchone()


def _why_no_results(
    connection: Any, player_id: int, tag: str, now: datetime,
    newest: dict[int, Any] | None = None,
) -> dict[str, Any]:
    """Explain why a tracked player's newest processed profile gives no
    current results.

    Among tracked players, only a Legend I profile whose Season ID is 0 shows
    its name, clan and trophies, and only on the player's own page. One the
    Live Leaderboard ranks at 5,000 needs none: the player has not played
    yet, and their page shows them at 5,000.
    """
    row = _newest_profile(connection, player_id, now, newest)
    if row is None:
        return {"reason": "pending"}
    season, reason, eligibility, contract, name, clan, trophies, battles, _, clan_tag = row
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
