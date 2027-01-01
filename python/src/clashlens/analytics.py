from __future__ import annotations

import hashlib
import json
from array import array
from datetime import UTC, datetime
from fractions import Fraction
from itertools import chain, groupby
from time import monotonic, sleep
from typing import Any, NamedTuple

from .db_rows import text_value
from .domain import (
    RANKED_DAY_DURATION,
    SEASON_DURATION,
    SEASON_START_TROPHIES,
    ranked_day_for,
)
from .profile import LEGEND_I_TIER_ID, normalize_player_tag

SNAPSHOT_ORDERING_RULE_VERSION = "tracked-player-order-v3"
SEASON_DESTRUCTION_ORDERING_RULE_VERSION = "tracked-player-order-v2"
FRESHNESS_RULE_VERSION = "profile-freshness-10m-v1"
PROFILE_FRESHNESS_SECONDS = 600
CLASSIFICATION_VERSION = "army-classifier-unavailable-v1"
CLASSIFICATION_CONFIDENCE = "unclassified"


def deterministic_tag_hash(tag: str) -> str:
    """The tag hash both boards break their last ties with: MD5 of the
    normalized tag, as PostgreSQL's md5() gives it."""
    normalized_tag = normalize_player_tag(tag)
    return hashlib.md5(normalized_tag.encode("ascii")).hexdigest()


def tie_order_key(attacks: int, destruction: int, tag: str) -> tuple[Any, ...]:
    """Sort key among equal trophies, smallest first."""
    if attacks <= 0:
        return (True, Fraction(0), 0, deterministic_tag_hash(tag), tag)
    return (
        False, -Fraction(destruction, attacks), -attacks, deterministic_tag_hash(tag), tag,
    )


def tie_order_sql(attacks: str, destruction: str, tag: str) -> str:
    """SQL ORDER BY terms for ``tie_order_key``, after trophies."""
    return (
        f"COALESCE({attacks}, 0) <= 0, "
        f"{destruction}::numeric / NULLIF({attacks}, 0) DESC NULLS LAST, "
        f"COALESCE({attacks}, 0) DESC, md5({tag}) COLLATE \"C\", {tag} COLLATE \"C\""
    )


def latest_change_order_key(
    latest_change_at: datetime | None, tag: str
) -> tuple[Any, ...]:
    """Sort key among equal trophies, smallest first."""
    return (
        latest_change_at is None,
        -latest_change_at.timestamp() if latest_change_at else 0.0,
        deterministic_tag_hash(tag),
        tag,
    )


_MEDIAN_ATTACK_LENGTH_SECONDS = 155


_LATEST_CHANGE_SQL = f"""
SELECT side.player_id, max(ended.at) AS latest_change_at
FROM legend_battles AS battle
LEFT JOIN battle_perspectives AS attacker_side
  ON attacker_side.battle_id = battle.id AND attacker_side.perspective = 'attacker'
LEFT JOIN battle_evidence AS attacker ON attacker.id = attacker_side.evidence_id
LEFT JOIN battle_perspectives AS defender_side
  ON defender_side.battle_id = battle.id AND defender_side.perspective = 'defender'
LEFT JOIN battle_evidence AS defender ON defender.id = defender_side.evidence_id
CROSS JOIN LATERAL (
    SELECT COALESCE(attacker.battle_timestamp,
                    defender.battle_timestamp
                        + interval '{_MEDIAN_ATTACK_LENGTH_SECONDS} seconds') AS at
) AS ended
CROSS JOIN LATERAL (VALUES
    (battle.attacker_player_id,
     COALESCE(attacker.attacker_gain, defender.attacker_gain)),
    (battle.defender_player_id,
     COALESCE(defender.defender_loss, attacker.defender_loss))
) AS side (player_id, change)
WHERE battle.ranked_day_start = %(day_start)s
  AND (battle.attacker_player_id = ANY(%(player_ids)s::bigint[])
       OR battle.defender_player_id = ANY(%(player_ids)s::bigint[]))
  AND side.player_id = ANY(%(player_ids)s::bigint[])
  AND side.change <> 0
  AND ended.at < %(cutoff)s
GROUP BY side.player_id
"""


def latest_trophy_changes(
    connection: Any, *, day_start: datetime, cutoff: datetime, player_ids: list[int]
) -> dict[int, datetime]:
    """Each player's latest trophy change in the day before ``cutoff``."""
    return {
        int(row[0]): row[1]
        for row in connection.execute(
            _LATEST_CHANGE_SQL,
            {"day_start": day_start, "cutoff": cutoff, "player_ids": player_ids},
        ).fetchall()
    }


def season_end_placements(
    connection: Any, boundary_at: datetime, trophies: dict[int, int]
) -> dict[int, int]:
    """At a Season's last Reset, the game's official final rank of each
    player in ``trophies`` (player to board total) whose league history
    gives that total as their official Season-end total. Elsewhere none."""
    if ranked_day_for(boundary_at - RANKED_DAY_DURATION).season_end != boundary_at:
        return {}
    rows = connection.execute(
        """
        SELECT player_id, league_trophies, placement
        FROM player_league_history_entries
        WHERE league_season_id = %s AND league_tier_id = %s
          AND player_id = ANY(%s::bigint[]) AND placement >= 1
        """,
        (str(int(boundary_at.timestamp())), LEGEND_I_TIER_ID, list(trophies)),
    ).fetchall()
    return {
        int(player_id): int(placement)
        for player_id, total, placement in rows
        if total is not None and int(total) == trophies[int(player_id)]
    }


def follow_official_ties(
    entries: list[dict[str, Any]], placements: dict[int, int]
) -> list[dict[str, Any]]:
    """``entries``, sorted by trophies, with each tie in the game's order."""
    ordered = list(entries)
    for _, run in groupby(range(len(ordered)), key=lambda i: ordered[i]["trophies"]):
        places = [i for i in run if ordered[i]["player_id"] in placements]
        official = sorted(
            (ordered[i] for i in places), key=lambda e: placements[e["player_id"]]
        )
        for place, entry in zip(places, official, strict=True):
            ordered[place] = entry
    return ordered


def unplayed_profile_sql(profile: str) -> str:
    """SQL true when the profile version ``profile`` can show a player who
    has not played yet: Legend I at 5,000, and accepted or naming Season 0,
    which the game sends before sign-up. Any other rejected profile, such as
    one with a malformed Season, stays rejected."""
    return f"""({profile}.eligibility_state = 'eligible'
        AND {profile}.trophies = {SEASON_START_TROPHIES}
        AND ({profile}.source_contract_state = 'accepted'
             OR {profile}.current_league_season_id = '0'))"""


def unplayed_sql(player_id: str, profile: str, season_start: str, before: str) -> str:
    """SQL true when the profile version ``profile`` can show a player who
    has not played yet (``unplayed_profile_sql``) and the player's saved
    Legend days from ``season_start`` to ``before`` hold no battle: both
    boards rank them at 5,000."""
    # A one-row lookup rather than NOT EXISTS, which the planner may answer
    # by reading every saved day of the Season with its battles: on 11
    # October 2026 that took the Live Leaderboard past its 10 second limit.
    return f"""({unplayed_profile_sql(profile)} AND (
        SELECT 1 FROM api_player_daily_logs AS played
        WHERE played.player_id = {player_id}
          AND played.ranked_day_start >= {season_start}
          AND played.ranked_day_start < {before}
          AND jsonb_array_length(played.battles) > 0
          -- A battle a newer result moved out of this Season does not count.
          AND NOT EXISTS (
              SELECT 1 FROM api_player_daily_logs AS newer
              WHERE newer.player_id = played.player_id
                AND newer.ranked_day_start = played.ranked_day_start
                AND newer.version > played.version)
        LIMIT 1) IS NULL)"""


def unplayed_since_sql(player_id: str, season_start: str, day: str) -> str:
    """SQL for when the player's "has not played yet" is counted from for
    the Legend day starting at ``day``: the Season's start ``season_start``
    or, if later, the Monday Reset of their newest week up to that day that
    the weekly league record says they were promoted or first seen in
    Legend I. So a player who played earlier in the Season, dropped and was
    promoted back, or whose lower-league profiles named another total
    before their promotion, has not played since. Daily boards and Reset
    readings both count from it."""
    return f"""GREATEST({season_start}::timestamptz, (
        SELECT max(week.week_start) FROM player_league_weeks AS week
        WHERE week.player_id = {player_id}
          AND week.week_start <= {day}
          AND week.league = 'legend_i'
          AND week.entry IN ('promoted', 'first_seen')))"""


_SEASON_ATTACKS_SQL = """
SELECT battle.attacker_player_id, battle.ranked_day_start,
       count(*), sum(evidence.destruction_percentage)
FROM legend_battles AS battle
JOIN battle_perspectives AS side
  ON side.battle_id = battle.id AND side.perspective = 'attacker'
JOIN battle_evidence AS evidence ON evidence.id = side.evidence_id
WHERE battle.ranked_day_start >= %(season_start)s
  AND battle.ranked_day_start < %(cutoff)s
GROUP BY battle.attacker_player_id, battle.ranked_day_start
"""

_CHANGED_ATTACKS_SQL = """
-- The same counts for each player's Legend day that a report numbered above
-- ``settled`` is about (``reported``): a new battle, a late one and a
-- corrected one all save a new report. Everyone with an attack ``today`` is
-- counted for it too, so a change that saved no report is soon put right.
WITH changed AS MATERIALIZED (
    SELECT attacker_player_id, ranked_day_start, bool_or(reported) AS reported
    FROM (
        SELECT battle.attacker_player_id, battle.ranked_day_start, true AS reported
        FROM battle_evidence AS evidence
        JOIN legend_battles AS battle ON battle.id = evidence.battle_id
        WHERE evidence.id > %(settled)s AND evidence.perspective = 'attacker'
          AND battle.ranked_day_start >= %(season_start)s
          AND battle.ranked_day_start < %(cutoff)s
        UNION ALL
        SELECT attacker_player_id, ranked_day_start, false
        FROM legend_battles WHERE ranked_day_start = %(today)s
    ) AS found
    GROUP BY attacker_player_id, ranked_day_start
)
SELECT changed.attacker_player_id, changed.ranked_day_start,
       counted.attacks, counted.destruction, changed.reported
FROM changed
CROSS JOIN LATERAL (
    SELECT count(*) AS attacks,
           COALESCE(sum(evidence.destruction_percentage), 0) AS destruction
    FROM legend_battles AS battle
    JOIN battle_perspectives AS side
      ON side.battle_id = battle.id AND side.perspective = 'attacker'
    JOIN battle_evidence AS evidence ON evidence.id = side.evidence_id
    WHERE battle.attacker_player_id = changed.attacker_player_id
      AND battle.ranked_day_start = changed.ranked_day_start
) AS counted
"""

_SAVE_TALLIES_SQL = """
WITH counted AS MATERIALIZED (
    SELECT * FROM unnest(%(players)s::bigint[], %(attacks)s::integer[],
                         %(destruction)s::integer[])
        AS counted (player_id, attacks, destruction)
), upserted AS (
    INSERT INTO live_attack_tallies AS tally
        (player_id, official_season_id, attacks, destruction)
    SELECT player_id, %(season_id)s, attacks, destruction FROM counted
    WHERE NOT EXISTS (
        SELECT 1 FROM live_attack_tallies AS saved
        WHERE saved.player_id = counted.player_id
          AND saved.official_season_id = %(season_id)s
          AND saved.attacks = counted.attacks
          AND saved.destruction = counted.destruction
    )
    ON CONFLICT (player_id) DO UPDATE
    SET official_season_id = excluded.official_season_id,
        attacks = excluded.attacks,
        destruction = excluded.destruction,
        refreshed_at = clock_timestamp()
    RETURNING 1
), emptied AS (
    -- A player whose counted battles all moved out of the Season has none left.
    UPDATE live_attack_tallies AS tally
    SET attacks = 0, destruction = 0, refreshed_at = clock_timestamp()
    WHERE tally.official_season_id = %(season_id)s
      AND tally.attacks > 0
      AND NOT EXISTS (
          SELECT 1 FROM counted WHERE counted.player_id = tally.player_id
      )
    RETURNING 1
)
SELECT (SELECT count(*) FROM upserted) + (SELECT count(*) FROM emptied)
"""


LIVE_TALLY_SECONDS = 300
FULL_TALLY_SECONDS = 6 * 60 * 60
FIRST_TALLY_WAIT_SECONDS = 10
_SEASON_DAYS = SEASON_DURATION // RANKED_DAY_DURATION


class _LiveCounts(NamedTuple):
    """The Season's attacks as this process last counted and saved them.

    ``players`` holds each player's attacks on each day, then their
    destruction on each day. It includes every report numbered up to
    ``settled``, which is None when a lower-numbered one may have been saved
    too late to be counted. ``newest`` is a newest report and a transaction
    begun after it was saved: once all older transactions have ended, no
    lower-numbered report can appear. ``full_at`` is when to recount all.
    """

    season_start: datetime
    players: dict[int, array[int]]
    settled: int | None
    newest: tuple[int, str]
    full_at: float


_next_live_tally_at = float("-inf")
_live_counts: _LiveCounts | None = None


def _unreported_changes(
    before: dict[int, array[int]],
    after: dict[int, array[int]],
    reported: set[tuple[int, int]],
) -> int:
    """How many player days changed though no new report was about them."""
    none = array("I", [0] * (2 * _SEASON_DAYS))
    changed = {
        (player_id, index % _SEASON_DAYS)
        for player_id in before.keys() | after.keys()
        for index, (old, new) in enumerate(
            zip(before.get(player_id, none), after.get(player_id, none), strict=True)
        )
        if old != new
    }
    return len(changed - reported)


def _count_live_attacks(
    connection: Any, day: Any, previous: _LiveCounts | None, started: float
) -> tuple[_LiveCounts, dict[str, Any]]:
    """Save the Season's attacks: (counts, what to log). ``missed`` in the log
    is how many player days the turn put right that no new report explains.
    ``previous`` is left as it was, so a turn that fails is made up by the
    next.

    The newest report is read before the transaction number is taken: a
    worker holds its own number before it numbers its reports, so one still
    saving a lower-numbered report is older. The lock is for a process that
    just lost the maintenance permit and may still be saving."""
    with connection.transaction():
        report_id = connection.execute(
            "SELECT COALESCE(max(id), 0) FROM battle_evidence"
        ).fetchone()[0]
        transaction_id = connection.execute(
            "SELECT pg_current_xact_id()::text"
        ).fetchone()[0]
    found = (int(report_id), text_value(transaction_id))
    newest = found if previous is None else previous.newest

    def older_ended() -> bool:
        return connection.execute(
            "SELECT pg_snapshot_xmin(pg_current_snapshot()) >= %s::text::xid8",
            (newest[1],),
        ).fetchone()[0]

    with connection.transaction():
        connection.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended('live-attack-tallies', 0))"
        )
        ended = older_ended()
        while (
            previous is None
            and not ended
            and monotonic() < started + FIRST_TALLY_WAIT_SECONDS
        ):
            sleep(0.1)
            ended = older_ended()
        known = (
            previous is not None
            and previous.settled is not None
            and previous.season_start == day.season_start
        )
        full = not known or started >= previous.full_at
        bounds = {"season_start": day.season_start, "cutoff": day.season_end}
        results = [connection.execute(_SEASON_ATTACKS_SQL, bounds)] if full else []
        if known:
            results.append(connection.execute(
                _CHANGED_ATTACKS_SQL,
                {**bounds, "settled": previous.settled, "today": day.start},
            ))
        players = {} if full else dict(previous.players)
        reported = set()
        for player_id, day_start, attacks, destruction, *from_report in chain.from_iterable(results):
            index = (day_start - day.season_start) // RANKED_DAY_DURATION
            days = array("I", players.get(player_id) or [0] * (2 * _SEASON_DAYS))
            days[index], days[_SEASON_DAYS + index] = int(attacks), int(destruction)
            players[player_id] = days
            if any(from_report):
                reported.add((player_id, index))
        totals = [
            (player_id, attacks, sum(days[_SEASON_DAYS:]))
            for player_id, days in players.items()
            if (attacks := sum(days[:_SEASON_DAYS]))
        ]
        changed = connection.execute(
            _SAVE_TALLIES_SQL,
            {
                "players": [total[0] for total in totals],
                "attacks": [total[1] for total in totals],
                "destruction": [total[2] for total in totals],
                "season_id": day.official_season_id,
            },
        ).fetchone()[0]
    counts = _LiveCounts(
        season_start=day.season_start,
        players=players,
        settled=newest[0] if ended else previous and previous.settled,
        newest=found if ended else newest,
        full_at=started + FULL_TALLY_SECONDS if full else previous.full_at,
    )
    return counts, {
        "changed": int(changed),
        "full": full,
        "missed": _unreported_changes(previous.players, players, reported)
        if known else 0,
    }


def refresh_live_attack_tallies(database: Any, *, now: datetime | None = None) -> None:
    """Save the current Season's attacks when due: every player's on this
    process's first turn, in a new Season and every FULL_TALLY_SECONDS, else
    only the Legend days with a new report and those of everyone who attacked
    today. No worker code changes a saved battle's day or players, or deletes
    one of the current Season; the full recount also catches one changed by
    hand on an earlier day. A failure waits a turn."""
    global _next_live_tally_at, _live_counts
    started = monotonic()
    if started < _next_live_tally_at:
        return
    previous = None if _next_live_tally_at == float("-inf") else _live_counts
    _next_live_tally_at = started + LIVE_TALLY_SECONDS
    day = ranked_day_for(now or datetime.now(UTC))
    try:
        with database.pool.connection() as connection:
            counts, outcome = _count_live_attacks(connection, day, previous, started)
    except Exception as error:  # noqa: BLE001 - tried again at the next turn
        _live_counts = previous
        print(
            json.dumps(
                {
                    "event": "live_attack_tallies",
                    "status": "failed",
                    "error": type(error).__name__,
                }
            ),
            flush=True,
        )
        return
    _live_counts = counts
    print(
        json.dumps(
            {
                "event": "live_attack_tallies",
                "status": "complete",
                **outcome,
                "seconds": round(monotonic() - started, 1),
            }
        ),
        flush=True,
    )
