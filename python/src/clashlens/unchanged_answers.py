"""Confirm ordinary repeats together only after their daily archive check."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Collection

from . import league_week, profile_extras, queue_refresh
from .async_runtime import drain_to_thread
from .collector_db import CollectorDatabase, ResponseHandoff

GATHER_SECONDS = 0.1
MOST_TOGETHER = 100

_ANSWERS = """unnest(
    %(keys)s::text[], %(tags)s::text[], %(endpoints)s::text[], %(players)s::bigint[],
    %(ats)s::timestamptz[], %(hashes)s::text[], %(fingerprints)s::text[],
    %(statuses)s::integer[]
) AS answer (occurrence_key, tag, endpoint, player_id, at, response_hash,
             fingerprint, status)"""

_LOCK_UNCHANGED = f"""
SELECT answer.occurrence_key, saved.id, saved.response_hash, saved.archive_reference
FROM {_ANSWERS}
JOIN collector_response_state AS state
  ON state.scope = 'player' AND state.identity_key = answer.tag
 AND state.endpoint = answer.endpoint AND state.player_id = answer.player_id
JOIN collector_observations AS saved ON saved.id = state.last_observation_id
WHERE state.last_content_fingerprint IN (answer.fingerprint, answer.response_hash)
  AND state.last_seen_at <= answer.at
  AND NOT (answer.endpoint = 'battle_log' AND EXISTS (
      SELECT FROM players WHERE id = answer.player_id AND first_battle_pending))
FOR UPDATE OF state SKIP LOCKED
FOR NO KEY UPDATE OF saved SKIP LOCKED
"""

_LOCK_PROFILES = """
SELECT player.id FROM players AS player
WHERE player.id = ANY(%s) AND NOT EXISTS (
    SELECT FROM promotion_candidates AS candidate
    WHERE candidate.normalized_tag = player.normalized_tag)
FOR NO KEY UPDATE SKIP LOCKED
"""

_COUNT_ANSWERS = f"""
UPDATE collector_response_state AS state
SET request_count = state.request_count + 1,
    last_response_hash = answer.response_hash,
    last_content_fingerprint = answer.fingerprint,
    last_occurrence_key = answer.occurrence_key,
    last_seen_at = answer.at,
    last_success_at = CASE WHEN answer.status BETWEEN 200 AND 299
        THEN answer.at ELSE state.last_success_at END,
    last_not_found_at = CASE WHEN answer.endpoint = 'profile' AND answer.status = 404
        THEN answer.at ELSE state.last_not_found_at END,
    updated_at = clock_timestamp()
FROM {_ANSWERS}
WHERE state.scope = 'player' AND state.identity_key = answer.tag
  AND state.endpoint = answer.endpoint
"""


def _columns(answers: Collection[ResponseHandoff]) -> dict[str, list]:
    return {
        "keys": [answer.occurrence_key for answer in answers],
        "tags": [answer.identity_key for answer in answers],
        "endpoints": [answer.endpoint for answer in answers],
        "players": [answer.player_id for answer in answers],
        "ats": [answer.response_completed_at for answer in answers],
        "hashes": [answer.response_hash for answer in answers],
        "fingerprints": [answer.content_fingerprint for answer in answers],
        "statuses": [answer.http_status for answer in answers],
    }


def _confirm_together(database: CollectorDatabase, answers: list[ResponseHandoff]) -> set[str]:
    """Queue each log against its preceding successful check, before advancing
    the state or taking player locks. Each log has its own Reset cutoff."""
    for answer in answers:
        database._validate_handoff(answer)
    asked = {answer.occurrence_key: answer for answer in answers}
    with database.pool.connection(timeout=2.0) as connection, connection.transaction():
        connection.execute("SET LOCAL transaction_timeout = '2s'")
        plain = {}
        for key, saved_id, digest, reference in connection.execute(_LOCK_UNCHANGED, _columns(answers)):
            answer = asked[key]
            if database.sighting_confirmed(answer.response_completed_at, (digest, reference)) and not (
                league_week.saves_unchanged_answer(connection, answer, saved_id)
            ):
                plain[key] = answer

        profiles = {}
        for key, answer in plain.items():
            if 200 <= answer.http_status < 300:
                if answer.endpoint == "battle_log":
                    queue_refresh.queue_for_check(connection, answer)
                elif answer.endpoint == "profile":
                    profiles[answer.player_id] = key
        if profiles:
            held = connection.execute(_LOCK_PROFILES, (list(profiles),)).fetchall()
            for player_id in profiles.keys() - {row[0] for row in held}:
                del plain[profiles[player_id]]
        if plain:
            connection.execute(_COUNT_ANSWERS, _columns(plain.values()))
            details = [answer for answer in plain.values() if answer.profile_extras is not None]
            if details:
                profile_extras.store(connection, details)
    return set(plain)


class UnchangedAnswers:
    """Only already committed fingerprints reach this wait. SavedResponses
    drains each caller through commit or the ordinary durable fallback."""

    def __init__(self, database: CollectorDatabase, count: Callable[[str], None]) -> None:
        self._database = database
        self._count = count
        self._gathered: dict[tuple[str, str], ResponseHandoff] = {}
        self._named: set[str] = set()

    async def confirm(self, answer: ResponseHandoff) -> bool:
        key = (answer.identity_key, answer.endpoint)
        if (
            answer.scope == "player" and key not in self._gathered
            and len(self._gathered) < MOST_TOGETHER
        ):
            if not self._gathered:
                self._full = asyncio.Event()
                self._group = asyncio.create_task(self._confirm_group())
            self._gathered[key] = answer
            if len(self._gathered) == MOST_TOGETHER:
                self._full.set()
            if answer.occurrence_key in await self._group:
                return True
        return await asyncio.to_thread(self._database.record_unchanged_response, answer)

    async def _confirm_group(self) -> set[str]:
        try:
            await asyncio.wait_for(self._full.wait(), GATHER_SECONDS)
        except TimeoutError:
            pass
        answers = list(self._gathered.values())
        self._gathered.clear()
        if len(answers) > 1:
            try:
                return await drain_to_thread(_confirm_together, self._database, answers)
            except Exception as error:  # noqa: BLE001 - fall back to individual checks.
                self._count("confirm_together_failed")
                name = type(error).__name__
                if name not in self._named:
                    self._named.add(name)
                    print(json.dumps({"event": "confirm_together", "status": "failed", "error": name}),
                          flush=True)
        return set()
