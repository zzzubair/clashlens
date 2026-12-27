"""One rule for every profile reading of a Legend day.

At the moment a profile was read, its trophy count must equal what the
ledger says the player had then. During the day that is the day's start
plus every battle the game had shown by then, plus the day before's
automatic defense loss while it may not have landed. From the day's end
Reset it is the day's end plus any battle of the new day the profile
already showed, less the automatic loss once the game applied it. A
reading taken while a battle may or may not have landed yet is read both
ways. One short of exactly the gains of the player's latest landed
attacks shows the game crediting the attacker's profile late, which it can
do until the player stops attacking: it neither confirms nor contradicts. A
trustworthy reading that fits no value makes the day Uncertain, and no
later match erases that, though one still says where the next day starts
(``Verdict.corrected``); nor can a later reading take back a loss an
earlier one showed landed. Otherwise the first clean match showing the
final loss decides, and a later one changes nothing; a reading during the
day taken once its last battle had landed, fitting one way only, is one,
read before the loss. A reading can only confirm when it
is not trustworthy: a Legend I profile naming Season 0, one read after the
player's continuous battle logs, or one read after a battle only the
opponent has reported so far. Nor can a reading taken from
``SETTLE_WINDOW`` after the end Reset contradict a day whose end a run of
readings had already proven (``first_proof``): the automatic loss (as late
as 05:29 in lab data) and the weekly raise (from about 05:20 on 12 October
2026) land within that hour, so a later misfit says nothing of it, unless
readings agree on another start for the next day (``Verdict.confirmed``):
the day is then Uncertain. On 6 November 2026 #LGRUVPGGC's day, proven at
4,900 by its 05:23:22 reading, was made Inconsistent by a 13:58:13 one 27
off.

This one rule replaces four: a Reset reading taken before the automatic
loss landed, a later reading settling a Reset reading taken too early, a
Reset reading that missed the day's last battles, and a Reset reading taken
after the player's first battle of the new day.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from itertools import combinations
from typing import Any

# The game shows a battle in the profile after its report: an attacker's own
# attack about 4 minutes after the report, a defense about 2 minutes after it
# starts (measured 7 October 2026), and either can take longer. A reading in
# this span after a battle's earliest landing may or may not show it.
BATTLE_LANDING_LAG = timedelta(minutes=10)
# The automatic defense loss landed no earlier than 7 minutes 38 seconds
# after the Reset in 733 sampled days (6 and 8 October 2026) and as late as
# 05:29 in lab data. Neither bound is official, so a reading may show the
# loss at any time after the Reset: its value says whether it did.
# A reading with more battles than this possibly in flight cannot be judged.
MAX_AMBIGUOUS_BATTLES = 6
SETTLE_WINDOW = timedelta(hours=1)
# A day's readings are checked from this long after its start Reset: the
# day before's last attack is reported by 05:05 and lands within
# BATTLE_LANDING_LAG.
DAY_READINGS_FROM = timedelta(minutes=15)
# The game's battles last at most 3 minutes.
MAX_BATTLE_LENGTH = timedelta(minutes=3)
# A defense can show in the defender's profile before its report time plus
# its length: replaying 13,467 days from 5 to 13 October 2026, a reading
# showed one up to 134 seconds before. Allowing 135 seconds kept every day
# that allowing it from the report time kept; 120 lost 2 and 60 lost 42.
# 150 is that 134 with a 16-second margin.
DEFENSE_SHOWS_EARLY = timedelta(seconds=150)
# A reading equal to the total just before one of the player's battles is
# set aside as stale (``judge``) for at most this long after that battle.
# Battles reported up to 10 minutes before it (13 for a 3-minute defense)
# may still be landing then and be missing from the reading too, so a
# missing battle can be up to about 53 minutes old. Of 496 readings lacking
# battles their own player's log already listed, from 5 to 13 October 2026
# the lag was 21 minutes at the median, 62 at the 90th percentile and 850
# at most. Longer limits make more days Complete, but in simulated days
# whose automatic loss differed from the rule, 45 minutes and more made some
# Complete with the wrong loss; 40 made none. Replaying 5 to 13 October 2026, it keeps 1,216 of the 1,338 days that
# setting a stale reading aside with no limit made Complete.
STALE_READING_LAG = timedelta(minutes=40)
_JUST_BEFORE = timedelta(microseconds=1)
# The landing time of a battle with no report time: taken as shown.
UNTIMED = datetime.min.replace(tzinfo=UTC)


@dataclass(frozen=True, slots=True)
class Effect:
    """One battle's trophy change for the player, the earliest moment the
    profile can show it, and how much longer than an attack it can take: a
    defense from ``DEFENSE_SHOWS_EARLY`` before its stamp plus its length
    to its stamp plus its length. Of 231 readings from 5 to 13 October 2026
    showing a defense before its stamp plus its length, 223 came after the
    attacker's own report."""

    identity: str
    change: int
    lands_from: datetime
    disputed: bool = False
    length: timedelta = timedelta(0)

    @property
    def lands_until(self) -> datetime:
        return self.lands_from + self.length + BATTLE_LANDING_LAG


@dataclass(frozen=True, slots=True)
class Reading:
    """One profile's trophies, or, when ``official``, the game's own Season
    total in the Reset profile's place: that profile's time says nothing of
    it, so ``decide`` never leaves it out as a late reading."""

    read_at: datetime
    trophies: int
    # A Legend I profile naming Season 0, which the game also sends to
    # signed-up players: its trophies can confirm the ledger, never
    # contradict it.
    confirm_only: bool = False
    # Read from the end Reset on after the battle logs that cover it: a
    # battle it shows may not be known, so it can confirm what trustworthy
    # readings showed but never show a loss.
    uncovered: bool = False
    # The Reset pair's own profile.
    reset_reading: bool = False
    # When its request started: a battle reported from then on may or may
    # not show in it (``reset_total``).
    requested_at: datetime | None = None
    official: bool = False


@dataclass(frozen=True, slots=True)
class Verdict:
    """What a day's readings say of it. ``corrected`` is what the readings
    after a contradiction say once only the day's end, not the contradicting
    total, explains them (``_corrected``): the game took that total back, so
    the next day starts from the day's end. After the 24 December 2026 Reset the game took off a defense it
    had skipped: #2VCUVLP8Q read 5,164 at 05:04:05 and 5,124, its calculated
    end, at 05:22:00, with no battle between. ``confirmed`` is, when they
    explain it by neither, the total they agree the next day starts from
    (``_confirmed``), and the last reading needed."""

    # "verified", "contradicted" or "unverified".
    outcome: str
    reading: Reading | None = None
    # The automatic loss the reading showed already applied: 0 when it had
    # not landed yet, or none applies.
    loss: int = 0
    # The reading proves the whole day: no battle in flight had to be read
    # either way, and any certain loss had landed.
    exact: bool = False
    # Ended-day battles the reading had not shown yet.
    missed: tuple[str, ...] = ()
    # New-day trophy change the reading already showed.
    new_day_change: int = 0
    # A contradiction: the reading less the nearest value it could have had.
    residual: int | None = None
    # The reading proves the day's end before the automatic loss: it showed
    # every battle landed and none was in flight, whether or not the loss
    # had landed yet.
    clean: bool = False
    # Attacks a reading lacked the gains of, the game's attacker-profile lag,
    # that withheld a guess: the ended day's, or new-day ones stamped by it.
    lagged: tuple[str, ...] = ()
    corrected: Verdict | None = None
    confirmed: tuple[int, Reading] | None = None


Way = tuple[int, bool, frozenset[str]]


@dataclass(frozen=True, slots=True)
class _Judged:
    reading: Reading
    matched: bool
    ambiguous: bool
    loss: int = 0
    missed: tuple[str, ...] = ()
    new_day_change: int = 0
    residual: int = 0
    # Landed attacks whose gains the reading lacks: the attacker's profile lag.
    lagged: tuple[str, ...] = ()
    # Every way it fits: the automatic loss it shows applied, whether it
    # shows the weekly raise to ``floor``, and the battles whose credit it shows.
    ways: frozenset[Way] = frozenset()

    @property
    def losses(self) -> frozenset[int]:
        return frozenset(loss for loss, _, _ in self.ways)


def judge(
    reading: Reading,
    *,
    end_before_loss: int,
    loss_candidates: tuple[int, ...],
    loss_certain: bool,
    day_effects: Iterable[Effect],
    new_day_effects: Iterable[Effect],
    floor: int | None = None,
    reset: bool = False,
    stale: bool = True,
) -> _Judged | None:
    """Whether one reading equals a value the ledger allows at its time, or
    ``None`` when it cannot be judged: a disputed battle may be in it, too
    many battles may be, or, unless ``stale`` is false, it fits no value
    but one a reading taken just before a battle that has landed could
    show. ``floor`` is the weekly raise: an ended-day value
    below it may also be read raised to it, before any new-day battle; with
    ``reset``, a Season's reset, any ended-day value may be read set to it."""
    day_effects, new_day_effects = tuple(day_effects), tuple(new_day_effects)
    ledger = {"end_before_loss": end_before_loss, "loss_candidates": loss_candidates,
              "loss_certain": loss_certain, "day_effects": day_effects,
              "new_day_effects": new_day_effects, "floor": floor, "reset": reset}
    at = reading.read_at
    base = end_before_loss
    missed: list[str] = []
    # A battle the reading may or may not show: the change if it does not
    # (ended day) or does (new day), its identity, and which day.
    maybes: list[tuple[int, str, bool]] = []
    new_day_change = 0
    shown: list[str] = []
    # An undisputed battle worth no trophies shows the same either way.
    for effect in day_effects:
        if not (effect.change or effect.disputed):
            continue
        if effect.lands_until <= at:
            shown.append(effect.identity)
            continue
        if effect.disputed:
            return None
        if effect.lands_from > at:
            base -= effect.change
            missed.append(effect.identity)
        else:
            maybes.append((-effect.change, effect.identity, True))
    for effect in new_day_effects:
        if effect.lands_from > at or not (effect.change or effect.disputed):
            continue
        if effect.disputed:
            return None
        if effect.lands_until <= at:
            new_day_change += effect.change
            shown.append(effect.identity)
        else:
            maybes.append((effect.change, effect.identity, False))
    if len(maybes) > MAX_AMBIGUOUS_BATTLES:
        return None
    losses = [0, *(loss for loss in loss_candidates if loss)]

    def fits(ended: int, new: int) -> list[bool]:
        """Whether the reading shows the value unraised, raised, or both: a
        raise applied to a total above it changes nothing."""
        # A Season's reset can land after the first readings (5 October
        # 2026), and so can the weekly raise: on 12 October 2026 the game
        # raised totals below 5,000 from about 05:20, after every Reset
        # reading was taken by 05:13. Until a reading shows it, any value can
        # still be read unraised (``_following``).
        values = [(ended, False)]
        values += [(floor if reset else max(ended, floor), True)] if floor is not None else []
        return [raised for value, raised in values if reading.trophies == value + new]

    def shows(run: list[tuple[Effect, bool]], chosen: tuple[tuple[int, str, bool], ...]
              ) -> frozenset[str]:
        picked = {identity for _, identity, _ in chosen}
        return frozenset(shown + [identity for _, identity, ended in maybes
                                  if (identity in picked) != ended]
                         ) - {effect.identity for effect, _ in run}

    # The game can credit an attack to the attacker's own profile long after
    # it: on 6 October 2026 #P20G0CUJY read 4,766 at 05:02:41 without all 308
    # of the day's attack gains, and 5,074 at 05:09:56. The profile catches
    # up when the player stops attacking, so a reading short of exactly the
    # latest landed attacks' gains, of either day, shows that lag, tried only
    # when nothing else fits, though every way it fits counts toward the loss
    # it shows. A battle in flight is read both ways either way.
    attacks = sorted(
        [(effect, True) for effect in day_effects]
        + [(effect, False) for effect in new_day_effects if effect.lands_from <= at],
        key=lambda item: item[0].lands_from)
    attacks = [(effect, ended) for effect, ended in attacks
               if effect.change > 0 and effect.lands_until <= at]
    runs = [attacks[len(attacks) - count:] for count in range(len(attacks) + 1)]
    found = []
    for run in runs:
        short = sum(effect.change for effect, ended in run if ended)
        new_short = sum(effect.change for effect, ended in run if not ended)
        found += [
            (run, chosen, loss, raised)
            for count in range(len(maybes) + 1)
            for chosen in combinations(maybes, count)
            for loss in losses
            for raised in fits(
                base - short - loss + sum(delta for delta, _, ended in chosen if ended),
                new_day_change - new_short
                + sum(delta for delta, _, ended in chosen if not ended))
        ]
    if found:
        run, chosen, loss, _ = found[0]
        lagged = tuple(effect.identity for effect, _ in run)
        return _Judged(
            # Any battle in flight leaves the reading read one way or the
            # other, even when it fits as read.
            reading, True, bool(maybes or run), loss,
            tuple(missed) + tuple(identity for _, identity, ended in chosen if ended)
            + tuple(effect.identity for effect, ended in run if ended),
            new_day_change - sum(effect.change for effect, ended in run if not ended)
            + sum(delta for delta, _, ended in chosen if not ended),
            lagged=lagged, ways=frozenset(
                (way_loss, raised, shows(way_run, way_chosen))
                for way_run, way_chosen, way_loss, raised in found),
        )
    # A profile can lag its battle log by an hour or more: on 14 October
    # 2026 #9G29VJ8C9 read 5,013 at 05:26:19, its total at the Reset, after
    # seven new-day battles its own log listed by 05:19:48. Such a reading
    # is stale: it neither confirms nor contradicts, and the battles count
    # in their own day. Of 514 readings from 5 to 13 October lacking a
    # battle, the player's own log already listed it in 487. Before the
    # Reset no loss or raise had landed. A value the timeline reached only
    # with an attack's credit lagging as well is not one it showed, nor one
    # it left more than ``STALE_READING_LAG`` before.
    before_reset = {"loss_candidates": (), "floor": None, "reset": False}
    if stale and any(
        (earlier := judge(replace(reading, read_at=effect.lands_from - _JUST_BEFORE), stale=False,
                          **(ledger | (before_reset if ended else {})))) is not None
        and earlier.matched and not earlier.lagged
        for effects, ended in ((day_effects, True), (new_day_effects, False))
        for effect in effects if effect.change and UNTIMED < effect.lands_from and (
            effect.lands_until <= at <= effect.lands_from + STALE_READING_LAG)
    ):
        return None
    # The residual is against the day's end after a certain loss, the value
    # every saved result records as the expected next start.
    expected = base + new_day_change - (
        max(loss_candidates) if loss_certain and loss_candidates else 0)
    return _Judged(reading, False, bool(maybes), residual=reading.trophies - expected)


def unraised_end(verdict: Verdict) -> dict[str, Any] | None:
    """What a clean verdict proves of a day the weekly raise hides, its
    reading taken before the raise landed (``decide`` takes a 5,000 one only
    during the day): the day's end before its automatic loss, the Daily
    board's total."""
    if verdict.outcome != "verified" or not verdict.clean or verdict.reading is None:
        return None
    return {"read_at": verdict.reading.read_at.isoformat(), "trophies": verdict.reading.trophies,
            "outcome": "verified", "exact": False, "new_day_change": verdict.new_day_change,
            "clean": True}


def decide(
    readings: Iterable[Reading],
    *,
    reset_at: datetime,
    end_before_loss: int,
    loss_candidates: tuple[int, ...],
    loss_certain: bool,
    day_effects: tuple[Effect, ...],
    new_day_effects: tuple[Effect, ...],
    unknown_from: datetime | None = None,
    start_proven: bool,
    floor: int | None = None,
    reset: bool = False,
    history: frozenset[Way] | None = None,
    proof: Reading | None = None,
    stale: bool = True,
) -> Verdict:
    """The day's verdict from every reading taken from its end Reset on.

    A reading is trustworthy unless it is confirm-only or taken at or after
    ``unknown_from``, the earliest report of a new-day battle only the
    opponent has reported, which it may show. A trustworthy reading that
    fits no value, each battle in flight read both ways, contradicts the
    day, and no later match erases that. One short of exactly the gains of
    the player's latest landed attacks, the game's attacker-profile lag,
    never contradicts and confirms nothing. A reading shows a loss only when
    every way it fits has it: once every way a trustworthy reading fits has
    the loss landed, or the weekly raise applied, a later one that fits only
    without it contradicts too (``_settle``), and a clean match fits
    one way only. With a ``floor``, a reading of 5,000, or of 5,000 or the
    raise to it once its new-day battles are taken off, proves neither the
    day's end nor a loss: it decides nothing, and a possible loss only it
    shows leaves the day unverified. Otherwise the first
    trustworthy clean match showing the final loss decides, a match proving
    the day with the loss landed when one is certain or a reading showed it,
    or, read before the loss, proving its end before the loss; with none, the
    first clean confirm-only match showing the most loss confirms. Neither it nor a
    reading taken from ``unknown_from`` shows a possible loss did not land,
    nor the latter that it did. A reading that fits
    only with a battle not yet shown, or read one way, is a guess: taken
    when the day's start is proven, no clean reading decided, and no reading
    lacked the credit of an ended-day attack or a new-day one stamped by the
    guess's reading. ``history``
    is what the readings during the day left possible, and ``proof`` the
    reading during the day that shows its end (``contradiction_during_day``):
    equal to the end before the loss, it is a clean match read before the
    loss, beside the confirm-only ones, as it cannot show whether the loss
    landed; so never on a day whose loss is only possible. ``stale`` sets
    aside a stale reading (``judge``) instead of letting it contradict.
    Once the first run of readings that proves the day's end has
    (``first_proof``), a reading taken after it and from ``SETTLE_WINDOW``
    after the Reset can still confirm the day, or show a loss landed, but
    neither contradicts it nor leaves it unverified; unless such readings
    agree on another start (``Verdict.confirmed``), which only a
    contradiction carries to the next day.
    """
    readings = tuple(readings)
    ledger = {"end_before_loss": end_before_loss, "loss_candidates": loss_candidates,
              "loss_certain": loss_certain, "day_effects": day_effects,
              "new_day_effects": new_day_effects, "floor": floor, "reset": reset}
    rest = {"unknown_from": unknown_from, "start_proven": start_proven, "history": history,
            "proof": proof}
    raw = tuple(judge(item, **ledger, stale=False) or _Judged(item, False, True)
                for item in readings if item.reset_reading)
    judged = _judged(readings, reset_at, ledger, stale)
    verdict = _verdict(judged, ledger, **rest, raw=raw)
    settled_at = reset_at + SETTLE_WINDOW
    if verdict.outcome == "verified" or verdict.confirmed or verdict.reading is None or (
            verdict.reading.official or verdict.reading.read_at < settled_at):
        return verdict
    proving = first_proof(readings, reset_at=reset_at, stale=stale, **ledger, **rest)
    if proving is None:
        return verdict
    return _verdict(judged, ledger, **rest, raw=raw,
                    confirm_after=max(proving.read_at, settled_at - _JUST_BEFORE))


def _judged(readings: Iterable[Reading], reset_at: datetime, ledger: dict[str, Any],
            stale: bool) -> list[_Judged | None]:
    """Each reading from ``reset_at`` on, in time order, judged (``judge``)."""
    return [judge(reading, **ledger, stale=stale)
            for reading in sorted(readings, key=lambda item: (item.read_at, item.trophies))
            if reading.read_at >= reset_at]


def _trusted(item: _Judged, unknown_from: datetime | None) -> bool:
    """Whether a judged reading can contradict (``decide``)."""
    return not (item.reading.confirm_only or item.reading.uncovered
                or (unknown_from is not None and item.reading.read_at >= unknown_from))


def _verdict(
    items: list[_Judged | None], ledger: dict[str, Any], *, unknown_from: datetime | None,
    start_proven: bool, history: frozenset[Way] | None, proof: Reading | None,
    raw: tuple[_Judged, ...] = (), confirm_after: datetime | None = None,
) -> Verdict:
    """``decide``'s verdict from its readings, judged in time order. ``raw``
    is the Reset reading, judged even where the readings set it aside as
    stale (``_corrected``); one taken after ``confirm_after`` can confirm but
    neither contradicts nor leaves the day unverified."""
    judged = [item for item in items if item is not None]
    end_before_loss, loss_candidates, loss_certain, floor = (
        ledger["end_before_loss"], ledger["loss_candidates"], ledger["loss_certain"], ledger["floor"])
    day_effects, new_day_effects = ledger["day_effects"], ledger["new_day_effects"]

    def unknown(item: _Judged) -> bool:
        return unknown_from is not None and item.reading.read_at >= unknown_from

    def floored(item: _Judged) -> bool:
        return _floored(item, floor)

    def clean(item: _Judged) -> bool:
        return item.matched and not item.ambiguous and not item.missed and len(
            item.losses) == 1 and not floored(item)

    def shows(item: _Judged) -> int:
        return item.loss if len(item.losses) == 1 else 0

    lagged = tuple(dict.fromkeys(name for item in judged for name in item.lagged))
    # Of the credits the readings during the day showed, those of battles it judges stay shown.
    judged_ids = {effect.identity for effect in (*day_effects, *new_day_effects)}
    history = None if history is None else frozenset(
        (loss, raised, shown & judged_ids) for loss, raised, shown in history)
    trusted = [item for item in judged if _trusted(item, unknown_from)]
    misfit, settled = _settle(trusted, history, confirm_after)
    if misfit is not None:
        corrected = _corrected(trusted, ledger, history, raw)
        confirmed = _confirmed(trusted, ledger, history, raw)
        if corrected and confirmed and corrected.reading and (
                corrected.reading.read_at > confirmed[1].read_at):
            corrected = _corrected(trusted, ledger, history, raw, after=confirmed[1])
        return replace(misfit, corrected=corrected, confirmed=None if corrected else confirmed)
    shown = max((shows(item) for item in settled if not floored(item)), default=0)
    matches = [item for item in settled if clean(item)]
    possible = bool(loss_candidates) and not loss_certain
    proven = [_Judged(proof, True, False)] if proof is not None and not possible and (
        proof.trophies == end_before_loss) else []
    floored_loss = next((item for item in settled if possible and shows(item) > shown and (
        confirm_after is None or item.reading.read_at <= confirm_after)), None)
    if floored_loss is not None:
        return Verdict("unverified", floored_loss.reading)

    def confirming(item: _Judged) -> _Judged | None:
        """An untrusted reading, never contradicting, with only the ways the
        trustworthy readings before it leave possible. One no log covers, or
        one that may show a battle only the opponent has reported, never
        shows a loss, nor that a possible loss did not land; a Season 0
        reading may show a possible loss landed, but showing none proves
        nothing: it may be read before the loss lands."""
        ways = _ways_after(item, settled, history)
        if item.reading.uncovered or unknown(item):
            ways = frozenset() if possible else frozenset(way for way in ways if not way[0])
        elif possible and not all(way[0] for way in ways):
            ways = frozenset()
        return _narrowed(item, ways) if ways else None

    judged = sorted(
        [*settled, *filter(None, (confirming(item) for item in judged
                                  if not _trusted(item, unknown_from)))],
        key=lambda item: (item.reading.read_at, item.reading.trophies))
    matches = matches or proven + [item for item in judged if clean(item)]
    if matches:
        loss = max(shown, *(item.loss for item in matches))
        # The first match showing the final loss decides: a later one proves
        # nothing more, so the saved result does not move to it.
        decider = ([item for item in matches if item.loss == loss] or matches)[0]
        return Verdict(
            # A certain loss must have landed for the whole day; a possible
            # one (a day with no defense slot used) is uncharged until a
            # reading shows otherwise.
            "verified", decider.reading, loss, bool(loss or not loss_certain),
            (), decider.new_day_change, clean=True,
        )
    # A reading showing the lag confirms nothing, and no guess stands beside
    # it when a lagging attack is the ended day's, whose credit the guess
    # counts, or was stamped by the guess's reading, which may lack it too.
    # A new-day attack stamped after it says nothing of it (#20GCYC90Q, 10
    # November 2026: three lagging at 05:44:56 took the 05:04:28 guess away).
    guessed = next((item for item in judged if item.matched and not floored(item)), None)
    stamped = {effect.identity: effect.lands_from for effect in new_day_effects}
    held = () if guessed is None else tuple(
        name for name in lagged if stamped.get(name, UNTIMED) <= guessed.reading.read_at)
    if guessed is not None and start_proven and not held:
        return Verdict(
            "verified", guessed.reading, max(shown, shows(guessed)), False,
            guessed.missed, guessed.new_day_change,
        )
    lagging = next((item.reading for item in judged if set(item.lagged) & set(held)), None)
    return Verdict("unverified", lagging, lagged=held)


def _corrected(
    trusted: list[_Judged], ledger: dict[str, Any], surviving: frozenset[Way] | None,
    raw: tuple[_Judged, ...], others: frozenset[int] = frozenset(), first: Reading | None = None,
    after: Reading | None = None,
) -> Verdict | None:
    """What the first readings in a row to explain a contradiction as a total
    the game took back say (``Verdict.corrected``): each fits the day's end,
    and in order they fit no other end: neither one a contradicting reading,
    or ``raw``, the Reset reading the next day starts from otherwise, could be
    showing, even with attacks it had not shown credited late, nor one their
    own battles in flight allow (``_ends``). So a late credit, or a
    new defense in flight worth what the game took back, corrects nothing
    until a reading tells them apart. Nor does a reading taken at the same
    moment as the contradicting one, as none followed it. A later contradiction belongs to the
    new day and undoes nothing, nor does any undo a loss a reading showed
    landed. For ``_confirmed``, they also fit none of ``others``, and are
    ``first`` and at least one taken later; ``raw`` alone need contradict.
    ``after`` is the reading that confirmed another start: moving from it to
    the day's end takes two readings with no battle in flight, taken after it
    at different times, and none between them contradicting the day's end. On
    15 October 2026 one reading of #PGVJ0CVGQ, 20 minutes after a defense,
    fitted the day's end by chance; the 10 such readings after it did not."""
    floor, loss_certain, history = ledger["floor"], ledger["loss_certain"], surviving
    kept: list[_Judged] = []
    run: list[_Judged] = []
    taken_back: list[_Judged] = []
    decider: _Judged | None = None

    def fitting(readings: list[_Judged], end: int) -> list[_Judged]:
        """These readings judged as if the day ended at ``end``."""
        return [found for item in readings if (found := judge(
            item.reading, **{**ledger, "end_before_loss": end})) is not None]

    def told_apart(telling: list[_Judged]) -> bool:
        return all(
            end == ledger["end_before_loss"] or _settle(fitting([item, *run], end))[0]
            for item in (*taken_back, *raw) for end in _ends(item, ledger)
        ) and all(
            end == ledger["end_before_loss"]
            or any(item.lagged for item in fitting(run, end)) or _settle(fitting(run, end))[0]
            for item in telling for end in _ends(item, ledger)
        ) and all(_settle(fitting(run, end), history)[0] for end in others)

    for item in trusted:
        ways = _following(item.ways, surviving)
        if not ways:
            taken_back.append(item)
            run = []
            continue
        surviving = ways
        kept.append(item := _narrowed(item, ways))
        if taken_back and item.reading.read_at == taken_back[-1].reading.read_at:
            continue
        run.append(item)
        telling = [each for each in run if not (
            each.lagged or len(each.losses) > 1 or _floored(each, floor))]
        quiet = {each.reading.read_at for each in telling if after is not None
                 and not each.ambiguous and each.reading.read_at > after.read_at}
        if decider is None and telling and (after is None or len(quiet) > 1) and (
                taken_back if first is None else telling[0].reading is first
                and telling[-1].reading.read_at > first.read_at) and told_apart(telling):
            decider = telling[-1]
    if decider is None:
        return None
    shown = [item for item in kept if len(item.losses) == 1]
    loss = max((item.loss for item in shown if not _floored(item, floor)), default=0)
    if not loss_certain and any(item.loss > loss for item in shown):
        return None
    return Verdict("verified", decider.reading, loss, bool(loss or not loss_certain),
                   decider.missed, decider.new_day_change)


def _confirmed(
    trusted: list[_Judged], ledger: dict[str, Any], history: frozenset[Way] | None,
    raw: tuple[_Judged, ...],
) -> tuple[int, Reading] | None:
    """The total the next day starts from when the readings fit neither the
    day's end nor the Reset reading (``Verdict.confirmed``): one read after
    the Reset reading with no battle in flight or landed since, and which a
    later reading confirms as ``_corrected`` would the day's end. They must
    not fit the day's end, nor that total with the ended day's latest attacks
    still uncredited. Never when an automatic loss or a raise could explain
    it: at a weekly Reset, every total must be above the raise. After the 24
    December 2026 Reset #20QGGU8VQ read 5,021 at 05:05:36 and 4,981 at
    05:20:00 with no battle between, as did 3 later readings; its battles
    said 5,015."""
    if not raw or ledger["loss_candidates"] or ledger["reset"]:
        return None
    floor, reset_total = ledger["floor"], raw[0].reading.trophies
    day, new_day = ledger["day_effects"], ledger["new_day_effects"]
    gains = [effect.change for effect in sorted(day, key=lambda item: item.lands_from) if effect.change > 0]
    for item in trusted:
        at, total = item.reading.read_at, item.reading.trophies
        if floor is not None and min(total, reset_total, ledger["end_before_loss"]) <= floor:
            continue
        if at <= raw[0].reading.read_at or total == reset_total or any(
                effect.lands_until > at for effect in day) or any(effect.lands_from <= at for effect in new_day):
            continue
        rule = {**ledger, "end_before_loss": total}
        others = {ledger["end_before_loss"], *(total + sum(gains[n:]) for n in range(len(gains)))}
        found = _corrected(
            [each for one in trusted if (each := judge(one.reading, **rule, stale=False)) is not None], rule,
            history, tuple(judge(one.reading, **rule, stale=False) or one for one in raw),
            frozenset(others - {total, reset_total}), item.reading)
        if found is not None and found.reading is not None:
            return total, found.reading
    return None


def _ends(item: _Judged, ledger: dict[str, Any]) -> set[int]:
    """Every end before the automatic loss that the reading could be showing,
    each battle in flight read both ways and every attack credited in time;
    and, for the Reset reading, its own total, which the next day starts from
    unless corrected, however many new-day credits it lacks."""
    at = item.reading.read_at
    end = item.reading.trophies - sum(
        effect.change for effect in ledger["new_day_effects"] if effect.lands_until <= at) + sum(
        effect.change for effect in ledger["day_effects"] if effect.lands_from > at)
    flying = [effect.change * sign for effects, sign in (
        (ledger["new_day_effects"], 1), (ledger["day_effects"], -1))
              for effect in effects if effect.lands_from <= at < effect.lands_until]
    losses = item.losses if item.matched else {0, *ledger["loss_candidates"]}
    ends = {end + loss for loss in losses}
    for change in flying:
        ends |= {total - change for total in ends}
    return ends | {item.reading.trophies + loss for loss in losses if item.reading.reset_reading}


def first_proof(
    readings: Iterable[Reading], *, reset_at: datetime, end_before_loss: int,
    others: Iterable[int] = (), unknown_from: datetime | None = None, start_proven: bool = False,
    history: frozenset[Way] | None = None, proof: Reading | None = None, stale: bool = True,
    **ledger: Any,
) -> Reading | None:
    """The last reading of the first run of readings from the day's end
    Reset on, in time order (the first one, the first two, and so on), that
    proves the day ended at ``end_before_loss`` before its automatic loss
    and at none of ``others`` (``proves_end``): ``decide`` verifies that
    end cleanly from them, and contradicts each other one; the reading
    during the day that already shows the end (``proof``) when no reading
    from the Reset on is needed. A reading after that run cannot take the
    proof back, however often and in whatever order the day is judged.
    ``None`` when no run proves it, as when a reading contradicts it first.
    The rest is ``decide``'s."""
    readings = tuple(readings)
    ledger = {"end_before_loss": end_before_loss, **ledger}
    first = 0
    for other in set(others) - {end_before_loss}:
        rule = {**ledger, "end_before_loss": other}
        ways = _judged(readings, reset_at, rule, False)
        misfit = _verdict(ways, rule, unknown_from=unknown_from, start_proven=start_proven,
                          history=history, proof=proof)
        if misfit.outcome != "contradicted":
            return None
        first = max(first, 1 + next(index for index, item in enumerate(ways)
                                    if item is not None and item.reading is misfit.reading))
    after = sorted((reading for reading in readings if reading.read_at >= reset_at),
                   key=lambda item: (item.read_at, item.trophies))
    judged: list[_Judged | None] = []
    for count in range(len(after) + 1):
        added = judge(after[count - 1], **ledger, stale=stale) if count else None
        if count:
            judged.append(added)
        # A trustworthy reading fitting no value contradicts every longer run.
        if added is not None and not added.matched and _trusted(added, unknown_from):
            return None
        if count < first or count > first and not _may_prove(added, ledger):
            continue
        verdict = _verdict(judged, ledger, unknown_from=unknown_from,
                           start_proven=start_proven, history=history, proof=proof)
        if verdict.outcome == "contradicted":
            return None
        if verdict.outcome == "verified" and verdict.clean:
            return after[count - 1] if count else verdict.reading
    return None


def _may_prove(item: _Judged | None, ledger: dict[str, Any]) -> bool:
    """Whether adding this judged reading can make a run of readings prove
    the day where the run before it did not (``decide``): a match that may
    be clean, or, on a day whose loss is only possible, one not floored,
    which may show more loss than the ones before it. A floored reading is
    never clean and only ever withholds a proof."""
    if item is None or not item.matched or _floored(item, ledger["floor"]):
        return False
    return not (item.ambiguous or item.missed) or (
        bool(ledger["loss_candidates"]) and not ledger["loss_certain"])


def _floored(item: _Judged, floor: int | None) -> bool:
    """A reading of the weekly raise's ``floor``, before or after its new-day
    battles: it proves neither the day's end nor a loss (``decide``)."""
    return floor is not None and floor in (
        item.reading.trophies, item.reading.trophies - item.new_day_change)


def contradiction_during_day(
    readings: Iterable[Reading],
    *,
    day_start: datetime,
    reset_at: datetime,
    start: int,
    pending_loss: int,
    day_effects: tuple[Effect, ...],
    earlier: tuple[Effect, ...] = (),
    floor: int | None = None,
    reset: bool = False,
    unshown: datetime | None = None,
    stale: bool = True,
) -> tuple[Verdict | None, frozenset[Way] | None, Reading | None]:
    """The first trustworthy reading taken during the day, from
    ``DAY_READINGS_FROM`` after its start, that fits no value the ledger
    allows at its time: the day before's end, ``start`` before any weekly
    raise to ``floor``, plus its automatic loss, ``pending_loss``, while it
    may not have landed, which has no fixed time, then raised, then every
    battle of the day landed by then. With ``reset``, on a Season's first day,
    ``start`` is the previous Season's total and the reset to ``floor`` may
    land after the first readings (on 5 October 2026, 112 of 14,877 Day 1
    profiles read from 05:15 still showed the old total). Once every way a
    reading fits has the loss landed, or the raise or reset applied, every
    later one must too. A battle in flight is read both
    ways, and the latest attacks' late credits, ``earlier`` the day before's
    battles already in its end, may be missing. Also every way the day's
    battles may have shown by then, from which the readings from its end
    Reset on go on (``decide``'s ``history``). And, with no reading
    disagreeing, the last that shows the day's end: taken once every battle
    of the day had landed, so none came after it, and fitting one way only
    among those the trustworthy readings before it leave possible; a
    confirm-only one only when no trustworthy one does (``decide``'s
    ``proof``). A battle of the day stamped at ``unshown`` that only the
    opponent has reported counts as one of the day's, landing as late as a
    defense can: the player's own log, which the day is built from, may not
    hold it yet. ``stale`` as ``decide``'s."""
    judged = [
        item for item in (
            judge(
                reading, end_before_loss=start + pending_loss,
                loss_candidates=(pending_loss,) if pending_loss else (),
                loss_certain=bool(pending_loss), day_effects=earlier,
                new_day_effects=day_effects, floor=floor, reset=reset, stale=stale,
            )
            for reading in sorted(readings, key=lambda item: (item.read_at, item.trophies))
            if day_start + DAY_READINGS_FROM <= reading.read_at < reset_at
        )
        if item is not None
    ]
    misfit, settled = _settle(item for item in judged if not item.reading.confirm_only)
    before = {effect.identity for effect in earlier}
    history = None if not settled else frozenset(
        (0, False, shown - before) for _, _, shown in settled[-1].ways)
    landed = max((effect.lands_until for effect in day_effects if effect.change or effect.disputed),
                 default=day_start)
    if unshown is not None:
        landed = max(landed, unshown + MAX_BATTLE_LENGTH + BATTLE_LANDING_LAG)

    def shows_end(item: _Judged) -> bool:
        return item.reading.read_at >= landed and item.matched and not (
            item.ambiguous or item.missed) and len(item.losses) == 1

    confirming = [_narrowed(item, ways) for item in judged
                  if item.reading.confirm_only and (ways := _ways_after(item, settled))]
    proofs = [item.reading for item in settled if shows_end(item)] or [
        item.reading for item in confirming if shows_end(item)]
    return misfit, history, None if misfit or not proofs else proofs[-1]


def _settle(
    judged: Iterable[_Judged], surviving: frozenset[Way] | None = None,
    confirm_after: datetime | None = None,
) -> tuple[Verdict | None, list[_Judged]]:
    """These readings, in order, each with only the ways it fits that can
    follow a way the one before it fits, or one of ``surviving``: a loss
    landed, the weekly raise applied and a credit shown stay so; and the
    first that fits no value or no such way, unless taken after
    ``confirm_after``: that one is left out."""
    settled: list[_Judged] = []
    for item in judged:
        ways = _following(item.ways, surviving)
        if not ways and confirm_after is not None and item.reading.read_at > confirm_after:
            continue
        if not ways:
            landed = max((way[0] for way in surviving or ()), default=0)
            residual = item.residual if not item.matched else (landed - item.loss) or None
            return Verdict("contradicted", item.reading, residual=residual), settled
        surviving = ways
        settled.append(_narrowed(item, ways))
    return None, settled


def _ways_after(
    item: _Judged, settled: list[_Judged], history: frozenset[Way] | None = None,
) -> frozenset[Way]:
    """The ways ``item`` fits that can follow the last of ``settled`` taken
    before it, or ``history`` when none was."""
    return _following(item.ways, next(
        (before.ways for before in reversed(settled)
         if before.reading.read_at <= item.reading.read_at), history))


def _following(ways: frozenset[Way], before: frozenset[Way] | None) -> frozenset[Way]:
    """The ways that can follow one of ``before``, if given."""
    return ways if before is None else frozenset(
        (loss, raised, shown) for loss, raised, shown in ways
        if any((not before_loss or loss == before_loss)
               and (raised or not before_raised) and before_shown <= shown
               for before_loss, before_raised, before_shown in before))


def _narrowed(item: _Judged, ways: frozenset[Way]) -> _Judged:
    losses = {way[0] for way in ways}
    return replace(item, ways=ways, loss=item.loss if item.loss in losses else min(losses))
