"""One record per Reset of how it went against the 05:30 board target.

The alert check calls ``refresh`` once a minute through the worker's database
role, passing the Reset of the board the website's public Daily leaderboard
page showed and when it read it. The record keeps what a healthy Reset must
show and what a green board build does not prove on its own (8 Oct 2026:
every member collected by 05:10, yet the first board published at 06:26 with
40% of its inputs Partial): how many members the sweep captured; when their
Reset readings were all collected and all processed; when the first frozen
board's inputs froze, when it was saved as published and when the website
first showed it; and that board's input states (Complete, Partial,
Inconsistent and the rest). Each value is set once, when first seen. A record
can wait days for the archive, but an unobserved stage can stay unknown
forever. Recheck unfinished records for the latest 14 Legend days, without
marking older ones complete. Rows are never deleted: one a day, under 1 KB each.
"""

from __future__ import annotations

import os
from datetime import datetime
from enum import StrEnum
from typing import Any

from psycopg.types.json import Jsonb


class Milestone(StrEnum):
    """A stage a Reset's record notes, by the column holding when it was
    first seen. MEMBERSHIP_CAPTURED: the sweep's members were saved.
    COLLECTION_FINISHED: every member's Reset reading was collected or gave
    up. PROOF_PROCESSED: every response those readings saved was processed.
    INPUTS_FROZEN: the first board's inputs froze. PUBLISHED: that board was
    saved as published. READABLE: the website first showed a board of it.

    They are independent facts, not one path: a board can publish while
    readings still wait for the archive. Each is set once and never cleared
    (``_refresh_one``); aging out of the recheck window is not a milestone.
    """

    MEMBERSHIP_CAPTURED = "membership_captured_at"
    COLLECTION_FINISHED = "collection_finished_at"
    PROOF_PROCESSED = "proof_processed_at"
    INPUTS_FROZEN = "inputs_frozen_at"
    PUBLISHED = "published_at"
    READABLE = "readable_at"


def reached(record: dict[str, Any]) -> frozenset[Milestone]:
    return frozenset(milestone for milestone in Milestone if record[milestone] is not None)


def settled(record: dict[str, Any]) -> bool:
    """Whether nothing the record still checks for can change."""
    return {Milestone.PROOF_PROCESSED, Milestone.READABLE} <= reached(record)


def refresh(
    connection: Any,
    *,
    readable_boundary: datetime | None,
    readable_at: datetime | None,
) -> dict[str, Any] | None:
    """Return the latest Reset, or None before any sweep. Anchor rechecks
    to the latest sweep, not the clock, so an outage cannot hide it. Setting
    CLASHLENS_RESET_ACCEPTANCE_RECHECK_ALL=true restores all rechecks.
    """
    with connection.transaction():
        connection.execute("SET LOCAL lock_timeout = '1s'")
        connection.execute("SET LOCAL statement_timeout = '20s'")
        sweeps = connection.execute(
            """
            SELECT sweep.id, sweep.boundary_at, cardinality(sweep.member_ids),
                   sweep.membership_captured_at
            FROM collector_reset_sweeps AS sweep
            CROSS JOIN (SELECT max(boundary_at) AS newest FROM collector_reset_sweeps) AS latest
            LEFT JOIN reset_acceptance_records AS record USING (boundary_at)
            WHERE record.boundary_at IS NULL
               OR sweep.boundary_at >= latest.newest - interval '24 hours'
               OR ((record.proof_processed_at IS NULL OR record.readable_at IS NULL)
                   AND (%s OR sweep.boundary_at > latest.newest - 14 * interval '24 hours'))
            ORDER BY sweep.boundary_at
            """,
            (os.environ.get("CLASHLENS_RESET_ACCEPTANCE_RECHECK_ALL") == "true",),
        ).fetchall()
        if not sweeps:
            return None
        for sweep_id, boundary_at, captured, captured_at in sweeps:
            connection.execute(
                """
                INSERT INTO reset_acceptance_records (
                    boundary_at, sweep_id, captured_count, membership_captured_at
                ) VALUES (%s, %s, %s, %s)
                ON CONFLICT (boundary_at) DO NOTHING
                """,
                (boundary_at, sweep_id, captured or 0, captured_at),
            )
            record = _refresh_one(
                connection,
                boundary_at,
                sweep_id,
                readable_at=readable_at if readable_boundary == boundary_at else None,
            )
        return record


def _refresh_one(
    connection: Any,
    boundary_at: datetime,
    sweep_id: int,
    *,
    readable_at: datetime | None,
) -> dict[str, Any]:
    record = _record(connection, boundary_at)
    changes: dict[str, Any] = {}
    collected, not_collected, total, finished_at = connection.execute(
        """
        SELECT count(*) FILTER (WHERE status = 'complete'),
               count(*) FILTER (WHERE status IN ('failed', 'cancelled')),
               count(*), max(COALESCE(completed_at, updated_at))
        FROM collector_work WHERE sweep_id = %s AND kind = 'reset_baseline'
        """,
        (sweep_id,),
    ).fetchone()
    for column, value in (
        ("collected_count", collected),
        ("not_collected_count", not_collected),
    ):
        if record[column] != value:
            changes[column] = value
    collection_done = total > 0 and collected + not_collected == total
    if collection_done:
        _first_seen(record, changes, Milestone.COLLECTION_FINISHED, finished_at)
    if (
        record[Milestone.PROOF_PROCESSED] is None
        and collection_done
        and not _reading_unprocessed(connection, boundary_at, sweep_id)
    ):
        pending, gone, processed_at = connection.execute(
            """
            SELECT count(*) FILTER (WHERE processing.jobs > 0 AND NOT processing.done),
                   count(*) FILTER (WHERE processing.jobs = 0
                                      AND COALESCE(observation.created_at >= %s, true)),
                   max(processing.completed_at)
            FROM collector_work AS work
            CROSS JOIN LATERAL unnest(
                ARRAY[work.profile_observation_id, work.battle_log_observation_id,
                      work.league_history_observation_id] || work.replaced_observation_ids
            ) AS reading (observation_id)
            LEFT JOIN collector_observations AS observation
              ON observation.id = reading.observation_id
            CROSS JOIN LATERAL (
                SELECT count(*) AS jobs,
                       COALESCE(bool_or(job.state = 'complete'), false) AS done,
                       min(job.completed_at) FILTER (WHERE job.state = 'complete')
                           AS completed_at
                FROM python_processing_jobs_worker AS job
                WHERE COALESCE(job.observation_id, job.replay_observation_id)
                      = reading.observation_id
            ) AS processing
            WHERE work.sweep_id = %s AND work.kind = 'reset_baseline'
              AND reading.observation_id IS NOT NULL
            """,
            (boundary_at, sweep_id),
        ).fetchone()
        if pending == 0 and gone == 0:
            _first_seen(record, changes, Milestone.PROOF_PROCESSED, processed_at)
    frozen_at, published_at, manifest_id = connection.execute(
        """
        SELECT manifest.frozen_at, snapshot.published_at, manifest.id
        FROM boundary_publication_generations AS generation
        JOIN boundary_publication_manifests AS manifest
          ON manifest.id = generation.snapshot_manifest_id
        LEFT JOIN leaderboard_snapshots AS snapshot
          ON snapshot.id = generation.snapshot_id
        WHERE generation.boundary_at = %s
        ORDER BY manifest.frozen_at, generation.generation
        LIMIT 1
        """,
        (boundary_at,),
    ).fetchone() or (None, None, None)
    _first_seen(record, changes, Milestone.INPUTS_FROZEN, frozen_at)
    _first_seen(record, changes, Milestone.PUBLISHED, published_at)
    _first_seen(record, changes, Milestone.READABLE, readable_at)
    if record["board_inputs"] is None and manifest_id is not None:
        changes["board_inputs"] = Jsonb(
            _counts(
                connection,
                """
                SELECT classification, count(*)
                FROM boundary_publication_manifest_rows WHERE manifest_id = %s
                GROUP BY classification
                """,
                (manifest_id,),
            )
        )
    if not changes:
        return record
    assignments = ", ".join(f"{column} = %s" for column in changes)
    connection.execute(
        f"""
        UPDATE reset_acceptance_records
        SET {assignments}, updated_at = clock_timestamp()
        WHERE boundary_at = %s
        """,
        (*changes.values(), boundary_at),
    )
    return _record(connection, boundary_at)


def _reading_unprocessed(connection: Any, boundary_at: datetime, sweep_id: int) -> bool:
    """Whether any reading still blocks PROOF_PROCESSED, stopping at the first.

    A Reset with a reading that failed for good stays blocked until it leaves
    the recheck window, so its thousands of others are not read every minute.
    The subqueries keep each step an index lookup, and only a reading without
    a job needs its observation.
    """
    return connection.execute(
        """
        SELECT EXISTS (
            SELECT FROM collector_work AS work
            CROSS JOIN LATERAL unnest(
                ARRAY[work.profile_observation_id, work.battle_log_observation_id,
                      work.league_history_observation_id] || work.replaced_observation_ids
            ) AS reading (observation_id)
            CROSS JOIN LATERAL (
                SELECT bool_or(job.state = 'complete') AS done
                FROM python_processing_jobs_worker AS job
                WHERE COALESCE(job.observation_id, job.replay_observation_id)
                      = reading.observation_id
            ) AS processing
            WHERE work.sweep_id = %s AND work.kind = 'reset_baseline'
              AND reading.observation_id IS NOT NULL
              AND NOT COALESCE(
                  processing.done,
                  (SELECT observation.created_at < %s
                   FROM collector_observations AS observation
                   WHERE observation.id = reading.observation_id),
                  false))
        """,
        (sweep_id, boundary_at),
    ).fetchone()[0]


def _first_seen(
    record: dict[str, Any], changes: dict[str, Any], milestone: Milestone, at: datetime | None
) -> None:
    if record[milestone] is None and at is not None:
        changes[milestone.value] = at


def _record(connection: Any, boundary_at: datetime) -> dict[str, Any]:
    cursor = connection.execute(
        """
        SELECT boundary_at, captured_count, membership_captured_at,
               collected_count, not_collected_count, collection_finished_at,
               proof_processed_at, inputs_frozen_at, published_at, readable_at,
               board_inputs
        FROM reset_acceptance_records WHERE boundary_at = %s
        """,
        (boundary_at,),
    )
    row = cursor.fetchone()
    return dict(zip([column.name for column in cursor.description], row, strict=True))


def _counts(connection: Any, query: str, parameters: tuple[Any, ...]) -> dict[str, int]:
    return {
        str(state): int(count)
        for state, count in connection.execute(query, parameters).fetchall()
    }
