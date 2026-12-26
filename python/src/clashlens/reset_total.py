"""The Reset total: a player's trophies at exactly 05:00:00 UTC at a Reset,
before the automatic defense loss, the number the Daily board ranks by.

The day calculation works it out when it saves an ended day's result and
stores it there (``formula_components["reset_total"]``): its value, whether
it is proven, what it rests on, and the reading that proved it.

| The day is | Reset total | Proven |
| --- | --- | --- |
| The Season's last day, with the game's official final saved | the official final | yes |
| Complete | its calculated end, unless the reading side was proven first | when a reading proves it |
| Unproven (Partial, only ``end_reading_unverified``) | its calculated end, or the reading side once a reading proves that | when a reading proves it |
| Contradicted, or missing its start or end | the reading side | when a reading proves it |
| Without usable battles | the old reading | no |

The calculated end is the day's end before its automatic loss, less the
battles whose attack ended at or after the Reset. The old reading is the
newest profile reading taken at or before the Reset; the reading side is
that reading plus every battle stamped after it, less those whose attack
ended at or after the Reset; unproven, it also counts the latest battles
stamped before the reading that it lags (``lagged``), unless earlier
readings already differed as much (``_differed_before``) or one from the
Reset on still does long after (``_still_differs``). Usable battles are
the day's continuous battle logs, an old reading taken at least
``reading_rule.DAY_READINGS_FROM`` into the day, a time on every battle,
and no battle the two players' reports disagree on.

Proven once: the readings from the Reset on are taken in time order, and
the total is proven by the first run of them that proves it, at the
standard a confirmed board entry needs (``reading_rule.first_proof``).
Readings after that run cannot take the proof back, nor prove the other
answer instead: when both are proven, the one proven first stands, the
calculated end on a tie, even once the day is Complete. A defense reported in
the last ``ATTACK_ENDS_WITHIN`` before the Reset whose attacker's report is
not saved may have ended after it, so a total counting it is not proven.
The old reading may or may not show a battle reported between its request
and its response, or a defense reported up to ``ATTACK_ENDS_WITHIN`` before
that request: the reading side is then proven only when the same run also
contradicts every other way of reading it. Nor is the reading side proven
while its old reading lags battles (``lagged``): every reading from the
Reset on that fits it fits the same profile still lagging them, so none
tells the two apart. On 15 November 2026 #2CC2CQC2G read 5,093 at
04:40:08, 05:06:13 and 05:21:14, all without its defense for 40 reported
at 04:30:49: its day ended at 5,053, as the game's country list at 05:03
and its 05:30:03 reading showed, but the stored total was 5,093, proven at
05:06:13.

A Season's last Reset keeps the board's older rule: without the official
final, a Complete day gives its EOD and any other its reading side, neither
proven.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import combinations
from typing import Any

from . import reading_rule
from .reading_rule import Reading

# A defense is reported near the attack's start; the attack can end up to
# this long after, when the attacker's own report is stamped.
ATTACK_ENDS_WITHIN = timedelta(minutes=4)
LATE_NO_LONGER = timedelta(hours=3)
LATEST_SEEN = timedelta(minutes=112)

OFFICIAL_FINAL = "official_final"
CALCULATED_END = "calculated_end"
# The old reading plus the battles stamped after it.
READING_SIDE = "reading_side"
OLD_READING = "old_reading"
NO_ANSWER = "none"


@dataclass(frozen=True, slots=True)
class Battle:
    """One battle the day counts: its trophy change for the player, its own
    report time, whether it was a defense, whether the two players' reports
    disagree on it, and, for a defense, the attacker's report time, when
    the attack ended, if saved."""

    change: int
    stamped_at: datetime | None
    defense: bool
    disputed: bool = False
    attack_ended_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class ResetTotal:
    value: int | None
    proven: bool
    basis: str
    # The reading that proved it, and the old reading it rests on.
    proven_at: datetime | None = None
    reading_at: datetime | None = None

    def evidence(self) -> dict[str, Any]:
        return {
            "value": self.value, "proven": self.proven, "basis": self.basis,
            "proven_at": None if self.proven_at is None else self.proven_at.astimezone(UTC).isoformat(),
            "reading_at": None if self.reading_at is None else self.reading_at.astimezone(UTC).isoformat(),
        }


def reset_total(
    *,
    reset_at: datetime,
    day_start: datetime,
    state: str,
    failure_reasons: Iterable[str],
    end_before_loss: int | None,
    eod: int | None,
    season_end: bool,
    official_final: int | None,
    battles: Iterable[Battle],
    battles_usable: bool,
    old_reading: Reading | None,
    earlier_readings: Iterable[Reading] = (),
    listed: Callable[[], Reading | None] = lambda: None,
    day_rule: Mapping[str, Any] | None = None,
    end_proof: Mapping[str, Any] | None,
    reading_proof: Mapping[str, Any] | None,
) -> ResetTotal:
    """The day's Reset total (module docstring). ``earlier_readings`` are
    the day's trustworthy readings before the old one, ``listed`` reads
    the player's total in the game's 17:00 UTC country list, called only
    when no reading settles whether the old one is late, and ``day_rule``
    ``reading_rule.contradiction_during_day``'s rule for them, ``None`` when
    they cannot be judged. ``end_proof`` is ``reading_rule.first_proof``'s rule for the calculated end, ``None``
    when the day's own battles, start and readings during it leave no end a
    reading can prove; ``reading_proof`` is its rule for the reading side,
    without the end, ``None`` when the automatic loss is not known."""
    if season_end and official_final is not None:
        return ResetTotal(official_final, True, OFFICIAL_FINAL)
    battles = tuple(battles)
    after_reset = sum(battle.change for battle in battles if _ended_after(battle, reset_at))
    end_unknown = any(may_end_after(battle, reset_at) for battle in battles)
    complete = state == "Complete" and end_before_loss is not None
    calculated = None if end_before_loss is None else end_before_loss - after_reset
    proven = None
    if not season_end and calculated is not None and end_proof is not None and not end_unknown:
        proving = reading_rule.first_proof(end_before_loss=end_before_loss, **end_proof)
        if proving is not None:
            proven = ResetTotal(calculated, True, CALCULATED_END, proving.read_at)
    # The reading side stands only when proven first: by readings before the
    # one that proved the day's own end, whatever the day's state now, and
    # never while its reading lags battles (``side[3]`` counts them).
    if reading_proof is not None and proven is not None and proven.proven_at is not None:
        reading_proof = {**reading_proof, "readings": [
            reading for reading in reading_proof["readings"] if reading.read_at < proven.proven_at]}
    side = _reading_side(old_reading, earlier_readings, listed, day_rule, battles, day_start, reset_at,
                         battles_usable, end_before_loss, reading_proof)
    reading_at = None if old_reading is None else old_reading.read_at
    if season_end:
        if complete:
            return ResetTotal(eod, False, CALCULATED_END)
        if side is None or side[2]:
            return _old_reading(old_reading)
        return ResetTotal(side[3], False, READING_SIDE, reading_at=reading_at)
    if side is not None and reading_proof is not None and not end_unknown and (
            side[3] == side[1] and len(side[2]) <= reading_rule.MAX_AMBIGUOUS_BATTLES):
        end, value, unshown, _ = side
        proving = reading_rule.first_proof(
            end_before_loss=end, **reading_proof,
            others=[end + sum(changes) for count in range(1, len(unshown) + 1)
                    for changes in combinations(unshown, count)])
        if proving is not None:
            return ResetTotal(value, True, READING_SIDE, proving.read_at, reading_at)
    if proven is not None:
        return proven
    if complete:
        return ResetTotal(calculated, False, CALCULATED_END)
    if calculated is not None and tuple(failure_reasons) == ("end_reading_unverified",):
        return ResetTotal(calculated, False, CALCULATED_END)
    if side is None:
        return _old_reading(old_reading)
    return ResetTotal(side[3], False, READING_SIDE, reading_at=reading_at)


def _old_reading(old_reading: Reading | None) -> ResetTotal:
    if old_reading is None:
        return ResetTotal(None, False, NO_ANSWER)
    return ResetTotal(old_reading.trophies, False, OLD_READING, reading_at=old_reading.read_at)


def _reading_side(
    old_reading: Reading | None, earlier_readings: Iterable[Reading],
    listed: Callable[[], Reading | None], day_rule: Mapping[str, Any] | None,
    battles: tuple[Battle, ...], day_start: datetime, reset_at: datetime, battles_usable: bool,
    end_before_loss: int | None, reading_proof: Mapping[str, Any] | None,
) -> tuple[int, int, list[int], int] | None:
    """The old reading plus the battles stamped after it, at the day's end
    and at the Reset, the changes of the battles it may or may not show,
    and the total at the Reset with those it lags (``lagged``) too;
    ``None`` without usable battles."""
    if old_reading is None or not battles_usable or (
            old_reading.read_at < day_start + reading_rule.DAY_READINGS_FROM):
        return None
    read_at = old_reading.read_at
    requested_at = old_reading.requested_at or read_at
    after = [battle for battle in battles
             if battle.stamped_at is not None and battle.stamped_at > read_at]
    unshown = [
        battle.change for battle in battles
        if battle.stamped_at is not None
        and requested_at - (ATTACK_ENDS_WITHIN if battle.defense else timedelta(0))
        <= battle.stamped_at <= read_at
    ]
    recent = sorted((battle for battle in battles if battle.stamped_at is not None
                     and read_at - reading_rule.STALE_READING_LAG <= battle.stamped_at <= read_at),
                    key=lambda battle: battle.stamped_at)
    end = old_reading.trophies + sum(battle.change for battle in after)
    value = end - sum(battle.change for battle in after if _ended_after(battle, reset_at))
    lags = recent[len(recent) - lagged([battle.change for battle in recent], end, end_before_loss):]
    if lags and (
        reading_proof is not None and _still_differs(
            reading_proof, max(battle.stamped_at for battle in battles), end, end_before_loss)
        or day_rule is not None and any(
            _differed_before(earlier_readings, read(), day_rule, battles, lags[0].stamped_at, end,
                             end_before_loss) for read in (lambda: None, listed))
    ):
        lags = []
    return end, value, unshown, value + sum(
        battle.change for battle in lags if not _ended_after(battle, reset_at))


def lagged(changes: Sequence[int], shown: int, end: int | None) -> int:
    """How many of the latest battles stamped in the
    ``reading_rule.STALE_READING_LAG`` up to an old reading, whose trophy
    changes are ``changes`` in time order, the reading lags: the fewest
    whose changes take ``shown``, the reading plus the battles after it, to
    the day's calculated end before its automatic loss, ``end``, when it
    differs. The reading then shows the total from before them, as the
    reading rule's stale reading does, which the day's own calculation sets
    aside. On 12 November 2026 #82PLV802V read 5,024 at 04:41:10, without
    its defense for 40 reported at 04:09:22: its day ended at 4,984, as the
    game's country list and its 05:19:58 reading showed, but the board
    ranked the reading as if it held that defense, 5,024."""
    if end is not None and shown != end:
        for count in range(1, len(changes) + 1):
            if shown + sum(changes[len(changes) - count:]) == end:
                return count
    return 0


def _differed_before(
    readings: Iterable[Reading], listed: Reading | None, day_rule: Mapping[str, Any],
    battles: tuple[Battle, ...], missed_from: datetime, shown: int, end_before_loss: int,
) -> bool:
    """Whether the day's readings already differed from its calculated end
    by as much as the old reading, whose total is ``shown``, before the
    first battle it seems to lag, reported at ``missed_from``. The old
    reading then shows those battles, and its difference is the game's own
    or the day's start, not lag.

    Going back from that battle, each reading plus the battles after it must
    come to ``shown`` until one is found that contradicts the day by itself
    (``day_rule``) and could not itself lack (``lagged``) battles of the
    ``LATEST_SEEN`` before it, the longest a profile was seen to lag one
    (``_still_differs``). One the day can explain, by a late battle, attack credit,
    automatic loss, weekly raise or Season reset, may lag that by the same
    trophies, so it says nothing of this one.

    ``listed``, the game's 17:00 UTC country list, is one more such reading,
    passed over when it does not come to ``shown``: a list can be minutes
    old, and a few players' entries in it stay the same for days. On 23
    December 2026 each of #8V28L2C8P's readings that was 40 above its
    battles came soon after a defense for 40, but the list was 40 above them
    114 minutes after one. The board showed 5,058; the game's list at the
    Reset said 5,098.

    On 24 December 2026 #28PRQVRCY read 40 above its battles from 12:18:11
    on 23 December, a defense the game took off only after the Reset. Its
    last battle before its 03:08:18 reading was also a defense for 40, so
    the board showed 5,377; the game's country list at the Reset said
    5,417."""
    for reading in sorted((*readings, *([listed] if listed else ())),
                          key=lambda reading: reading.read_at, reverse=True):
        if reading.read_at >= missed_from:
            continue
        if shown != reading.trophies + sum(
                battle.change for battle in battles if battle.stamped_at > reading.read_at):
            if reading is listed:
                continue
            return False
        recent = [battle.change for battle in sorted(battles, key=lambda battle: battle.stamped_at)
                  if reading.read_at - LATEST_SEEN <= battle.stamped_at <= reading.read_at]
        if lagged(recent, shown, end_before_loss):
            continue
        if reading_rule.contradiction_during_day([reading], **day_rule)[0] is not None:
            return True
    return False


def _still_differs(
    reading_proof: Mapping[str, Any], last_battle: datetime, shown: int, end_before_loss: int,
) -> bool:
    """Whether a trustworthy reading from the Reset on, taken
    ``LATE_NO_LONGER`` after the day's last battle and before any of the new
    day, still says ``shown``, the old reading's total. A total of the
    raise or reset the game may have applied since says nothing, nor one the
    day's automatic loss takes ``end_before_loss`` to, nor any from the
    first new-day battle only its opponent reported on (``unknown_from``).
    By then the game left the battle out: on the days of 10 to 24 December
    2026 that a reading contradicted, its country lists at the Reset showed
    profiles still late 111 minutes after a battle, and none later.

    On 24 December 2026 #QC90LQJY read 5,161 at 22:31:09, 5 minutes after a
    defense for 40, and again at 05:03:50, as the game's country list said.
    The board showed 5,121."""
    unknown_from = reading_proof.get("unknown_from")
    return shown != reading_proof["floor"] and (
        end_before_loss - shown not in reading_proof["loss_candidates"]) and any(
        reading.trophies == shown and not reading.confirm_only and not reading.uncovered
        and reading.read_at >= last_battle + LATE_NO_LONGER
        and (unknown_from is None or reading.read_at < unknown_from)
        and all(effect.lands_from > reading.read_at for effect in reading_proof["new_day_effects"])
        for reading in reading_proof["readings"])


def _ended_after(battle: Battle, reset_at: datetime) -> bool:
    """Whether the battle's attack ended at or after the Reset: an attack's
    own report is its end, and a defense's is its attacker's."""
    ended = battle.attack_ended_at if battle.defense else battle.stamped_at
    return ended is not None and ended >= reset_at


def may_end_after(battle: Battle, reset_at: datetime) -> bool:
    """A defense reported in the last ``ATTACK_ENDS_WITHIN`` before the
    Reset without its attacker's report: its attack may have ended after."""
    return (battle.defense and battle.attack_ended_at is None
            and battle.stamped_at is not None
            and reset_at - ATTACK_ENDS_WITHIN <= battle.stamped_at < reset_at)
