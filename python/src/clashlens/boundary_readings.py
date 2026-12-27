"""A settled Reset reading on its Reset's first Daily board.

Owned by the board (``boundary``), which exposes it as
``boundary.reset_reading_settled``: the Reset reading job (``reset_baselines``)
judges the reading and hands the board only the fact that it settled.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from . import boundary, boundary_members
from .db import Database
from .db_rows import text_value
from .in_step import Ask, Steps, stepped, steps_of


@stepped
def reset_reading_settled(
    database: Database,
    connection: Any,
    *,
    boundary_at: datetime,
    reset_sweep_id: int,
    player_id: int,
    state: str,
) -> Steps:
    """Record one terminal reset result and reevaluate both artifacts.

    Under the full lock a result can freeze the board, so each is recorded
    whole before the next; under the shared one they only wait together."""
    boundary_at = boundary_at.astimezone(UTC)
    shared = yield from steps_of(boundary.lock_boundary_members, connection, boundary_at)
    details = (database, connection, boundary_at, reset_sweep_id, player_id, state, shared)
    if shared:
        yield from steps_of(_record, *details)
    else:
        _record(*details)


@stepped
def _record(
    database: Database, connection: Any, boundary_at: datetime, reset_sweep_id: int,
    player_id: int, state: str, shared: bool,
) -> Steps:
    if (yield from steps_of(
            boundary_members.swept_among, connection, boundary_at, [player_id])) != (reset_sweep_id, [player_id]):
        return
    [generations] = yield [Ask(
        """
        SELECT id, snapshot_state, army_state, correction_state,
               snapshot_manifest_id, army_manifest_id
        FROM boundary_publication_generations
        WHERE boundary_at = %s AND generation = 1
        """
        + ("" if shared else " FOR UPDATE"),
        "timestamptz", (boundary_at,),
    )]
    generation = generations[0] if generations else None
    if shared:
        boundary.require_open_generation(generation and generation[1:], boundary_at)
    if generation is None:
        generation_id, _generation = boundary_members.create_generation(
            database,
            connection,
            boundary_at=boundary_at,
            sweep_id=reset_sweep_id,
            generation=1,
            supersedes_id=None,
        )
        generation = (generation_id, "pending", "pending", "none", None, None)
    if generation[4] is not None or generation[5] is not None or (
        text_value(generation[1]) == "superseded"
        and text_value(generation[2]) == "superseded"
    ):
        return

    if state == "failed":
        snapshot_status = army_status = "unavailable"
    else:
        [ranked_state] = yield [Ask(
            """
            SELECT ranked_day_version_id
            FROM boundary_publication_generation_members
            WHERE generation_id = %s AND player_id = %s
            FOR UPDATE
            """,
            "bigint, bigint", (int(generation[0]), player_id),
        )]
        ranked_version_id = (
            int(ranked_state[0][0]) if ranked_state and ranked_state[0][0] is not None else None
        )
        snapshot_status = army_status = "pending"
        if ranked_version_id is not None:
            snapshot_status = yield from steps_of(
                boundary_members.snapshot_status, connection, player_id=player_id, ranked_day_version_id=ranked_version_id,
                boundary_at=boundary_at,
            )
            army_status = yield from steps_of(
                boundary_members.army_status, database, connection, player_id=player_id,
                ranked_day_version_id=ranked_version_id, snapshot_status=snapshot_status,
            )
    yield from steps_of(
        boundary_members.write_member_result, connection, int(generation[0]), player_id, snapshot_status, army_status,
        status="unavailable" if snapshot_status == "unavailable" else None,
    )
    if not shared:
        boundary._try_enqueue_boundary_artifacts(database,
            connection, boundary_at=boundary_at, generation_id=int(generation[0])
        )
