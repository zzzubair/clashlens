"""Raw-response expiry using immutable location tombstones.

A raw response becomes due 86 days after its latest sighting; every new sighting
of the same body moves the deadline later. Upgraded records count from the later
of their retained latest sighting and first verification. A due response is first
marked 'retiring', which
blocks every new use, and its bytes are deleted only after a twelve-day hold,
longer than the promised seven-day recovery window plus a two-day restore
allowance. A restore to any promised point therefore still finds every byte its
catalogue calls usable.
Run only on the collector host with its exact shared spool and a separate
operator credential. Never configure an upload-age bucket lifecycle instead.
"""
from __future__ import annotations

import re
import sys
from enum import StrEnum
from typing import Any

RECOVERY_WINDOW_DAYS = 7
# Set when the window was ten days; kept when it became seven on 2026-10-22.
RECOVERY_HOLD = "12 days"

_UNFINISHED_UPLOAD = """
    (SELECT u.state <> 'complete' FROM collector_response_uploads AS u
        WHERE u.response_hash = c.response_hash) IS TRUE
"""
"""A hash has one upload row, so this is one lookup by key. As an EXISTS it let
PostgreSQL read every upload row to choose each batch."""
_UNFINISHED_JOB = """
    EXISTS (SELECT 1 FROM collector_observations AS o
        JOIN python_processing_jobs AS p
          ON o.id = COALESCE(p.observation_id, p.replay_observation_id)
        WHERE o.response_hash = c.response_hash
          AND o.archive_reference = c.archive_reference
          AND p.status NOT IN ('complete', 'cancelled'))
"""
# Unfinished uploads of the same bytes and unfinished processing or replay
# keep a response usable.
_ACTIVE = f"{_UNFINISHED_UPLOAD} OR {_UNFINISHED_JOB}"
_DUE = "c.availability = 'verified' AND c.retire_after <= statement_timestamp()"
_RELEASED = "c.availability = 'retiring' AND c.retiring_since <= statement_timestamp() - %s::interval"


def _text(value: Any) -> str:
    return value.decode() if isinstance(value, bytes) else value


class ArchiveCopy(StrEnum):
    """Where one archived raw response is (``archive_copy``); the catalogue
    names only ``verified``, ``retiring`` and ``expired``.

    - ``kept``: verified and not yet due; a new sighting of the same bytes
      moves its due time later.
    - ``protected``: verified and due, but an unfinished upload of the same
      bytes or unfinished processing or replay uses it (``_ACTIVE``); left
      as it is until that work finishes.
    - ``due``: verified, due and unused: the next run marks it retiring.
    - ``held``: retiring, inside ``RECOVERY_HOLD``. New use is refused
      (``clashlens_lock_archive_reference_work``) and its bytes are kept.
    - ``released``: retiring with the hold over: the next run deletes its
      bytes and marks it expired.
    - ``expired``: bytes deleted.

    Only ``retire_archive_objects``, the operator's command, moves it,
    marking before deleting. A failed or unknown delete stays ``released``
    and the next run retries it. The same bytes collected again after
    retirement began are archived at a new location with its own
    generation, never at the retiring one, so they start ``kept``.
    """

    KEPT = "kept"
    PROTECTED = "protected"
    DUE = "due"
    HELD = "held"
    RELEASED = "released"
    EXPIRED = "expired"


def archive_copy(connection: Any, reference: str) -> ArchiveCopy | None:
    """Where the response archived at ``reference`` is; None if unknown."""
    row = connection.execute(
        f"""
        SELECT CASE
            WHEN c.availability = 'expired' THEN 'expired'
            WHEN {_RELEASED} THEN 'released'
            WHEN c.availability = 'retiring' THEN 'held'
            WHEN NOT ({_DUE}) THEN 'kept'
            WHEN {_ACTIVE} THEN 'protected'
            ELSE 'due'
        END
        FROM archive_catalogue AS c WHERE c.archive_reference = %s
        """, (RECOVERY_HOLD, reference),
    ).fetchone()
    return None if row is None else ArchiveCopy(_text(row[0]))


def retire_archive_objects(
    connection: Any, spool: Any, client: Any, *, bucket: str,
    instance_id: str, max_objects: int = 100, apply: bool = False,
) -> dict[str, Any]:
    """Delete up to max_objects held responses, then mark up to max_objects due ones.

    Safe to re-run: marking commits before deletion, and a failed delete
    stays 'retiring' for the next run to retry.
    """
    if not instance_id or not bucket or not 1 <= max_objects <= 1000:
        raise ValueError("archive instance, bucket and a 1..1000 object batch are required")
    if not connection.autocommit:
        raise ValueError("archive retirement requires an autocommit operator connection")
    isolation = connection.execute("SHOW transaction_isolation").fetchone()[0]
    if isolation not in ("read committed", b"read committed"):
        raise ValueError("archive retirement requires READ COMMITTED isolation")
    report: dict[str, Any] = {
        "apply": apply, "recovery_hold": RECOVERY_HOLD,
        "deleted_objects": 0, "deleted_bytes": 0, "marked_objects": 0, "marked_bytes": 0,
        "protected_objects": 0, "failed_objects": 0,
    }
    def location(digest: Any, reference: Any) -> tuple[str, str]:
        digest, reference = _text(digest), _text(reference)
        prefix = f"s3://{bucket}/sha256/{digest[:2]}/{digest}"
        if not re.fullmatch(r"[0-9a-f]{64}", digest) or not re.fullmatch(
            re.escape(prefix) + r"(?:/generation/[0-9a-f]{32})?", reference
        ):
            raise ValueError("archive retirement location is outside the configured hash namespace")
        return digest, reference

    def failed(reference: str, error: Exception) -> None:
        # Exception text from storage or database clients can carry request
        # details; log only its type and the object's location.
        report["failed_objects"] += 1
        print(f"prune-archive: {type(error).__name__} for {reference}", file=sys.stderr)

    released = connection.execute(
        f"""
        SELECT c.response_hash, c.archive_reference, c.byte_size FROM archive_catalogue AS c
        WHERE c.archive_instance_id = %s AND {_RELEASED}
        ORDER BY c.retiring_since, c.archive_reference LIMIT %s
        """, (instance_id, RECOVERY_HOLD, max_objects),
    ).fetchall()
    for digest, reference, size in released:
        digest, reference = location(digest, reference)
        try:
            with spool.storage_lock():
                # Recheck: the location must still be this instance's held
                # tombstone. Collection never reuses a retiring location.
                current = connection.execute(
                    f"""
                    SELECT 1 FROM archive_catalogue AS c
                    WHERE c.response_hash = %s AND c.archive_reference = %s
                      AND c.archive_instance_id = %s AND {_RELEASED}
                    """, (digest, reference, instance_id, RECOVERY_HOLD),
                ).fetchone()
            if current is None:
                continue
            if apply:
                client.remove_object(bucket, reference.removeprefix(f"s3://{bucket}/"))
                connection.execute(
                    "UPDATE archive_catalogue SET availability = 'expired' WHERE archive_reference = %s AND availability = 'retiring'",
                    (reference,),
                )
            report["deleted_objects"] += 1
            report["deleted_bytes"] += size
        except Exception as error:  # noqa: BLE001 - one object never stops the batch
            failed(reference, error)

    due = connection.execute(
        f"""
        SELECT c.response_hash, c.archive_reference, c.byte_size FROM archive_catalogue AS c
        WHERE c.archive_instance_id = %s AND {_DUE}
          AND NOT ({_UNFINISHED_UPLOAD}) AND NOT {_UNFINISHED_JOB}
        ORDER BY c.retire_after, c.archive_reference LIMIT %s
        """, (instance_id, max_objects),
    ).fetchall()
    for digest, reference, size in due:
        digest, reference = location(digest, reference)
        try:
            with spool.storage_lock(), connection.transaction():
                connection.execute("SET LOCAL lock_timeout = '1s'")
                connection.execute("SET LOCAL statement_timeout = '30s'")
                # Fence new replay references and changes to existing jobs before
                # checking activity. The trigger rejects new work after retirement.
                connection.execute(
                    "SELECT clashlens_lock_archive_reference_work(%s)", (reference,),
                )
                current = connection.execute(
                    f"""
                    SELECT ({_ACTIVE}) FROM archive_catalogue AS c
                    WHERE c.response_hash = %s AND c.archive_reference = %s
                      AND c.archive_instance_id = %s AND {_DUE} FOR UPDATE
                    """, (digest, reference, instance_id),
                ).fetchone()
                if current is None:
                    continue
                if current[0]:
                    report["protected_objects"] += 1
                    continue
                if apply:
                    connection.execute(
                        """
                        UPDATE archive_catalogue
                        SET availability = 'retiring', retiring_since = clock_timestamp()
                        WHERE archive_reference = %s
                        """, (reference,),
                    )
            report["marked_objects"] += 1
            report["marked_bytes"] += size
        except Exception as error:  # noqa: BLE001 - one object never stops the batch
            failed(reference, error)
    return report
