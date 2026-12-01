from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from typing import Any

from . import loss_rule, reading_rule, reset_total
from .day_result import (
    TROPHY_RECONCILIATION_TOLERANCE,
    Confidence,
    DayState,
    ShieldState,
    assess,
    infer_shield,
)
from .domain import MAX_DAILY_ATTACKS, MAX_DAILY_DEFENSES, RankedDay
from .loss_rule import Landing, LossEvidence, StartCharge
from .profile import ProfileParseError, normalize_player_tag

# Version 3 freezes the selected battle-event projection (including the source
# opponent identity) in each ranked-day version. Version 2 records the complete
# formula and evidence boundary but could not reproduce the public event rows.
# Version 1 used an incomplete automatic-defense average and could infer a
# shield from counts.
RECONCILIATION_RULE_VERSION = "legend-ranked-day-reconciliation-v3"
BATTLE_EVENT_SERIALIZATION_VERSION = "legend-ranked-day-battle-events-v1"
BATTLE_LOG_MAX_ROWS = 50


@dataclass(frozen=True, slots=True)
class CoverageObservation:
    observed_at: datetime
    row_count: int
    battle_identities: tuple[str, ...]
    has_row_gap: bool
    observation_id: int | None = None
    valid: bool = True
    stale_window: bool = False
    unclassified_row_count: int = 0
    malformed_row_count: int = 0
    response_hash: str | None = None
    parser_version: str | None = None
    processing_version: str | None = None
    source_row_ids: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class BattleContribution:
    battle_identity: str
    lens: str
    trophy_amount: int
    # Some source adapters expose the signed award/change directly. When it is
    # present, it is the value used by reconciliation. Stars and destruction
    # are never used here to replace a source-provided value.
    source_trophy_change: int | None = None
    valid: bool = True
    failure_reason: str | None = None
    source_rule_version: str | None = None
    disagreement: bool = False
    source_observation_id: int | None = None
    source_evidence_id: int | None = None
    source_row_id: int | None = None
    source_observed_at: datetime | None = None
    battle_timestamp: datetime | None = None
    stars: int | None = None
    destruction_percentage: int | None = None
    army_share_code: str | None = None
    # The source row's battleTime: how many seconds the battle lasted, or None
    # for older rows, whose battleTime is the date.
    battle_seconds: int | None = None
    attacker_gain: int | None = None
    defender_loss: int | None = None
    # These values come from the selected battle_source_rows source_json. They
    # are copied into the ranked-day evidence before publication so later
    # profile changes cannot alter a historical event's opponent identity.
    opponent_tag: str | None = None
    opponent_name: str | None = None

    def __post_init__(self) -> None:
        if self.lens not in {"offense", "defense"}:
            raise ValueError("battle contribution lens must be offense or defense")

    @property
    def amount(self) -> int | None:
        value = (
            self.source_trophy_change
            if self.source_trophy_change is not None
            else self.trophy_amount
        )
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            return None
        return value


@dataclass(frozen=True, slots=True)
class PreviousRankedDay:
    complete: bool
    observed_defense_count: int
    observed_defense_loss: int
    shield_run_length: int
    coverage_complete: bool = True
    shield_state: str | None = None
    version_id: int | None = None
    ranked_day_start: datetime | None = None
    state: str | None = None
    confidence: str | None = None
    # The automatic defense loss that day's Reset reading had not yet applied
    # (see ``_settled_start``), and the Reset evidence the reading came from.
    unsettled_automatic_loss: int = 0
    end_baseline_id: int | None = None
    # That day's "no opponent, no battle" defense rows (see
    # ``ReconciliationInput``).
    zero_result_defense_slots: int = 0
    # How far a later reading settled that day's end Reset reading, which
    # the game had not finished crediting, and that day's automatic loss,
    # which may land after this day's first readings.
    reset_reading_correction: int = 0
    automatic_loss: int = 0
    # That day's end after its automatic loss, before any reset.
    final_trophies: int | None = None
    # That day's calculated end, after any weekly or Season reset, when its
    # battles and automatic loss are known: the next day's start when its
    # Reset reading cannot give one (see ``recalculate_ranked_day``).
    expected_next_start: int | None = None
    # Continuous battle logs and established counts, whether or not that
    # day's readings were usable; ``None`` keeps the older meaning, Complete
    # with continuous coverage.
    battles_known: bool | None = None


@dataclass(frozen=True, slots=True)
class ReconciliationInput:
    ranked_day: RankedDay
    now: datetime
    start_baseline_id: int | None
    end_baseline_id: int | None
    start_trophies: int | None
    next_start_trophies: int | None
    coverage_observations: tuple[CoverageObservation, ...]
    contributions: tuple[BattleContribution, ...]
    previous_day: PreviousRankedDay | None
    boundary_kind: str | None
    season_anchor_valid: bool
    # The battle-log responses that the start and end reset-baseline sweeps
    # selected. A sweep requests its endpoints after the 05:00 UTC boundary,
    # so these observations are normally observed after the ranked-day
    # boundary timestamps; the continuity chain is bound to these exact
    # observation identities, not to boundary-time comparisons.
    start_baseline_battle_log_observation_id: int | None = None
    end_baseline_battle_log_observation_id: int | None = None
    # None preserves the original seam's meaning: an existing baseline ID is
    # accepted. False is explicit incomplete reset evidence.
    start_baseline_complete: bool | None = None
    end_baseline_complete: bool | None = None
    player_eligible: bool = True
    perspective_disagreement: bool = False
    malformed_evidence: bool = False
    unclassified_evidence: bool = False
    start_baseline_evidence: dict[str, Any] = field(default_factory=dict)
    end_baseline_evidence: dict[str, Any] = field(default_factory=dict)
    parser_version: str | None = None
    processing_version: str | None = None
    domain_rule_version: str | None = None
    season_anchor_rule_version: str | None = None
    trophy_allocation_rule_versions: tuple[str, ...] = ()
    # A Season's first Legend day, whose day before belongs to the previous
    # Season.
    season_first_day: bool = False
    # The day's "no opponent, no battle" Legend rows: not battles, but the
    # game counts each as a used attack or defense, with no loss, when it
    # charges the automatic defense loss.
    zero_result_attack_slots: int = 0
    zero_result_defense_slots: int = 0
    # Every other profile read from the day's start Reset to the next Reset after its
    # end that can judge it (``reading_rule``), the day before's and new day's battles,
    # the first report of a new-day battle only the opponent has, from when an unreadable
    # row leaves no reading usable, and until when logs cover readings from the Reset on.
    readings: tuple[reading_rule.Reading, ...] = ()
    previous_day_contributions: tuple[BattleContribution, ...] = ()
    new_day_contributions: tuple[BattleContribution, ...] = ()
    first_unshown_report: datetime | None = None
    unreadable_from: datetime | None = None
    covered_until: datetime | None = None
    # The latest report of a battle of the day only the opponent has
    # reported: the player's own log may not hold it yet.
    day_unshown_report: datetime | None = None
    # Whether the day before's automatic loss came off this day's start: as
    # the day before's result says (``_settled_start``), else the other way
    # (``loss_rule.other_start``).
    start_charged: StartCharge = StartCharge.AS_RESULT_SAYS
    # Whether the day starts from the weekly raise to 5,000 that the day
    # before's result could not give (``reconcile_ranked_day``).
    weekly_raise: bool = False
    # The next day's saved start, when that day ended proven from this day's
    # end Reset reading (``loss_rule.next_day_landing``).
    next_day_start: int | None = None
    # The attacker's report, the attack's end, of each defense reported in
    # the last minutes before the day's end or in the next day, by battle
    # (``reset_total``, ``_effects``).
    attack_ends: Mapping[str, datetime] = field(default_factory=dict)
    # The newest reading at or before the day's start Reset, when none from
    # the day can be its old reading (``reset_total``).
    older_reading: reading_rule.Reading | None = None

    def __post_init__(self) -> None:
        if self.boundary_kind not in {None, "weekly", "season"}:
            raise ValueError("boundary kind must be weekly, season, or None")


@dataclass(frozen=True, slots=True)
class ReconciliationResult:
    state: DayState
    confidence: Confidence
    attack_count: int
    defense_count: int
    attack_trophy_gain: int
    observed_defense_loss: int
    automatic_defense_loss: int | None
    automatic_defense_evidence_state: LossEvidence
    boundary_adjustment: int
    boundary_adjustment_type: str | None
    final_trophies_before_reset: int | None
    shield_state: ShieldState
    shield_duration_days: int | None
    coverage_complete: bool
    failure_reasons: tuple[str, ...]
    reconciliation_rule_version: str = RECONCILIATION_RULE_VERSION
    net_trophy_change: int | None = None
    observed_trophy_change: int | None = None
    observed_boundary_adjustment: int | None = None
    expected_next_start_trophies: int | None = None
    unexplained_residual: int | None = None
    formula_components: dict[str, Any] = field(default_factory=dict)
    shield_evidence: dict[str, Any] = field(default_factory=dict)
    input_evidence: dict[str, Any] = field(default_factory=dict)
    # The day's starting trophies: the Reset reading, less the previous day's
    # unsettled automatic defense loss when that reading predates it.
    start_trophies: int | None = None
    # The next day's starting trophies: the end Reset reading, less this
    # day's unsettled automatic defense loss, the loss the reading had not
    # yet applied.
    next_start_trophies: int | None = None
    unsettled_automatic_loss: int = 0

    @property
    def attack_gain(self) -> int:
        return self.attack_trophy_gain

    @property
    def defense_loss(self) -> int:
        return self.observed_defense_loss


# Any of these means the battle logs may have missed a battle.
COVERAGE_GAP_REASONS = frozenset(
    {
        "missing_start_battle_log_baseline",
        "missing_end_battle_log_baseline",
        "battle_log_row_gap",
        "battle_log_overlap_gap",
        "battle_log_stale_window",
        "battle_log_row_count_exceeds_fifty",
        "unclassified_rows",
    }
)
DISPUTED_BATTLE_REASONS = frozenset(
    {"perspective_disagreement", "duplicate_contribution_disagreement"}
)


def all_battles_recorded(
    attack_count: int | None, defense_count: int | None, reasons: Iterable[Any]
) -> bool:
    """The game allows 8 attacks and 8 defenses a day, so with all 16 recorded
    and undisputed none can be missing, and 8 defenses leave no automatic
    defense loss."""
    return (
        attack_count == MAX_DAILY_ATTACKS
        and defense_count == MAX_DAILY_DEFENSES
        and not any(
            isinstance(reason, str) and reason in DISPUTED_BATTLE_REASONS
            for reason in reasons
        )
    )


def day_totals_supported(
    coverage_complete: bool,
    attack_count: int | None,
    defense_count: int | None,
    reasons: Iterable[Any],
) -> bool:
    """Whether a day's EOD and net change can be shown. A battle missing from
    the logs is missing from the sums too, so the total would look exact while
    being wrong."""
    return coverage_complete or all_battles_recorded(
        attack_count, defense_count, reasons
    )


def reconcile_ranked_day(data: ReconciliationInput) -> ReconciliationResult:
    """The day's result. The game takes the day before's automatic loss 7 to
    12 minutes after the Reset in 7,532 of 7,541 days (5 to 13 October
    2026), later in 9, and sometimes never: no time shows whether a reading
    came before it. A day that its own readings do not prove from the start
    the day before's result gives is tried from the other, and takes it
    only if they prove it there (``_proven``). A loss that never landed
    fits every reading of a day as still to land, so only the day's end can
    tell. A stale reading (``reading_rule.judge``) is set aside only when,
    without that, a reading fits neither start: in simulated days, setting
    it aside first proved some from the wrong start. A day from a Monday
    Reset whose day before gave no next start, as an unfinished one does,
    that fails from every start below 5,000 is tried from the weekly raise
    to it too (``_raise_untried``), taken only if its readings prove it: 27
    such days on 10 November 2026 missed exactly the raise."""
    other = loss_rule.other_start(data)
    starts = [replace(data, start_charged=start)
              for start in (StartCharge.AS_RESULT_SAYS, other) if start is not None]
    raises = [replace(item, weekly_raise=True) for item in starts if _raise_untried(item)]
    for stale in (False, True):
        tried: list[ReconciliationResult] = []
        for item in (*starts, *raises):
            if item.weekly_raise and not any(result.state is DayState.INCONSISTENT for result in tried):
                break
            result = _reconcile(item, stale=stale)
            if _proven(result):
                return result
            tried.append(result)
        if not stale and not any(result.state is DayState.INCONSISTENT for result in tried):
            return tried[0]
    return tried[0]


def _raise_untried(data: ReconciliationInput) -> bool:
    """Whether an ended day from a Monday Reset, not a Season's first,
    starts below 5,000 with no next start from the day before to raise
    (``_settled_start``): the game raised it if it stayed in Legend I."""
    previous, start = data.previous_day, _settled_start(data)[0]
    return data.now >= data.ranked_day.end and data.ranked_day.start.weekday() == 0 and not (
        data.season_first_day or previous and previous.expected_next_start is not None
    ) and start is not None and start < 5000


def _proven(result: ReconciliationResult) -> bool:
    """A Complete day whose end a reading proves exactly, or cleanly before a reset."""
    return result.state is DayState.COMPLETE and (
        result.confidence is Confidence.EXACT or (result.input_evidence.get("end_reading") or {}).get("clean") is True)


def _reconcile(data: ReconciliationInput, *, stale: bool) -> ReconciliationResult:
    failures: list[str] = []
    malformed_evidence = data.malformed_evidence
    if data.malformed_evidence:
        failures.append("malformed_evidence")
    if data.unclassified_evidence:
        failures.append("unclassified_rows")
    inconsistent_evidence = data.perspective_disagreement
    if data.perspective_disagreement:
        failures.append("perspective_disagreement")

    coverage_complete, coverage_evidence, coverage_malformed = _coverage_is_continuous(
        data, failures
    )
    malformed_evidence = malformed_evidence or coverage_malformed

    (
        contributions,
        contribution_evidence,
        contribution_reasons,
        contribution_malformed,
        contribution_inconsistent,
    ) = _deduplicate_contributions(data.contributions)
    failures.extend(contribution_reasons)
    malformed_evidence = malformed_evidence or contribution_malformed
    inconsistent_evidence = inconsistent_evidence or contribution_inconsistent

    offenses = tuple(item for item in contributions if item.lens == "offense")
    defenses = tuple(item for item in contributions if item.lens == "defense")
    attack_count = len(offenses)
    defense_count = len(defenses)
    attack_gain = sum(item.amount or 0 for item in offenses)
    defense_loss = sum(item.amount or 0 for item in defenses)

    if attack_count > MAX_DAILY_ATTACKS:
        failures.append("attack_count_exceeds_eight")
    if defense_count > MAX_DAILY_DEFENSES:
        failures.append("defense_count_exceeds_eight")
    if not (coverage_complete or malformed_evidence) and all_battles_recorded(
            attack_count, defense_count, failures):
        coverage_complete, failures = True, [r for r in failures if r not in COVERAGE_GAP_REASONS]

    automatic_loss, automatic_state = loss_rule.adjustment(
        data,
        coverage_complete=coverage_complete,
        attack_count=attack_count,
        defense_count=defense_count,
        observed_defense_loss=defense_loss,
        failures=failures,
    )
    start_trophies, start_unsettled_loss, start_correction = _settled_start(data)
    next_start_trophies = data.next_start_trophies
    unsettled_loss = 0
    reading_correction = 0
    landed: Landing | None = None
    never_landed = 0
    battles_after_reading: tuple[str, ...] = ()
    verdict: reading_rule.Verdict | None = None
    later_reading_at: datetime | None = None
    end_reading_evidence: dict[str, Any] | None = None

    ended = data.now >= data.ranked_day.end
    # The Season rule can start Day 1 without a saved Reset reading, and the
    # day before's calculated end can start any other day whose reading
    # cannot; both are calculations, not readings.
    start_source = data.start_baseline_evidence.get("start_trophies_source")
    season_rule_start = start_source == "season_rule"
    chain_start = start_source == "previous_day_end"
    start_proven = (
        season_rule_start
        or data.season_first_day
        or (
            data.previous_day is not None
            and data.previous_day.complete
            and data.previous_day.end_baseline_id == data.start_baseline_id
        )
    )
    start_available = _baseline_available(
        data.start_baseline_id is not None or season_rule_start or chain_start,
        data.start_trophies,
        data.start_baseline_complete,
        "start",
        failures,
    )
    official_end = "official_final_trophies" in data.end_baseline_evidence
    end_available = _baseline_available(
        data.end_baseline_id is not None or official_end
        or data.end_baseline_evidence.get("start_trophies_source") == "season_rule",
        data.next_start_trophies,
        data.end_baseline_complete,
        "end",
        failures,
    )
    if not data.season_anchor_valid:
        failures.append("season_anchor_conflict")
    if not data.player_eligible:
        failures.append("player_not_eligible")

    final_trophies: int | None = None
    net_trophy_change: int | None = None
    observed_trophy_change: int | None = None
    boundary_adjustment = 0
    boundary_type: str | None = None
    observed_boundary_adjustment: int | None = None
    expected_next: int | None = None
    residual: int | None = None
    # A Season reset, or the weekly raise for a total at or below 5,000, makes the next start
    # 5,000 whatever the day ended on: that reading proves neither the end total nor the loss.
    end_hidden_by_reset = False

    # Readings during the day (reading_rule.contradiction_during_day); a pre-reset Day 1 shows the official total.
    previous = None if data.season_first_day or season_rule_start else data.previous_day
    reset = data.season_first_day and (data.start_baseline_evidence.get("official_final_trophies")
                                       or data.previous_day and data.previous_day.final_trophies)
    raised = previous and (previous.final_trophies or 5000) < 5000 == start_trophies
    unraised = _settled_start(replace(data, weekly_raise=False))[0] if data.weekly_raise else None
    earlier = _deduplicate_contributions(data.previous_day_contributions)[0] if previous else ()
    during, history, proof = reading_rule.contradiction_during_day(
        data.readings, day_start=data.ranked_day.start, reset_at=data.ranked_day.end,
        start=unraised if unraised is not None else previous.final_trophies if raised else reset or start_trophies,
        pending_loss=previous.automatic_loss if previous and data.start_charged is not StartCharge.NOT_CHARGED else 0,
        reset=bool(reset),
        day_effects=_effects(contributions), earlier=_effects(earlier),
        floor=5000 if raised or reset or data.ranked_day.start.weekday() == 0 else None,
        unshown=data.day_unshown_report, stale=stale,
    ) if ended and coverage_complete and start_trophies is not None and start_available and not (
        malformed_evidence or inconsistent_evidence) else (None, None, None)
    automatic_value_known = automatic_state is not LossEvidence.UNKNOWN
    # What a reading may show from the end Reset on: the day's end before its loss, or
    # after it raised to 5,000 on a Monday or reset to it at a Season's end, either of
    # which can land after the Reset; the official Season-end total shows only the end.
    possible = loss_rule.possible_losses(data, attack_count, defense_count, defense_loss)
    ledger: dict[str, Any] = {
        "loss_candidates": () if official_end and automatic_loss else
        loss_rule.loss_candidates(automatic_loss, automatic_state, possible),
        "loss_certain": automatic_state is LossEvidence.CALCULATED and bool(automatic_loss) and not official_end,
        "day_effects": () if official_end else _effects(contributions, data.attack_ends),
        "new_day_effects": () if official_end else _effects(
            _deduplicate_contributions(data.new_day_contributions)[0], data.attack_ends),
        "floor": 5000 if data.boundary_kind in {"weekly", "season"} else None,
        "reset": data.boundary_kind == "season",
    }
    # Every reading from the end Reset on judges a clean, ended day (reading_rule), even one
    # with no defense whose player dropped out of Legend I: its end before the loss is known.
    judged = ended and coverage_complete and not (malformed_evidence or inconsistent_evidence) and all(
        reason in {"missing_end_baseline", "automatic_defense_basis_unavailable"} for reason in failures)
    # One hidden by a reset a reading can only contradict.
    proof_rule: dict[str, Any] | None = {
        "readings": _readings(replace(data, readings=(), unreadable_from=None, covered_until=None)
                              if official_end else data),
        "reset_at": data.ranked_day.end, "start_proven": start_proven, **ledger, "history": history,
        "unknown_from": None if official_end else data.first_unshown_report, "proof": proof,
        "stale": stale,
    } if judged and start_available else None
    if start_available and automatic_value_known:
        assert start_trophies is not None
        final_trophies = (
            start_trophies + attack_gain - defense_loss - (automatic_loss or 0)
        )
        net_trophy_change = final_trophies - start_trophies
        if data.next_start_trophies is not None:
            observed_trophy_change = data.next_start_trophies - start_trophies

        if data.boundary_kind == "season" or (
            data.boundary_kind == "weekly" and final_trophies < 5000
        ):
            boundary_adjustment = 5000 - final_trophies
            boundary_type = f"{data.boundary_kind}_reset"
        end_hidden_by_reset = data.boundary_kind == "season" or (
            data.boundary_kind == "weekly" and final_trophies <= 5000
        )
        expected_next = final_trophies + boundary_adjustment

        rule = {"end_before_loss": expected_next if official_end else final_trophies + (automatic_loss or 0),
                **ledger}
        verdict = reading_rule.decide(end_before_loss=rule["end_before_loss"], **proof_rule) if (
            proof_rule is not None) else None
        if verdict is not None and verdict.outcome == "verified" and verdict.loss in possible and (
                data.boundary_kind == "weekly" and final_trophies - verdict.loss <= 5000):
            automatic_loss, automatic_state, final_trophies = verdict.loss, LossEvidence.CALCULATED, final_trophies - verdict.loss
            net_trophy_change, boundary_adjustment, boundary_type = final_trophies - start_trophies, 5000 - final_trophies, "weekly_reset"
            expected_next, end_hidden_by_reset = 5000, True
        if end_available and data.next_start_trophies is not None:
            residual = data.next_start_trophies - expected_next
            reset = next((item for item in _readings(data) if item.reset_reading), None)
            # A late Reset reading may already show new-day battles, landed or in flight.
            judged = reading_rule.judge(reset, **rule) if (
                end_hidden_by_reset and residual and reset is not None) else None
            if judged is not None and judged.matched:
                reading_correction, residual, next_start_trophies = -residual, 0, expected_next
                observed_trophy_change = next_start_trophies - start_trophies
        if end_hidden_by_reset and verdict is not None and verdict.outcome != "contradicted":
            end_reading_evidence = reading_rule.unraised_end(verdict) if data.boundary_kind == "weekly" else None
            verdict = None
        if verdict is not None and verdict.outcome == "verified":
            assert verdict.reading is not None
            if verdict.loss in possible:
                # The game can charge a day with no used defense slots the
                # automatic loss for all 8, or charge it nothing; its battles
                # do not say which. On 6 October 2026, 3 such days lost
                # exactly this (304, 272 and 248) and 86 kept their trophies.
                # A first Legend day with fewer attacks than defenses is the
                # same (``loss_rule.possible_losses``). Only a reading showing
                # the charge takes it.
                automatic_loss = verdict.loss
                automatic_state = LossEvidence.CALCULATED
                final_trophies -= verdict.loss
                net_trophy_change = final_trophies - start_trophies
                expected_next = final_trophies + boundary_adjustment
            if automatic_loss in rule["loss_candidates"] and not verdict.loss:
                # The reading came before the loss landed: the day's end is
                # calculated and the next day starts from the reading less it.
                # 589, 998 and 2,889 days at the 2, 3 and 5 October 2026 Resets.
                unsettled_loss = automatic_loss
            next_start_trophies = expected_next
            observed_trophy_change = next_start_trophies - start_trophies
            if data.next_start_trophies is not None:
                # What the Reset reading was short of: credits that had not
                # landed, a loss it was read before, or new-day battles it showed.
                reading_correction = (
                    expected_next + unsettled_loss - data.next_start_trophies
                )
            if verdict.reading.reset_reading:
                battles_after_reading = verdict.missed
            else:
                later_reading_at = verdict.reading.read_at
            residual = 0
            failures = [reason for reason in failures if reason != "missing_end_baseline"]
            end_available = True
        elif verdict is not None and verdict.outcome == "contradicted":
            # The saved residual is the Reset reading's, less what it was found
            # to show above, so the saved next start still adds up; the
            # contradicting reading's own is kept with that reading.
            residual = next_start_trophies - expected_next if next_start_trophies is not None else None
            failures = [reason for reason in failures if reason != "missing_end_baseline"]
            failures.append("trophy_equation_mismatch")
        elif verdict is not None and data.next_start_trophies is not None:
            residual = None
            failures.append("end_reading_unverified")
        elif residual is not None and abs(residual) > TROPHY_RECONCILIATION_TOLERANCE:
            failures.append("trophy_equation_mismatch")
        landed = loss_rule.next_day_landing(data, automatic_loss, unsettled_loss, next_start_trophies)
        if landed is Landing.NEVER:
            assert automatic_loss is not None and next_start_trophies is not None
            final_trophies, expected_next = final_trophies + automatic_loss, expected_next + automatic_loss
            net_trophy_change, next_start_trophies = final_trophies - start_trophies, expected_next
            never_landed, automatic_loss, unsettled_loss = automatic_loss, 0, 0
        elif landed is Landing.LATE:
            assert automatic_loss is not None and next_start_trophies is not None
            next_start_trophies, unsettled_loss = next_start_trophies - automatic_loss, automatic_loss
            residual = None if residual is None else next_start_trophies - expected_next
        if landed is not None:
            observed_trophy_change = next_start_trophies - start_trophies
        if verdict is not None and verdict.reading is not None:
            end_reading_evidence = {
                "read_at": verdict.reading.read_at.isoformat(),
                "trophies": verdict.reading.trophies,
                "outcome": verdict.outcome,
                "exact": verdict.exact,
                "new_day_change": verdict.new_day_change,
                "clean": verdict.clean,
                **({"residual": verdict.residual} if verdict.residual is not None else {}),
                **({"lagged_credits": list(verdict.lagged)} if verdict.lagged else {}),
            }
        if next_start_trophies is not None:
            observed_boundary_adjustment = next_start_trophies - final_trophies
        if (
            residual == 0
            and automatic_loss is not None
            and automatic_state is LossEvidence.CALCULATED
            and not end_hidden_by_reset
            and not unsettled_loss
        ):
            # The readings isolate the calculated settlement loss.
            automatic_state = LossEvidence.CONFIRMED
    elif automatic_value_known and loss_rule.next_day_landing(
            data, automatic_loss, 0, next_start_trophies) is Landing.LATE:
        # With no start the day takes its Reset reading as is: the next
        # day's proven start says its loss landed after it.
        assert automatic_loss is not None and next_start_trophies is not None
        landed, unsettled_loss = Landing.LATE, automatic_loss
        next_start_trophies -= automatic_loss
    if during is not None and during.reading is not None:
        failures.append("trophy_equation_mismatch")
        end_reading_evidence = {**(end_reading_evidence or {}), "during_day": {
            "read_at": during.reading.read_at.isoformat(),
            "trophies": during.reading.trophies, "residual": during.residual}}

    if not day_totals_supported(coverage_complete, attack_count, defense_count, failures):
        # The equation check above has already recorded any mismatch it found.
        final_trophies = None
        net_trophy_change = None
        boundary_adjustment = 0
        boundary_type = None
        observed_boundary_adjustment = None
        expected_next = None
        residual = None

    if not ended:
        shield_state, shield_duration, shield_evidence = infer_shield(
            data,
            ended=False,
            attack_count=attack_count,
            defense_count=defense_count,
            coverage_complete=coverage_complete,
            start_trophies=start_trophies,
            final_trophies=final_trophies,
            residual=residual,
            automatic_state=automatic_state,
            start_available=start_available,
            end_available=end_available,
            previous=data.previous_day,
        )
        state, confidence = assess(ended=False)
        return ReconciliationResult(
            state=state,
            confidence=confidence,
            attack_count=attack_count,
            defense_count=defense_count,
            attack_trophy_gain=attack_gain,
            observed_defense_loss=defense_loss,
            automatic_defense_loss=automatic_loss,
            automatic_defense_evidence_state=automatic_state,
            boundary_adjustment=0,
            boundary_adjustment_type=None,
            start_trophies=start_trophies,
            next_start_trophies=next_start_trophies,
            final_trophies_before_reset=None,
            shield_state=shield_state,
            shield_duration_days=shield_duration,
            coverage_complete=coverage_complete,
            failure_reasons=tuple(dict.fromkeys(failures)),
            net_trophy_change=None,
            observed_trophy_change=None,
            observed_boundary_adjustment=None,
            expected_next_start_trophies=None,
            unexplained_residual=None,
            unsettled_automatic_loss=0,
            formula_components=_formula_components(
                data,
                start_trophies=start_trophies,
                start_unsettled_loss=start_unsettled_loss,
                start_correction=start_correction,
                attack_gain=attack_gain,
                defense_loss=defense_loss,
                automatic_loss=automatic_loss,
                final_trophies=None,
                boundary_adjustment=0,
                expected_next=None,
                next_start_trophies=next_start_trophies,
                residual=None,
                unsettled_loss=0,
                reading_correction=0,
            ),
            shield_evidence=shield_evidence,
            input_evidence=_input_evidence(
                data,
                coverage_evidence=coverage_evidence,
                contribution_evidence=contribution_evidence,
            ),
        )

    shield_state, shield_duration, shield_evidence = infer_shield(
        data,
        ended=True,
        attack_count=attack_count,
        defense_count=defense_count,
        coverage_complete=coverage_complete,
        start_trophies=start_trophies,
        final_trophies=final_trophies,
        residual=residual,
        automatic_state=automatic_state,
        start_available=start_available,
        end_available=end_available,
        previous=data.previous_day,
    )
    if shield_state is ShieldState.UNKNOWN and coverage_complete is False:
        # The coverage reasons already carry the precise cause. This marker is
        # useful to consumers that only inspect the shield evidence state.
        shield_evidence.setdefault("unknown_reason", "coverage_incomplete")

    if net_trophy_change is None and all_battles_recorded(
        attack_count, defense_count, failures
    ):
        # Without a usable start, the recorded battles alone give the day's
        # result.
        net_trophy_change = attack_gain - defense_loss

    unique_failures = tuple(dict.fromkeys(failures))
    state, confidence = assess(
        ended=True,
        malformed=malformed_evidence,
        inconsistent=inconsistent_evidence,
        failures=unique_failures,
        coverage_complete=coverage_complete,
        start_available=start_available,
        end_available=end_available,
        shield=shield_state,
        calculated=bool(
            end_hidden_by_reset
            # A start from the day before's end is a calculation. One from the
            # Season rule is the game's own rule, so it is known exactly.
            or chain_start
            # The reading predates the loss, so the day's end is calculated.
            or unsettled_loss
            # A reading in a battle's landing span, read the one way that fits.
            or (verdict is not None and verdict.outcome == "verified" and not verdict.exact)
        ),
    )
    end_before_loss = None if final_trophies is None else final_trophies + (automatic_loss or 0)
    # Nothing else fails, not even a reading during the day.
    dropped = loss_rule.dropped_without_defense(data, defense_count) and proof_rule is not None and set(
        unique_failures) <= {"missing_end_baseline", "automatic_defense_basis_unavailable"}
    if dropped:
        # The day's end before its unknown loss; the EOD stays unknown. As for a day whose
        # loss is known (``reconcile_ranked_day``), a stale reading is set aside only when,
        # without that, a reading contradicts it.
        assert start_trophies is not None
        end_before_loss = start_trophies + attack_gain - defense_loss
        if not stale and reading_rule.decide(
                end_before_loss=end_before_loss, **proof_rule).outcome == "contradicted":
            proof_rule = {**proof_rule, "stale": True}
    at_reset = _reset_total(
        data, contributions, state=state, failures=unique_failures, coverage_complete=coverage_complete,
        final_trophies=final_trophies, end_before_loss=end_before_loss,
        # A reading during the day that contradicts it leaves no end to prove.
        end_proof=None if during is not None and during.reading is not None else proof_rule,
        # A dropped day's readings prove only its own end: a reading side
        # resting on an old reading that lags its battles can match readings
        # still lagging them.
        ledger=ledger if automatic_value_known else None,
    )

    return ReconciliationResult(
        state=state,
        confidence=confidence,
        attack_count=attack_count,
        defense_count=defense_count,
        attack_trophy_gain=attack_gain,
        observed_defense_loss=defense_loss,
        automatic_defense_loss=automatic_loss,
        automatic_defense_evidence_state=automatic_state,
        boundary_adjustment=boundary_adjustment,
        boundary_adjustment_type=boundary_type,
        start_trophies=start_trophies,
        next_start_trophies=next_start_trophies,
        final_trophies_before_reset=final_trophies,
        shield_state=shield_state,
        shield_duration_days=shield_duration,
        coverage_complete=coverage_complete,
        failure_reasons=tuple(dict.fromkeys(unique_failures)),
        net_trophy_change=net_trophy_change,
        observed_trophy_change=observed_trophy_change,
        observed_boundary_adjustment=observed_boundary_adjustment,
        expected_next_start_trophies=expected_next,
        unexplained_residual=residual,
        unsettled_automatic_loss=unsettled_loss,
        formula_components=_formula_components(
            data,
            start_trophies=start_trophies,
            start_unsettled_loss=start_unsettled_loss,
            start_correction=start_correction,
            attack_gain=attack_gain,
            defense_loss=defense_loss,
            automatic_loss=automatic_loss,
            final_trophies=final_trophies,
            boundary_adjustment=boundary_adjustment,
            expected_next=expected_next,
            next_start_trophies=next_start_trophies,
            residual=residual,
            unsettled_loss=unsettled_loss,
            reading_correction=reading_correction,
            battles_after_reading=battles_after_reading,
            later_reading_at=later_reading_at,
            next_day=None if landed is None else (data.next_day_start, never_landed),
            reset_total=at_reset.evidence(),
        ),
        shield_evidence=shield_evidence,
        input_evidence=_input_evidence(
            data,
            coverage_evidence=coverage_evidence,
            contribution_evidence=contribution_evidence,
            end_reading=end_reading_evidence,
        ),
    )


def _settled_start(data: ReconciliationInput) -> tuple[int | None, int, int]:
    """The day's starting trophies, what was taken off the Reset reading,
    and what a later reading added to it.

    The previous day's result can say its end reading, this day's start
    reading, came before the game applied its automatic defense loss,
    whatever that day's state: a reading disagreeing does not change its
    battles. The day then starts from the reading less that loss, as the
    player did once it landed. On 2 October 2026 that explained 728 of 733
    next days whose start was too high and a later reading could check;
    from 5 to 13 October 2026, 266 days after one not Complete started too
    high without it. It can instead say a later reading settled the Reset
    reading; the day then starts from that. ``start_charged`` takes the loss
    off, or not, whatever it says. A start taken from the day before's
    calculated end already has both. A Monday after a day the weekly raise
    takes to 5,000 starts there, whatever its Reset reading shows, as does
    one tried from the raise (``weekly_raise``).
    """
    previous = data.previous_day
    start, loss, correction = data.start_trophies, 0, 0
    if loss_rule.reading_start(data):
        assert previous is not None and data.start_trophies is not None
        loss = {StartCharge.AS_RESULT_SAYS: previous.unsettled_automatic_loss,
                StartCharge.CHARGED: previous.automatic_loss,
                StartCharge.NOT_CHARGED: 0}[data.start_charged]
        correction = previous.reset_reading_correction
        start = data.start_trophies - loss + correction
    if start is not None and (data.weekly_raise or previous and previous.expected_next_start == 5000) and (
            data.ranked_day.start.weekday() == 0 and not data.season_first_day):
        start, correction = 5000, correction + 5000 - start
    return start, loss, correction


def _reset_total(
    data: ReconciliationInput, contributions: tuple[BattleContribution, ...], *, state: DayState,
    failures: tuple[str, ...], coverage_complete: bool, final_trophies: int | None,
    end_before_loss: int | None, end_proof: dict[str, Any] | None, ledger: dict[str, Any] | None,
) -> reset_total.ResetTotal:
    """The ended day's Reset total (``reset_total``), from its counted
    battles and its newest trustworthy reading at or before the Reset;
    ``end_proof`` is the rule the day's own end was judged by, ``None``
    when none was, and ``ledger`` what a reading may show from the end
    Reset on, ``None`` when the automatic loss is not known."""
    official = data.end_baseline_evidence.get("official_final_trophies")
    old = max((reading for reading in data.readings if reading.read_at <= data.ranked_day.end
               and not reading.confirm_only), key=lambda reading: reading.read_at,
              default=data.older_reading)
    return reset_total.reset_total(
        reset_at=data.ranked_day.end, day_start=data.ranked_day.start, state=state,
        failure_reasons=failures,
        end_before_loss=end_before_loss, eod=final_trophies,
        season_end=data.boundary_kind == "season" or official is not None,
        official_final=None if official is None else int(official),
        battles=[reset_total.Battle(
            -(item.amount or 0) if item.lens == "defense" else item.amount or 0,
            item.battle_timestamp, item.lens == "defense", item.disagreement,
            data.attack_ends.get(item.battle_identity),
        ) for item in contributions],
        battles_usable=coverage_complete and not DISPUTED_BATTLE_REASONS & set(failures) and all(
            item.battle_timestamp is not None and not item.disagreement for item in contributions),
        old_reading=old, end_proof=end_proof,
        reading_proof=None if ledger is None else {
            "readings": _readings(data), "reset_at": data.ranked_day.end, **ledger,
            "unknown_from": data.first_unshown_report},
    )


def _deduplicate_contributions(
    contributions: tuple[BattleContribution, ...],
) -> tuple[
    tuple[BattleContribution, ...],
    list[dict[str, Any]],
    list[str],
    bool,
    bool,
]:
    by_key: dict[tuple[str, str], BattleContribution] = {}
    evidence: list[dict[str, Any]] = []
    reasons: list[str] = []
    malformed = False
    inconsistent = False
    for contribution in contributions:
        amount = contribution.amount
        if not contribution.valid or not contribution.battle_identity or amount is None:
            malformed = True
            reasons.append(contribution.failure_reason or "malformed_contribution")
            evidence.append(_contribution_evidence(contribution, included=False))
            continue
        key = (contribution.battle_identity, contribution.lens)
        previous = by_key.get(key)
        if previous is not None:
            if previous.amount != amount or contribution.disagreement:
                inconsistent = True
                reasons.append("duplicate_contribution_disagreement")
            evidence.append(
                _contribution_evidence(
                    contribution,
                    included=False,
                    duplicate_of=previous.battle_identity,
                )
            )
            continue
        by_key[key] = contribution
        evidence.append(_contribution_evidence(contribution, included=True))
        if contribution.disagreement:
            inconsistent = True
            reasons.append("perspective_disagreement")
    return (
        tuple(by_key[key] for key in sorted(by_key)),
        evidence,
        list(dict.fromkeys(reasons)),
        malformed,
        inconsistent,
    )


def _contribution_evidence(
    contribution: BattleContribution,
    *,
    included: bool,
    duplicate_of: str | None = None,
) -> dict[str, Any]:
    return {
        "battle_identity": contribution.battle_identity,
        "lens": contribution.lens,
        "source_trophy_change": contribution.source_trophy_change,
        "trophy_amount": contribution.trophy_amount,
        "amount_used": contribution.amount,
        "source_rule_version": contribution.source_rule_version,
        "included": included,
        "duplicate_of": duplicate_of,
        "valid": contribution.valid,
        "failure_reason": contribution.failure_reason,
        "disagreement": contribution.disagreement,
        "source_observation_id": contribution.source_observation_id,
        "source_evidence_id": contribution.source_evidence_id,
        "source_row_id": contribution.source_row_id,
        "source_observed_at": (
            contribution.source_observed_at.isoformat()
            if contribution.source_observed_at is not None
            else None
        ),
        "battle_timestamp": (
            contribution.battle_timestamp.isoformat()
            if contribution.battle_timestamp is not None
            else None
        ),
        "stars": contribution.stars,
        "destruction_percentage": contribution.destruction_percentage,
        "army_share_code": contribution.army_share_code,
        "attacker_gain": contribution.attacker_gain,
        "defender_loss": contribution.defender_loss,
        "opponent_tag": contribution.opponent_tag,
        "opponent_name": contribution.opponent_name,
    }


def serialize_ranked_day_battles(
    contributions: Iterable[BattleContribution | Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Serialize selected ranked-day evidence as canonical battle events.

    ``contributions`` is normally the frozen ``input_evidence.contributions``
    list from a ranked-day version.  Accepting ``BattleContribution`` values as
    well keeps the projection useful at the reconciliation seam and makes its
    selection rules explicit.  Invalid, excluded and duplicate evidence is
    deliberately omitted; the full evidence decision remains in
    ``input_evidence``.  A valid own report the other side disagrees with is
    kept and flagged, because reconciliation still counts it.
    """

    selected: set[str] = set()
    events: list[tuple[datetime, str, dict[str, Any]]] = []
    for contribution in contributions:
        if isinstance(contribution, BattleContribution):
            if not contribution.valid:
                continue
            disagreement = contribution.disagreement
            battle_id_value: Any = contribution.battle_identity
            lens = contribution.lens
            amount = contribution.amount
            battle_timestamp: Any = contribution.battle_timestamp
            stars: Any = contribution.stars
            destruction: Any = contribution.destruction_percentage
            opponent_tag: Any = contribution.opponent_tag
            opponent_name: Any = contribution.opponent_name
        elif isinstance(contribution, Mapping):
            # Only rows explicitly retained by reconciliation may become a
            # public event.  Missing ``included`` is not an implicit opt-in.
            if (
                contribution.get("included") is not True
                or contribution.get("valid") is not True
            ):
                continue
            disagreement = contribution.get("disagreement") is True
            battle_id_value = contribution.get(
                "battle_identity", contribution.get("battle_id")
            )
            lens = contribution.get("lens")
            amount = contribution.get("amount_used")
            if amount is None:
                amount = contribution.get("source_trophy_change")
            if amount is None:
                amount = contribution.get("trophy_amount")
            battle_timestamp = contribution.get("battle_timestamp")
            stars = contribution.get("stars")
            destruction = contribution.get("destruction_percentage")
            opponent = contribution.get("opponent")
            if isinstance(opponent, Mapping):
                opponent_tag = contribution.get("opponent_tag", opponent.get("tag"))
                opponent_name = contribution.get("opponent_name", opponent.get("name"))
            else:
                opponent_tag = contribution.get("opponent_tag")
                opponent_name = contribution.get("opponent_name")
        else:
            continue

        if not isinstance(battle_id_value, (str, int)) or isinstance(
            battle_id_value, bool
        ):
            continue
        battle_id = str(battle_id_value)
        if not battle_id or battle_id in selected:
            continue
        if lens not in {"offense", "defense"}:
            continue
        if isinstance(amount, bool) or not isinstance(amount, int) or amount < 0:
            continue
        timestamp = _canonical_event_timestamp(battle_timestamp)
        if timestamp is None:
            continue
        if isinstance(stars, bool) or not isinstance(stars, int) or not 0 <= stars <= 3:
            continue
        if (
            isinstance(destruction, bool)
            or not isinstance(destruction, int)
            or not 0 <= destruction <= 100
        ):
            continue
        if not isinstance(opponent_tag, str):
            continue
        try:
            normalized_opponent_tag = normalize_player_tag(opponent_tag)
        except ProfileParseError:
            continue
        if opponent_name is not None and not isinstance(opponent_name, str):
            continue

        selected.add(battle_id)
        event = {
            "battle_id": battle_id,
            "battle_timestamp": timestamp.isoformat().replace("+00:00", "Z"),
            "opponent": {
                "tag": normalized_opponent_tag,
                "name": opponent_name,
            },
            "destruction_percentage": destruction,
            "stars": stars,
            "trophy_change": amount if lens == "offense" else -amount,
        }
        if disagreement:
            event["disagreement"] = True
        events.append((timestamp, battle_id, event))

    events.sort(
        key=lambda item: (item[0], _battle_event_id_sort_key(item[1])),
        reverse=True,
    )
    return [event for _timestamp, _battle_id, event in events]


def _canonical_event_timestamp(value: Any) -> datetime | None:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        return None
    return value.astimezone(UTC)


def _battle_event_id_sort_key(value: str) -> tuple[int, Any]:
    try:
        return 0, int(value)
    except ValueError:
        return 1, value


def _coverage_is_continuous(
    data: ReconciliationInput,
    failures: list[str],
) -> tuple[bool, list[dict[str, Any]], bool]:
    observations = tuple(
        sorted(
            data.coverage_observations,
            key=lambda item: (item.observed_at, item.observation_id or 0),
        )
    )
    evidence = [
        {
            "observation_id": item.observation_id,
            "observed_at": item.observed_at.isoformat(),
            "row_count": item.row_count,
            "battle_identities": list(item.battle_identities),
            "has_row_gap": item.has_row_gap,
            "valid": item.valid,
            "stale_window": item.stale_window,
            "unclassified_row_count": item.unclassified_row_count,
            "malformed_row_count": item.malformed_row_count,
            "response_hash": item.response_hash,
            "parser_version": item.parser_version,
            "processing_version": item.processing_version,
            "source_row_ids": list(item.source_row_ids),
        }
        for item in observations
    ]
    malformed = False
    if not observations:
        failures.extend(
            ["missing_start_battle_log_baseline", "missing_end_battle_log_baseline"]
        )
        return False, evidence, malformed
    if (
        data.start_baseline_battle_log_observation_id is None
        or observations[0].observation_id
        != data.start_baseline_battle_log_observation_id
    ):
        failures.append("missing_start_battle_log_baseline")
    if (
        data.end_baseline_battle_log_observation_id is None
        or observations[-1].observation_id
        != data.end_baseline_battle_log_observation_id
    ):
        failures.append("missing_end_battle_log_baseline")

    for observation in observations:
        if observation.row_count < 0 or observation.row_count > BATTLE_LOG_MAX_ROWS:
            failures.append("battle_log_row_count_exceeds_fifty")
            malformed = True
        if log_has_row_gap(observation):
            failures.append("battle_log_row_gap")
            malformed = True
        if observation.unclassified_row_count:
            failures.append("unclassified_rows")
        if observation.stale_window:
            failures.append("battle_log_stale_window")
        if len(set(observation.battle_identities)) != len(
            observation.battle_identities
        ):
            failures.append("duplicate_battle_identity_in_observation")
            malformed = True

    for previous, current in pairwise(observations):
        if logs_leave_gap(previous, current):
            failures.append("battle_log_overlap_gap")

    complete = not any(reason in COVERAGE_GAP_REASONS for reason in failures)
    return complete, evidence, malformed


def log_has_row_gap(observation: CoverageObservation) -> bool:
    """A battle log that may be missing a row of its own."""
    return (
        not observation.valid
        or observation.has_row_gap
        or bool(observation.malformed_row_count)
    )


def logs_leave_gap(previous: CoverageObservation, current: CoverageObservation) -> bool:
    """A full battle log sharing no row with the log before it: battles
    between the two may be in neither."""
    # A saved source row shared by both logs is the same reported row,
    # Legend or not: each row's saved identity includes its battle time.
    return current.row_count >= BATTLE_LOG_MAX_ROWS and not (
        set(previous.battle_identities) & set(current.battle_identities)
        or set(previous.source_row_ids) & set(current.source_row_ids)
    )


def _readings(data: ReconciliationInput) -> tuple[reading_rule.Reading, ...]:
    """Every reading that can judge the day: the Reset pair's own, when
    usable and timed, and every later one loaded with the day."""
    readings = list(data.readings)
    observed_at = (data.end_baseline_evidence.get("profile") or {}).get("observed_at")
    # A Reset reading saved without its time is read as taken at the Reset.
    read_at = datetime.fromisoformat(observed_at) if isinstance(observed_at, str) else data.ranked_day.end
    if data.next_start_trophies is not None and (
            data.unreadable_from is None or read_at < data.unreadable_from):
        readings.append(reading_rule.Reading(read_at, data.next_start_trophies, reset_reading=True,
                        uncovered=data.covered_until is not None and read_at > data.covered_until))
    return tuple(readings)


def _effects(
    contributions: Iterable[BattleContribution],
    attack_ends: Mapping[str, datetime] | None = None,
) -> tuple[reading_rule.Effect, ...]:
    """Each battle's trophy change for the player and the earliest the
    profile can show it: an attack from its report, a defense from its
    attacker's report in ``attack_ends``, when the attack ended, else up to
    ``reading_rule.DEFENSE_SHOWS_EARLY`` before its report plus its length.
    A battle with no report time is taken as shown."""
    effects = []
    for battle in contributions:
        if battle.amount is None:
            continue
        defense = battle.lens == "defense"
        ended = (attack_ends or {}).get(battle.battle_identity) if defense else None
        if ended is not None:
            effects.append(reading_rule.Effect(
                battle.battle_identity, -battle.amount, ended, battle.disagreement))
            continue
        length = timedelta(seconds=battle.battle_seconds or 0) if defense else timedelta(0)
        early = min(length, reading_rule.DEFENSE_SHOWS_EARLY)
        effects.append(reading_rule.Effect(
            battle.battle_identity,
            -battle.amount if defense else battle.amount,
            battle.battle_timestamp + length - early if battle.battle_timestamp else reading_rule.UNTIMED,
            battle.disagreement,
            early,
        ))
    return tuple(effects)


def _baseline_available(
    saved: bool,
    trophies: int | None,
    explicit_complete: bool | None,
    label: str,
    failures: list[str],
) -> bool:
    if not saved or trophies is None:
        failures.append(f"missing_{label}_baseline")
        return False
    if explicit_complete is False:
        failures.append(f"{label}_baseline_incomplete")
        return False
    return True


def _formula_components(
    data: ReconciliationInput,
    *,
    start_trophies: int | None,
    start_unsettled_loss: int,
    start_correction: int,
    attack_gain: int,
    defense_loss: int,
    automatic_loss: int | None,
    final_trophies: int | None,
    boundary_adjustment: int,
    expected_next: int | None,
    next_start_trophies: int | None,
    residual: int | None,
    unsettled_loss: int,
    reading_correction: int,
    battles_after_reading: tuple[str, ...] = (),
    later_reading_at: datetime | None = None,
    next_day: tuple[int | None, int] | None = None,
    reset_total: dict[str, Any] | None = None,
) -> dict[str, Any]:
    components: dict[str, Any] = {
        "start_trophies": start_trophies,
        "attack_gain": attack_gain,
        "observed_defense_loss": defense_loss,
        "automatic_defense_loss": automatic_loss,
        "final_trophies_before_reset": final_trophies,
        "boundary_adjustment": boundary_adjustment,
        "expected_next_start_trophies": expected_next,
        "next_start_trophies": next_start_trophies,
        "unexplained_residual": residual,
        "tolerance": TROPHY_RECONCILIATION_TOLERANCE,
        "equation": "next_start = start + attack_gain - defense_loss - automatic_defense_loss + boundary_adjustment",
    }
    # Only days the Reset reading's timing changed carry these keys, so every
    # other saved result keeps its hash.
    if data.start_charged is not StartCharge.AS_RESULT_SAYS:
        components["start_automatic_loss_charged"] = data.start_charged is StartCharge.CHARGED
    if data.weekly_raise:
        components["start_weekly_raise_proven"] = True
    if start_unsettled_loss or start_correction:
        components["start_reading_trophies"] = data.start_trophies
    if start_unsettled_loss:
        components["start_unsettled_automatic_loss"] = start_unsettled_loss
    if start_correction:
        components["start_reading_correction"] = start_correction
    if unsettled_loss or reading_correction:
        components["next_start_reading_trophies"] = data.next_start_trophies
    if unsettled_loss:
        components["unsettled_automatic_loss"] = unsettled_loss
    if reading_correction:
        components["next_start_reading_correction"] = reading_correction
    if battles_after_reading:
        components["next_start_battles_after_reading"] = list(battles_after_reading)
    if later_reading_at is not None:
        components["next_start_later_reading_at"] = later_reading_at.isoformat()
    if next_day is not None:
        # The next day's start that showed when this day's loss landed.
        components["next_day_start_trophies"] = next_day[0]
    if next_day is not None and next_day[1]:
        components["automatic_loss_never_landed"] = next_day[1]
    if reset_total is not None:
        components["reset_total"] = reset_total
    return components


def _input_evidence(
    data: ReconciliationInput,
    *,
    coverage_evidence: list[dict[str, Any]],
    contribution_evidence: list[dict[str, Any]],
    end_reading: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "ranked_day_start": data.ranked_day.start.isoformat(),
        "ranked_day_end": data.ranked_day.end.isoformat(),
        "start_baseline_id": data.start_baseline_id,
        "end_baseline_id": data.end_baseline_id,
        "start_baseline_battle_log_observation_id": (
            data.start_baseline_battle_log_observation_id
        ),
        "end_baseline_battle_log_observation_id": (
            data.end_baseline_battle_log_observation_id
        ),
        "start_baseline_complete": data.start_baseline_complete,
        "end_baseline_complete": data.end_baseline_complete,
        "start_trophies": data.start_trophies,
        "next_start_trophies": data.next_start_trophies,
        "boundary_kind": data.boundary_kind,
        "season_anchor_valid": data.season_anchor_valid,
        "player_eligible": data.player_eligible,
        **({"zero_result_attack_slots": data.zero_result_attack_slots}
           if data.zero_result_attack_slots else {}),
        **({"zero_result_defense_slots": data.zero_result_defense_slots}
           if data.zero_result_defense_slots else {}),
        # The reading that judged the day's end, or one during the day that
        # contradicted it, only when one did.
        **({"end_reading": end_reading} if end_reading is not None else {}),
        "perspective_disagreement": data.perspective_disagreement,
        "malformed_evidence": data.malformed_evidence,
        "unclassified_evidence": data.unclassified_evidence,
        "start_baseline_evidence": data.start_baseline_evidence,
        "end_baseline_evidence": data.end_baseline_evidence,
        "previous_day": _previous_day_evidence(data.previous_day),
        "rule_versions": {
            "reconciliation": RECONCILIATION_RULE_VERSION,
            "battle_event_serialization": BATTLE_EVENT_SERIALIZATION_VERSION,
            "parser": data.parser_version,
            "processing": data.processing_version,
            "domain": data.domain_rule_version,
            "season_anchor": data.season_anchor_rule_version,
            "trophy_allocation": list(data.trophy_allocation_rule_versions),
        },
        "coverage_observations": coverage_evidence,
        "contributions": contribution_evidence,
    }


def _previous_day_evidence(previous: PreviousRankedDay | None) -> dict[str, Any] | None:
    """Every value the calculation reads from the day before, and the saved
    result it read them from."""
    if previous is None:
        return None
    evidence = asdict(previous)
    if previous.ranked_day_start is not None:
        evidence["ranked_day_start"] = previous.ranked_day_start.isoformat()
    return evidence


# Where a battle's saved report came from: the poll that saved it and when.
_POLL_KEYS = frozenset({"source_observation_id", "source_observed_at"})


def fingerprint(evidence: Mapping[str, Any]) -> dict[str, Any]:
    """The part of a day's input evidence its saved result's hash covers.

    Saved with the result but left out: which saved result of the day before
    the values came from, which poll saved each battle's report, and the
    battle logs that covered the day. A result worked out again from another
    saved result of the day before holding the same values, or from more logs
    showing the same battles, decides the same, so it is not saved again; the
    logs' gaps count through the result's own failure reasons."""
    covered = {key: value for key, value in evidence.items() if key != "coverage_observations"}
    if covered.get("previous_day") is not None:
        covered["previous_day"] = {
            key: value for key, value in covered["previous_day"].items() if key != "version_id"}
    covered["start_baseline_evidence"] = {
        key: value for key, value in (covered.get("start_baseline_evidence") or {}).items()
        if key != "previous_day_version_id"}
    covered["contributions"] = [
        {key: value for key, value in battle.items() if key not in _POLL_KEYS}
        for battle in covered.get("contributions") or ()]
    return covered
