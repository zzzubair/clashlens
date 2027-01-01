"""What one player's Legend day is calculated from, read from saved evidence."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta
from itertools import pairwise
from typing import Any

from . import battle, domain, game_rankings, reading_rule, reset_total
from .day_result import shield_run_length
from .db import Database
from .db_rows import text_value
from .domain import CHAIN_BREAK_REASONS, MAX_DAILY_DEFENSES, RankedDay
from .job_contracts import PROCESSING_VERSION
from .reconciliation import (
    BATTLE_LOG_MAX_ROWS,
    DISPUTED_BATTLE_REASONS,
    RECONCILIATION_RULE_VERSION,
    BattleContribution,
    CoverageObservation,
    PreviousRankedDay,
    log_has_row_gap,
    logs_leave_gap,
)


def only_no_opponent_gaps_sql(log: str) -> str:
    """SQL: every row battle log ``log`` rejected, at least one, is a "no
    opponent, no battle" row, so its gap flag and gap outcome hide no battle.

    Logs saved before those rows stopped counting as gaps keep their saved
    flag and outcome; their saved rows decide instead.
    """
    no_opponent = battle.no_opponent_row_sql("gap_row", f"{log}.parser_version")
    # An aggregate subquery stays a per-log index lookup; an EXISTS can be
    # planned as a scan of every saved row.
    return f"""COALESCE((
        SELECT bool_and({no_opponent}) FROM battle_log_observation_source_rows AS gap_row
        WHERE gap_row.battle_log_observation_id = {log}.id
          AND gap_row.outcome = 'malformed_legend_row'
    ), false)"""


def _coverage_sql() -> str:
    """SQL: the player's battle logs between two Reset logs, with each log's
    coverage and quality read from its saved rows.

    ``listed`` holds what the view ``battle_log_observation_source_rows``
    lists for these logs, from its three storage layouts. A day's logs repeat
    mostly the same rows, and through the view each log read every row and
    its reports again: about 9,000 pages for one player's day on 23 December
    2026, against 800 reading each distinct row once. Each log still takes a
    row's newest report no later than itself, or, for the oldest logs, which
    own their rows, every report (``every_report``), as the view does.
    """
    no_opponent = battle.no_opponent_row_sql("sr", "wanted.parser_version")
    return f"""
        WITH logs AS MATERIALIZED (
            SELECT blo.id, blo.observation_id, blo.player_id, blo.parsed_payload_id,
                   blo.parser_version, blo.observed_at, blo.row_count, blo.has_row_gap
            FROM battle_log_observations AS blo
            WHERE blo.player_id = %s
              AND blo.observed_at >= COALESCE(
                  (SELECT start_blo.observed_at
                     FROM battle_log_observations AS start_blo
                    WHERE start_blo.observation_id = %s),
                  %s
              )
              AND blo.observed_at <= COALESCE(
                  (SELECT end_blo.observed_at
                     FROM battle_log_observations AS end_blo
                    WHERE end_blo.observation_id = %s),
                  %s
              )
        ), listed AS MATERIALIZED (
            SELECT logs.id AS log_id, logs.parser_version, logs.observed_at,
                   logs.observation_id, own.id AS source_row_id, true AS every_report
            FROM logs JOIN battle_source_rows AS own
              ON own.battle_log_observation_id = logs.id
            WHERE logs.parsed_payload_id IS NULL
            UNION ALL
            SELECT logs.id, logs.parser_version, logs.observed_at,
                   logs.observation_id, member.source_row_id, false
            FROM logs JOIN battle_payload_rows AS member
              ON member.parsed_payload_id = logs.parsed_payload_id
             AND member.reporting_player_id = logs.player_id
            UNION ALL
            SELECT logs.id, logs.parser_version, logs.observed_at,
                   logs.observation_id, unnest(list.source_row_ids), false
            FROM logs JOIN battle_payload_row_lists AS list
              ON list.parsed_payload_id = logs.parsed_payload_id
             AND list.reporting_player_id = logs.player_id
        ), source AS MATERIALIZED (
            SELECT wanted.source_row_id, wanted.parser_version, quality.*
            FROM (SELECT DISTINCT source_row_id, parser_version FROM listed) AS wanted
            CROSS JOIN LATERAL (
                SELECT (sr.outcome = 'malformed_legend_row'
                        OR sr.failure_category LIKE 'malformed%%'
                        OR sr.failure_category LIKE 'unsupported%%'
                        OR sr.failure_category LIKE 'identity%%')
                           AND NOT {no_opponent} AS malformed,
                       sr.failure_category LIKE 'unclassified%%' AS unclassified,
                       CASE WHEN sr.outcome = 'malformed_legend_row'
                            THEN {no_opponent} END AS no_opponent
                FROM battle_source_rows AS sr
                WHERE sr.id = wanted.source_row_id
                OFFSET 0
            ) AS quality
        ), report AS MATERIALIZED (
            SELECT wanted.source_row_id, saved.*
            FROM (SELECT DISTINCT source_row_id FROM listed) AS wanted
            CROSS JOIN LATERAL (
                SELECT be.id, be.battle_id, be.source_observed_at, be.observation_id,
                       lead(be.source_observed_at) OVER newer AS next_observed_at,
                       lead(be.observation_id) OVER newer AS next_observation_id
                FROM battle_evidence AS be
                WHERE be.source_row_id = wanted.source_row_id
                  AND be.observation_row_id IS NULL
                WINDOW newer AS (
                    ORDER BY be.source_observed_at, be.observation_id, be.id)
            ) AS saved
        ), evidence AS (
            SELECT listed.log_id,
                   array_agg(report.battle_id::text ORDER BY report.id)
                       FILTER (WHERE report.battle_id IS NOT NULL) AS battle_identities,
                   array_agg(listed.source_row_id ORDER BY listed.source_row_id)
                       AS source_row_ids,
                   count(*) FILTER (WHERE source.malformed) AS malformed_count,
                   count(*) FILTER (WHERE source.unclassified) AS unclassified_count,
                   COALESCE(bool_and(source.no_opponent), false) AS only_no_opponent
            FROM listed
            JOIN source USING (source_row_id, parser_version)
            LEFT JOIN report
              ON report.source_row_id = listed.source_row_id
             AND (listed.every_report OR (
                 (report.source_observed_at, report.observation_id)
                     <= (listed.observed_at, listed.observation_id)
                 AND COALESCE((report.next_observed_at, report.next_observation_id)
                     > (listed.observed_at, listed.observation_id), true)))
            GROUP BY listed.log_id
        )
        SELECT
            logs.observation_id,
            logs.observed_at,
            logs.row_count,
            -- A log saved before "no opponent, no battle" rows stopped
            -- counting as gaps keeps its saved flag and outcome; its rows
            -- decide instead.
            logs.has_row_gap AND NOT COALESCE(evidence.only_no_opponent, false),
            COALESCE(evidence.battle_identities, ARRAY[]::text[]),
            COALESCE(evidence.source_row_ids, ARRAY[]::bigint[]),
            COALESCE(evidence.malformed_count, 0),
            COALESCE(evidence.unclassified_count, 0),
            COALESCE(
                processing.outcome = 'processed'
                OR (processing.outcome = 'processed_with_gaps'
                    AND evidence.only_no_opponent),
                false
            ),
            observed.response_hash,
            logs.parser_version,
            processing.processing_version
        FROM logs
        JOIN collector_observations AS observed ON observed.id = logs.observation_id
        LEFT JOIN observation_processing_outcomes AS processing
          ON processing.observation_id = logs.observation_id
         AND processing.parser_version = logs.parser_version
        LEFT JOIN evidence ON evidence.log_id = logs.id
        ORDER BY logs.observed_at, logs.id
        """


def load_coverage(
    database: Database,
    connection: Any,
    player_id: int,
    ranked_day: RankedDay,
    start_battle_log_observation_id: int | None,
    end_battle_log_observation_id: int | None,
) -> tuple[CoverageObservation, ...]:
    """The player's battle logs from the start to the end Reset log, in order."""
    coverage_rows = connection.execute(
        _coverage_sql(),
        (
            player_id,
            start_battle_log_observation_id,
            ranked_day.start,
            end_battle_log_observation_id,
            ranked_day.end,
        ),
    ).fetchall()
    if start_battle_log_observation_id is not None:
        start_index = next(
            (
                index
                for index, row in enumerate(coverage_rows)
                if int(row[0]) == start_battle_log_observation_id
            ),
            None,
        )
        if start_index is not None:
            coverage_rows = coverage_rows[start_index:]
    if end_battle_log_observation_id is not None:
        end_index = next(
            (
                index
                for index, row in enumerate(coverage_rows)
                if int(row[0]) == end_battle_log_observation_id
            ),
            None,
        )
        if end_index is not None:
            coverage_rows = coverage_rows[: end_index + 1]
    # Keep both ends of identical runs. Interior duplicate polls
    # add no overlap/quality evidence, and their later expiry
    # must not manufacture a new ranked-day publication.
    coverage_rows = [
        row for index, row in enumerate(coverage_rows)
        if index in (0, len(coverage_rows) - 1)
        or row[2:] != coverage_rows[index - 1][2:]
        or row[2:] != coverage_rows[index + 1][2:]
    ]
    return tuple(
        CoverageObservation(
            observation_id=int(row[0]),
            observed_at=row[1],
            row_count=int(row[2]),
            has_row_gap=bool(row[3]),
            battle_identities=tuple(str(value) for value in row[4]),
            source_row_ids=tuple(int(value) for value in row[5]),
            malformed_row_count=int(row[6]),
            unclassified_row_count=int(row[7]),
            valid=bool(row[8]),
            response_hash=text_value(row[9]),
            parser_version=text_value(row[10]),
            processing_version=(
                text_value(row[11]) if row[11] is not None else None
            ),
        )
        for row in coverage_rows
    )


def _players_battles_sql(days: str) -> str:
    """SQL: the ``id``, ``disagreement_state`` and ``side`` (``attacker`` or
    ``defender``) of each battle of the player ``%(player)s`` whose
    ``ranked_day_start`` meets ``days``.

    Attacks and defenses are looked up apart, each through its own index
    keyed by the player. With both sides in one OR, PostgreSQL read every
    battle of the days and filtered by player whenever its statistics
    predated them: at the 20 December 2026 Reset, statistics 3 days old made
    one player's day read 206,509 pages in 209 ms, against 434 pages and
    2.9 ms looked up apart."""
    return f"""
        SELECT id, disagreement_state, 'attacker'::text AS side FROM legend_battles
        WHERE attacker_player_id = %(player)s AND {days}
        UNION ALL
        SELECT id, disagreement_state, 'defender'::text FROM legend_battles
        WHERE defender_player_id = %(player)s AND {days}"""


def load_contributions(
    connection: Any, player_id: int, ranked_day: RankedDay
) -> tuple[BattleContribution, ...]:
    """The player's own report of each battle whose report time is in the day."""
    since, until = domain.battle_window(ranked_day.start)
    contribution_rows = connection.execute(
        f"""
        SELECT
            b.id,
            p.perspective,
            e.id,
            e.source_row_id,
            e.observation_id,
            e.source_observed_at,
            e.battle_timestamp,
            e.stars,
            e.destruction_percentage,
            e.army_share_code,
            e.attacker_gain,
            e.defender_loss,
            e.trophy_rule_version,
            b.disagreement_state,
            source_row.outcome,
            source_row.failure_category,
            CASE e.parser_version
                WHEN 'supercell-source-parser-v1'
                    THEN source_row.source_json -> 'opponent' ->> 'tag'
                ELSE source_row.source_json ->> 'opponentPlayerTag'
            END,
            CASE e.parser_version
                WHEN 'supercell-source-parser-v1'
                    THEN source_row.source_json -> 'opponent' ->> 'name'
                ELSE source_row.source_json ->> 'opponentName'
            END,
            CASE
                WHEN e.parser_version <> 'supercell-source-parser-v1'
                     AND source_row.source_json ->> 'battleTimestamp' IS NOT NULL
                    THEN source_row.source_json ->> 'battleTime'
            END
        FROM ({_players_battles_sql(
            "ranked_day_start BETWEEN %(day)s::timestamptz - interval '1 day'"
            " AND %(day)s::timestamptz + interval '1 day'")}) AS b
        JOIN battle_perspectives AS p ON p.battle_id = b.id AND p.perspective = b.side
        JOIN battle_evidence AS e ON e.id = p.evidence_id
        JOIN battle_source_rows AS source_row
          ON source_row.id = e.source_row_id
        WHERE e.battle_timestamp >= %(since)s
          AND e.battle_timestamp < %(until)s
        ORDER BY b.id, p.perspective
        """,
        {"day": ranked_day.start, "player": player_id, "since": since, "until": until},
    ).fetchall()
    return tuple(
        BattleContribution(
            battle_identity=str(row[0]),
            lens=(
                "offense"
                if text_value(row[1]) == "attacker"
                else "defense"
            ),
            trophy_amount=int(
                row[10] if text_value(row[1]) == "attacker" else row[11]
            ),
            source_rule_version=text_value(row[12]),
            valid=text_value(row[14]) == "valid_legend",
            failure_reason=(
                text_value(row[15]) if row[15] is not None else None
            ),
            disagreement=text_value(row[13]) == "disagreement",
            source_observation_id=int(row[4]),
            source_evidence_id=int(row[2]),
            source_row_id=int(row[3]),
            source_observed_at=row[5],
            battle_timestamp=row[6],
            stars=int(row[7]),
            destruction_percentage=int(row[8]),
            army_share_code=text_value(row[9]),
            attacker_gain=int(row[10]),
            defender_loss=int(row[11]),
            opponent_tag=(
                text_value(row[16]) if row[16] is not None else None
            ),
            opponent_name=(
                text_value(row[17]) if row[17] is not None else None
            ),
            battle_seconds=(
                int(row[18]) if row[18] is not None and str(row[18]).isdigit() else None
            ),
        )
        for row in contribution_rows
    )


# Everything a day's calculation reads from the day before's saved result:
# results that hold the same values give the next day the same inputs
# (``late_battle_sweep``, ``domain_repair``).
PREVIOUS_DAY_VALUES = """
    state, confidence, defense_count, observed_defense_loss, coverage_complete,
    shield_state, shield_duration_days, end_baseline_id,
    COALESCE((formula_components ->> 'unsettled_automatic_loss')::int, 0),
    COALESCE((input_evidence ->> 'zero_result_defense_slots')::int, 0),
    COALESCE((formula_components ->> 'next_start_reading_correction')::int, 0),
    expected_next_start_trophies, failure_reasons,
    COALESCE(automatic_defense_loss, 0), final_trophies_before_reset,
    automatic_defense_evidence_state
"""


def load_previous_day(
    connection: Any, player_id: int, ranked_day: RankedDay
) -> PreviousRankedDay | None:
    """The latest saved calculation of the day before, under the current rule."""
    previous_row = connection.execute(
        f"""
        SELECT id, {PREVIOUS_DAY_VALUES}
        FROM ranked_day_versions
        WHERE player_id = %s AND ranked_day_start = %s
          AND reconciliation_rule_version = %s
        ORDER BY version DESC, id DESC
        LIMIT 1
        """,
        (
            player_id,
            ranked_day.start - timedelta(days=1),
            RECONCILIATION_RULE_VERSION,
        ),
    ).fetchone()
    if previous_row is None:
        return None
    reasons = previous_row[13] if isinstance(previous_row[13], list) else []
    state = text_value(previous_row[1])
    # Continuous logs, a saved Legend day, no 9th attack or defense and no
    # disputed battle: every battle of that day is known, whether or not its
    # readings were usable or agreed. Of 564 days this Season whose
    # automatic loss was unknown, 372 followed an Inconsistent day whose
    # logs were complete.
    battles_known = bool(previous_row[5]) and state in {
        "Complete", "Partial", "Inconsistent"} and not any(
        reason in CHAIN_BREAK_REASONS or reason in DISPUTED_BATTLE_REASONS
        for reason in reasons
    )
    # A loss only a reading shows (``loss_rule.possible_losses``), for all 8
    # slots of a day with none used or on a first Legend day with fewer
    # attacks than defenses, leaves an end no reading settled unable to start
    # the next day, as does a reading that disagreed.
    slots = int(previous_row[3]) + int(previous_row[10])
    end_known = battles_known and (state == "Complete" or state == "Partial" and 0 < slots and not (
        slots < MAX_DAILY_DEFENSES and text_value(previous_row[16]) == "not_applicable"))
    return (
        PreviousRankedDay(
            complete=state == "Complete" and bool(previous_row[5]),
            observed_defense_count=int(previous_row[3]),
            observed_defense_loss=int(previous_row[4]),
            shield_run_length=shield_run_length(
                text_value(previous_row[6]), previous_row[7]),
            coverage_complete=bool(previous_row[5]),
            shield_state=text_value(previous_row[6]),
            version_id=int(previous_row[0]),
            ranked_day_start=ranked_day.start - timedelta(days=1),
            state=state,
            confidence=text_value(previous_row[2]),
            end_baseline_id=(
                int(previous_row[8]) if previous_row[8] is not None else None
            ),
            unsettled_automatic_loss=int(previous_row[9]),
            zero_result_defense_slots=int(previous_row[10]),
            reset_reading_correction=int(previous_row[11]),
            automatic_loss=int(previous_row[14]),
            final_trophies=(
                int(previous_row[15]) if previous_row[15] is not None else None
            ),
            expected_next_start=(
                int(previous_row[12])
                if end_known and previous_row[12] is not None
                else None
            ),
            battles_known=battles_known,
        )
    )


def load_next_day_start(
    connection: Any, player_id: int, ranked_day: RankedDay, end_baseline_id: int,
) -> int | None:
    """The next day's latest saved start, when that day started from this
    day's end Reset reading and its readings proved it, Complete and exact
    or its end read cleanly (``reconciliation``'s ``_proven``)."""
    row = connection.execute(
        """
        SELECT start_trophies, state, confidence, start_baseline_id,
               input_evidence -> 'start_baseline_evidence' ->> 'start_trophies_source',
               input_evidence -> 'end_reading' ->> 'clean'
        FROM ranked_day_versions
        WHERE player_id = %s AND ranked_day_start = %s
          AND reconciliation_rule_version = %s
        ORDER BY version DESC, id DESC
        LIMIT 1
        """,
        (player_id, ranked_day.end, RECONCILIATION_RULE_VERSION),
    ).fetchone()
    if row is None or row[0] is None or text_value(row[1]) != "Complete" or (
            row[3] != end_baseline_id or row[4] == "previous_day_end") or not (
            text_value(row[2]) == "exact" or row[5] == "true"):
        return None
    return int(row[0])


def previous_end_start(
    baseline: dict[str, Any] | None, previous: PreviousRankedDay, *, complete: bool
) -> dict[str, Any]:
    """The day before's calculated end as a day's start, in the shape of a
    Reset reading that could not give one. The saved Reset evidence, if any,
    stays in place; ``complete`` is whether a battle log proves the day's
    battles from the Reset."""
    evidence = (
        dict(baseline["evidence"])
        if baseline is not None
        else {"reset_reading": None, "battle_log_observation_id": None}
    )
    evidence["start_trophies_source"] = "previous_day_end"
    evidence["previous_day_version_id"] = previous.version_id
    return {
        "id": baseline["id"] if baseline is not None else None,
        "version": baseline["version"] if baseline is not None else None,
        "state": baseline["state"] if baseline is not None else "previous_day_end",
        "complete": complete,
        "trophies": previous.expected_next_start,
        "eligibility_state": "eligible",
        "evidence": evidence,
    }


def load_zero_result_slots(
    connection: Any, coverage: tuple[CoverageObservation, ...]
) -> frozenset[tuple[datetime, bool]]:
    """Each "no opponent, no battle" row these battle logs hold, as (report
    time, is an attack). A live log keeps the row for days, so each later
    log repeating it adds nothing. None is a battle; the automatic defense
    loss alone counts them as used attack and defense slots."""
    parsers = {
        row_id: observation.parser_version
        for observation in coverage
        if observation.parser_version is not None
        for row_id in observation.source_row_ids
    }
    rows = connection.execute(
        """
        SELECT id, source_json FROM battle_source_rows
        WHERE id = ANY(%s) AND (source_json -> 'battleTime')::text = '0'
        """,
        (list(parsers),),
    ).fetchall() if parsers else []
    return _slots((parsers[int(row_id)], source) for row_id, source in rows)


def load_late_zero_result_slots(
    database: Database, connection: Any, player_id: int, ranked_day: RankedDay,
    after: datetime,
) -> frozenset[tuple[datetime, bool]]:
    """``load_zero_result_slots`` of the player's battle logs saved after
    ``after``, the end Reset log, until 10 minutes past the day's battle
    window: a row can first be returned after that log."""
    until = domain.battle_window(ranked_day.start)[1] + timedelta(minutes=10)
    parsers = dict(_log_ids(
        connection, "player_id = %s AND observed_at > %s AND observed_at <= %s",
        (player_id, after, until),
    ))
    rows = connection.execute(
        """
        SELECT sr.battle_log_observation_id, sr.source_json FROM battle_log_observation_source_rows AS sr
        WHERE sr.battle_log_observation_id = ANY(%s)
          AND (sr.source_json -> 'battleTime')::text = '0'
        """,
        (list(parsers),),
    ).fetchall() if parsers else []
    return _slots((parsers[log_id], source) for log_id, source in rows)


def _slots(rows: Any) -> frozenset[tuple[datetime, bool]]:
    slots = set()
    for parser, source in rows:
        if not battle.is_no_opponent_row(source, parser) or not isinstance(
            source.get("attack"), bool
        ):
            continue
        try:
            slots.add((battle._parse_battle_timestamp(
                battle._battle_timestamp_value(source, parser), parser
            ), source["attack"]))
        except battle.BattleLogParseError:
            continue
    return frozenset(slots)


def slot_counts(
    slots: frozenset[tuple[datetime, bool]], since: datetime, until: datetime
) -> tuple[int, int]:
    """The attack and defense slots reported in ``[since, until)``."""
    attacks = [attack for at, attack in slots if since <= at < until]
    return sum(attacks), len(attacks) - sum(attacks)


def _log_ids(connection: Any, condition: str, params: tuple[Any, ...]) -> list[Any]:
    # Look the logs up first: the row view only narrows to known log IDs.
    return connection.execute(
        f"SELECT id, parser_version FROM battle_log_observations WHERE {condition}", params
    ).fetchall()


def load_unreadable_report_times(
    database: Database,
    connection: Any,
    player_id: int,
    after: datetime,
    until: datetime,
) -> list[datetime | None]:
    """When each unreadable row in the player's battle logs saved in
    ``(after, until]`` happened; ``None`` when even that is unreadable."""
    parsers = dict(_log_ids(
        connection, "player_id = %s AND observed_at > %s AND observed_at <= %s",
        (player_id, after, until),
    ))
    rows = connection.execute(
        """
        SELECT sr.battle_log_observation_id, sr.source_json FROM battle_log_observation_source_rows AS sr
        WHERE sr.battle_log_observation_id = ANY(%s)
          AND (sr.outcome = 'malformed_legend_row'
               OR sr.failure_category LIKE 'malformed%%'
               OR sr.failure_category LIKE 'unsupported%%'
               OR sr.failure_category LIKE 'identity%%'
               OR sr.failure_category LIKE 'unclassified%%')
        """,
        (list(parsers),),
    ).fetchall()
    times: list[datetime | None] = []
    for log_id, source in rows:
        if battle.is_no_opponent_row(source, parsers[log_id]):
            continue
        try:
            times.append(battle._parse_battle_timestamp(
                battle._battle_timestamp_value(source, parsers[log_id]), parsers[log_id]
            ))
        except (AttributeError, battle.BattleLogParseError):
            times.append(None)
    return times


_OUTCOME = """
    LEFT JOIN LATERAL (
        SELECT outcome, parser_version FROM observation_processing_outcomes
        WHERE observation_id = observed.id AND processing_version = %(processing)s
        ORDER BY id DESC LIMIT 1
    ) AS outcome ON true
"""


_PROFILE_JOIN = """
    LEFT JOIN player_profile_effects AS effect
      ON effect.observation_id = observed.id
     AND effect.parser_version = outcome.parser_version
    LEFT JOIN player_profile_versions AS profile
      ON profile.id = effect.profile_version_id
    """


def lock_ranked_day(connection: Any, player_id: int, ranked_day: RankedDay) -> None:
    """Serialize work deciding or saving one player's Legend day result."""
    connection.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
        (f"ranked-day:{player_id}:{ranked_day.start.isoformat()}",),
    )

def load_readings(
    database: Database, connection: Any, player_id: int, ranked_day: RankedDay,
    *, reset_profile_observation_id: int | None,
    end_battle_log_observation_id: int | None,
) -> tuple[tuple[reading_rule.Reading, ...], datetime | None, datetime]:
    """Every profile of this player read between the day's start Reset and
    the next Reset after its end, other than the end Reset pair's own,
    ``reset_profile_observation_id``, which the day reads as its Reset
    reading, that can judge the day (``reading_rule``): one accepted,
    eligible and naming the day's Season, or a Legend I profile naming
    Season 0, which can only confirm. A reading during the day is judged on
    the day's own battle logs; one from its end Reset on can contradict only
    while the player's battle logs from the day's end Reset log on are
    continuous up to it: one taken after the last log before one that may have missed
    a battle, or after the newest, or the last successful check with its
    content, can only confirm, as a battle it shows may not be known.
    Readings from when an unreadable row of a battle log saved
    since the Reset happened, or from the Reset when that row is older or
    its time unreadable, are left out: a battle they may show cannot be
    placed. Readings during the day stay. Also return that time, or the Reset when
    it is unreadable, for the Reset reading, and until when the logs cover
    readings from the Reset on (the day's start when none does)."""
    until = ranked_day.end + timedelta(days=1)
    unreadable = load_unreadable_report_times(
        database, connection, player_id, ranked_day.end, until
    )
    cut = max(ranked_day.end, min(at or ranked_day.end for at in unreadable)) if unreadable else None
    logs = load_coverage(
        database, connection, player_id, domain.ranked_day_for(ranked_day.end),
        end_battle_log_observation_id, None,
    )
    known_until = None
    for previous, current in pairwise((None, *logs)):
        if log_has_row_gap(current) or (
            current.observation_id != end_battle_log_observation_id if previous is None
            else logs_leave_gap(previous, current)
        ):
            break
        known_until = current.observed_at
    else:
        # A later successful check repeating the newest log saves no log of
        # its own, and still shows no battle came since, when that log is
        # short and the check returned its exact bytes: a full log can roll a
        # battle out past rows its change check ignores.
        checked = connection.execute(
            """
            SELECT max(state.last_success_at) FROM collector_response_state AS state
            JOIN collector_observations AS observed
              ON observed.id = state.last_observation_id
             AND observed.response_hash = state.last_response_hash
            WHERE state.player_id = %s AND state.endpoint = 'battle_log'
              AND state.last_observation_id = %s
            """,
            (player_id, logs[-1].observation_id),
        ).fetchone()[0] if logs and logs[-1].row_count < BATTLE_LOG_MAX_ROWS else None
        if checked is not None and checked > known_until:
            known_until = checked
    rows = connection.execute(
        f"""
        SELECT observed.response_completed_at, profile.trophies,
               profile.source_contract_state = 'accepted', observed.request_started_at
        FROM collector_observations AS observed
        {_OUTCOME}
        {_PROFILE_JOIN}
        WHERE observed.player_id = %(player)s AND observed.endpoint = 'profile'
          AND observed.response_completed_at > %(after)s
          AND observed.response_completed_at < %(until)s
          AND observed.id IS DISTINCT FROM %(reset)s
          AND observed.http_status BETWEEN 200 AND 299
          AND outcome.outcome = 'processed'
          AND profile.player_id = %(player)s
          AND profile.eligibility_state = 'eligible'
          AND ((profile.source_contract_state = 'accepted'
                AND profile.current_league_season_id = %(season)s)
               OR (profile.source_contract_state = 'conflict'
                   AND profile.current_league_season_id = '0'))
        ORDER BY observed.response_completed_at
        """,
        {"processing": PROCESSING_VERSION, "player": player_id,
         "after": ranked_day.start, "reset": reset_profile_observation_id,
         "until": min(until, cut or until),
         "season": ranked_day.official_season_id},
    ).fetchall()
    covered_until = known_until or ranked_day.start
    return tuple(
        reading_rule.Reading(
            at, int(trophies), confirm_only=not accepted,
            uncovered=at >= ranked_day.end and at > covered_until, requested_at=requested_at,
        )
        for at, trophies, accepted, requested_at in rows
        if trophies is not None
    ), cut, covered_until


def load_older_reading(
    connection: Any, player_id: int, ranked_day: RankedDay,
) -> reading_rule.Reading | None:
    """The player's newest accepted, eligible profile naming the day's
    Season read at or before the day's start Reset: the reading the Daily
    board ranks a day by when none was taken during it (``reset_total``)."""
    row = connection.execute(
        f"""
        SELECT observed.response_completed_at, profile.trophies, observed.request_started_at
        FROM collector_observations AS observed
        {_OUTCOME}
        {_PROFILE_JOIN}
        WHERE observed.player_id = %(player)s AND observed.endpoint = 'profile'
          AND observed.response_completed_at <= %(start)s
          AND observed.http_status BETWEEN 200 AND 299
          AND outcome.outcome = 'processed'
          AND profile.player_id = %(player)s
          AND profile.source_contract_state = 'accepted'
          AND profile.eligibility_state = 'eligible'
          AND profile.current_league_season_id = %(season)s
        ORDER BY observed.response_completed_at DESC LIMIT 1
        """,
        {"processing": PROCESSING_VERSION, "player": player_id, "start": ranked_day.start,
         "season": ranked_day.official_season_id},
    ).fetchone()
    return None if row is None or row[1] is None else reading_rule.Reading(
        row[0], int(row[1]), requested_at=row[2])


def load_listed(
    connection: Any, tag: str, ranked_day: RankedDay,
) -> reading_rule.Reading | None:
    """The player's total in the game's country list pulled at 17:00 UTC
    during an ended day, for ``reset_total``; ``None`` when no kept list has
    a reliable one (``game_rankings.midday_row``), as 28 days later."""
    found = game_rankings.midday_row(connection, ranked_day.start, tag)
    return None if found is None else reading_rule.Reading(
        found[0], found[1].trophies, requested_at=found[0])


def load_attack_ends(
    connection: Any, ranked_day: RankedDay, contributions: Iterable[BattleContribution],
    new_day_contributions: Iterable[BattleContribution],
) -> dict[str, datetime]:
    """The attacker's report, the attack's end, of each of the player's
    defenses reported from ``reset_total.ATTACK_ENDS_WITHIN`` before the
    day's end on, the next day's included, by battle, when saved: a
    defense is reported near the attack's start."""
    late = [int(item.battle_identity) for item in (*contributions, *new_day_contributions)
            if item.lens == "defense" and item.battle_timestamp is not None
            and item.battle_timestamp >= ranked_day.end - reset_total.ATTACK_ENDS_WITHIN]
    return {} if not late else {str(battle_id): reported_at for battle_id, reported_at in connection.execute(
        """
        SELECT side.battle_id, evidence.battle_timestamp FROM battle_perspectives AS side
        JOIN battle_evidence AS evidence ON evidence.id = side.evidence_id
        WHERE side.battle_id = ANY(%s) AND side.perspective = 'attacker'
        """,
        (late,),
    ).fetchall()}


def load_unshown_reports(
    connection: Any, player_id: int, ranked_day: RankedDay,
) -> tuple[datetime | None, datetime | None]:
    """The latest report in the day's battle window, and the earliest in the
    next day's, of a battle of this player that only the opponent has
    reported so far: a profile read after it may show a battle the player's
    own logs do not hold yet.

    Each report is saved under the battle day of its own timestamp
    (``battle.py``), so only those two days' battles are read."""
    since, next_from = domain.battle_window(ranked_day.start)[0], domain.battle_window(ranked_day.end)[0]
    row = connection.execute(
        f"""
        SELECT max(evidence.battle_timestamp) FILTER (WHERE evidence.battle_timestamp < %(next)s),
               min(evidence.battle_timestamp) FILTER (WHERE evidence.battle_timestamp >= %(next)s)
        FROM ({_players_battles_sql("ranked_day_start IN (%(day)s, %(next_day)s)")}) AS battle
        JOIN battle_evidence AS evidence ON evidence.battle_id = battle.id
        WHERE evidence.battle_timestamp >= %(since)s
          AND evidence.battle_timestamp < %(next)s + interval '1 day'
          AND NOT EXISTS (SELECT 1 FROM battle_evidence AS own
              WHERE own.battle_id = battle.id AND own.reporting_player_id = %(player)s)
        """,
        {"since": since, "next": next_from, "player": player_id,
         "day": ranked_day.start, "next_day": ranked_day.end},
    ).fetchone()
    return row[0], row[1]


def load_first_reports(
    connection: Any, player_id: int, since: datetime, new_day_from: datetime,
    until: datetime,
) -> tuple[datetime | None, datetime | None]:
    """The earliest report, by either player, of a battle of this player at
    or after ``since``, and at or after ``new_day_from``, before ``until``."""
    row = connection.execute(
        f"""
        SELECT min(evidence.battle_timestamp)
                   FILTER (WHERE evidence.battle_timestamp >= %(since)s),
               min(evidence.battle_timestamp)
                   FILTER (WHERE evidence.battle_timestamp >= %(new_day)s)
        FROM ({_players_battles_sql(
            "ranked_day_start > LEAST(%(since)s, %(new_day)s) - interval '2 days'"
            " AND ranked_day_start < %(until)s")}) AS battle
        JOIN battle_evidence AS evidence ON evidence.battle_id = battle.id
        WHERE evidence.battle_timestamp >= LEAST(%(since)s, %(new_day)s)
          AND evidence.battle_timestamp < %(until)s
        """,
        {"since": since, "new_day": new_day_from, "player": player_id, "until": until},
    ).fetchone()
    return row[0], row[1]

