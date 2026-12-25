"""Bounded compaction of completed collection bookkeeping.

Operators run it by hand; a timer runs only the finished-job part (``jobs_only``).

This does not delete raw objects, battles, profiles, publications, or corrections.
The database's restrictive domain foreign keys are a final safety barrier.
"""

from __future__ import annotations

from typing import Any

from .domain import SEASON_ANCHOR_RULE_VERSION

# Keep source transitions and both ends of unchanged log runs. Removing an
# interior repeat cannot change the overlap/quality result of the log chain.
_ELIGIBLE = """
SELECT work.id FROM collector_work AS work
WHERE work.status = 'complete'
  AND work.kind IN (
      'initial_collection', 'live_refresh', 'global_player_rankings',
      'discovery_profile'
  )
  AND work.updated_at < clock_timestamp() - make_interval(hours => %s)
  AND (work.kind <> 'discovery_profile'
       OR work.due_at < clashlens_eligibility_week(clock_timestamp()))
  AND (%s::bigint[] IS NULL OR work.id = ANY(%s::bigint[]))
  AND NOT EXISTS (
      SELECT 1 FROM collector_observations AS o
      WHERE o.id IN (work.profile_observation_id, work.battle_log_observation_id,
                     work.league_history_observation_id)
        AND (
          NOT EXISTS (
              SELECT 1 FROM observation_processing_outcomes AS outcome
              WHERE outcome.observation_id = o.id AND outcome.outcome = 'processed'
          )
          OR EXISTS (
              SELECT 1 FROM python_processing_jobs AS p
              WHERE (p.observation_id = o.id OR p.replay_observation_id = o.id)
                AND (p.status <> 'complete' OR
                     p.updated_at >= clock_timestamp() - make_interval(hours => %s))
          )
          OR EXISTS (SELECT 1 FROM player_profile_versions WHERE observation_id = o.id)
          OR EXISTS (SELECT 1 FROM battle_evidence WHERE observation_id = o.id)
          OR EXISTS (SELECT 1 FROM player_league_history_entries WHERE observation_id = o.id)
          OR EXISTS (
              SELECT 1 FROM leaderboard_snapshot_entries
              WHERE trophy_observation_id = o.id OR profile_observation_id = o.id
          )
          OR EXISTS (
              SELECT 1 FROM reset_baseline_evidence
              WHERE profile_observation_id = o.id OR battle_log_observation_id = o.id
          )
          OR EXISTS (
              SELECT 1 FROM player_profile_effects AS effect
              WHERE effect.observation_id = o.id AND NOT EXISTS (
                  SELECT 1 FROM player_profile_effects AS newer
                  WHERE newer.profile_version_id = effect.profile_version_id
                    AND (newer.observed_at, newer.id) > (effect.observed_at, effect.id)
              )
          )
          OR EXISTS (
              SELECT 1 FROM official_top200_versions AS version
              WHERE version.observation_id = o.id AND (
                  EXISTS (SELECT 1 FROM leaderboard_snapshot_entries
                          WHERE official_rank_version_id = version.id)
                  OR NOT EXISTS (
                      SELECT 1 FROM official_top200_versions AS newer
                      WHERE newer.parser_version = version.parser_version
                        AND (newer.observed_at, newer.id) > (version.observed_at, version.id)
                  )
              )
          )
          OR EXISTS (
              SELECT 1 FROM battle_log_observations AS log
              WHERE log.observation_id = o.id AND (
                  log.parsed_payload_id IS NULL OR log.has_row_gap
                  OR log.parsed_payload_id IS DISTINCT FROM (
                      SELECT previous.parsed_payload_id FROM battle_log_observations AS previous
                      WHERE previous.player_id = log.player_id
                        AND previous.parser_version = log.parser_version
                        AND (previous.observed_at, previous.id) < (log.observed_at, log.id)
                      ORDER BY previous.observed_at DESC, previous.id DESC LIMIT 1
                  )
                  OR log.parsed_payload_id IS DISTINCT FROM (
                      SELECT following.parsed_payload_id FROM battle_log_observations AS following
                      WHERE following.player_id = log.player_id
                        AND following.parser_version = log.parser_version
                        AND (following.observed_at, following.id) > (log.observed_at, log.id)
                      ORDER BY following.observed_at, following.id LIMIT 1
                  )
              )
          )
        )
  )
ORDER BY work.updated_at, work.id
LIMIT %s
FOR UPDATE OF work SKIP LOCKED
"""


_DISCOVERY_CANDIDATE = """
SELECT target.id FROM {table} AS target
JOIN collector_observations AS o ON o.id = target.{obs_column}
WHERE o.response_completed_at < (
      SELECT current_start FROM legend_season_anchors
      WHERE state = 'confirmed' AND anchor_rule_version = %s
  )
  AND ({extra})
  AND EXISTS (
      SELECT 1 FROM observation_processing_outcomes AS outcome
      WHERE outcome.observation_id = o.id AND outcome.outcome = 'processed'
  )
  AND NOT EXISTS (
      SELECT 1 FROM python_processing_jobs AS p
      WHERE (p.observation_id = o.id OR p.replay_observation_id = o.id)
        AND (p.status <> 'complete' OR
             p.updated_at >= clock_timestamp() - make_interval(hours => %s))
  )
  AND NOT EXISTS (
      SELECT 1 FROM python_replay_requests AS request
      WHERE request.observation_id = o.id
        AND request.status IN ('requested', 'enqueued')
  )
  AND NOT EXISTS (
      SELECT 1 FROM reset_baseline_evidence AS baseline
      WHERE baseline.profile_observation_id = o.id
         OR baseline.battle_log_observation_id = o.id
  )
  AND NOT EXISTS (
      SELECT 1 FROM collector_work AS work
      WHERE o.id IN (work.profile_observation_id, work.battle_log_observation_id,
                     work.league_history_observation_id)
        AND (
            work.status IN ('pending', 'leased', 'waiting_retry')
            OR work.updated_at >= clock_timestamp() - make_interval(hours => %s)
        )
  )
  AND (%s::bigint[] IS NULL OR target.id = ANY(%s::bigint[]))
ORDER BY target.id
LIMIT %s
FOR UPDATE OF target SKIP LOCKED
"""

_DISCOVERY_TABLES = (
    # Discovery rows are write-once provenance: scheduling consumes the
    # in-transaction discovery list, so old rows are redundant once their
    # observation is processed and pre-season. Source-less events (submitted
    # tags, account links) have no owning observation and are preserved.
    ("known_player_discoveries", "observation_id", "TRUE"),
    (
        "player_discovery_events",
        "source_observation_id",
        "target.source_observation_id IS NOT NULL",
    ),
)


def _require_read_committed(connection: Any) -> None:
    isolation = connection.execute("SHOW transaction_isolation").fetchone()[0]
    if isinstance(isolation, bytes):
        isolation = isolation.decode()
    if isolation != "read committed":
        raise ValueError("history cleanup requires READ COMMITTED isolation")


def _prune_discovery_children(
    connection: Any, hours: int, limit: int, apply: bool
) -> dict[str, int]:
    counts: dict[str, int] = {}
    for table, obs_column, extra in _DISCOVERY_TABLES:
        query = _DISCOVERY_CANDIDATE.format(
            table=table, obs_column=obs_column, extra=extra
        )
        with connection.transaction():
            _require_read_committed(connection)
            connection.execute("SET LOCAL lock_timeout = '1s'")
            connection.execute("SET LOCAL statement_timeout = '30s'")
            candidates = [
                row[0]
                for row in connection.execute(
                    query,
                    (
                        SEASON_ANCHOR_RULE_VERSION,
                        hours,
                        hours,
                        None,
                        None,
                        limit,
                    ),
                ).fetchall()
            ]
            if candidates:
                # Fence the owning observations and their processing jobs,
                # then recheck: concurrent replay/processing either protects
                # its inputs or safely re-creates a deleted provenance row.
                observations = [
                    row[0]
                    for row in connection.execute(
                        f"""SELECT o.id FROM {table} AS target
                        JOIN collector_observations AS o ON o.id = target.{obs_column}
                        WHERE target.id = ANY(%s::bigint[])
                        ORDER BY o.id FOR UPDATE OF o""",
                        (candidates,),
                    ).fetchall()
                ]
                if observations:
                    connection.execute(
                        """SELECT p.id FROM python_processing_jobs AS p
                        WHERE p.observation_id = ANY(%s::bigint[])
                           OR p.replay_observation_id = ANY(%s::bigint[])
                        ORDER BY p.id FOR UPDATE OF p""",
                        (observations, observations),
                    ).fetchall()
                candidates = [
                    row[0]
                    for row in connection.execute(
                        query,
                        (
                            SEASON_ANCHOR_RULE_VERSION,
                            hours,
                            hours,
                            candidates,
                            candidates,
                            limit,
                        ),
                    ).fetchall()
                ]
            deleted = 0
            if apply and candidates:
                deleted = connection.execute(
                    f"DELETE FROM {table} WHERE id = ANY(%s::bigint[])",
                    (candidates,),
                ).rowcount
            counts[f"eligible_{table}"] = len(candidates)
            counts[f"deleted_{table}"] = deleted
    return counts


def prune_completed_history(
    connection: Any,
    *,
    retention_hours: int = 48,
    max_jobs: int = 1000,
    apply: bool = False,
    max_discoveries: int = 1000,
    jobs_only: bool = False,
) -> dict[str, int | bool]:
    if not 48 <= retention_hours <= 24 * 28:
        raise ValueError("retention_hours must be between 48 and 672")
    if not 1 <= max_jobs <= 1000:
        raise ValueError("max_jobs must be between 1 and 1000")
    if not 1 <= max_discoveries <= 1000:
        raise ValueError("max_discoveries must be between 1 and 1000")
    if jobs_only:
        # The scheduled cleanup: finished processing jobs only, under a role
        # that can do nothing else.
        return {
            **_prune_finished_jobs(connection, retention_hours, max_jobs, apply),
            "apply": apply,
            "retention_hours": retention_hours,
        }
    discoveries = _prune_discovery_children(
        connection, retention_hours, max_discoveries, apply
    )
    with connection.transaction():
        connection.execute("SET LOCAL lock_timeout = '1s'")
        connection.execute("SET LOCAL statement_timeout = '30s'")
        locked_observations: list[tuple[int, int]] = []
        observation_ids: list[int] = []
        candidates = [
            row[0]
            for row in connection.execute(
                _ELIGIBLE,
                (retention_hours, None, None, retention_hours, max_jobs),
            ).fetchall()
        ]
        if candidates:
            # Block new replay references, then fence existing processing jobs.
            # Recheck eligibility in a fresh READ COMMITTED statement after locks.
            locked_observations = [
                (int(row[0]), int(row[1]))
                for row in connection.execute(
                    """
                SELECT work.id, observation.id
                FROM collector_observations AS observation
                JOIN collector_work AS work
                  ON observation.id IN (
                      work.profile_observation_id, work.battle_log_observation_id,
                      work.league_history_observation_id
                )
                WHERE work.id = ANY(%s::bigint[])
                ORDER BY observation.id, work.id
                FOR UPDATE OF observation
                """,
                    (candidates,),
                ).fetchall()
            ]
            connection.execute(
                """
                SELECT p.id FROM python_processing_jobs AS p
                JOIN collector_observations AS o
                  ON o.id = COALESCE(p.observation_id, p.replay_observation_id)
                JOIN collector_work AS work
                  ON o.id IN (
                      work.profile_observation_id, work.battle_log_observation_id,
                      work.league_history_observation_id
                  )
                WHERE work.id = ANY(%s::bigint[])
                ORDER BY p.id FOR UPDATE OF p
                """,
                (candidates,),
            ).fetchall()
            candidates = [
                row[0]
                for row in connection.execute(
                    _ELIGIBLE,
                    (retention_hours, candidates, candidates, retention_hours, max_jobs),
                ).fetchall()
            ]
            retained_candidates = set(candidates)
            observation_ids = [
                observation_id
                for work_id, observation_id in locked_observations
                if work_id in retained_candidates
            ]
        deleted = 0
        if apply and candidates:
            if observation_ids:
                connection.execute(
                    "DELETE FROM collector_observations WHERE id = ANY(%s::bigint[])",
                    (observation_ids,),
                )
            deleted = connection.execute(
                "DELETE FROM collector_work WHERE id = ANY(%s::bigint[])",
                (candidates,),
            ).rowcount
    garbage = _prune_unused_content(connection, retention_hours, max_jobs, apply)
    return {
        **garbage,
        **discoveries,
        "apply": apply,
        "retention_hours": retention_hours,
        "max_discoveries": max_discoveries,
        # Keep the operator report keys stable while the stored admission
        # identity moves from collector jobs to compact work rows.
        "eligible_collection_jobs": len(candidates),
        "deleted_collection_jobs": deleted,
    }


def _prune_finished_jobs(connection: Any, hours: int, limit: int, apply: bool) -> dict[str, int]:
    # Migration 0053's function owns which jobs are finished and old enough.
    with connection.transaction():
        connection.execute("SET LOCAL lock_timeout = '1s'")
        connection.execute("SET LOCAL statement_timeout = '30s'")
        eligible, deleted = connection.execute(
            "SELECT eligible, deleted FROM clashlens_prune_finished_jobs(%s, %s, %s)",
            (hours, limit, apply),
        ).fetchone()
    return {
        "eligible_python_processing_jobs": eligible,
        "deleted_python_processing_jobs": deleted,
    }


def _prune_unused_content(connection: Any, hours: int, limit: int, apply: bool) -> dict[str, int]:
    # Only these operational tables are eligible; account/export jobs and domain
    # histories are deliberately outside this cleanup surface.
    counts = _prune_finished_jobs(connection, hours, limit, apply)
    predicates = {
        "official_top200_entries": """
            target.version_id IS NULL AND target.parsed_payload_id IS NOT NULL
            AND EXISTS (SELECT 1 FROM parsed_source_payloads AS payload
                        WHERE payload.id = target.parsed_payload_id
                          AND payload.created_at < clock_timestamp() - make_interval(hours => %s)
                          AND NOT EXISTS (SELECT 1 FROM collector_observations AS o
                              WHERE o.response_hash = payload.response_hash))
            AND NOT EXISTS (SELECT 1 FROM official_top200_attempt_entries WHERE source_row_id = target.id)
            AND NOT EXISTS (SELECT 1 FROM official_top200_version_entries WHERE source_row_id = target.id)
        """,
        "parsed_source_payloads": """
            target.created_at < clock_timestamp() - make_interval(hours => %s)
            AND NOT EXISTS (SELECT 1 FROM collector_observations WHERE response_hash = target.response_hash)
            AND NOT EXISTS (SELECT 1 FROM observation_processing_outcomes WHERE parsed_payload_id = target.id)
            AND NOT EXISTS (SELECT 1 FROM player_profile_versions WHERE parsed_payload_id = target.id)
            AND NOT EXISTS (SELECT 1 FROM player_profile_effects WHERE parsed_payload_id = target.id)
            AND NOT EXISTS (SELECT 1 FROM battle_log_observations WHERE parsed_payload_id = target.id)
            AND NOT EXISTS (SELECT 1 FROM battle_source_rows WHERE parsed_payload_id = target.id)
            AND NOT EXISTS (SELECT 1 FROM battle_payload_row_lists WHERE base_payload_id = target.id)
            AND NOT EXISTS (SELECT 1 FROM official_top200_entries WHERE parsed_payload_id = target.id)
            AND NOT EXISTS (SELECT 1 FROM player_league_history_entries WHERE parsed_payload_id = target.id)
        """,
        "source_response_parses": """
            target.created_at < clock_timestamp() - make_interval(hours => %s)
            AND NOT EXISTS (SELECT 1 FROM processed_observation_versions WHERE parse_id = target.id)
            AND NOT EXISTS (SELECT 1 FROM collector_observations WHERE response_hash = target.response_hash)
        """,
    }
    for table, predicate in predicates.items():
        with connection.transaction():
            connection.execute("SET LOCAL lock_timeout = '1s'")
            connection.execute("SET LOCAL statement_timeout = '30s'")
            rows = connection.execute(
                f"SELECT target.id FROM {table} AS target WHERE {predicate} "
                "ORDER BY target.id LIMIT %s FOR UPDATE OF target SKIP LOCKED",
                (hours, limit),
            ).fetchall()
            counts[f"eligible_{table}"] = len(rows)
            counts[f"deleted_{table}"] = 0
            if apply and rows:
                counts[f"deleted_{table}"] = connection.execute(
                    f"DELETE FROM {table} WHERE id = ANY(%s::bigint[])",
                    ([row[0] for row in rows],),
                ).rowcount
    return counts
