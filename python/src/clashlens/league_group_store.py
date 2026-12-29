"""What the Legend II and III group reader reads next and how it saves it.

Its own path: it writes only the group tables, the upload row of each answer
and, for an answer seen before, that copy's expiry. Nothing here touches
players, Legend I profiles, the Reset, boards or the worker's queue.

Which groups are due (``due_groups``), in this order: groups of the current
week never read, so the finder learns a new group's members within seconds;
groups of the three weeks before it without a final table, read once after
their week ended (the game still answers for a finished group three weeks
on); then current groups not read for 30 minutes, oldest first.
A group is asked with the member after the one last asked, by tag, among the
members its first read listed, so over a week its reads carry every member's
own battle log; its first read asks with the member the finder found it by.

Saving answers takes two steps, bytes first, so no read is ever saved without
the bytes that prove it. A crash between them leaves kept bytes no read names.

``keep_answers`` keeps the bytes of every answer waiting. New bytes are saved
to the spool and given an upload row in one step, holding off spool cleanup
until the rows commit, so the uploader archives them like any response.
Bytes saved before add no file and no upload: they only move the saved
copy's expiry, as a repeated response does elsewhere. Bytes repeat when an
answer lists every member's numbers and its asker's battles as an earlier
one did, as when its askers have not played since. An answer that saves no
read (an error, one the reader cannot read, or one that does not list its
asker) keeps its bytes too, so a change in the game's answers can be worked
out from them.

``save_read`` then saves one answer's read: a light read row; each member's
numbers when they differ from that member's last saved ones (all of them on a
group's first read); the asking member's battles not saved before; and, on
a read after the week ended, the final table. ``link_archives`` later
points each read at its copy once the upload is verified. Saving the same
read again, as a database call retried after a lost reply does, adds nothing.

The Reset that ends a Season (``season_end_final``) keeps the reader quiet
until its Daily board can no longer change.
"""

from __future__ import annotations

from array import array
from collections.abc import Collection, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any

from .collector_db import SPOOL_FLUSH_THREADS, CollectorDatabase
from .league_group_api import GroupAnswer
from .promotion_candidates import CANDIDATE_TIER_IDS
from .promotion_recheck import START_DELAY, week_start
from .spool import Spool

READ_EVERY = timedelta(minutes=30)
WEEK = timedelta(days=7)
FINALS_WITHIN = timedelta(days=21)
LINK_BATCH = 1_000

_LAST_READ = """
    SELECT r.asked_tag FROM league_group_reads AS r WHERE r.group_id = g.id
    ORDER BY r.read_at DESC, r.id DESC LIMIT 1
"""
_NEVER_READ = """
    SELECT g.id, g.group_tag, g.week_start, g.found_tag, NULL::text, false
    FROM league_groups AS g
    WHERE g.week_start = %(week)s AND g.id <> ALL(%(skip)s::bigint[])
      AND NOT EXISTS (SELECT FROM league_group_reads AS r WHERE r.group_id = g.id)
    ORDER BY g.found_at, g.id LIMIT %(limit)s
"""
_FINALS_DUE = f"""
    SELECT g.id, g.group_tag, g.week_start, g.found_tag, last.asked_tag, true
    FROM league_groups AS g
    LEFT JOIN LATERAL ({_LAST_READ}) AS last ON true
    WHERE g.week_start >= %(week)s - %(finals_within)s AND g.week_start < %(week)s
      AND g.id <> ALL(%(skip)s::bigint[])
      AND NOT EXISTS (SELECT FROM league_group_finals AS f WHERE f.group_id = g.id)
    ORDER BY g.week_start, g.id LIMIT %(limit)s
"""
_READ_AGAIN = """
    SELECT g.id, g.group_tag, g.week_start, g.found_tag, last.asked_tag, false
    FROM league_groups AS g
    JOIN LATERAL (
        SELECT r.read_at, r.asked_tag FROM league_group_reads AS r WHERE r.group_id = g.id
        ORDER BY r.read_at DESC, r.id DESC LIMIT 1
    ) AS last ON true
    WHERE g.week_start = %(week)s AND last.read_at <= %(now)s - %(every)s
      AND g.id <> ALL(%(skip)s::bigint[])
    ORDER BY last.read_at, g.id LIMIT %(limit)s
"""
_DAY_WORK = """
    (sweep.boundary_at = %(reset)s
     OR (work.kind = 'league_history_refresh' AND work.coalescing_key LIKE %(refreshes)s))
"""
_SEASON_END_WORK = f"""
    SELECT EXISTS (
        SELECT FROM collector_work AS work
        LEFT JOIN collector_reset_sweeps AS sweep ON sweep.id = work.sweep_id
        WHERE work.status IN ('pending', 'waiting_retry') AND {_DAY_WORK}
    ) OR EXISTS (
        SELECT FROM python_processing_jobs AS job
        WHERE job.status IN ('pending', 'leased', 'waiting_retry', 'waiting_dependency')
          AND ((job.work_type = 'reconcile_ranked_day'
                AND job.input_json ->> 'ranked_day_start' = %(day_text)s)
               OR (job.work_type IN ('build_snapshot', 'build_analytics', 'build_army_analytics')
                   AND job.input_json ->> 'boundary_at' = %(reset_text)s)
               OR (job.work_type = 'process_observation' AND EXISTS (
                   SELECT FROM collector_work AS work
                   LEFT JOIN collector_reset_sweeps AS sweep ON sweep.id = work.sweep_id
                   WHERE job.observation_id IN (work.profile_observation_id,
                         work.battle_log_observation_id, work.league_history_observation_id)
                     AND {_DAY_WORK})))
    ) OR clashlens_season_end_corrections_open(%(reset)s)
"""
_FIRST_MEMBERS = """
    SELECT g.id, s.player_tag
    FROM unnest(%s::bigint[]) AS g(id)
    CROSS JOIN LATERAL (
        SELECT r.id FROM league_group_reads AS r WHERE r.group_id = g.id
        ORDER BY r.read_at, r.id LIMIT 1
    ) AS first
    JOIN league_group_standings AS s ON s.read_id = first.id
    ORDER BY g.id, s.player_tag
"""


@dataclass(frozen=True, slots=True)
class DueGroup:
    id: int
    tag: str
    week_start: datetime
    found_tag: str
    last_asked: str | None
    final: bool
    members: tuple[str, ...] = ()

    def asking_member(self, last_tried: str | None = None) -> str:
        """The member after the last one asked or tried, by tag, wrapping round."""
        after = last_tried or self.last_asked
        if not self.members or after is None:
            return self.found_tag
        return next((tag for tag in self.members if tag > after), self.members[0])


def due_groups(
    database: CollectorDatabase, now: datetime, limit: int, skip: list[int]
) -> list[DueGroup]:
    values: dict[str, Any] = {
        "week": week_start(now), "now": now, "every": READ_EVERY,
        "finals_within": FINALS_WITHIN,
    }
    rows: list[tuple[Any, ...]] = []
    with database.connection() as connection:
        for query in (_NEVER_READ, _FINALS_DUE, _READ_AGAIN):
            if len(rows) == limit:
                break
            taken = [*skip, *(row[0] for row in rows)]
            rows += connection.execute(
                query, {**values, "skip": taken, "limit": limit - len(rows)}
            ).fetchall()
        members: dict[int, list[str]] = {}
        for group_id, tag in connection.execute(_FIRST_MEMBERS, ([row[0] for row in rows],)):
            members.setdefault(group_id, []).append(tag)
    return [
        DueGroup(*row[:6], members=tuple(members.get(row[0], ()))) for row in rows
    ]


@dataclass(frozen=True, slots=True)
class GroupRead:
    group_id: int
    asked_tag: str
    response_completed_at: datetime
    body: bytes
    response_hash: str
    answer: GroupAnswer | None
    final: bool

    @property
    def byte_size(self) -> int:
        return len(self.body)

    @property
    def spool_key(self) -> str:
        return f"sha256/{self.response_hash[:2]}/{self.response_hash}"


def standings_seen(answer: GroupAnswer) -> array[int]:
    """Each member's numbers in this answer, reduced to one number apiece.

    The reader keeps these from each group's last saved answer (about 1 KB a
    group) to tell which members changed without reading the group's saved
    rows back, which by a week's end are tens of thousands a group."""
    return array("q", sorted(hash((member.tag, *member.standing)) for member in answer.members))


def keep_answers(
    database: CollectorDatabase, spool: Spool, reads: Sequence[GroupRead]
) -> list[str]:
    """Keep each answer's bytes; for each, ``unchanged`` when they were kept
    before, else ``changed``.

    New bytes wait while a spool cleanup deletes, and cleanups follow each
    other with a 0.1 s gap while files are left to delete: 12 to 23 s apart
    on 29 December 2026. So all new bytes go in one gap, side by side so
    their flushes share disk commits: one answer a gap was 3 groups a minute.
    Their threads never add to a cleanup's, which waits for them. Bytes kept
    before are checked one transaction each: a cleanup locks many upload rows
    at once, and several held here could deadlock with it."""
    outcomes = []
    new: dict[str, GroupRead] = {}
    with database.connection() as connection:
        with connection.transaction():
            known = {
                str(row[0]) for row in connection.execute(
                    "SELECT response_hash FROM collector_response_uploads"
                    " WHERE response_hash = ANY(%s)",
                    ([read.response_hash for read in reads],),
                )
            }
        for read in reads:
            kept = False
            if read.response_hash in known:
                with connection.transaction():
                    connection.execute("SET LOCAL transaction_timeout = '2s'")
                    kept = _keep_saved(connection, read)
            if not kept:
                new[read.response_hash] = read
            outcomes.append("unchanged" if kept else "changed")
        if new:
            with spool.publication():
                with ThreadPoolExecutor(SPOOL_FLUSH_THREADS) as threads:
                    list(threads.map(partial(_publish, spool), new.values()))
                with connection.transaction():
                    connection.execute("SET LOCAL transaction_timeout = '5s'")
                    for _hash, read in sorted(new.items()):
                        CollectorDatabase.save_upload(connection, read)
    return outcomes


def _publish(spool: Spool, read: GroupRead) -> None:
    with spool.reserve(read.byte_size) as reservation:
        spool.publish(read.body, read.response_hash, reservation)


def save_read(
    database: CollectorDatabase, read: GroupRead, seen: Collection[int] | None
) -> None:
    """Save the read of an answer whose bytes are kept. ``seen`` is
    ``standings_seen`` of the group's last saved answer, or None to read the
    members' last saved numbers from the database instead."""
    with database.connection() as connection, connection.transaction():
        connection.execute("SET LOCAL transaction_timeout = '2s'")
        _record(connection, read, seen)


def _record(connection: Any, read: GroupRead, seen: Collection[int] | None) -> None:
    assert read.answer is not None
    values = (read.group_id, read.response_completed_at, read.asked_tag, read.response_hash)
    if connection.execute(
        """
        SELECT FROM league_group_reads
        WHERE group_id = %s AND read_at = %s AND asked_tag = %s AND response_hash = %s
        """,
        values,
    ).fetchone() is not None:
        return
    read_id = connection.execute(
        """
        INSERT INTO league_group_reads (group_id, read_at, asked_tag, response_hash)
        VALUES (%s, %s, %s, %s) RETURNING id
        """,
        values,
    ).fetchone()[0]
    if seen is None:
        seen = standings_seen_saved(connection, read.group_id)
    seen = set(seen)
    changed = [m for m in read.answer.members if hash((m.tag, *m.standing)) not in seen]
    connection.execute(
        """
        INSERT INTO league_group_standings (read_id, trophies, place, attack_wins,
            attack_losses, defense_wins, defense_losses, tied, player_tag)
        SELECT %s, * FROM unnest(%s::integer[], %s::smallint[], %s::smallint[],
            %s::smallint[], %s::smallint[], %s::smallint[], %s::boolean[], %s::text[])
        """,
        (read_id, *_columns(changed, "trophies", "place", "attack_wins", "attack_losses",
                            "defense_wins", "defense_losses", "tied", "tag")),
    )
    battles = read.answer.battles
    connection.execute(
        """
        INSERT INTO league_group_battles (group_id, read_id, battle_at, stars,
            destruction, trophies, attack, player_tag, opponent_tag)
        SELECT %s, %s, b.at, b.stars, b.destruction, b.trophies, b.attack, %s, b.opponent
        FROM unnest(%s::timestamptz[], %s::smallint[], %s::smallint[], %s::smallint[],
                    %s::boolean[], %s::text[])
             AS b(at, stars, destruction, trophies, attack, opponent)
        ON CONFLICT DO NOTHING
        """,
        (read.group_id, read_id, read.asked_tag,
         *_columns(battles, "battle_at", "stars", "destruction", "trophies", "attack",
                   "opponent_tag")),
    )
    if read.final:
        connection.execute(
            """
            INSERT INTO league_group_finals (group_id, read_id, trophies, place,
                attack_wins, attack_losses, defense_wins, defense_losses, tied,
                player_tag, player_name, clan_tag, clan_name)
            SELECT %s, %s, * FROM unnest(%s::integer[], %s::smallint[], %s::smallint[],
                %s::smallint[], %s::smallint[], %s::smallint[], %s::boolean[], %s::text[],
                %s::text[], %s::text[], %s::text[])
            ON CONFLICT DO NOTHING
            """,
            (read.group_id, read_id,
             *_columns(read.answer.members, "trophies", "place", "attack_wins",
                       "attack_losses", "defense_wins", "defense_losses", "tied", "tag",
                       "name", "clan_tag", "clan_name")),
        )


def standings_seen_saved(connection: Any, group_id: int) -> set[int]:
    """``standings_seen`` from each member's last saved numbers."""
    return {
        hash((str(row[0]), *row[1:]))
        for row in connection.execute(
            """
            SELECT DISTINCT ON (s.player_tag) s.player_tag, s.trophies, s.place,
                   s.attack_wins, s.attack_losses, s.defense_wins, s.defense_losses, s.tied
            FROM league_group_reads AS r
            JOIN league_group_standings AS s ON s.read_id = r.id
            WHERE r.group_id = %s
            ORDER BY s.player_tag, r.read_at DESC, r.id DESC
            """,
            (group_id,),
        )
    }


def _columns(rows: Any, *names: str) -> list[list[Any]]:
    return [[getattr(row, name) for row in rows] for name in names]


def _keep_saved(connection: Any, read: GroupRead) -> bool:
    """Whether bytes saved before stay kept without saving them again: their
    upload is still to finish, or their archived copy stays. Like any
    repeated response, a new sighting moves that copy's deadline to 86 days
    after it; a deadline runs to the end of its sighting's day, so only the
    first repeat on a later day writes."""
    values = {"h": read.response_hash, "at": read.response_completed_at}
    connection.execute(
        """
        UPDATE collector_response_uploads SET latest_sighting_at = %(at)s
        WHERE response_hash = %(h)s
          AND clashlens_season_retire_after(latest_sighting_at)
              < clashlens_season_retire_after(%(at)s)
        """,
        values,
    )
    connection.execute(
        """
        UPDATE archive_catalogue AS copy SET retire_after = clashlens_season_retire_after(%(at)s)
        FROM collector_response_uploads AS upload
        WHERE upload.response_hash = %(h)s AND copy.response_hash = upload.response_hash
          AND copy.archive_reference = upload.archive_reference
          AND copy.availability = 'verified'
          AND copy.retire_after < clashlens_season_retire_after(%(at)s)
        """,
        values,
    )
    kept = connection.execute(
        """
        SELECT upload.state <> 'complete' OR EXISTS (
            SELECT FROM archive_catalogue AS copy
            WHERE copy.response_hash = upload.response_hash
              AND copy.archive_reference = upload.archive_reference
              AND copy.availability = 'verified'
              AND copy.retire_after >= clashlens_season_retire_after(%(at)s)
            FOR SHARE
        )
        FROM collector_response_uploads AS upload WHERE upload.response_hash = %(h)s
        """,
        values,
    ).fetchone()
    return kept is not None and bool(kept[0])


def link_archives(database: CollectorDatabase, limit: int = LINK_BATCH) -> int:
    """Point reads at their answer's archived copy once it is verified."""
    with database.connection() as connection, connection.transaction():
        return int(connection.execute(
            """
            WITH linkable AS (
                SELECT r.id, upload.archive_reference
                FROM league_group_reads AS r
                JOIN collector_response_uploads AS upload
                  ON upload.response_hash = r.response_hash AND upload.state = 'complete'
                JOIN archive_catalogue AS copy
                  ON copy.response_hash = upload.response_hash
                 AND copy.archive_reference = upload.archive_reference
                 AND copy.availability = 'verified'
                WHERE r.archive_reference IS NULL
                LIMIT %s
            )
            UPDATE league_group_reads AS r SET archive_reference = linkable.archive_reference
            FROM linkable WHERE r.id = linkable.id AND r.archive_reference IS NULL
            """,
            (limit,),
        ).rowcount)


def promotion_scan_due(database: CollectorDatabase, monday: datetime) -> bool:
    """Whether the Monday re-check still has a listed player to ask."""
    with database.connection() as connection:
        return bool(connection.execute(
            """
            SELECT EXISTS (SELECT FROM promotion_candidates
                           WHERE league_tier_id = ANY(%s) AND checked_at < %s)
            """,
            (sorted(CANDIDATE_TIER_IDS), monday + START_DELAY),
        ).fetchone()[0])


def season_end_final(database: CollectorDatabase, reset: datetime) -> bool:
    """Whether the Daily board of the Reset at ``reset``, which ends a Season,
    is published and can no longer change, or Legend I never collected that
    Reset, so no board will come from it: it has no Reset sweep while a later
    Reset has one. The collector begins only the current day's Reset, one
    Reset at a time, and saves its sweep with all its work in one
    transaction, so it can pick that Reset just before midnight and save it
    well after; until a later Reset's sweep is saved, a missing one may still
    be coming, as after a restart.

    A board publishes leaving out members still unfinished at its deadline
    (``board_deadline``) and is corrected when their day saves, and an
    official Season total from league history corrects a day too. So it is
    final only once none of that Reset's work is unfinished: its collection
    and settlement checks, its league history refreshes, the worker's
    processing of their answers, the worker's calculations of the Season's
    last day and builds of this board, and any correction to the board still
    waiting or underway (``clashlens_season_end_corrections_open``), since a
    correction waits for the next rebuild with no job open meanwhile."""
    with database.connection() as connection:
        swept, moved_on = connection.execute(
            """
            SELECT EXISTS (SELECT FROM collector_reset_sweeps WHERE boundary_at = %(reset)s),
                   EXISTS (SELECT FROM collector_reset_sweeps WHERE boundary_at > %(reset)s)
            """,
            {"reset": reset},
        ).fetchone()
        if not swept:
            return moved_on
        if not connection.execute(
            "SELECT EXISTS (SELECT FROM clashlens_game_ranking_board(%s))", (reset,)
        ).fetchone()[0]:
            return False
        return not connection.execute(
            _SEASON_END_WORK,
            {
                "reset": reset,
                "reset_text": f"{reset.astimezone(UTC):%Y-%m-%dT%H:%M:%SZ}",
                "day_text": f"{(reset - timedelta(days=1)).astimezone(UTC):%Y-%m-%dT%H:%M:%SZ}",
                "refreshes": f"league-history-refresh:{int(reset.timestamp())}:%",
            },
        ).fetchone()[0]

