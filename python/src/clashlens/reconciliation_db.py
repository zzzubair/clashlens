from __future__ import annotations

import hashlib
import json
from collections import Counter
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from itertools import groupby
from operator import itemgetter
from typing import Any

from psycopg.types.json import Jsonb

from . import (
    boundary,
    claimed_jobs,
    domain,
    first_battle_log,
    league_days,
    league_week,
    queue_refresh,
    ranked_day_inputs,
    reading_rule,
    reconcile_pass,
    reset_baselines,
)
from .day_result import Confidence, DayState
from .db import (
    DEFAULT_PARSER_VERSION,
    PYTHON_LIVE_PRIORITY,
    RESET_LOCK_WAIT,
    Claim,
    Database,
    ended_day_priority,
)
from .db_rows import text_value
from .domain import (
    SEASON_ANCHOR_RULE_VERSION,
    DomainRuleError,
    RankedDay,
    ranked_day_for,
)
from .in_step import Ask, Save, Steps, in_step, stepped, steps_of
from .job_contracts import (
    ANALYTICS_RULE_VERSION,
    DOMAIN_RULE_VERSION,
    PROCESSING_VERSION,
    PYTHON_BACKFILL_PRIORITY,
    claim_contract_error,
)
from .profile import LEGEND_I_TIER_ID, normalize_player_tag
from .reconciliation import (
    RECONCILIATION_RULE_VERSION,
    BattleContribution,
    ReconciliationInput,
    ReconciliationResult,
    fingerprint,
    reconcile_ranked_day,
    serialize_ranked_day_battles,
)
from .season_anchors import anchored_day
from .season_lifecycle import acquire_player_season_lock
from .season_summaries import materialize_player_season
from .stage_metrics import Counts

# Day results saved again with the same state, confidence and calculated
# end, by what queued the recalculation; reported in ``worker_health``.
SAVED_AGAIN = Counts()

# The 2026-10-05 and 2026-10-06 Resets saved every reading within 45 minutes.
DAY_END_RECALCULATION_DELAY = timedelta(hours=2)


def limit_lock_waits(connection: Any) -> None:
    """Make each lock the rest of this transaction waits for give up after
    RESET_LOCK_WAIT.

    A daily calculation that cannot take a lock in time rolls back and is
    retried later, rather than holding its player's days, and any Resets it
    already took, while it waits.
    """
    connection.execute(
        "SELECT set_config('lock_timeout', %s, true)", (RESET_LOCK_WAIT,)
    )


def record_boundary_members(
    database: Database, connection: Any, members: list[dict[str, Any]]
) -> None:
    """Make the Reset board records ``recalculate_ranked_day`` left in
    ``members``, just before the caller commits, so each Reset's lock is
    held only while they and the commit run, not while the caller's days
    are calculated."""
    # Oldest Reset first, the lock order every path keeps.
    for boundary_at, group in groupby(
            sorted(members, key=itemgetter("boundary_at")), itemgetter("boundary_at")):
        boundary.record_members(database, connection, boundary_at, list(group))


def are_single_days(claims: list[Claim]) -> bool:
    """Whether each claim is a different player's one day, which its Reset
    reading ended or new battles changed, so ``complete_days`` can take them."""
    return all(
        claim.work_type == "reconcile_ranked_day" and claim_contract_error(claim) is None
        and "recalculate_season" not in claim.input_json
        and claim.input_json.get("trigger", "reset_baseline_id" in claim.input_json)
        in (True, "live_battle_projection") for claim in claims
    ) and len({claim.input_json["player_id"] for claim in claims}) == len(claims)


def complete_days(database: Database, claims: list[Claim]) -> list[Claim]:
    """``complete_reconciliation`` for several ``are_single_days`` claims in
    step; returns those done, less any whose lease was lost.

    One transaction holds them all, so an error undoes every one: the worker
    then runs each on its own and it fails only the job it belongs to. The
    players go in the order every calculation takes their day locks."""
    saved_again: list[str | dict[str, Any]] = []
    with database.pool.connection() as connection, connection.transaction():
        live = claimed_jobs.lock_live_claims(connection, claims)
        limit_lock_waits(connection)
        members: list[dict[str, Any]] = []

        def days(claim: Claim) -> Steps:
            player_id = int(claim.input_json["player_id"])
            day_start = datetime.fromisoformat(str(claim.input_json["ranked_day_start"]))
            trigger = str(claim.input_json.get("trigger") or "none")
            while (yield from steps_of(
                recalculate_ranked_day, database, connection, player_id=player_id, day_start=day_start,
                parser_version=claim.parser_version, processing_version=claim.processing_version,
                domain_rule_version=claim.domain_rule_version,
                analytics_rule_version=claim.analytics_rule_version,
                boundary_members=members, trigger=trigger, saved_again=saved_again,
            )) and same_season(day_start, following := day_start + timedelta(days=1)) and (
                yield from steps_of(_next_day_follows, connection, claim, player_id, following)
            ):
                day_start, trigger = following, "previous_day_changed"

        in_step(connection, [days(claim) for claim in sorted(
            live, key=lambda claim: int(claim.input_json["player_id"]))])
        record_boundary_members(database, connection, members)
        claimed_jobs.finish_claims(connection, live, ["processed"] * len(live))
    report_saved_again(saved_again)
    return live


def same_season(day_start: datetime, following: datetime) -> bool:
    return (ranked_day_for(following).official_season_id
            == ranked_day_for(day_start).official_season_id)


@stepped
def _next_day_follows(
    connection: Any, claim: Claim, player_id: int, following: datetime
) -> Steps:
    """Whether ``claim``, which changed the result of the day before
    ``following``, calculates that day again too: if it has a saved result.

    Another worker calculating it now may have read the old result, and
    what it saves cannot be seen yet: the day is queued once more instead,
    for when that worker is done. With the day free, its lock, kept until
    this result is saved, makes one that starts now wait to read it. In a
    test Reset of 1,400 players, 24 new days kept a start from before the
    ended day's result."""
    if (yield from steps_of(
            ranked_day_inputs.ranked_day_is_free, connection, player_id, ranked_day_for(following))):
        [saved] = yield [_saved_day(player_id, following)]
        return bool(saved)
    yield from steps_of(
        _queue_live_day, connection, player_id, following,
        f"previous-day:{claim.job_id}", "previous_day_changed", wait=timedelta(seconds=2))
    return False


def _saved_day(player_id: int, day_start: datetime) -> Ask:
    """One row when the player's day has a saved result under the current rule."""
    return Ask(
        """
        SELECT 1 FROM ranked_day_versions
        WHERE player_id = %s AND ranked_day_start = %s
          AND reconciliation_rule_version = %s
        LIMIT 1
        """,
        "bigint, timestamptz, text", (player_id, day_start, RECONCILIATION_RULE_VERSION),
    )


def complete_reconciliation(database: Database, claim: Claim) -> None:
    """A Reset-proof recalculation only proves the stored Reset total; once
    a result stores it proven, no later reading takes that back
    (``reset_total``), so it skips the day and the Reset lock, which the
    board's freeze holds (``queue_refresh``)."""
    saved_again: list[str | dict[str, Any]] = []
    with database.pool.connection() as connection:
        with connection.transaction():
            job = claimed_jobs.lock_live_claim(connection, claim)
            limit_lock_waits(connection)
            player_id = int(claim.input_json["player_id"])
            day_start = datetime.fromisoformat(str(claim.input_json["ranked_day_start"]))
            day_starts = {day_start}
            if "recalculate_season" in claim.input_json:
                last_day = datetime.fromisoformat(
                    str(claim.input_json["last_ranked_day_start"])
                )
                day_starts.add(last_day)
                if claim.input_json.get("every_day"):
                    day_starts.update(
                        day_start + timedelta(days=offset)
                        for offset in range(1, (last_day - day_start).days)
                    )
                saved_days = connection.execute(
                    """
                    SELECT DISTINCT ranked_day_start
                    FROM api_player_daily_logs
                    WHERE player_id = %s AND ranked_day_start >= %s
                      AND (official_season_id = %s
                           OR %s AND ranked_day_start < %s)
                    ORDER BY ranked_day_start
                    """,
                    (player_id, day_start, claim.input_json["recalculate_season"],
                     claim.input_json.get("trigger") == "season_repair",
                     ranked_day_for(day_start).season_end),
                ).fetchall()
                day_starts.update(row[0] for row in saved_days)
            if claim.input_json.get("trigger") == "battle_log_check" and connection.execute(
                *_saved_day(player_id, day_start)[::2]
            ).fetchone() is None:
                day_starts = set()
            if claim.input_json.get("trigger") in {"day_end", "recheck"} and connection.execute(
                f"SELECT {queue_refresh.settled('%(player)s', '%(day)s', 'clock_timestamp()')}",
                {"player": player_id, "day": day_start, "rule": RECONCILIATION_RULE_VERSION},
            ).fetchone()[0]:
                day_starts = set()
            if claim.input_json.get("trigger") == "reset_proof" and connection.execute(
                """
                SELECT formula_components -> 'reset_total' ->> 'proven' = 'true'
                FROM ranked_day_versions
                WHERE player_id = %s AND ranked_day_start = %s
                  AND reconciliation_rule_version = %s
                ORDER BY version DESC LIMIT 1
                """,
                (player_id, day_start, RECONCILIATION_RULE_VERSION),
            ).fetchone() == (True,):
                day_starts = set()
            pending = sorted(day_starts)
            # Each Reset's board records wait for the end, so the Reset locks
            # they take are held only while they and the commit run, not
            # while every day is calculated. On 13 October 2026 a Season
            # repair job held up to 8 Resets while it calculated 8 days, and
            # 81% of the other repair jobs gave up waiting: about 1 of 6
            # background slots ran.
            members: list[dict[str, Any]] = []
            trigger = str(claim.input_json.get("trigger") or "none")
            followed: set[datetime] = set()
            while pending:
                day_start = pending.pop(0)
                following = day_start + timedelta(days=1)
                if recalculate_ranked_day(
                    database,
                    connection,
                    player_id=player_id,
                    day_start=day_start,
                    parser_version=claim.parser_version,
                    processing_version=claim.processing_version,
                    domain_rule_version=claim.domain_rule_version,
                    analytics_rule_version=claim.analytics_rule_version,
                    boundary_members=members,
                    trigger="previous_day_changed" if day_start in followed else trigger,
                    saved_again=saved_again,
                ) and following not in day_starts and same_season(
                    day_start, following
                ) and _next_day_follows(connection, claim, player_id, following):
                    day_starts.add(following)
                    followed.add(following)
                    pending.insert(0, following)
            record_boundary_members(database, connection, members)
            reconcile_pass.note_fix_done(connection, claim)
            claimed_jobs.finish_claim(
                connection, claim, job, state="complete", outcome="processed"
            )
    report_saved_again(saved_again)


@stepped
def recalculate_ranked_day(
    database: Database,
    connection: Any,
    *,
    player_id: int,
    day_start: datetime,
    parser_version: str,
    processing_version: str,
    domain_rule_version: str,
    analytics_rule_version: str,
    boundary_members: list[dict[str, Any]] | None = None,
    trigger: str = "none",
    saved_again: list[str | dict[str, Any]] | None = None,
) -> Steps:
    """Recalculate and publish one player-day in the caller's transaction;
    whether the day has ended and this changed the state, end or next start
    of its saved result, or saved its first. With ``boundary_members``, a new
    result's record for its Reset's board is added there for the caller to
    make before it commits, instead of made here. ``trigger`` names what
    queued it, for the evidence ``_saved_again_note`` gives, added to
    ``saved_again`` for the caller to report once it commits
    (``report_saved_again``), as a rolled-back save is retried."""
    ranked_day = ranked_day_for(day_start)
    # Different source changes can enqueue distinct jobs for one
    # player-day. Serialize their version/publication writes while
    # allowing unrelated player-days to reconcile concurrently.
    yield from steps_of(ranked_day_inputs.lock_ranked_day, connection, player_id, ranked_day)
    from .season_lifecycle import (
        SEASON_DETAIL_RETIRED,
        acquire_season_lock_shared,
        is_detail_retired_for_day,
        is_season_detail_retired,
    )

    [[(now,)], seasons, players] = yield [
        Ask("SELECT clock_timestamp()"),
        Ask(
            """
            SELECT official_season_id FROM ranked_day_versions
            WHERE player_id = %s AND ranked_day_start = %s
            ORDER BY id DESC LIMIT 1
            """,
            "bigint, timestamptz", (player_id, ranked_day.start),
        ),
        Ask("SELECT id, normalized_tag FROM players WHERE id = %s", "bigint", (player_id,)),
    ]
    anchor, season_day = yield from steps_of(anchored_day, connection, ranked_day.start)
    season_id = text_value(seasons[0][0]) if seasons else None
    if season_id is None:
        season_id = season_day.official_season_id if season_day else None
    if season_id is not None and season_id != "unknown":
        yield from steps_of(acquire_season_lock_shared, connection, season_id)
    if (yield from steps_of(is_detail_retired_for_day, connection, ranked_day.start)) or (
        season_id is not None
        and (yield from steps_of(is_season_detail_retired, connection, season_id))
    ):
        raise DomainRuleError(
            SEASON_DETAIL_RETIRED,
            f"ranked day {ranked_day.start.isoformat()} is retired",
        )
    if not players:
        raise ValueError(f"unknown reconciliation player id {player_id}")
    league = yield from steps_of(league_days.day_league, connection, player_id, ranked_day)
    if not league.legend_day:
        return False
    if league.entry is league_week.Entry.FIRST_SEEN and first_battle_log.coverage_start(
        database, connection, player_id, ranked_day
    ) is None:
        # A player found later in the week may have been in Legend I for
        # weeks: only a first battle log reaching back past the Monday's
        # start, with no Legend battle of the week before, shows they came
        # up at the Reset and began at 5,000.
        league = replace(league, entry=league_week.Entry.UNKNOWN)

    start_baseline = yield from steps_of(
        reset_baselines._load_reset_baseline, database, connection, player_id, ranked_day.start, processing_version,
        season_rule=league.starts_at_5000,
    )
    end_baseline = yield from steps_of(
        reset_baselines._load_reset_baseline, database, connection, player_id, ranked_day.end, processing_version,
        season_rule=ranked_day.end == ranked_day.season_end
        and league.following is league_week.League.LEGEND_I,
    )
    start_battle_log_observation_id = (
        int(start_baseline["evidence"]["battle_log_observation_id"])
        if start_baseline is not None
        and start_baseline["evidence"]["battle_log_observation_id"]
        is not None
        else None
    )
    end_battle_log_observation_id = (
        int(end_baseline["evidence"]["battle_log_observation_id"])
        if end_baseline is not None
        and end_baseline["evidence"]["battle_log_observation_id"]
        is not None
        else None
    )
    # A player first tracked or promoted after the day's start has no Reset
    # battle log; their first one saved since can prove the day's battles
    # instead.
    if start_battle_log_observation_id is None and (
        first_log := first_battle_log.coverage_start(
            database, connection, player_id, ranked_day
        )
    ):
        start_battle_log_observation_id, holds_whole_day = first_log
        if holds_whole_day and end_battle_log_observation_id is None:
            end_battle_log_observation_id = start_battle_log_observation_id
    if start_baseline is None:
        start_baseline = first_battle_log.season_rule_start(
            connection, player_id, ranked_day.start,
            complete=start_battle_log_observation_id is not None,
            at_5000=league.starts_at_5000,
        )
    if start_baseline is not None and league.promoted:
        start_baseline = {**start_baseline, "evidence": {
            **start_baseline["evidence"], "promoted_into_legend_i": True}}
    if end_baseline is None and ranked_day.end <= now and (
        ranked_day.end < ranked_day.season_end
    ) and connection.execute(
        "SELECT EXISTS (SELECT 1 FROM battle_log_observations"
        " WHERE player_id = %s AND observed_at >= %s)",
        (player_id, ranked_day.end),
    ).fetchone()[0]:
        end_baseline = first_battle_log.season_rule_start(
            connection, player_id, ranked_day.end,
            complete=end_battle_log_observation_id is not None, at_5000=False,
        )
    coverage = yield from steps_of(
        ranked_day_inputs.load_coverage, database,
        connection,
        player_id,
        ranked_day,
        start_battle_log_observation_id,
        end_battle_log_observation_id,
    )
    contributions = yield from steps_of(
        ranked_day_inputs.load_contributions, connection, player_id, ranked_day
    )
    previous = (
        (yield from steps_of(ranked_day_inputs.load_previous_day, connection, player_id, ranked_day))
        if league.after_legend_day else None
    )
    zero_result_slots = yield from steps_of(
        ranked_day_inputs.load_zero_result_slots, connection, coverage)
    late_zero_result_slots = yield from steps_of(
        ranked_day_inputs.load_late_zero_result_slots, database, connection, player_id, ranked_day,
        coverage[-1].observed_at if coverage else ranked_day.start,
    )
    zero_result_attacks, zero_result_defenses = ranked_day_inputs.slot_counts(
        zero_result_slots | late_zero_result_slots, *domain.battle_window(ranked_day.start),
    )
    anchor_valid = season_day is not None and ranked_day.start >= anchor[3]
    official_season_id = season_day.official_season_id if season_day else "unknown"
    season_day_number = season_day.day_number if season_day else 1
    boundary_kind = None
    if season_day is not None and ranked_day.end == season_day.season_end:
        boundary_kind = "season"
    elif ranked_day.end.weekday() == 0:
        boundary_kind = "weekly"
    official_final = (
        _official_final(connection, player_id, ranked_day.end)
        if boundary_kind == "season"
        else None
    )
    if official_final is not None:
        boundary_kind = None
        end_baseline = {
            **(end_baseline or {"id": None}),
            "trophies": official_final,
            "eligibility_state": None,
            "complete": True,
            "evidence": {
                **(end_baseline["evidence"] if end_baseline else {
                    "profile": {"observed_at": None},
                    "battle_log_observation_id": None,
                }),
                "official_final_trophies": official_final,
            },
        }
    if boundary_kind == "weekly" and league.dropped:
        boundary_kind = None
        if end_baseline is not None:
            end_baseline = {
                **end_baseline,
                "evidence": {**end_baseline["evidence"], "dropped_from_legend_i": True},
            }
    # A profile read on a Season's first day before the game's reset to 5,000
    # lands still shows the previous Season's total: the official one, when
    # league history saved it, which the day before's calculated end can
    # miss. On 5 October 2026, 14 of 17 such readings that disagreed matched
    # only the official total (5,343 against a calculated 5,378 for one).
    # Day 1 still starts at 5,000.
    season_first_day = season_day is not None and season_day.day_number == 1
    pre_reset_official = (
        _official_final(connection, player_id, ranked_day.start)
        if season_first_day
        else None
    )

    if (
        (start_baseline is None or start_baseline["trophies"] is None)
        and league.chains
        and previous is not None
        and previous.expected_next_start is not None
        and season_day is not None
        and season_day.day_number > 1
    ):
        start_baseline = ranked_day_inputs.previous_end_start(
            start_baseline, previous,
            complete=start_battle_log_observation_id is not None,
        )
    trophy_rule_versions = tuple(
        sorted(
            {
                contribution.source_rule_version
                for contribution in contributions
                if contribution.source_rule_version is not None
            }
        )
    )
    malformed_evidence = any(
        observation.malformed_row_count > 0 for observation in coverage
    )
    unclassified_evidence = any(
        observation.unclassified_row_count > 0 for observation in coverage
    )
    perspective_disagreement = any(
        contribution.disagreement for contribution in contributions
    )
    readings: tuple[reading_rule.Reading, ...] = ()
    new_day_contributions: tuple[BattleContribution, ...] = ()
    previous_day_contributions: tuple[BattleContribution, ...] = ()
    first_unshown_report: datetime | None = None
    day_unshown_report: datetime | None = None
    unreadable_from: datetime | None = None
    covered_until: datetime | None = None
    next_day_start: int | None = None
    attack_ends: dict[str, datetime] = {}
    older_reading: reading_rule.Reading | None = None
    if now >= ranked_day.end:
        readings, unreadable_from, covered_until = yield from steps_of(
            ranked_day_inputs.load_readings, database, connection, player_id, ranked_day,
            reset_profile_observation_id=(
                end_baseline["evidence"].get("profile_observation_id")
                if end_baseline is not None and end_baseline["trophies"] is not None
                else None
            ),
            end_battle_log_observation_id=end_battle_log_observation_id,
        )
        new_day_contributions = yield from steps_of(
            ranked_day_inputs.load_contributions, connection, player_id, ranked_day_for(ranked_day.end)
        )
        previous_day_contributions = yield from steps_of(
            ranked_day_inputs.load_contributions, connection, player_id, ranked_day_for(ranked_day.start - timedelta(days=1))
        )
        day_unshown_report, first_unshown_report = (
            yield from steps_of(ranked_day_inputs.load_unshown_reports, connection, player_id, ranked_day))
        attack_ends = ranked_day_inputs.load_attack_ends(
            connection, ranked_day, contributions, new_day_contributions)
        if not any(reading.read_at <= ranked_day.end and not reading.confirm_only
                   for reading in readings):
            older_reading = ranked_day_inputs.load_older_reading(connection, player_id, ranked_day)
        if end_baseline is not None and end_baseline["id"] is not None:
            next_day_start = yield from steps_of(
                ranked_day_inputs.load_next_day_start, connection, player_id, ranked_day, int(end_baseline["id"]))
    data = ReconciliationInput(
        ranked_day=ranked_day,
        now=now,
        start_baseline_id=(
            int(start_baseline["id"])
            if start_baseline is not None and start_baseline["id"] is not None
            else None
        ),
        end_baseline_id=(
            int(end_baseline["id"])
            if end_baseline is not None and end_baseline["id"] is not None
            else None
        ),
        start_trophies=(
            int(start_baseline["trophies"])
            if start_baseline is not None
            and start_baseline["trophies"] is not None
            else None
        ),
        next_start_trophies=(
            int(end_baseline["trophies"])
            if end_baseline is not None
            and end_baseline["trophies"] is not None
            else None
        ),
        start_baseline_battle_log_observation_id=(
            start_battle_log_observation_id
        ),
        end_baseline_battle_log_observation_id=(
            end_battle_log_observation_id
        ),
        coverage_observations=coverage,
        contributions=contributions,
        previous_day=previous,
        boundary_kind=boundary_kind,
        season_anchor_valid=anchor_valid,
        start_baseline_complete=(
            bool(start_baseline["complete"])
            if start_baseline is not None
            else False
        ),
        end_baseline_complete=(
            bool(end_baseline["complete"])
            if end_baseline is not None
            else False
        ),
        perspective_disagreement=perspective_disagreement,
        malformed_evidence=malformed_evidence,
        unclassified_evidence=unclassified_evidence,
        start_baseline_evidence={
            **(start_baseline["evidence"] if start_baseline is not None else {}),
            **({"official_final_trophies": pre_reset_official}
               if pre_reset_official is not None else {}),
        },
        end_baseline_evidence=(
            end_baseline["evidence"] if end_baseline is not None else {}
        ),
        parser_version=parser_version,
        processing_version=processing_version,
        domain_rule_version=domain_rule_version,
        season_anchor_rule_version=SEASON_ANCHOR_RULE_VERSION,
        trophy_allocation_rule_versions=trophy_rule_versions,
        season_first_day=season_first_day,
        zero_result_attack_slots=zero_result_attacks,
        zero_result_defense_slots=zero_result_defenses,
        readings=readings,
        new_day_contributions=new_day_contributions,
        previous_day_contributions=previous_day_contributions,
        first_unshown_report=first_unshown_report,
        day_unshown_report=day_unshown_report,
        unreadable_from=unreadable_from,
        covered_until=covered_until,
        next_day_start=next_day_start,
        attack_ends=attack_ends,
        older_reading=older_reading,
    )
    result = reconcile_ranked_day(data)
    result_data = {
        "state": result.state,
        "confidence": result.confidence,
        "failure_reasons": list(result.failure_reasons),
        "start_trophies": result.start_trophies,
        "next_start_trophies": result.next_start_trophies,
        "attack_count": result.attack_count,
        "defense_count": result.defense_count,
        "attack_gain": result.attack_trophy_gain,
        "observed_defense_loss": result.observed_defense_loss,
        "automatic_defense_loss": result.automatic_defense_loss,
        "automatic_defense_evidence_state": (
            result.automatic_defense_evidence_state
        ),
        "net_trophy_change": result.net_trophy_change,
        "observed_trophy_change": result.observed_trophy_change,
        "final_trophies_before_reset": result.final_trophies_before_reset,
        "boundary_adjustment": result.boundary_adjustment,
        "boundary_adjustment_type": result.boundary_adjustment_type,
        "observed_boundary_adjustment": result.observed_boundary_adjustment,
        "expected_next_start_trophies": (
            result.expected_next_start_trophies
        ),
        "unexplained_residual": result.unexplained_residual,
        "shield_state": result.shield_state,
        "shield_duration_days": result.shield_duration_days,
        "coverage_complete": result.coverage_complete,
        "formula_components": result.formula_components,
        "input_evidence": result.input_evidence,
        "shield_evidence": result.shield_evidence,
    }
    rule_versions = {
        "parser_version": parser_version,
        "processing_version": processing_version,
        "domain_rule_version": domain_rule_version,
        "season_anchor_rule_version": SEASON_ANCHOR_RULE_VERSION,
        "reconciliation_rule_version": RECONCILIATION_RULE_VERSION,
        "trophy_allocation_rule_versions": list(trophy_rule_versions),
    }
    input_payload = {
        "player_id": player_id,
        "ranked_day_start": ranked_day.start.isoformat(),
        "ranked_day_end": ranked_day.end.isoformat(),
        "official_season_id": official_season_id,
        "season_day_number": season_day_number,
        "boundary_kind": boundary_kind,
        "rule_versions": rule_versions,
        "input_evidence": fingerprint(result.input_evidence),
    }
    input_hash = hashlib.sha256(
        json.dumps(
            input_payload,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    result_hash = hashlib.sha256(
        json.dumps(
            {
                "input_hash": input_hash,
                "result": {**result_data, "input_evidence": input_payload["input_evidence"]},
                "rule_versions": rule_versions,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    input_evidence = result.input_evidence
    contribution_evidence = input_evidence.get("contributions", [])
    [versions, [(previous_publication,)]] = yield [
        Ask(
            """
            SELECT id, version, result_hash, replaces_version_id, state,
                   final_trophies_before_reset, next_start_trophies, confidence
            FROM ranked_day_versions
            WHERE player_id = %s AND ranked_day_start = %s
              AND reconciliation_rule_version = %s
            ORDER BY version DESC LIMIT 1
            FOR NO KEY UPDATE
            """,
            "bigint, timestamptz, text",
            (player_id, ranked_day.start, RECONCILIATION_RULE_VERSION),
        ),
        Ask(
            """
            SELECT max(version) FROM api_player_daily_logs
            WHERE player_id = %s AND ranked_day_start = %s
            """,
            "bigint, timestamptz", (player_id, ranked_day.start),
        ),
    ]
    previous_version = versions[0] if versions else None
    existing = None
    if previous_version is not None and text_value(previous_version[2]) in (
        result_hash,
        _restored_result_hash(result_hash, previous_version[3]),
    ):
        existing = previous_version
    elif previous_version is not None and connection.execute(
        """
        SELECT 1 FROM ranked_day_versions
        WHERE player_id = %s AND ranked_day_start = %s
          AND reconciliation_rule_version = %s AND result_hash = %s
        """,
        (player_id, ranked_day.start, RECONCILIATION_RULE_VERSION, result_hash),
    ).fetchone() is not None:
        # The inputs returned to an earlier, non-current result. Publish it
        # again as the current version so later days and the leaderboard stop
        # reading the replaced one; the hash names what it replaces.
        result_hash = _restored_result_hash(result_hash, previous_version[0])
    if existing is None:
        next_ranked_day_version = (
            int(previous_version[1]) + 1
            if previous_version is not None
            else 1
        )
        next_publication_version = (
            int(previous_publication) + 1
            if previous_publication is not None
            else 1
        )
        # ``api_player_daily_logs.version`` predates the
        # reconciliation-rule version and has a global per-day
        # uniqueness constraint. Continue above any v2 publication
        # when the first v3 republication is written, while
        # retaining idempotence for the same v3 result.
        version_number = max(
            next_ranked_day_version, next_publication_version
        )
        evidence_complete = bool(
            result.coverage_complete
            and start_baseline is not None
            and start_baseline["complete"]
            and end_baseline is not None
            and end_baseline["complete"]
        )
        [[(version_id,)]] = yield [Save(
            """
            INSERT INTO ranked_day_versions (
                player_id, ranked_day_start, ranked_day_end,
                official_season_id, season_day_number,
                season_anchor_rule_version, reconciliation_rule_version,
                result_hash, input_hash,
                parser_version, processing_version, domain_rule_version,
                analytics_rule_version, trophy_allocation_rule_versions,
                version, replaces_version_id, state, confidence,
                failure_reasons, start_trophies,
                final_trophies_before_reset, next_start_trophies,
                expected_next_start_trophies,
                attack_count, defense_count, attack_gain,
                observed_defense_loss, automatic_defense_loss,
                automatic_defense_evidence_state, net_trophy_change,
                observed_trophy_change, boundary_adjustment,
                boundary_adjustment_type, observed_boundary_adjustment,
                unexplained_residual, formula_components,
                input_evidence, shield_evidence,
                evidence_complete, coverage_complete, reconciled,
                shield_state, shield_duration_days,
                start_baseline_id, end_baseline_id
            ) VALUES (
                %s, %s, %s, %s, %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s, %s, %s
            ) RETURNING id
            """,
            (
                player_id,
                ranked_day.start,
                ranked_day.end,
                official_season_id,
                season_day_number,
                SEASON_ANCHOR_RULE_VERSION,
                RECONCILIATION_RULE_VERSION,
                result_hash,
                input_hash,
                parser_version,
                processing_version,
                domain_rule_version,
                analytics_rule_version,
                Jsonb(trophy_rule_versions),
                version_number,
                previous_version[0]
                if previous_version is not None
                else None,
                result.state,
                result.confidence,
                Jsonb(list(result.failure_reasons)),
                result_data["start_trophies"],
                result.final_trophies_before_reset,
                result_data["next_start_trophies"],
                result.expected_next_start_trophies,
                result.attack_count,
                result.defense_count,
                result.attack_trophy_gain,
                result.observed_defense_loss,
                result.automatic_defense_loss,
                result.automatic_defense_evidence_state,
                # This table keeps only a net proven by trophy readings; a
                # net from 8 attacks and 8 defenses alone is published below.
                result.net_trophy_change
                if result.final_trophies_before_reset is not None
                else None,
                result.observed_trophy_change,
                result.boundary_adjustment,
                result.boundary_adjustment_type,
                result.observed_boundary_adjustment,
                result.unexplained_residual,
                Jsonb(result.formula_components),
                Jsonb(input_evidence),
                Jsonb(result.shield_evidence),
                evidence_complete,
                result.coverage_complete,
                result.state == "Complete",
                result.shield_state,
                result.shield_duration_days,
                (
                    start_baseline["id"]
                    if start_baseline is not None
                    else None
                ),
                (end_baseline["id"] if end_baseline is not None else None),
            ),
            returns=True,
        )]
        yield from steps_of(_store_ranked_day_adjustments, connection, version_id, result)
        note = _saved_again_note(connection, trigger, player_id, ranked_day,
                                 previous_version, result, contribution_evidence)
        if note is not None and saved_again is not None:
            saved_again.append(note)
    else:
        version_id = int(existing[0])
        version_number = int(existing[1])
    yield from steps_of(
        _publish_player_daily_log, database,
        connection,
        player_id=player_id,
        ranked_day_start=ranked_day.start,
        ranked_day_end=ranked_day.end,
        official_season_id=official_season_id,
        season_day_number=season_day_number,
        version_number=version_number,
        ranked_day_version_id=version_id,
        result=result,
        contribution_evidence=contribution_evidence,
    )
    if result.state == "Live" or now < ranked_day.end + DAY_END_RECALCULATION_DELAY:
        yield from steps_of(_enqueue_day_end_reconciliation, connection, player_id, ranked_day)
    if "start_automatic_loss_charged" in result.formula_components:
        yield from steps_of(queue_refresh.queue_for_next_day_start, connection, player_id, ranked_day.start, version_id)
    if not league.starts_at_5000 and start_baseline is not None and start_baseline[
        "evidence"
    ].get("start_trophies_source") == "season_rule":
        queue_refresh.queue_for_season_rule_start(
            connection, player_id, ranked_day.start, version_id)
    if existing is None:
        # A reset sweep is the sole source of expected population.
        # No population-wide job is created for an uncoordinated
        # legacy fixture or a late/discovered player. A busy Reset fails
        # the whole calculation, which rolls back, releasing any earlier
        # Resets it took, and retries later instead of holding them.
        member = {
            "boundary_at": ranked_day.end,
            "player_id": player_id,
            "ranked_day_version_id": version_id,
            "ranked_day_input_hash": input_hash,
            "reset_lock_wait": RESET_LOCK_WAIT,
        }
        if boundary_members is None:
            boundary._record_boundary_generation(database, connection, **member)
        else:
            boundary_members.append(member)
    return now >= ranked_day.end and (
        previous_version is None
        or (text_value(previous_version[4]), *previous_version[5:7]) != (
            result.state,
            result.final_trophies_before_reset,
            result_data["next_start_trophies"],
        )
    )


def _saved_again_note(
    connection: Any,
    trigger: str,
    player_id: int,
    ranked_day: RankedDay,
    previous: Any,
    result: ReconciliationResult,
    contributions: list[dict[str, Any]],
) -> str | dict[str, Any] | None:
    """Evidence for later changes to when a day is recalculated; it changes
    nothing saved. For a result saved over one with the same state,
    confidence and calculated end, ``trigger``, to count. For one saved over
    a Complete result as another state, or that loses ``exact`` confidence,
    a ``day_proof_lost`` event: whether the calculated end and the day's
    counted battles changed, and the reading that decided."""
    if previous is None:
        return None
    old_state, old_confidence = text_value(previous[4]), text_value(previous[7])
    if (old_state, old_confidence, previous[5]) == (
            result.state, result.confidence, result.final_trophies_before_reset):
        return trigger
    if old_state != DayState.COMPLETE or result.state == DayState.COMPLETE and (
            old_confidence != Confidence.EXACT or result.confidence == Confidence.EXACT):
        return None
    old_contributions = connection.execute(
        "SELECT input_evidence -> 'contributions' FROM ranked_day_versions WHERE id = %s",
        (previous[0],),
    ).fetchone()[0]
    end_reading = result.input_evidence.get("end_reading") or {}
    reading = ({**end_reading["during_day"], "outcome": "contradicted_during_day"}
               if "during_day" in end_reading else end_reading)
    return {
        "event": "day_proof_lost", "player_id": player_id,
        "ranked_day_start": ranked_day.start.isoformat(), "trigger": trigger,
        "old_state": old_state, "new_state": result.state,
        "old_confidence": old_confidence, "new_confidence": result.confidence,
        "end_changed": previous[5] != result.final_trophies_before_reset,
        "battles_changed": _counted(old_contributions or []) != _counted(contributions),
        "failure_reasons": list(result.failure_reasons),
        "reading_at": reading.get("read_at"), "reading_outcome": reading.get("outcome"),
        "leftover": reading.get("residual"),
    }


def report_saved_again(notes: list[str | dict[str, Any]]) -> None:
    """Count or log each ``_saved_again_note`` of a committed save."""
    for note in notes:
        if isinstance(note, str):
            SAVED_AGAIN.add(note)
        else:
            print(json.dumps(note), flush=True)


def _counted(contributions: list[dict[str, Any]]) -> Counter[tuple[str, Any]]:
    """The battles a day result counted, with the amount each counted for."""
    return Counter((str(item["battle_identity"]), item["amount_used"])
                   for item in contributions if item.get("included"))


def _official_final(connection: Any, player_id: int, season_end: datetime) -> int | None:
    """The player's official Legend I total for the Season ending at
    ``season_end``, whose league history labels it by that end."""
    row = connection.execute(
        """
        SELECT league_trophies FROM player_league_history_entries
        WHERE player_id = %s AND league_season_id = %s AND league_tier_id = %s
        """,
        (player_id, str(int(season_end.timestamp())), LEGEND_I_TIER_ID),
    ).fetchone()
    return None if row is None or row[0] is None else int(row[0])


def _restored_result_hash(result_hash: str, replaces_version_id: Any) -> str:
    """The unique hash of an earlier result published again over another."""
    return hashlib.sha256(
        f"{result_hash}:restores-over:{replaces_version_id}".encode()
    ).hexdigest()


@stepped
def _store_ranked_day_adjustments(
    connection: Any,
    ranked_day_version_id: int,
    result: ReconciliationResult,
) -> Steps:
    if result.automatic_defense_loss is not None:
        yield [Save(
            """
            INSERT INTO ranked_day_adjustments (
                ranked_day_version_id, adjustment_type, amount,
                evidence_state, rule_version, evidence_json
            ) VALUES (%s, 'automatic_defense', %s, %s, %s, %s)
            """,
            (
                ranked_day_version_id,
                -result.automatic_defense_loss,
                result.automatic_defense_evidence_state,
                RECONCILIATION_RULE_VERSION,
                Jsonb(
                    {
                        "defense_count": result.defense_count,
                        "observed_defense_loss": result.observed_defense_loss,
                    }
                ),
            ),
        )]
    if result.boundary_adjustment_type is not None:
        connection.execute(
            """
            INSERT INTO ranked_day_adjustments (
                ranked_day_version_id, adjustment_type, amount,
                evidence_state, rule_version, evidence_json
            ) VALUES (%s, %s, %s, 'official_rule', %s, '{}'::jsonb)
            """,
            (
                ranked_day_version_id,
                result.boundary_adjustment_type,
                result.boundary_adjustment,
                RECONCILIATION_RULE_VERSION,
            ),
        )


@stepped
def _publish_player_daily_log(
    database: Database,
    connection: Any,
    *,
    player_id: int,
    ranked_day_start: datetime,
    ranked_day_end: datetime,
    official_season_id: str,
    season_day_number: int,
    version_number: int,
    ranked_day_version_id: int,
    result: ReconciliationResult,
    contribution_evidence: list[dict[str, Any]],
) -> Steps:
    if official_season_id != "unknown":
        from .season_lifecycle import (
            SEASON_DETAIL_RETIRED,
            acquire_season_lock_shared,
            is_season_detail_retired,
        )

        yield from steps_of(acquire_season_lock_shared, connection, official_season_id)
        if (yield from steps_of(is_season_detail_retired, connection, official_season_id)):
            raise DomainRuleError(
                SEASON_DETAIL_RETIRED,
                f"season {official_season_id} detail is retired",
            )
    [adjustment_rows] = yield [Ask(
        """
        SELECT adjustment_type, amount, evidence_state, rule_version,
               evidence_json
        FROM ranked_day_adjustments
        WHERE ranked_day_version_id = %s
        ORDER BY id
        """,
        "bigint", (ranked_day_version_id,),
    )]
    adjustments = [
        {
            "type": text_value(row[0]),
            "amount": int(row[1]),
            "evidence_state": text_value(row[2]),
            "rule_version": text_value(row[3]),
            "evidence": row[4],
        }
        for row in adjustment_rows
    ]
    canonical_events = serialize_ranked_day_battles(contribution_evidence)
    events_by_battle_id = {
        str(event["battle_id"]): event for event in canonical_events
    }
    battles: list[dict[str, Any]] = []
    for item in contribution_evidence:
        if item.get("included") is not True:
            continue
        battle_id = item.get("battle_identity")
        # Keep the frozen reconciliation evidence (source and decision
        # fields) and add the canonical screen-event projection alongside
        # it. Evidence that cannot produce a screen event is still kept
        # here for the existing private/audit contract; the API mapper
        # excludes it from offense/defense event arrays.
        event = (
            events_by_battle_id.get(str(battle_id))
            if battle_id is not None
            else None
        )
        battles.append({**item, **event} if event is not None else dict(item))
    attack_three_star_count = sum(
        item.get("lens") == "offense" and item.get("stars") == 3 for item in battles
    )
    defense_three_star_count = sum(
        item.get("lens") == "defense" and item.get("stars") == 3 for item in battles
    )
    # Automatic reset loss is published in adjustments, not attributed to
    # an opponent battle. Keep this aggregate equal to the defense events.
    defense_loss = result.observed_defense_loss
    public_state = (
        result.state
        if result.state in {"Live", "Complete", "Partial"}
        else "Partial"
    )
    partial_reasons = list(result.failure_reasons)
    if public_state != result.state:
        partial_reasons.append(f"ranked_day_state:{result.state}")
    offense_events = [
        item
        for item in battles
        if item.get("lens") == "offense" and "battle_id" in item
    ]
    defense_events = [
        item
        for item in battles
        if item.get("lens") == "defense" and "battle_id" in item
    ]
    projection_consistent = (
        len(offense_events) == result.attack_count
        and len(defense_events) == result.defense_count
        and sum(item.get("stars") == 3 for item in offense_events)
        == attack_three_star_count
        and sum(item.get("stars") == 3 for item in defense_events)
        == defense_three_star_count
        and sum(int(item["trophy_change"]) for item in offense_events)
        == result.attack_trophy_gain
        and abs(sum(int(item["trophy_change"]) for item in defense_events))
        == result.observed_defense_loss
    )
    if not projection_consistent:
        if public_state == "Complete":
            public_state = "Partial"
        partial_reasons.append("battle_event_projection_incomplete")
    daily_log_values = (
        player_id,
        ranked_day_start,
        version_number,
        public_state,
        "complete" if result.coverage_complete else "partial",
        Jsonb(adjustments),
        Jsonb(battles),
        Jsonb(partial_reasons),
        ranked_day_end,
        official_season_id,
        season_day_number,
        result.confidence,
        result.attack_count,
        attack_three_star_count,
        result.attack_trophy_gain,
        result.defense_count,
        defense_three_star_count,
        defense_loss,
        result.net_trophy_change,
    )
    week = (
        (league_week.week_start(ranked_day_start), league_week.League.LEGEND_I.value)
        if ranked_day_start >= league_week.RECORDED_FROM else (None, None)
    )
    yield [Save(
        """
        INSERT INTO api_player_daily_logs (
            player_id, ranked_day_start, ranked_day_version_id, version, state, coverage,
            adjustments, battles, partial_reasons, ranked_day_end,
            official_season_id, season_day_number, confidence,
            attack_count, attack_three_star_count, attack_gain,
            defense_count, defense_three_star_count, defense_loss,
            net_trophy_change, week_start, league
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                  %s, %s)
        ON CONFLICT (player_id, ranked_day_start, version) DO NOTHING
        """,
        (
            player_id,
            ranked_day_start,
            ranked_day_version_id,
            *daily_log_values[2:],
            *week,
        ),
    )]
    # Refresh the compact historical summary in the same transaction:
    # a late correction updates an already-summarized season, and a
    # completed day-28 publication establishes one. Active seasons stay
    # on explicit backfill, and unchanged input is a no-op, so routine
    # live publication is unaffected.
    if public_state != "Live" and official_season_id != "unknown":
        refresh = season_day_number == 28 and public_state == "Complete"
        if not refresh:
            # Probe under the per-player-season lock so a racing first
            # backfill commits or is fenced out before the check, the
            # same serialization the retired exclusive season lock
            # used to give this read for free.
            yield from steps_of(
                acquire_player_season_lock, connection, player_id, official_season_id
            )
            [summaries] = yield [Ask(
                """
                SELECT 1 FROM player_season_summaries
                WHERE player_id = %s AND official_season_id = %s
                """,
                "bigint, text", (player_id, official_season_id),
            )]
            refresh = bool(summaries)
        if refresh:
            materialize_player_season(
                connection,
                player_id=player_id,
                season_id=official_season_id,
            )


_LIVE_PROJECTION = f"""
SELECT
    battle.id,
    p.perspective,
    evidence.battle_timestamp,
    evidence.stars,
    evidence.destruction_percentage,
    evidence.army_share_code,
    evidence.reporter_trophies,
    evidence.opponent_trophies,
    evidence.attacker_gain,
    evidence.defender_loss,
    evidence.trophy_rule_version,
    battle.disagreement_state,
    source_row.outcome,
    source_row.failure_category,
    jsonb_build_object(
        'tag', CASE evidence.parser_version
            WHEN 'supercell-source-parser-v1'
                THEN source_row.source_json -> 'opponent' -> 'tag'
            ELSE source_row.source_json -> 'opponentPlayerTag'
        END,
        'name', CASE evidence.parser_version
            WHEN 'supercell-source-parser-v1'
                THEN source_row.source_json -> 'opponent' -> 'name'
            ELSE source_row.source_json -> 'opponentName'
        END
    )
FROM ({ranked_day_inputs.players_battles_sql("ranked_day_start = %(day)s")}) AS battle
JOIN battle_perspectives AS p
  ON p.battle_id = battle.id AND p.perspective = battle.side
JOIN battle_evidence AS evidence ON evidence.id = p.evidence_id
JOIN battle_source_rows AS source_row
  ON source_row.id = evidence.source_row_id
WHERE evidence.battle_timestamp >= %(since)s
  AND evidence.battle_timestamp < %(until)s
ORDER BY battle.id, p.perspective
"""
"""SQL: each saved report of the player ``%(player)s`` of a battle of the
day ``%(day)s`` timed from ``%(since)s`` to before ``%(until)s``, with the
battle's disagreement and the report's source row.

With the player's attacks and defenses in one OR, PostgreSQL whose
statistics knew no day after 16 December 2026 read all 94,182 battles of a
day to return one player's 16, in 78 ms."""


@stepped
def _enqueue_live_reconciliation(
    connection: Any,
    *,
    player_id: int,
    ranked_day_start: datetime,
    source_quality: dict[str, Any] | None,
) -> Steps:
    ranked_day = ranked_day_for(ranked_day_start)
    ranked_day_start = ranked_day.start.astimezone(UTC)
    [[(live,)]] = yield [Ask(
        "SELECT clock_timestamp() >= %s AND clock_timestamp() < %s",
        "timestamptz, timestamptz", (ranked_day.start, ranked_day.end),
    )]
    if not live:
        return
    since, until = domain.battle_window(ranked_day.start)
    [rows] = yield [Ask(
        _LIVE_PROJECTION, "timestamptz, bigint, timestamptz, timestamptz",
        {"day": ranked_day.start, "player": player_id, "since": since, "until": until},
    )]
    projection_rows = [
        {
            "battle_id": int(row[0]),
            "perspective": text_value(row[1]),
            "battle_timestamp": row[2].astimezone(UTC).isoformat(),
            "stars": int(row[3]),
            "destruction_percentage": int(row[4]),
            "army_share_code": text_value(row[5]),
            "reporter_trophies": (None if row[6] is None else int(row[6])),
            "opponent_trophies": (None if row[7] is None else int(row[7])),
            "attacker_gain": int(row[8]),
            "defender_loss": int(row[9]),
            "trophy_rule_version": text_value(row[10]),
            "disagreement_state": text_value(row[11]),
            "source_outcome": text_value(row[12]),
            "failure_category": (None if row[13] is None else text_value(row[13])),
            "opponent": row[14],
        }
        for row in rows
    ]
    projection = {
        "events": projection_rows,
        "source_quality": source_quality,
    }
    projection_hash = hashlib.sha256(
        json.dumps(
            projection,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode()
    ).hexdigest()
    yield from steps_of(
        _queue_live_day, connection, player_id, ranked_day_start,
        f"{RECONCILIATION_RULE_VERSION}:{projection_hash}", "live_battle_projection",
        projection_hash=projection_hash)


@stepped
def _queue_live_day(
    connection: Any, player_id: int, day_start: datetime, key: str, trigger: str,
    *, wait: timedelta = timedelta(0), **named: str,
) -> Steps:
    """Queue one more calculation of a day for the new battles, or the new
    result of the day before, that ``key`` names, due after ``wait``.

    A day usually waits in one live calculation at most (migration 0104).
    One not started reads them when it runs, and stays locked until they
    are saved; one a worker is starting is skipped, so they queue the next.
    At 09:42 on 12 Oct 2026, 62,519 waited for 10,696 player days."""
    day = day_start.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    yield [Save(
        f"""
        WITH waiting AS MATERIALIZED (
            SELECT job.id FROM python_processing_jobs_worker AS job
            WHERE job.work_type = 'reconcile_ranked_day' AND job.state = 'pending'
              AND job.priority = {PYTHON_LIVE_PRIORITY}
              AND job.input_json ->> 'player_id' = %(player)s
              AND job.input_json ->> 'ranked_day_start' = %(day)s
              AND job.deduplication_key LIKE 'reconcile:live:%%'
            LIMIT 1 FOR UPDATE SKIP LOCKED)
        INSERT INTO python_processing_jobs_worker (
            observation_id, work_type, deduplication_key, input_json,
            state, due_at, parser_version, processing_version,
            domain_rule_version, analytics_rule_version, priority
        ) SELECT NULL, 'reconcile_ranked_day', %(key)s, %(input)s, 'pending',
                 clock_timestamp() + %(wait)s, %(parser)s, %(processing)s, %(domain)s,
                 %(analytics)s, %(priority)s
        WHERE NOT EXISTS (SELECT FROM waiting)
        ON CONFLICT (deduplication_key) DO NOTHING
        """,
        {
            "player": str(int(player_id)),
            "day": day,
            "key": f"reconcile:live:{player_id}:{day}:{key}",
            "wait": wait,
            "input": Jsonb({"player_id": int(player_id), "ranked_day_start": day,
                            "trigger": trigger, **named}),
            "parser": DEFAULT_PARSER_VERSION,
            "processing": PROCESSING_VERSION,
            "domain": DOMAIN_RULE_VERSION,
            "analytics": ANALYTICS_RULE_VERSION,
            "priority": ended_day_priority(day_start),
        },
    )]


@stepped
def _enqueue_day_end_reconciliation(
    connection: Any, player_id: int, ranked_day: RankedDay
) -> Steps:
    """Queue one calculation of a day saved before
    DAY_END_RECALCULATION_DELAY after its Reset, or saved Live, due then.

    Every reading and battle saved by then can settle or disprove the day,
    and a player switched off during the Reset, such as one moved out of
    Legend I when a Season starts, gets no Reset reading and nothing else
    calculates the day again: on 2026-10-06 that left 2,037 ended Day 1
    results Live. So every such day is calculated once more, about 13,000 a
    Reset, and the job runs only when no other work waits, unless the day
    is settled by then (``queue_refresh.settled``).
    """
    day_text = ranked_day.start.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    yield [Save(
        """
        INSERT INTO python_processing_jobs_worker (
            observation_id, work_type, deduplication_key, input_json,
            state, due_at, parser_version, processing_version,
            domain_rule_version, analytics_rule_version, priority
        ) VALUES (
            NULL, 'reconcile_ranked_day', %s, %s, 'pending', %s,
            %s, %s, %s, %s, %s
        )
        ON CONFLICT (deduplication_key) DO NOTHING
        """,
        (
            f"reconcile:day-end:{player_id}:{day_text}:{RECONCILIATION_RULE_VERSION}",
            Jsonb(
                {
                    "player_id": int(player_id),
                    "ranked_day_start": day_text,
                    "trigger": "day_end",
                }
            ),
            ranked_day.end + DAY_END_RECALCULATION_DELAY,
            DEFAULT_PARSER_VERSION,
            PROCESSING_VERSION,
            DOMAIN_RULE_VERSION,
            ANALYTICS_RULE_VERSION,
            PYTHON_BACKFILL_PRIORITY,
        ),
    )]


def enqueue_reconciliation(
    database: Database,
    *,
    player_tag: str,
    day_start: datetime,
    now: datetime,
    request_key: str,
) -> int:
    del now  # Production jobs use the worker's current time at claim.
    normalized_tag = normalize_player_tag(player_tag)
    ranked_day = ranked_day_for(day_start)
    ranked_day_start = ranked_day.start.astimezone(UTC)
    ranked_day_start_text = ranked_day_start.strftime("%Y-%m-%dT%H:%M:%SZ")
    deduplication_key = (
        f"reconcile:{normalized_tag}:{ranked_day_start_text}:{request_key}"
    )
    with database.pool.connection() as connection:
        player = connection.execute(
            "SELECT id FROM players WHERE normalized_tag = %s",
            (normalized_tag,),
        ).fetchone()
        if player is None:
            raise ValueError(f"unknown reconciliation player {normalized_tag}")
        player_id = int(player[0])
        row = connection.execute(
            """
            INSERT INTO python_processing_jobs_worker (
                observation_id, work_type, deduplication_key, input_json,
                state, due_at, parser_version, processing_version,
                domain_rule_version, analytics_rule_version
            ) VALUES (
                NULL, 'reconcile_ranked_day', %s, %s,
                'pending', clock_timestamp(), %s, %s, %s, %s
            )
            ON CONFLICT (deduplication_key) DO UPDATE SET
                deduplication_key = EXCLUDED.deduplication_key
            RETURNING id
            """,
            (
                deduplication_key,
                Jsonb(
                    {
                        "player_id": player_id,
                        "ranked_day_start": ranked_day_start_text,
                    }
                ),
                DEFAULT_PARSER_VERSION,
                PROCESSING_VERSION,
                DOMAIN_RULE_VERSION,
                ANALYTICS_RULE_VERSION,
            ),
        ).fetchone()
        connection.commit()
        assert row is not None
        return int(row[0])
