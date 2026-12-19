"""Find each week's Legend II and III groups and set Monday's group answers.

A group is read by its tag, which only its members' profiles name, each for
its player's group of the week (``currentLeagueGroupTag``, with the week's
Monday Reset in Unix seconds as ``currentLeagueSeasonId``). Asked with a
player outside the group, the game still lists its standings but no
battles, so the group reader asks with members. Any group
a downloaded profile names is saved once (``promotion_recheck.save_groups``):
the promotion scan's own profiles, every profile the collector downloads for
its own work (``note_profile``, saved by the finder's next step), then the
finder's, which it reads on the group key (``collector.group_keys``, shared
with the group reader inside its rate). The reader then reads the group,
which names all its members, so the finder skips every member of a group
already found: each group costs about one profile read instead of 100.

Order of candidates: last week's group members first (their final tables),
then the promotion list, Legend II before Legend III. A candidate is skipped
for the week once any read of the week, the promotion scan's included, shows
it in a found group, in Legend I, below Legend III or not found, or a read
after sign-ups shows it in no group yet. Two tries skip it too. The
week's finding stops when no candidate is left or after ``READ_CAP`` reads.
Each finding read is saved as a try before it is sent
(``league_group_finding_attempts``), so a restart keeps the week's count and
each player's tries, including reads that failed or whose answer could not be
saved; a crash between saving and sending loses that try. A request no key
started (the key's quiet hours or outage pause, a key the game refused, no
start in time) gives its try back and pauses the finding. Both writes name
the try, so one the database runs twice after a lost reply counts it once.

Players join a week's group only once its battles open at 17:00 UTC on
Monday; until then a Legend II or III profile names no group of that week
(week 0, seen on a real Legend II profile). Finding starts at 18:00 UTC.
Each group found waits up to ``GROUP_READ_WAIT`` for the reader's first read
before the next batch, since only that read names the members to skip.

On Monday, once the reader has saved last week's final tables, each member's
league from this Reset by their place is saved beside the promotion scan's
answer: Legend II's places 1-3 to Legend I and 86-100 to Legend III, Legend
III's places 1-5 to Legend II and 86-100 below it. These are the game's
places for a full group of 100, the only size seen; how it moves players of
a smaller group is not known, and a member at their Town Hall's floor in a
bottom place stays, which the tables cannot show. Every player the tables
promote into Legend I gets a profile read (the proof); every finding read is
a proof too. A proof whose read failed, or whose hand-over another job's lock
refused, is asked again after the next pause with nothing else to do, all
week, as the scan does.
These answers change nothing for tracking while the scan decides; with
``promotion_recheck.groups_decide`` the finder's answers go through the
scan's own hand-over and list steps instead.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections import Counter
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from . import promotion_recheck
from .collector_db import CollectorDatabase
from .collector_http import FetchedResponse, ProviderFailure
from .promotion_recheck import LEGEND_II_TIER_ID, Reading, week_start

if TYPE_CHECKING:
    from .collector import Collector

FINDING_FROM = timedelta(hours=13)
READ_CAP = 75_000
BATCH_SIZE = 50
IN_FLIGHT = 2
TRIES = 2
GROUP_READ_WAIT = timedelta(minutes=2)
POLL_SECONDS = 5.0
IDLE_SECONDS = 60.0
COMPARED_GROUPS_PER_PASS = 200
# Groups kept between two finder steps; past this many, as while the finder
# waits out quiet hours, the rest are left to finding reads.
NOTED_GROUPS = 500
# A group tag longer than Legend I's "#0", so a Legend I profile, nearly every
# profile the collector downloads, is passed over without being parsed.
_NAMES_A_GROUP = re.compile(rb'"currentLeagueGroupTag"\s*:\s*"#[0-9A-Z]{2,}"')
# Leagues with no Legend II or III group all week. A Legend II or III answer
# read before finding starts, such as a proof or the scan's, leaves the
# player findable.
_NO_GROUP_THIS_WEEK = ("legend_i", "below_legend_iii", "not_found")


def note_profile(collector: Collector, tag: str, response: FetchedResponse) -> None:
    """Keep the Legend II or III group a profile the collector downloaded for
    its own work names, with its player's answer, for the finder's next step
    to save if it is of that step's week. Only a readable answer of the
    player asked about is kept, one per group and week, so a stale or
    unreadable profile never takes the place of a later member's."""
    noted = collector.noted_groups
    if (
        collector.group_keys is None
        or len(noted) >= NOTED_GROUPS
        or not _NAMES_A_GROUP.search(response.body)
    ):
        return
    reading = promotion_recheck.interpret(tag, response, "collector-profile")
    if reading is not None and reading.group is not None:
        noted.setdefault(reading.group, reading)


def save_noted(
    database: CollectorDatabase, week: datetime, readings: list[Reading], at: datetime
) -> int:
    """Save each group of ``week`` the noted profiles name; returns the new ones."""
    with database.connection() as connection, connection.transaction():
        return promotion_recheck.save_groups(connection, week, readings, at)


def compare_finals(database: CollectorDatabase, monday: datetime, compared: list[int]) -> list[int]:
    """Save, for Monday ``monday``, each member's league by their place in a
    final table of last week not yet in ``compared``; returns those groups.

    A player's existing finals answer is kept, so a restart redoes nothing.
    """
    with database.connection() as connection, connection.transaction():
        return [
            group_id
            for (group_id,) in connection.execute(
                """
                WITH finished AS (
                    SELECT grp.id, grp.league_tier_id FROM league_groups AS grp
                    WHERE grp.week_start = %(last_week)s AND NOT grp.id = ANY(%(compared)s::bigint[])
                      AND EXISTS (SELECT 1 FROM league_group_finals AS final
                                  WHERE final.group_id = grp.id)
                    ORDER BY grp.id
                    LIMIT %(limit)s
                ), final AS (
                    SELECT final.group_id, final.player_tag, final.place, final_read.read_at,
                           finished.league_tier_id
                    FROM finished
                    JOIN league_group_finals AS final ON final.group_id = finished.id
                    JOIN league_group_reads AS final_read ON final_read.id = final.read_id
                ), saved AS (
                    INSERT INTO league_group_promotion_checks AS checks (
                        monday_at, player_tag, finals_group_id, finals_at, finals_league
                    )
                    SELECT DISTINCT ON (player_tag) %(monday)s, player_tag, group_id, read_at,
                           CASE
                               WHEN league_tier_id = %(legend_ii)s AND place <= 3 THEN 'legend_i'
                               WHEN league_tier_id = %(legend_ii)s AND place > 85 THEN 'legend_iii'
                               WHEN league_tier_id = %(legend_ii)s THEN 'legend_ii'
                               WHEN place <= 5 THEN 'legend_ii'
                               WHEN place > 85 THEN 'below_legend_iii'
                               ELSE 'legend_iii'
                           END
                    FROM final
                    ORDER BY player_tag, group_id
                    ON CONFLICT (monday_at, player_tag) DO UPDATE
                    SET finals_group_id = EXCLUDED.finals_group_id,
                        finals_at = EXCLUDED.finals_at,
                        finals_league = EXCLUDED.finals_league
                    WHERE checks.finals_league IS NULL
                )
                SELECT id FROM finished
                """,
                {
                    "last_week": monday - timedelta(days=7),
                    "monday": monday,
                    "compared": compared,
                    "limit": COMPARED_GROUPS_PER_PASS,
                    "legend_ii": LEGEND_II_TIER_ID,
                },
            )
        ]


def proof_due(database: CollectorDatabase, monday: datetime, skip: list[str]) -> list[str]:
    """Players the final tables promote into Legend I at ``monday`` with no
    profile answer yet, outside ``skip``."""
    with database.connection() as connection:
        return [
            str(tag)
            for (tag,) in connection.execute(
                """
                SELECT player_tag FROM league_group_promotion_checks
                WHERE monday_at = %s AND finals_league = 'legend_i' AND proof_league IS NULL
                  AND NOT player_tag = ANY(%s::text[])
                ORDER BY player_tag
                LIMIT %s
                """,
                (monday, skip, BATCH_SIZE),
            )
        ]


def unread_groups(database: CollectorDatabase, week: datetime, since: datetime) -> int:
    """Groups of the week found after ``since`` that the reader has not read yet."""
    with database.connection() as connection:
        return int(connection.execute(
            """
            SELECT count(*) FROM league_groups AS found
            WHERE week_start = %s AND found_at > %s
              AND NOT EXISTS (SELECT 1 FROM league_group_reads WHERE group_id = found.id)
            """,
            (week, since),
        ).fetchone()[0])


def finding_reads(database: CollectorDatabase, week: datetime) -> int:
    """The week's saved finding reads, after dropping earlier weeks' tries."""
    with database.connection() as connection, connection.transaction():
        connection.execute(
            "DELETE FROM league_group_finding_attempts WHERE week_start < %s", (week,)
        )
        return int(connection.execute(
            "SELECT coalesce(sum(tries), 0) FROM league_group_finding_attempts"
            " WHERE week_start = %s",
            (week,),
        ).fetchone()[0])


def reserve_read(database: CollectorDatabase, week: datetime, tag: str, tries: int) -> None:
    """Save ``tag``'s try number ``tries`` before its finding read is sent."""
    with database.connection() as connection:
        connection.execute(
            """
            INSERT INTO league_group_finding_attempts (week_start, player_tag, tries)
            VALUES (%s, %s, %s)
            ON CONFLICT (week_start, player_tag) DO UPDATE SET tries = EXCLUDED.tries
            """,
            (week, tag, tries),
        )


def release_read(database: CollectorDatabase, week: datetime, tag: str, tries: int) -> None:
    """Give back ``tag``'s try number ``tries``, whose read no key started."""
    with database.connection() as connection:
        if tries == 1:
            connection.execute(
                "DELETE FROM league_group_finding_attempts"
                " WHERE week_start = %s AND player_tag = %s AND tries = 1",
                (week, tag),
            )
        else:
            connection.execute(
                "UPDATE league_group_finding_attempts SET tries = %s"
                " WHERE week_start = %s AND player_tag = %s AND tries = %s",
                (tries - 1, week, tag, tries),
            )


def finding_due(
    database: CollectorDatabase, week: datetime, skip: list[str], limit: int
) -> dict[str, int]:
    """The next candidates no found group or earlier answer covers this week,
    each with its tries so far.

    A group's first read names all its members, so only first reads are
    joined; the found member stands in until that read.
    """
    with database.connection() as connection:
        return {
            str(tag): int(tries)
            for tag, tries in connection.execute(
                """
                WITH week_group AS (
                    SELECT id, found_tag FROM league_groups WHERE week_start = %(week)s
                ), covered (tag) AS (
                    SELECT standing.player_tag
                    FROM week_group
                    CROSS JOIN LATERAL (
                        SELECT id FROM league_group_reads WHERE group_id = week_group.id
                        ORDER BY read_at, id LIMIT 1
                    ) AS first_read
                    JOIN league_group_standings AS standing ON standing.read_id = first_read.id
                    UNION ALL
                    SELECT found_tag FROM week_group
                    UNION ALL
                    SELECT player_tag FROM league_group_promotion_checks
                    WHERE monday_at = %(week)s
                      AND (proof_at >= %(from)s OR proof_league = ANY(%(no_group)s::text[])
                           OR scan_at >= %(from)s OR scan_league = ANY(%(no_group)s::text[]))
                    UNION ALL
                    SELECT player_tag FROM league_group_finding_attempts
                    WHERE week_start = %(week)s AND tries >= %(tries)s
                    UNION ALL
                    SELECT unnest(%(skip)s::text[])
                ), candidate (tag, rank) AS (
                    SELECT final.player_tag, 0
                    FROM league_groups AS last_group
                    JOIN league_group_finals AS final ON final.group_id = last_group.id
                    WHERE last_group.week_start = %(last_week)s
                    UNION ALL
                    SELECT normalized_tag, CASE league_tier_id WHEN %(legend_ii)s THEN 1 ELSE 2 END
                    FROM promotion_candidates
                )
                SELECT tag, coalesce((
                    SELECT tries FROM league_group_finding_attempts
                    WHERE week_start = %(week)s AND player_tag = candidate.tag
                ), 0)
                FROM candidate
                WHERE NOT EXISTS (SELECT 1 FROM covered WHERE covered.tag = candidate.tag)
                GROUP BY tag
                ORDER BY min(rank), tag
                LIMIT %(limit)s
                """,
                {
                    "week": week,
                    "last_week": week - timedelta(days=7),
                    "from": week + FINDING_FROM,
                    "no_group": list(_NO_GROUP_THIS_WEEK),
                    "skip": skip,
                    "tries": TRIES,
                    "legend_ii": LEGEND_II_TIER_ID,
                    "limit": limit,
                },
            )
        }


def record_readings(
    database: CollectorDatabase, week: datetime, readings: list[Reading], at: datetime
) -> int:
    """Save the answers as the week's own profile answers, a newer one
    winning, and each group of the week they name. Returns the groups new to
    the week."""
    with database.connection() as connection, connection.transaction():
        connection.execute(
            """
            INSERT INTO league_group_promotion_checks AS checks (
                monday_at, player_tag, proof_league, proof_at
            )
            SELECT %s, tag, league, answered
            FROM unnest(%s::text[], %s::text[], %s::timestamptz[]) AS answer(tag, league, answered)
            ON CONFLICT (monday_at, player_tag) DO UPDATE
            SET proof_league = EXCLUDED.proof_league, proof_at = EXCLUDED.proof_at
            WHERE checks.proof_at IS NULL OR checks.proof_at < EXCLUDED.proof_at
            """,
            (
                week,
                [reading.answer.tag for reading in readings],
                [reading.answer.league for reading in readings],
                [reading.answer.answered_at for reading in readings],
            ),
        )
        return promotion_recheck.save_groups(connection, week, readings, at)


def comparison(database: CollectorDatabase, monday: datetime) -> dict[str, int]:
    """Monday's answers side by side, counted for the log."""
    with database.connection() as connection:
        row = connection.execute(
            """
            SELECT count(*) FILTER (WHERE finals_league IS NOT NULL),
                   count(*) FILTER (WHERE finals_league = 'legend_i'),
                   count(*) FILTER (WHERE finals_league = 'legend_i' AND proof_league = 'legend_i'),
                   count(*) FILTER (WHERE scan_league = 'legend_i'),
                   count(*) FILTER (WHERE scan_league = 'legend_i' AND finals_league = 'legend_i'),
                   count(*) FILTER (WHERE scan_league = 'legend_i' AND finals_league IS NULL),
                   count(*) FILTER (WHERE scan_league <> 'not_found' AND finals_league IS NOT NULL
                                    AND scan_league <> finals_league)
            FROM league_group_promotion_checks WHERE monday_at = %s
            """,
            (monday,),
        ).fetchone()
    names = (
        "finals", "finals_promoted", "finals_promoted_proved", "scan_promoted",
        "both_promoted", "scan_promoted_without_finals", "scan_and_finals_differ",
    )
    return dict(zip(names, (int(value) for value in row), strict=True))


class Finder:
    """One week's finding state; nothing here outlives a restart except
    through the saved answers and tries."""

    def __init__(
        self,
        collector: Collector,
        hand_on: bool,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.collector = collector
        self.hand_on = hand_on
        self.clock = clock
        self.week: datetime | None = None
        self.stretch: Counter[str] = Counter()

    def _start_week(self, week: datetime, reads: int) -> None:
        self.week = week
        self.compared: list[int] = []
        self.proof_left = True
        # Asked again after the next pause with nothing else to do.
        self.held: set[str] = set()
        self.proof_failed: set[str] = set()
        self.reads = reads

    async def step(self) -> float:
        """Do one piece of the week's work; returns the seconds to wait first."""
        pause = await self._step()
        if pause == IDLE_SECONDS:
            self.held.clear()
            self.proof_failed.clear()
            self.proof_left = True
        return pause

    async def _step(self) -> float:
        collector = self.collector
        database = collector.database
        now = self.clock()
        week = week_start(now)
        if week != self.week:
            self._start_week(week, await collector.database_call(finding_reads, database, week))
        noted, collector.noted_groups = collector.noted_groups, {}
        if noted:
            self.stretch.update(groups_noted=await collector.database_call(
                save_noted, database, week, list(noted.values()), now
            ))
        added = await collector.database_call(compare_finals, database, week, self.compared)
        if added:
            self.compared += added
            self.proof_left = True
            self.stretch.update(final_tables=len(added))
            return 0.0
        if self.proof_left:
            skip = sorted(self.held | self.proof_failed)
            tags = await collector.database_call(proof_due, database, week, skip)
            if tags:
                return await self._read(week, tags, "proof_reads")
            self.proof_left = False
        if now < week + FINDING_FROM:
            return IDLE_SECONDS
        if self.reads >= READ_CAP:
            return IDLE_SECONDS
        if await collector.database_call(unread_groups, database, week, now - GROUP_READ_WAIT):
            return POLL_SECONDS
        # A promotion whose proof failed waits for its own retry after the
        # pause, so it never takes a finding read from another candidate.
        due = await collector.database_call(
            finding_due, database, week, sorted(self.held | self.proof_failed),
            min(BATCH_SIZE, READ_CAP - self.reads),
        )
        if not due:
            return IDLE_SECONDS
        return await self._read(week, list(due), "finding_reads", due)

    async def _read(
        self, week: datetime, tags: list[str], kind: str, tries: dict[str, int] | None = None
    ) -> float:
        """Read the players' profiles and save the answers; returns the
        seconds to wait first. A finding read, one with its player's
        ``tries`` so far, saves its try before it is sent; a request no key
        started gives it back and pauses the work, since the key has no room
        for it now."""
        collector = self.collector
        database = collector.database
        gate = asyncio.Semaphore(IN_FLIGHT)
        unsent = False

        async def ask(tag: str) -> Reading | None:
            nonlocal unsent
            async with gate:
                if collector.stopping.is_set():
                    return None
                if tries is not None:
                    attempt = tries[tag] + 1
                    await collector.database_call(reserve_read, database, week, tag, attempt)
                    self.reads += 1
                try:
                    response = await collector.group_client.fetch_player(
                        collector.group_keys, tag, "profile"
                    )
                except ProviderFailure as failure:
                    if not failure.sent:
                        unsent = True
                        if tries is not None:
                            await collector.database_call(
                                release_read, database, week, tag, attempt
                            )
                            self.reads -= 1
                        return None
                    response = None
                self.stretch[kind] += 1
                reading = response and promotion_recheck.interpret(
                    tag, response, "league-group-finding"
                )
                if reading is None and tries is None:
                    self.proof_failed.add(tag)
                return reading

        tasks = [asyncio.create_task(ask(tag)) for tag in tags]
        try:
            results = await asyncio.gather(*tasks)
        except BaseException:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
        readings = [reading for reading in results if reading is not None]
        if self.hand_on and readings:
            # A promoted player whose hand-over another job's lock refused
            # keeps no answer, so it is asked again like the scan does.
            left_due = await collector.database_call(
                promotion_recheck.record_answers,
                collector.database,
                [reading.answer for reading in readings],
            )
            readings = [reading for reading in readings if reading.answer.tag not in left_due]
            self.held |= left_due
            self.stretch.update(left_due=len(left_due))
        self.stretch.update(
            groups_found=await collector.database_call(
                record_readings, collector.database, week, readings, self.clock()
            )
        )
        return IDLE_SECONDS if unsent else 0.0

    async def report(self) -> None:
        """Print one line for the work since the last line, if any."""
        if not self.stretch or self.week is None:
            return
        counts = await self.collector.database_call(
            comparison, self.collector.database, self.week
        )
        print(
            json.dumps({
                "event": "league_group_finding", "week_start": self.week.isoformat(),
                **self.stretch, **counts,
            }),
            flush=True,
        )
        self.stretch = Counter()


async def run(
    collector: Collector,
    stop_requested: asyncio.Event,
    quiet: Callable[[Collector, datetime], Awaitable[bool]],
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> None:
    """Find groups each week until stopped, while groups are read; nothing
    is asked while ``quiet``, the group reader's own check, says to wait."""
    if collector.group_keys is None:
        await stop_requested.wait()
        return
    finder = Finder(collector, promotion_recheck.groups_decide(collector), clock)
    while not stop_requested.is_set():
        try:
            pause = IDLE_SECONDS if await quiet(collector, finder.clock()) else await finder.step()
            if pause == IDLE_SECONDS:
                await finder.report()
        except Exception as error:  # noqa: BLE001 - retried after a pause
            pause = IDLE_SECONDS
            print(
                json.dumps({"event": "league_group_finding", "status": "failed",
                            "error": type(error).__name__}),
                flush=True,
            )
        if pause:
            try:
                await asyncio.wait_for(stop_requested.wait(), timeout=pause)
            except TimeoutError:
                pass
