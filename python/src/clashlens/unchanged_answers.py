"""Unchanged game answers, confirmed together.

Nearly every ordinary answer repeats the last one saved for that player and
endpoint. Confirming each in its own transaction cost about 11 trips to the
database, 126 times a second. The collector instead gathers those that
arrive within ``GATHER_SECONDS`` and confirms them in one transaction of at
most 7 statements, and the job each battle-log check may queue: in the hour
after a Reset at least 2 more a log, as alone. Each check still waits until
its own answer is committed, so nothing counts as saved before it is.

The batch confirms only the plain case and leaves out every other answer:
one whose saved row another transaction holds, whose fields changed, that is
older than the last one, that must be saved as its own evidence on a Monday
(``league_week``), that is its body's first sighting of a UTC day, or whose
player waits for a first battle log or is on the promotion list. An answer
left out, or in a batch that failed, is then confirmed alone, as one with no
company is (``CollectorDatabase.record_unchanged_response``), and saved from
the spool when that cannot confirm it either. The batch never waits for a
row lock it takes itself, so two batches, or a batch and a worker, cannot
wait on each other. It locks the players of successful profiles, last,
because confirming one also updates its player and any promotion list row
(migration 0078's trigger). It does not lock the saved observations: a prune of one
waits to clear the state row the batch holds.

A crash can lose the answers being gathered, as it could the ones being
confirmed one by one: each only repeated what was saved. A changed answer
never comes here; it reaches the spool first (``collector_commits``).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Collection
from datetime import UTC, datetime, timedelta
from typing import Any

from . import domain, league_week, profile_extras, queue_refresh
from .async_runtime import drain_to_thread
from .collector_db import ResponseHandoff
from .reconciliation import RECONCILIATION_RULE_VERSION

GATHER_SECONDS = 0.1
MOST_TOGETHER = 100

_ANSWERS = """unnest(
    %(keys)s::text[], %(tags)s::text[], %(endpoints)s::text[], %(players)s::bigint[],
    %(ats)s::timestamptz[], %(hashes)s::text[], %(fingerprints)s::text[],
    %(statuses)s::integer[]
) AS answer (occurrence_key, tag, endpoint, player_id, at, response_hash,
             fingerprint, status)"""
_CHECKED_LOG = "answer.endpoint = 'battle_log' AND answer.status BETWEEN 200 AND 299"

_LOCK_UNCHANGED = f"""
SELECT answer.occurrence_key, saved.response_completed_at,
       {_CHECKED_LOG} AND {queue_refresh.unread_profile(
           "answer.player_id", "answer.at", "state.last_success_at",
           "%(reset)s", "%(ended)s")}
FROM {_ANSWERS}
JOIN collector_response_state AS state
  ON state.scope = 'player' AND state.identity_key = answer.tag
 AND state.endpoint = answer.endpoint
JOIN collector_observations AS saved ON saved.id = state.last_observation_id
WHERE state.last_content_fingerprint IN (answer.fingerprint, answer.response_hash)
  AND state.last_seen_at <= answer.at
  AND EXISTS (SELECT FROM collector_response_uploads AS upload
      WHERE upload.response_hash = saved.response_hash
        AND upload.latest_sighting_at >= %(utc_day)s)
  AND (saved.archive_reference IS NULL OR EXISTS (
      SELECT FROM archive_catalogue AS copy
      WHERE copy.response_hash = saved.response_hash
        AND copy.archive_reference = saved.archive_reference
        AND copy.availability = 'verified'
        AND copy.retire_after >= (SELECT clashlens_season_retire_after(%(utc_day)s))))
  AND NOT ({_CHECKED_LOG} AND EXISTS (
      SELECT FROM players WHERE id = answer.player_id AND first_battle_pending))
FOR UPDATE OF state SKIP LOCKED
"""

_LOCK_PLAYERS = """
SELECT player.id FROM players AS player
WHERE player.id = ANY(%s) AND NOT EXISTS (
    SELECT FROM promotion_candidates AS candidate
    WHERE candidate.normalized_tag = player.normalized_tag)
FOR NO KEY UPDATE SKIP LOCKED
"""

_COUNT_ANSWERS = f"""
UPDATE collector_response_state AS state
SET request_count = state.request_count + 1,
    player_id = answer.player_id,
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


def confirm_together(database: Any, answers: list[ResponseHandoff]) -> set[str]:
    """Confirm the plain unchanged ones among ``answers``, each of another
    player or endpoint, in one transaction; returns their occurrence keys."""
    newest = max(answer.response_completed_at for answer in answers)
    utc_day = newest.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    reset = domain.ranked_day_for(newest).start
    both_days_began = max(utc_day, reset)
    asked = {
        answer.occurrence_key: answer
        for answer in answers
        if answer.response_completed_at >= both_days_began
    }
    with database.pool.connection(timeout=2.0) as connection, connection.transaction():
        connection.execute("SET LOCAL transaction_timeout = '2s'")
        plain: dict[str, ResponseHandoff] = {}
        checked: set[str] = set()
        for key, saved_at, unread_profile in connection.execute(
            _LOCK_UNCHANGED,
            {**_columns(asked.values()), "utc_day": utc_day, "reset": reset,
             "ended": reset - timedelta(days=1), "rule": RECONCILIATION_RULE_VERSION},
        ):
            new_week = league_week.new_week_answers_from(asked[key])
            if new_week is None or saved_at >= new_week:
                plain[key] = asked[key]
                if unread_profile or _may_prove_the_reset(asked[key], reset):
                    checked.add(key)
        for key, answer in asked.items():
            if key in checked:
                queue_refresh.queue_for_check(connection, answer)
        profiles = {
            answer.player_id: key for key, answer in plain.items()
            if answer.endpoint == "profile" and 200 <= answer.http_status < 300
        }
        if profiles:
            held = connection.execute(_LOCK_PLAYERS, (list(profiles),)).fetchall()
            for player_id in profiles.keys() - {row[0] for row in held}:
                del plain[profiles[player_id]]
        if not plain:
            return set()
        connection.execute(_COUNT_ANSWERS, _columns(plain.values()))
        detailed = [answer for answer in plain.values() if answer.profile_extras is not None]
        if detailed:
            profile_extras.store(connection, detailed)
    return set(plain)


def _may_prove_the_reset(answer: ResponseHandoff, reset: datetime) -> bool:
    return (
        answer.endpoint == "battle_log" and 200 <= answer.http_status < 300
        and answer.response_completed_at < reset + queue_refresh.RESET_PROOF_WINDOW
    )


def _columns(answers: Collection[ResponseHandoff]) -> dict[str, list[Any]]:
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


class UnchangedAnswers:
    """The unchanged answers being gathered, one per player and endpoint."""

    def __init__(self, database: Any, count: Callable[[str], None]) -> None:
        self._database = database
        self._count = count
        self._gathered: dict[tuple[str, str], tuple[ResponseHandoff, asyncio.Future[bool]]] = {}
        self._confirming: set[asyncio.Task[None]] = set()
        self._named: set[str] = set()

    async def confirm(self, answer: ResponseHandoff) -> bool:
        """Whether this unchanged answer was confirmed; False means it was
        not recorded and must be saved from the spool."""
        key = (answer.identity_key, answer.endpoint)
        if answer.scope == "player" and key not in self._gathered:
            loop = asyncio.get_running_loop()
            confirmed: asyncio.Future[bool] = loop.create_future()
            self._gathered[key] = (answer, confirmed)
            if len(self._gathered) == 1:
                loop.call_later(GATHER_SECONDS, self._confirm_gathered, self._gathered)
            elif len(self._gathered) >= MOST_TOGETHER:
                self._confirm_gathered(self._gathered)
            if await confirmed:
                return True
        return await asyncio.to_thread(self._database.record_unchanged_response, answer)

    def _confirm_gathered(self, gathered: dict[Any, Any]) -> None:
        already_confirmed_when_full = gathered is not self._gathered
        if already_confirmed_when_full:
            return
        self._gathered = {}
        task = asyncio.create_task(self._confirm_all(list(gathered.values())))
        self._confirming.add(task)
        task.add_done_callback(self._confirming.discard)

    async def _confirm_all(
        self, gathered: list[tuple[ResponseHandoff, asyncio.Future[bool]]]
    ) -> None:
        confirmed: set[str] = set()
        try:
            if len(gathered) > 1:
                answers = [answer for answer, _ in gathered]
                confirmed = await drain_to_thread(confirm_together, self._database, answers)
        except Exception as error:  # noqa: BLE001 - each is then confirmed alone.
            self._count("confirm_together_failed")
            self._name_once(type(error).__name__)
        finally:
            for answer, result in gathered:
                if not result.done():
                    result.set_result(answer.occurrence_key in confirmed)

    def _name_once(self, error: str) -> None:
        """One line for each kind of failure, however many batches it fails."""
        if error not in self._named:
            self._named.add(error)
            print(json.dumps({"event": "confirm_together", "status": "failed", "error": error}),
                  flush=True)
