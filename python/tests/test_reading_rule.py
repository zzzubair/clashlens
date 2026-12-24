"""One rule for every reading of a Legend day (``reading_rule``).

The day ends on 5,940 before its automatic loss of 70: start 6,000, a +20
attack reported at 07:00 and a 10-trophy defense started at 08:00. The Reset
is at 05:00 the next morning; the loss can land from 05:07 on.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import reconciliation_support as test_reconciliation

from clashlens.domain import allocate_trophies, ranked_day_for
from clashlens.reading_rule import Effect, Reading, contradiction_during_day, decide
from clashlens.reconciliation import (
    BattleContribution,
    PreviousRankedDay,
    reconcile_ranked_day,
)

RESET = datetime(2026, 8, 5, 5, tzinfo=UTC)
DAY_BATTLES = (
    Effect("attack-1", 20, RESET - timedelta(hours=22)),
    Effect("defense-1", -10, RESET - timedelta(hours=21)),
)
END_BEFORE_LOSS = 5940
LOSS = 70


def verdict(*readings: Reading, loss=(LOSS,), certain=True, new_day=(), day=DAY_BATTLES,
            start_proven=True, end=END_BEFORE_LOSS, unknown_from=None, floor=None, proof=None):
    return decide(
        readings, reset_at=RESET, end_before_loss=end,
        loss_candidates=loss, loss_certain=certain, day_effects=day,
        new_day_effects=new_day, unknown_from=unknown_from, start_proven=start_proven,
        floor=floor, proof=proof,
    )


def at(minutes: float) -> datetime:
    return RESET + timedelta(minutes=minutes)


def test_a_reset_reading_before_the_loss_confirms_the_battles_but_not_the_loss() -> None:
    result = verdict(Reading(at(2), 5940, reset_reading=True))

    assert (result.outcome, result.loss, result.exact) == ("verified", 0, False)
    # It still proves the day's end before the loss, the Daily board's number.
    assert result.clean is True


def test_a_reading_showing_the_loss_proves_the_day() -> None:
    result = verdict(Reading(at(2), 5940, reset_reading=True), Reading(at(20), 5870))

    assert (result.outcome, result.loss, result.exact) == ("verified", LOSS, True)
    assert result.reading is not None and result.reading.read_at == at(20)


def test_the_loss_can_show_at_any_time_after_the_reset() -> None:
    # Measured from 7 minutes 38 seconds after the Reset to 05:29, neither
    # bound official: the value says whether the loss had landed.
    assert verdict(Reading(at(2), 5870)).exact is True
    assert verdict(Reading(at(29), 5870)).exact is True
    assert verdict(Reading(at(29), 5940)).loss == 0


def test_a_clean_reading_that_fits_nothing_contradicts_the_day() -> None:
    result = verdict(Reading(at(2), 5938, reset_reading=True))

    # The residual is against the day's end after its loss, 5,870.
    assert (result.outcome, result.residual) == ("contradicted", 68)


def test_a_reading_short_of_some_attack_gains_waits_for_a_later_match() -> None:
    # The Reset reading lacks the +20 attack's gain, reported hours before:
    # the game had not credited the attacker's profile yet. It is read like a
    # reading with that attack in flight, and the 05:20 reading decides.
    result = verdict(Reading(at(2), 5920, reset_reading=True), Reading(at(20), 5870))

    assert (result.outcome, result.exact, result.clean) == ("verified", True, True)
    assert result.reading is not None and result.reading.read_at == at(20)
    # The lag decided nothing, so the saved result does not record it.
    assert result.lagged == ()
    # Alone, it confirms nothing and contradicts nothing.
    alone = verdict(Reading(at(2), 5920, reset_reading=True))
    assert (alone.outcome, alone.lagged) == ("unverified", ("attack-1",))


def test_a_shortfall_no_attack_gains_explain_stays_a_disagreement() -> None:
    # 1 trophy short is no set of the day's attack gains (only +20), so no
    # later match erases it.
    result = verdict(Reading(at(2), 5939, reset_reading=True), Reading(at(20), 5870))

    assert (result.outcome, result.residual) == ("contradicted", 69)
    assert result.reading is not None and result.reading.read_at == at(2)


def test_only_the_latest_attacks_can_lag() -> None:
    # The profile catches up when the player stops attacking, so it can lack
    # the +35 attack at 09:00, or both, but not the earlier +20 alone.
    day = (*DAY_BATTLES, Effect("attack-2", 35, RESET - timedelta(hours=20)))
    lag_35 = verdict(Reading(at(2), 5940, reset_reading=True), day=day, end=5975)
    lag_55 = verdict(Reading(at(2), 5920, reset_reading=True), day=day, end=5975)
    earlier = verdict(Reading(at(2), 5955, reset_reading=True), Reading(at(20), 5905),
                      day=day, end=5975)

    assert (lag_35.outcome, lag_35.lagged) == ("unverified", ("attack-2",))
    assert (lag_55.outcome, lag_55.lagged) == ("unverified", ("attack-1", "attack-2"))
    assert (earlier.outcome, earlier.residual) == ("contradicted", 50)
    # A later reading showing the loss proves the day either way.
    for lagging in (5940, 5920):
        later = verdict(Reading(at(2), lagging, reset_reading=True), Reading(at(20), 5905),
                        day=day, end=5975)
        assert (later.outcome, later.exact, later.lagged) == ("verified", True, ())


def test_a_reading_equal_to_an_earlier_point_of_the_timeline_is_set_aside() -> None:
    # 5,940 is the total before a -15 defense at 04:30 and a +35 attack at
    # 04:40, both landed by 05:02: a profile running late. It neither
    # contradicts nor confirms.
    late = (*DAY_BATTLES, Effect("defense-2", -15, RESET - timedelta(minutes=30)),
            Effect("attack-2", 35, RESET - timedelta(minutes=20)))
    stale = verdict(Reading(at(2), 5940, reset_reading=True), day=late, end=5960)
    later = verdict(Reading(at(2), 5940, reset_reading=True), Reading(at(20), 5890),
                    day=late, end=5960)

    assert stale.outcome == "unverified"
    assert (later.outcome, later.exact) == ("verified", True)
    # The same battles an hour earlier left 5,940 more than 40 minutes
    # before: no profile is taken to lag that long, so the reading contradicts.
    hour_earlier = (*DAY_BATTLES, *(replace(effect, lands_from=effect.lands_from - timedelta(hours=1))
                                    for effect in late[2:]))
    assert verdict(Reading(at(2), 5940, reset_reading=True), day=hour_earlier,
                   end=5960).outcome == "contradicted"
    # After a new-day attack of +30 at 05:10 has landed, a 05:26 reading of
    # the day's end is the same profile running late: the day stays proven.
    new_day = (Effect("next-attack", 30, at(10)),)
    assert verdict(Reading(at(2), 5940, reset_reading=True), Reading(at(26), 5940),
                   new_day=new_day).clean is True
    # One equal to no point of the timeline still contradicts.
    assert verdict(Reading(at(2), 5940, reset_reading=True), Reading(at(26), 5945),
                   new_day=new_day).outcome == "contradicted"
    # So does 5,920, the 5,975 before a -15 defense at 04:30 only with both
    # attacks' credits lagging as well.
    defended = (*DAY_BATTLES, Effect("attack-2", 35, RESET - timedelta(minutes=40)),
                Effect("defense-2", -15, RESET - timedelta(minutes=30)))
    assert verdict(Reading(at(2), 5920, reset_reading=True), day=defended,
                   end=5960).outcome == "contradicted"


def test_a_stale_reading_counts_40_minutes_from_the_battle_it_matches_up_to() -> None:
    # 5,940 lacks a -15 defense at 04:30 and a +35 attack at 04:40. It is the
    # total just before the attack, with the defense still landing, so the
    # 40 minutes run from 04:40 and the missing defense is 50 minutes old.
    late = (*DAY_BATTLES, Effect("defense-2", -15, RESET - timedelta(minutes=30)),
            Effect("attack-2", 35, RESET - timedelta(minutes=20)))

    def read(when: datetime) -> str:
        return verdict(Reading(when, 5940), day=late, end=5960).outcome

    assert read(at(20)) == "unverified"
    assert read(at(20) + timedelta(seconds=1)) == "contradicted"


def test_a_defense_can_show_up_to_150_seconds_before_it_ends() -> None:
    # A defense of 10 stamped 15:00 that lasted 180 s: from 5 to 13 October
    # 2026 a reading showed one up to 134 s before its stamp plus its length.
    # Read at 15:00:46 the profile may show it; at 15:00:20, 160 s before,
    # it cannot yet.
    stamp = test_reconciliation.DAY.start + timedelta(hours=10)

    def read_after(seconds: int):
        return reconcile_ranked_day(test_reconciliation._input(
            contributions=(
                BattleContribution("attack-1", "offense", 20,
                                   battle_timestamp=stamp - timedelta(hours=8)),
                BattleContribution("defense-1", "defense", 10, battle_timestamp=stamp,
                                   battle_seconds=180),
            ),
            readings=(Reading(stamp + timedelta(seconds=seconds), 6010),)))

    assert read_after(46).state == "Complete"
    assert read_after(20).state == "Inconsistent"


def test_a_clean_reading_after_an_exact_match_still_contradicts_the_day() -> None:
    result = verdict(Reading(at(20), 5870), Reading(at(40), 5880))

    assert (result.outcome, result.residual) == ("contradicted", 10)
    assert result.reading is not None and result.reading.read_at == at(40)
    # Readings of 5,880 and then 5,870 against 5,870: the first decides.
    settled = verdict(Reading(at(20), 5880), Reading(at(30), 5875), Reading(at(40), 5870))
    assert (settled.outcome, settled.residual) == ("contradicted", 10)


def test_a_reading_an_hour_after_the_reset_can_confirm_a_proven_day_but_not_contradict_it() -> None:
    """#LGRUVPGGC, 6 November 2026: proven at 05:23, then a 13:58 reading 27
    off fits nothing; the 05:23 reading still decides. Nor can a later one
    take back the loss it showed landed. A day read before its loss at 05:04
    is still shown the loss by a 07:00 reading, and a 09:00 misfit takes
    neither away. Inside the first hour a misfit still contradicts, as does
    any on a day nothing had proven before it."""
    proven, misfit = Reading(at(23), 5870), Reading(at(538), 5897)
    result = verdict(proven, misfit)
    assert (result.outcome, result.loss, result.exact, result.reading) == (
        "verified", LOSS, True, proven)
    assert verdict(proven, Reading(at(180), 5940)).reading == proven
    shows = verdict(Reading(at(4), 5940, reset_reading=True), Reading(at(120), 5870),
                    Reading(at(240), 5897))
    assert (shows.outcome, shows.loss, shows.exact) == ("verified", LOSS, True)
    assert verdict(proven, Reading(at(59), 5897)).outcome == "contradicted"
    assert verdict(misfit).outcome == "contradicted"
    assert verdict(misfit, Reading(at(600), 5870)).outcome == "contradicted"


def test_a_reading_after_new_day_battles_the_logs_hold_still_contradicts() -> None:
    # A +30 attack is reported at 05:38; continuous logs hold it, so a 05:55
    # reading of 5,910 fits nothing the ledger allows: neither 5,940 + 30 nor
    # 5,870 + 30.
    new_day = (Effect("next-attack", 30, at(38)),)
    result = verdict(Reading(at(55), 5910), new_day=new_day)

    assert (result.outcome, result.residual) == ("contradicted", 10)
    # Only the opponent's log has a defense reported at 05:10 yet: a 05:15
    # reading may show it, so it cannot contradict.
    assert verdict(Reading(at(15), 5880), unknown_from=at(10)).outcome == "unverified"


def test_a_reading_in_a_battles_landing_span_is_read_both_ways() -> None:
    late_attack = Effect("attack-late", 40, RESET - timedelta(minutes=2))
    day = (*DAY_BATTLES, late_attack)
    # The day ends on 5,980 before the loss. Read 4 minutes after the
    # attack's report, within its landing span: without the attack it fits,
    # so it confirms, but only as read one way.
    result = verdict(Reading(at(2), 5940, reset_reading=True), day=day, end=5980)

    assert (result.outcome, result.exact, result.missed) == (
        "verified", False, ("attack-late",))
    # The same guess needs a proven start.
    assert verdict(Reading(at(2), 5940, reset_reading=True), day=day, end=5980,
                   start_proven=False).outcome == "unverified"
    # With the attack shown, the reading is clean and exact once the loss landed.
    assert verdict(Reading(at(20), 5910), day=day, end=5980).exact is True


def test_a_clean_later_reading_disproves_a_reading_read_one_way() -> None:
    late_attack = Effect("attack-late", 40, RESET - timedelta(minutes=2))
    result = verdict(
        Reading(at(2), 5940, reset_reading=True), Reading(at(20), 5900),
        day=(*DAY_BATTLES, late_attack), end=5980,
    )

    assert result.outcome == "contradicted"


def test_a_late_reading_less_the_new_day_battles_it_shows_verifies_the_day() -> None:
    # Read at 05:41 after a new-day +30 attack (05:20) and a 15-trophy
    # defense started at 05:26 lasting 2 minutes, both landed; a +40 attack
    # reported after the reading is not in it.
    new_day = (
        Effect("next-attack", 30, at(20)),
        Effect("next-defense", -15, at(28)),
        Effect("later-attack", 40, at(51)),
    )
    result = verdict(Reading(at(41), 5885), new_day=new_day)

    assert (result.outcome, result.exact, result.new_day_change) == ("verified", True, 15)
    # 5,885 is 5,940 - 70 + 30 - 15. One trophy off, with the logs holding
    # every battle, it contradicts, as it does before the first new-day battle.
    assert verdict(Reading(at(41), 5886), new_day=new_day).outcome == "contradicted"
    assert verdict(Reading(at(15), 5871), new_day=new_day).outcome == "contradicted"


def test_a_new_day_battle_in_flight_at_the_reading_leaves_it_read_both_ways() -> None:
    new_day = (Effect("next-attack", 30, at(38)),)
    # Read 3 minutes after the attack's report: with or without it.
    assert verdict(Reading(at(41), 5870), new_day=new_day).exact is False
    assert verdict(Reading(at(41), 5900), new_day=new_day).exact is False
    # Neither fits, with or without the attack, before or after the loss, nor
    # short the +20 attack's late credit: a disagreement, which a later match
    # does not erase.
    assert verdict(Reading(at(41), 5885), new_day=new_day).outcome == "contradicted"
    result = verdict(Reading(at(41), 5885), Reading(at(60), 5900), new_day=new_day)
    assert (result.outcome, result.reading.read_at) == ("contradicted", at(41))


def test_a_disputed_battle_in_flight_makes_the_reading_unjudgeable() -> None:
    new_day = (Effect("disputed", 30, at(20), disputed=True),)
    assert verdict(Reading(at(41), 5900), new_day=new_day).outcome == "unverified"
    # Reported after the reading, it does not matter.
    assert verdict(Reading(at(15), 5870), new_day=new_day).outcome == "verified"


def test_a_season_zero_reading_can_confirm_but_never_contradict() -> None:
    assert verdict(Reading(at(20), 5870, confirm_only=True)).outcome == "verified"
    assert verdict(Reading(at(20), 5000, confirm_only=True)).outcome == "unverified"
    # Nor can its match overturn a trusted reading's contradiction.
    result = verdict(Reading(at(20), 5880), Reading(at(40), 5870, confirm_only=True))
    assert (result.outcome, result.residual) == ("contradicted", 10)


def test_a_day_with_no_used_defense_slot_is_charged_only_when_a_reading_shows_it() -> None:
    # The charge for all 8 slots, 304, is possible but not certain.
    charged = verdict(Reading(at(20), 5636), loss=(304,), certain=False)
    kept = verdict(Reading(at(20), 5940), loss=(304,), certain=False)
    early = verdict(Reading(at(2), 5940, reset_reading=True), loss=(304,), certain=False)

    assert (charged.loss, charged.exact) == (304, True)
    assert (kept.loss, kept.exact) == (0, True)
    assert (early.outcome, early.loss, early.exact) == ("verified", 0, True)
    # A later reading showing the charge outranks an earlier one without it.
    later = verdict(Reading(at(2), 5940, reset_reading=True), Reading(at(20), 5636),
                    loss=(304,), certain=False)
    assert (later.loss, later.exact) == (304, True)


def test_a_confirm_only_reading_never_settles_that_a_possible_loss_missed() -> None:
    # With no defense slot used the day may be charged 304, which can land
    # after a reading: a Season 0 profile showing none proves nothing.
    kept = verdict(Reading(at(2), 5940, confirm_only=True), loss=(304,), certain=False)
    charged = verdict(Reading(at(20), 5636, confirm_only=True), loss=(304,), certain=False)

    assert kept.outcome == "unverified"
    assert (charged.outcome, charged.loss, charged.exact) == ("verified", 304, True)


def test_a_reading_after_an_opponent_only_battle_never_settles_that_a_possible_loss_missed() -> None:
    # A zero-defense day ends at 6,000 before a possible 320 charge. The
    # opponent reports a new-day attack at 05:10 that the player's own log
    # lacks; the 05:20 profile may show it, so its 6,000 proves no charge missed.
    result = verdict(Reading(at(20), 6000), loss=(320,), certain=False, end=6000,
                     unknown_from=at(10))

    assert result.outcome == "unverified"


def test_no_confirm_only_reading_undoes_a_charge_a_reading_showed() -> None:
    # 05:20 shows the 304 charge. At 13:00, after battles no saved log holds
    # yet, the profile is back at 5,940: it can only confirm, and the charge
    # cannot be undone, nor by one confirm-only reading after another.
    charged = Reading(at(20), 5636)
    uncharged = Reading(at(480), 5940, confirm_only=True)
    for readings in ((charged, uncharged),
                     (replace(charged, confirm_only=True), uncharged)):
        result = verdict(*readings, loss=(304,), certain=False)
        assert (result.outcome, result.loss, result.exact) == ("verified", 304, True)
        assert result.reading.read_at == charged.read_at


def test_a_loss_shown_landed_never_un_lands() -> None:
    # A 05:02 reading matches the 304 charge; a covered 05:20 reading shows
    # 5,940, no charge. One of them is wrong, so the day is Uncertain.
    result = verdict(Reading(at(2), 5636), Reading(at(20), 5940), loss=(304,),
                     certain=False)

    assert (result.outcome, result.residual) == ("contradicted", 304)
    assert result.reading is not None and result.reading.read_at == at(20)


def test_a_later_reading_confirms_the_loss_after_a_new_day_battle() -> None:
    # A zero-defense day ends at 6,000 before its possible 320 charge. 05:02
    # reads 6,000; a +40 attack at 05:08 lands; a covered 05:30 reading of
    # 5,720 shows the charge, so the day ends at 5,680.
    new_day = (Effect("next-attack", 40, at(8)),)
    result = verdict(Reading(at(2), 6000, reset_reading=True), Reading(at(30), 5720),
                     loss=(320,), certain=False, end=6000, new_day=new_day)

    assert (result.outcome, result.loss, result.exact) == ("verified", 320, True)
    assert result.reading is not None and result.reading.read_at == at(30)


def test_a_zero_star_attack_gains_the_attacker_what_the_defender_does_not_lose() -> None:
    # 0 stars at 10%: the attacker gains 1, the defender loses nothing, and
    # each player's day takes their own amount.
    allocation = allocate_trophies(0, 10)
    assert (allocation.attacker_gain, allocation.defender_loss) == (1, 0)
    at_two = RESET - timedelta(hours=2)
    attacker = verdict(Reading(at(20), 5871), end=5941, day=(
        *DAY_BATTLES, Effect("zero-star", allocation.attacker_gain, at_two)))
    defender = verdict(Reading(at(20), 5870), day=(
        *DAY_BATTLES, Effect("zero-star", -allocation.defender_loss, at_two)))

    assert (attacker.outcome, attacker.exact) == ("verified", True)
    assert (defender.outcome, defender.exact) == ("verified", True)


def test_no_reading_leaves_the_day_unverified() -> None:
    assert verdict().outcome == "unverified"


def test_a_reading_during_the_day_must_show_the_battles_landed_by_then() -> None:
    # The day starts at 6,000 at 05:00; the +20 attack is reported at 07:00
    # and the 10-trophy defense starts at 08:00 (DAY_BATTLES).
    day_start = RESET - timedelta(days=1)

    def during(*readings: Reading, pending_loss: int = 0):
        return contradiction_during_day(
            readings, day_start=day_start, reset_at=RESET, start=6000,
            pending_loss=pending_loss, day_effects=DAY_BATTLES,
        )[0]

    noon = day_start + timedelta(hours=7)
    assert during(Reading(noon, 6010)) is None
    found = during(Reading(noon, 6100))
    assert found is not None and (found.reading.read_at, found.residual) == (noon, 90)
    # At 07:03 the attack may or may not have landed: either way fits, and
    # a value fitting neither way disagrees.
    assert during(Reading(day_start + timedelta(hours=2, minutes=3), 6000)) is None
    assert during(Reading(day_start + timedelta(hours=2, minutes=3), 6020)) is None
    found = during(Reading(day_start + timedelta(hours=2, minutes=3), 6010))
    assert found is not None and found.residual == 10
    # The day before's automatic loss may not have landed at 05:20.
    assert during(Reading(day_start + timedelta(minutes=20), 6070), pending_loss=70) is None
    # Once a reading shows it landed, a later one without it disagrees.
    landed = Reading(day_start + timedelta(minutes=20), 6000)
    unlanded = Reading(day_start + timedelta(minutes=90), 6080)
    assert during(landed, pending_loss=80) is None
    found = during(landed, unlanded, pending_loss=80)
    assert found is not None and (found.reading, found.residual) == (unlanded, 80)
    # Before 05:15 the day before's last credits may still be landing, and a
    # Season 0 reading can only confirm.
    assert during(Reading(day_start + timedelta(minutes=10), 5900)) is None
    assert during(Reading(noon, 6100, confirm_only=True)) is None


def test_the_weekly_raise_hides_a_possible_charge_a_reading_may_show() -> None:
    # A Sunday ending at 5,310 with no defense slot used may be charged 320,
    # which the Monday raise lifts from 4,990 to 5,000: a 5,000 reading, or
    # 5,030 after a new-day +30 attack, fits but cannot prove the charge.
    day = test_reconciliation._input(
        start_trophies=5310, next_start_trophies=5000, contributions=(),
        previous_day=PreviousRankedDay(True, 8, 320, 0), boundary_kind="weekly",
    )
    attack = BattleContribution("next-attack", "offense", 30,
                                battle_timestamp=day.ranked_day.end + timedelta(minutes=5))
    later = replace(day, next_start_trophies=5310, new_day_contributions=(attack,),
                    readings=(Reading(day.ranked_day.end + timedelta(minutes=20), 5030),))

    for data in (day, later):
        result = reconcile_ranked_day(data)
        assert (result.state, result.failure_reasons) == ("Partial", ("end_reading_unverified",))
        assert result.final_trophies_before_reset == 5310


def test_a_delayed_attack_credit_and_a_battle_in_flight_read_together() -> None:
    # The +20 attack landed at 04:44 but its credit has not shown; a
    # 10-trophy defense started at 04:55 may not have either. 6,000 lacks both.
    day = (Effect("attack", 20, at(-20)), Effect("defense", -10, at(-5)))
    result = verdict(Reading(at(2), 6000, reset_reading=True), day=day, end=6010)

    assert (result.outcome, result.lagged) == ("unverified", ("attack",))


def test_a_loss_every_reading_of_it_shows_landed_never_un_lands() -> None:
    # A new-day +30 attack reported at 05:17 is in flight at 05:20, whose
    # 5,870 fits only without it and with the 70 loss. At 05:40 5,970 fits
    # only without the loss: it disagrees.
    new_day = (Effect("next-attack", 30, at(17)),)
    result = verdict(Reading(at(20), 5870), Reading(at(40), 5970), new_day=new_day)

    assert (result.outcome, result.residual) == ("contradicted", 70)
    assert result.reading is not None and result.reading.read_at == at(40)

    # So too during the day: from a settled 6,000 with the day before's 80
    # loss pending, 05:20 reads 6,000 while a +30 attack reported at 05:17
    # is in flight, which only fits with the loss landed.
    day_start = RESET - timedelta(days=1)
    attack = (Effect("attack", 30, day_start + timedelta(minutes=17)),)
    found = contradiction_during_day(
        (Reading(day_start + timedelta(minutes=20), 6000),
         Reading(day_start + timedelta(hours=1), 6110)),
        day_start=day_start, reset_at=RESET, start=6000, pending_loss=80,
        day_effects=attack,
    )[0]
    assert found is not None and (found.reading.trophies, found.residual) == (6110, 80)


def test_a_reading_after_an_opponent_only_battle_never_shows_a_possible_charge() -> None:
    # The day may be charged 40. An opponent reports a new-day 40-trophy
    # defense the player's log lacks; the 05:20 profile's 5,960 may be that.
    result = verdict(Reading(at(20), 5960), loss=(40,), certain=False, end=6000,
                     unknown_from=at(10))

    assert result.outcome == "unverified"


def test_a_monday_reading_before_the_loss_shows_the_day_before_unraised() -> None:
    # Sunday ended at 4,900 after its 200 loss, so Monday starts at 5,000.
    # Before the loss lands the profile shows 5,100, never 5,200.
    def monday(trophies: int):
        return reconcile_ranked_day(test_reconciliation._input(
            start_trophies=5000, next_start_trophies=5000, contributions=(),
            previous_day=PreviousRankedDay(True, 8, 200, 0, automatic_loss=200,
                                           final_trophies=4900),
            readings=(Reading(test_reconciliation.DAY.start + timedelta(minutes=20),
                              trophies),),
        ))

    assert "trophy_equation_mismatch" not in monday(5100).failure_reasons
    assert "trophy_equation_mismatch" in monday(5200).failure_reasons


def test_a_reading_after_a_reset_that_hides_the_end_must_show_the_reset_total() -> None:
    # The day ends at 4,840 and the weekly raise takes it to 5,000, which
    # hides its end. A later 5,010, with no new-day battle, disagrees.
    day = test_reconciliation._input(start_trophies=4900, next_start_trophies=5000,
                                     boundary_kind="weekly")
    later = test_reconciliation.DAY.end + timedelta(minutes=20)
    kept = reconcile_ranked_day(replace(day, readings=(Reading(later, 5000),)))
    wrong = reconcile_ranked_day(replace(day, readings=(Reading(later, 5010),)))

    assert kept == reconcile_ranked_day(day)
    assert "trophy_equation_mismatch" not in kept.failure_reasons
    assert "trophy_equation_mismatch" in wrong.failure_reasons


def test_a_late_credit_for_a_new_day_attack_is_the_lag_not_a_disagreement() -> None:
    # A new-day +40 attack reported at 05:08 has landed by 05:30, yet the
    # profile still lacks it: 5,870 is the day's end after its loss.
    new_day = (Effect("next-attack", 40, at(8)),)
    result = verdict(Reading(at(30), 5870), new_day=new_day)

    assert (result.outcome, result.lagged) == ("unverified", ("next-attack",))


def test_the_first_clean_match_showing_the_final_loss_decides() -> None:
    # 05:02 proves the end before the loss; 05:20 and 05:40 both show it
    # landed. The 05:20 one decides, and the 05:40 one moves nothing.
    readings = (Reading(at(2), 5940, reset_reading=True), Reading(at(20), 5870))
    result = verdict(*readings)

    assert (result.outcome, result.reading, result.loss) == ("verified", readings[1], LOSS)
    assert verdict(*readings, Reading(at(40), 5870)) == result


def test_a_later_lag_of_new_day_attacks_after_the_guess_leaves_it_standing() -> None:
    # As #20GCYC90Q on 10 November 2026: the 05:04 reading shows the day's
    # end with a new-day defense of 10 from 05:01 in flight, a guess. Three
    # new-day attacks of 30 from 05:20 land, and a 05:45 reading, the loss
    # landed, still lacks their 90: it says nothing of the guess.
    defense = Effect("next-defense", -10, at(1))
    new_day = (defense, *(Effect(f"next-attack-{n}", 30, at(20 + 5 * n)) for n in range(3)))
    guess = Reading(at(4), 5940)
    result = verdict(guess, Reading(at(45), 5860), new_day=new_day)

    assert (result.outcome, result.reading, result.exact, result.lagged) == (
        "verified", guess, False, ())
    # One stamped before the guess was read may be missing from it too: the
    # guess at 05:15 read an attack of 30 from 05:12, in flight, as not shown.
    early = (replace(new_day[1], lands_from=at(12)),)
    held = verdict(Reading(at(15), 5940), Reading(at(45), 5870), new_day=early)
    assert (held.outcome, held.lagged) == ("unverified", ("next-attack-0",))
    assert held.reading is not None and held.reading.read_at == at(45)


def test_readings_before_and_after_a_loss_both_confirm_across_the_weekly_raise() -> None:
    # The day ends at 5,040 before its 70 loss, 4,970 after it, raised to
    # 5,000. The 05:00 Reset reading of 5,040 came before the loss and 05:20
    # shows the raised 5,000: both fit, and the hidden end stays unproven.
    day = test_reconciliation._input(start_trophies=5030, next_start_trophies=5040,
                                     boundary_kind="weekly")
    later = Reading(test_reconciliation.DAY.end + timedelta(minutes=20), 5000)
    result = reconcile_ranked_day(replace(day, readings=(later,)))

    assert (result.state, result.confidence, result.failure_reasons) == (
        "Complete", "inferred", ())
    assert (result.final_trophies_before_reset, result.next_start_trophies) == (4970, 5000)


def test_a_season_reset_removes_the_day_befores_pending_loss() -> None:
    # The previous Season ended at 5,800 after a 70 loss; Day 1 starts at
    # 5,000. A 05:20 reading of 5,070 is not the old loss still to land.
    def day_1(trophies: int):
        return reconcile_ranked_day(test_reconciliation._input(
            start_trophies=5000, next_start_trophies=5000, contributions=(),
            season_first_day=True,
            previous_day=PreviousRankedDay(True, 8, 70, 0, automatic_loss=70,
                                           final_trophies=5800),
            readings=(Reading(test_reconciliation.DAY.start + timedelta(minutes=20),
                              trophies),),
        ))

    assert "trophy_equation_mismatch" in day_1(5070).failure_reasons
    assert "trophy_equation_mismatch" not in day_1(5000).failure_reasons


def test_an_official_season_total_shows_a_possible_charge() -> None:
    # Day 28 starts at 6,000 with no battle; the day before's eight defenses
    # lost 320. The official Season total of 5,680 shows the 320 charge.
    result = reconcile_ranked_day(test_reconciliation._input(
        start_trophies=6000, next_start_trophies=5680, contributions=(),
        previous_day=PreviousRankedDay(True, 8, 320, 0),
        end_baseline_evidence={"official_final_trophies": 5680},
    ))

    assert (result.state, result.automatic_defense_loss) == ("Complete", 320)
    assert (result.final_trophies_before_reset, result.next_start_trophies) == (5680, 5680)
    assert "trophy_equation_mismatch" not in result.failure_reasons


def test_an_unreadable_new_day_row_leaves_the_official_season_total_standing() -> None:
    # As above, but a log saved after the Season reset holds a row whose time
    # cannot be read: the official total still shows the 320 charge.
    result = reconcile_ranked_day(test_reconciliation._input(
        start_trophies=6000, next_start_trophies=5680, contributions=(),
        previous_day=PreviousRankedDay(True, 8, 320, 0),
        end_baseline_evidence={"official_final_trophies": 5680},
        unreadable_from=test_reconciliation.DAY.end,
    ))

    assert (result.state, result.automatic_defense_loss) == ("Complete", 320)
    assert result.final_trophies_before_reset == 5680


def test_a_battle_worth_no_trophies_in_flight_leaves_the_reading_exact() -> None:
    # A zero-trophy attack reported at 04:59 may or may not show at 05:02:
    # either way 5,870 is the same, so the reading proves the day.
    day = (*DAY_BATTLES, Effect("zero-trophy", 0, at(-1)))
    result = verdict(Reading(at(2), 5870), day=day)

    assert (result.outcome, result.exact, result.clean) == ("verified", True, True)


def test_a_reading_still_judges_a_day_with_all_16_battles_despite_a_log_gap() -> None:
    # Eight +30 attacks and eight 30-trophy defenses leave 6,000; the logs do
    # not overlap, yet none can be missing. A noon reading of 6,010 disagrees.
    first, middle, last = test_reconciliation._coverage()
    battles = tuple(
        BattleContribution(f"{lens}-{index}", lens, 30)
        for lens in ("offense", "defense") for index in range(8)
    )
    day = test_reconciliation._input(
        start_trophies=6000, next_start_trophies=6000, contributions=battles,
        coverage_observations=(first, replace(middle, battle_identities=("daily",)), last),
        readings=(Reading(test_reconciliation.DAY.start + timedelta(hours=7), 6010),),
    )
    result = reconcile_ranked_day(day)

    assert result.state == "Inconsistent"
    assert "trophy_equation_mismatch" in result.failure_reasons

    # Without it, a 05:20 Reset reading of 6,040 already showing a new-day
    # +40 attack proves the day like any other: Complete, so the next day
    # starts from the corrected 6,000 and counts the attack once.
    end = test_reconciliation.DAY.end
    attack = BattleContribution("next-attack", "offense", 40,
                                battle_timestamp=end + timedelta(minutes=8))
    result = reconcile_ranked_day(replace(
        day, readings=(), next_start_trophies=6040, new_day_contributions=(attack,),
        end_baseline_evidence={"profile": {"observed_at": (end + timedelta(minutes=20)).isoformat()}},
    ))

    assert (result.state, result.confidence, result.coverage_complete) == (
        "Complete", "exact", True)
    assert result.next_start_trophies == 6000


def test_the_day_befores_late_attack_credit_carries_into_the_next_day() -> None:
    # The day before's last +40 attack has not shown yet, nor today's 05:10
    # +30 attack; today's 05:12 defense lost 40. From a start of 6,000,
    # 05:20 reads 5,920: both credits are late, which is no disagreement.
    day_start = RESET - timedelta(days=1)
    earlier = (Effect("b-attack", 40, day_start - timedelta(minutes=30)),)
    day = (Effect("c-attack", 30, day_start + timedelta(minutes=5)),
           Effect("c-defense", -40, day_start + timedelta(minutes=6)))

    def during(trophies: int):
        return contradiction_during_day(
            (Reading(day_start + timedelta(minutes=20), trophies),), day_start=day_start,
            reset_at=RESET, start=6000, pending_loss=0, day_effects=day, earlier=earlier,
        )[0]

    assert during(5920) is None
    assert during(5915) is not None


def test_a_reading_late_credits_also_explain_proves_no_loss_until_they_show() -> None:
    # The day ends at 6,080 before its 80 loss, its last +40 attack's credit
    # late; a new-day +40 attack at 05:08 is late too. 05:20 reads 6,040:
    # the loss, or both credits missing. 05:25 shows both credits, 6,120,
    # and 05:29 6,040 again: shown credits cannot hide again, so that is the
    # loss landed. None of them disagrees.
    result = verdict(
        Reading(at(20), 6040), Reading(at(25), 6120), Reading(at(29), 6040),
        loss=(80,), end=6080, day=(Effect("attack", 40, at(-20)),),
        new_day=(Effect("next-attack", 40, at(8)),),
    )

    assert (result.outcome, result.loss) == ("verified", 80)


def test_no_late_credit_carries_into_a_seasons_first_day() -> None:
    # The previous Season's last +40 attack is not in Day 1's 5,000 start, so
    # a 05:20 reading of 4,960 is not its late credit: it disagrees.
    old_attack = BattleContribution(
        "old-attack", "offense", 40,
        battle_timestamp=test_reconciliation.DAY.start - timedelta(minutes=30))
    result = reconcile_ranked_day(test_reconciliation._input(
        start_trophies=5000, next_start_trophies=5000, contributions=(),
        season_first_day=True, previous_day_contributions=(old_attack,),
        readings=(Reading(test_reconciliation.DAY.start + timedelta(minutes=20), 4960),),
    ))

    assert "trophy_equation_mismatch" in result.failure_reasons


def test_a_reading_that_fits_charged_or_uncharged_proves_no_charge() -> None:
    # A day with no defense slot used ends at 6,080 before a possible 80
    # charge, after two +40 attacks. 05:20 reads 6,000: the charge, or both
    # credits late. 05:25 reads 6,080: uncharged, so the day stays uncharged.
    day = (Effect("attack-1", 40, at(-60)), Effect("attack-2", 40, at(-40)))
    early = Reading(at(20), 6000)
    both = verdict(early, Reading(at(25), 6080), loss=(80,), certain=False, end=6080, day=day)
    alone = verdict(early, loss=(80,), certain=False, end=6080, day=day)

    assert (both.outcome, both.loss, both.exact) == ("verified", 0, True)
    assert (alone.loss, alone.exact) == (0, False)


def test_the_weekly_raise_applies_to_the_day_befores_late_credits_and_loss_together() -> None:
    # Sunday ends at 5,100 before its 200 loss, 4,900 after, raised to
    # Monday's 5,000; its last +40 attack's credit may be late. Monday has no
    # battle by 05:20: 5,100, 5,060 or the raised 5,000 fit; 4,960 does not.
    def monday(trophies: int):
        return reconcile_ranked_day(test_reconciliation._input(
            start_trophies=5000, next_start_trophies=5000, contributions=(),
            previous_day=PreviousRankedDay(True, 8, 200, 0, automatic_loss=200,
                                           final_trophies=4900),
            previous_day_contributions=(BattleContribution(
                "sunday-attack", "offense", 40,
                battle_timestamp=test_reconciliation.DAY.start - timedelta(minutes=30)),),
            readings=(Reading(test_reconciliation.DAY.start + timedelta(minutes=20),
                              trophies),),
        )).failure_reasons

    for fits in (5100, 5060, 5000):
        assert "trophy_equation_mismatch" not in monday(fits), fits
    assert "trophy_equation_mismatch" in monday(4960)


def test_the_weekly_raise_once_shown_never_goes_back() -> None:
    # Sunday ends at 5,100 before its 200 loss, 4,900 after it. 05:20 reads
    # the raised 5,000; 05:30 reads 4,900, unraised: it disagrees, and so it
    # does when judging Sunday from its end Reset on.
    day_start = RESET - timedelta(days=1)
    found = contradiction_during_day(
        (Reading(day_start + timedelta(minutes=20), 5000),
         Reading(day_start + timedelta(minutes=30), 4900)),
        day_start=day_start, reset_at=RESET, start=4900, pending_loss=200,
        day_effects=(), floor=5000,
    )[0]
    sunday = decide(
        (Reading(at(20), 5000), Reading(at(30), 4900)), reset_at=RESET,
        end_before_loss=5100, loss_candidates=(200,), loss_certain=True,
        day_effects=(), new_day_effects=(), start_proven=True, floor=5000,
    )

    assert found is not None and found.reading.trophies == 4900
    assert (sunday.outcome, sunday.reading.trophies) == ("contradicted", 4900)


def test_the_weekly_raise_can_land_after_the_reset_reading() -> None:
    # Sunday ends at 4,940 with no loss. On 12 October 2026 the game raised
    # such totals from about 05:20, after the 05:04 Reset reading: 4,940
    # then 5,000 both fit. Unraised again at 05:40, it disagrees.
    readings = (Reading(at(4), 4940, reset_reading=True), Reading(at(20), 5000))
    raised = verdict(*readings, loss=(), end=4940, day=(), floor=5000)
    undone = verdict(*readings, Reading(at(40), 4940), loss=(), end=4940, day=(), floor=5000)

    assert raised.outcome == "verified"
    assert (undone.outcome, undone.reading.trophies) == ("contradicted", 4940)


def test_a_reading_no_single_way_of_the_earlier_ones_leads_to_disagrees() -> None:
    # Sunday starts at 4,980 and gains 40, 30, 30, 40 and 40 with no defense
    # slot used, so it ends at 5,160 before a possible 80 charge. Monday's
    # 5,000 needs the charge or the raise; 4,980 after it needs neither
    # (every credit late), which no way the 5,000 fits can lead to.
    day = tuple(Effect(f"attack-{index}", gain, at(-60 + 10 * index))
                for index, gain in enumerate((40, 30, 30, 40, 40)))
    result = verdict(
        Reading(at(20), 5000), Reading(at(30), 4980), Reading(at(40), 5160),
        loss=(80,), certain=False, end=5160, day=day, floor=5000,
    )

    assert (result.outcome, result.reading.trophies) == ("contradicted", 4980)


def test_a_raise_that_changes_nothing_still_counts_as_applied() -> None:
    # Sunday ends at 5,220 before its 200 loss, 5,020 after, its last +40
    # credit late. Monday's 5,000 is the raised 4,980; 5,020 once the credit
    # shows is the raise applied to a total above 5,000. Both fit, judging
    # Sunday and during Monday.
    sunday_attack = Effect("sunday-attack", 40, at(-30))
    sunday = verdict(Reading(at(20), 5000), Reading(at(40), 5020), end=5220,
                     loss=(200,), day=(sunday_attack,), floor=5000)
    monday_start = RESET
    during = contradiction_during_day(
        (Reading(monday_start + timedelta(minutes=20), 5000),
         Reading(monday_start + timedelta(minutes=40), 5020)),
        day_start=monday_start, reset_at=monday_start + timedelta(days=1), start=5020,
        pending_loss=200, day_effects=(), earlier=(sunday_attack,), floor=5000,
    )[0]

    assert sunday.outcome == "verified"
    assert during is None


def test_a_monday_reading_can_show_the_raise_when_sunday_ended_above_5000() -> None:
    # As above, judged during Monday: Sunday ended at 5,020 after its 200
    # loss, so Monday starts there. 05:20 reads the raised 5,000.
    day = test_reconciliation.DAY
    monday = ranked_day_for(day.start - timedelta(hours=12))
    assert monday.start.weekday() == 0
    result = reconcile_ranked_day(test_reconciliation._input(
        ranked_day=monday, now=monday.end + timedelta(minutes=1),
        coverage_observations=tuple(
            replace(item, observed_at=item.observed_at - timedelta(days=1))
            for item in test_reconciliation._coverage()),
        start_trophies=5020, next_start_trophies=5020, contributions=(),
        previous_day=PreviousRankedDay(True, 8, 200, 0, automatic_loss=200,
                                       final_trophies=5020),
        previous_day_contributions=(BattleContribution(
            "sunday-attack", "offense", 40,
            battle_timestamp=monday.start - timedelta(minutes=30)),),
        readings=(Reading(monday.start + timedelta(minutes=20), 5000),),
    ))

    assert "trophy_equation_mismatch" not in result.failure_reasons


def test_a_credit_shown_during_the_day_stays_shown_after_its_end() -> None:
    # Tuesday starts at 6,000, gains 40 at 09:00 (read at 09:20 as 6,040),
    # then loses eight defenses of 40: it ends at 5,720. Wednesday's 05:20
    # 5,680 would be that +40 credit missing again, which cannot be.
    day = test_reconciliation.DAY
    battles = (BattleContribution("attack", "offense", 40,
                                  battle_timestamp=day.start + timedelta(hours=4)),
               *(BattleContribution(f"defense-{index}", "defense", 40,
                                    battle_timestamp=day.start + timedelta(hours=5 + index))
                 for index in range(8)))
    result = reconcile_ranked_day(test_reconciliation._input(
        start_trophies=6000, next_start_trophies=None, contributions=battles,
        readings=(Reading(day.start + timedelta(hours=4, minutes=20), 6040),
                  Reading(day.end + timedelta(minutes=20), 5680),
                  Reading(day.end + timedelta(minutes=40), 5720)),
    ))

    assert result.state == "Inconsistent"
    assert "trophy_equation_mismatch" in result.failure_reasons


def test_a_reading_no_log_covers_never_shows_a_loss() -> None:
    # A day with no defense slot used ends at 6,000 before a possible 40
    # charge. No log covers the 05:20 reading of 5,960, which may show a
    # new-day defense no saved log holds: it proves no charge.
    alone = verdict(Reading(at(20), 5960, uncovered=True), loss=(40,), certain=False, end=6000)
    # Nor does the Reset pair's own reading, read after the logs that cover it.
    reset = reconcile_ranked_day(test_reconciliation._input(
        start_trophies=6000, next_start_trophies=5960, contributions=(),
        previous_day=PreviousRankedDay(True, 8, 40, 0),
        covered_until=test_reconciliation.DAY.end - timedelta(minutes=1),
    ))

    assert alone.outcome == "unverified"
    assert (reset.automatic_defense_loss, reset.final_trophies_before_reset) != (40, 5960)


def test_a_reading_judged_by_what_the_days_readings_left_possible_can_prove_the_charge() -> None:
    # The day starts at 6,000, gains 40 at 09:00 (read at 09:20 as 6,040) and
    # uses no defense slot, so a 40 charge is possible. 05:20 reads 6,000:
    # the charge, as the +40 credit already showed and cannot be missing.
    day = test_reconciliation.DAY
    result = reconcile_ranked_day(test_reconciliation._input(
        start_trophies=6000, next_start_trophies=None,
        contributions=(BattleContribution("attack", "offense", 40,
                                          battle_timestamp=day.start + timedelta(hours=4)),),
        previous_day=PreviousRankedDay(True, 8, 40, 0),
        readings=(Reading(day.start + timedelta(hours=4, minutes=20), 6040),
                  Reading(day.end + timedelta(minutes=20), 6000)),
    ))

    assert (result.state, result.confidence, result.automatic_defense_loss) == (
        "Complete", "exact", 40)


def test_a_reading_after_an_opponent_only_battle_never_shows_a_calculated_loss() -> None:
    # The day ends at 6,000 before a calculated 10 loss. The opponent reports
    # a new-day 10-trophy defense at 05:08 the player's logs lack; 05:20 reads
    # 5,990, which may be that defense rather than the loss.
    result = verdict(Reading(at(20), 5990), loss=(10,), end=6000, day=(),
                     unknown_from=at(8))

    assert result.outcome == "unverified"


def test_a_season_zero_reading_is_read_with_what_the_days_readings_left_possible() -> None:
    # As above, but the 05:20 reading of 6,000 names Season 0: the +40
    # credit already showed, so it can only show the 40 charge.
    day = test_reconciliation.DAY
    result = reconcile_ranked_day(test_reconciliation._input(
        start_trophies=6000, next_start_trophies=None,
        contributions=(BattleContribution("attack", "offense", 40,
                                          battle_timestamp=day.start + timedelta(hours=4)),),
        previous_day=PreviousRankedDay(True, 8, 40, 0),
        readings=(Reading(day.start + timedelta(hours=4, minutes=20), 6040),
                  Reading(day.end + timedelta(minutes=20), 6000, confirm_only=True)),
    ))

    assert (result.state, result.automatic_defense_loss, result.final_trophies_before_reset) == (
        "Complete", 40, 6000)


def test_only_a_covered_season_zero_reading_can_show_a_loss() -> None:
    # The day ends at 6,000 before a calculated 10 loss; 05:20 reads 5,990.
    # Covered and naming Season 0, it confirms the loss; no log covering it,
    # or after a battle only the opponent has reported, it proves none.
    def read(reading: Reading, unknown_from=None):
        return verdict(reading, loss=(10,), end=6000, day=(), unknown_from=unknown_from)

    covered = read(Reading(at(20), 5990, confirm_only=True))
    assert (covered.outcome, covered.loss) == ("verified", 10)
    assert read(Reading(at(20), 5990, uncovered=True)).outcome == "unverified"
    assert read(Reading(at(20), 5990, confirm_only=True), unknown_from=at(8)).outcome == "unverified"


def test_a_reading_after_the_days_last_battle_shows_its_end() -> None:
    # From 6,000, the +20 attack and the 10-trophy defense have landed by
    # 08:10: from then a reading of 6,010 shows the day's end.
    day_start = RESET - timedelta(days=1)
    evening = Reading(day_start + timedelta(hours=12), 6010)

    def proof(*readings: Reading, pending_loss: int = 0, day=DAY_BATTLES, earlier=(),
              unshown=None):
        return contradiction_during_day(
            readings, day_start=day_start, reset_at=RESET, start=6000,
            pending_loss=pending_loss, day_effects=day, earlier=earlier, unshown=unshown,
        )[2]

    assert proof(evening) == evening
    # Nor before a battle only the opponent has reported, stamped at 04:55,
    # could land: the player's own log may not hold it yet.
    assert proof(evening, unshown=RESET - timedelta(minutes=5)) is None
    assert proof(evening, unshown=evening.read_at - timedelta(minutes=13)) == evening
    # Not while the defense may still land, nor after a reading that disagrees.
    assert proof(Reading(day_start + timedelta(hours=3, minutes=5), 6010)) is None
    assert proof(Reading(day_start + timedelta(hours=11), 6100), evening) is None
    # A Season 0 reading shows it only when no trustworthy reading does.
    seasonless = replace(evening, confirm_only=True)
    assert proof(seasonless) == seasonless
    sooner = replace(evening, read_at=evening.read_at - timedelta(hours=1))
    assert proof(sooner, seasonless) == sooner
    # Nor when it also fits with the day before's 30 loss not landed, as the
    # late credit of its +30 attack would explain.
    defense = DAY_BATTLES[1:]
    assert proof(Reading(evening.read_at, 5990), pending_loss=30, day=defense) is not None
    assert proof(Reading(evening.read_at, 5990), pending_loss=30, day=defense, earlier=(
        Effect("late", 30, day_start - timedelta(hours=1)),)) is None


def test_a_reading_showing_the_days_end_decides_like_one_read_before_the_loss() -> None:
    shown = Reading(RESET - timedelta(hours=1), END_BEFORE_LOSS)

    result = verdict(proof=shown)
    assert (result.outcome, result.loss, result.exact, result.clean) == ("verified", 0, False, True)
    later = verdict(Reading(at(20), 5870), proof=shown)
    assert (later.reading, later.exact) == (Reading(at(20), 5870), True)
    # It cannot show whether the loss landed: a Season 0 reading still can.
    seasonless = verdict(Reading(at(20), 5870, confirm_only=True), proof=shown)
    assert (seasonless.loss, seasonless.exact) == (LOSS, True)
    # A trustworthy reading from the Reset on that disagrees still wins.
    assert verdict(Reading(at(20), 5900), proof=shown).outcome == "contradicted"
    # Read before the Reset, it cannot show a possible loss did not land.
    assert verdict(proof=shown, certain=False).outcome == "unverified"
    assert verdict(proof=replace(shown, trophies=5950)).outcome == "unverified"


def test_only_a_later_reading_confirms_or_undoes_a_start_the_day_cannot_explain() -> None:
    """The day ends at 5,940, the Reset reading says 5,946 and 5,906 follows
    it: a second copy of the same moment is not a second proof, nor is one of
    a reading that fits the day's end afterwards."""
    reads = (Reading(at(4), 5946, reset_reading=True), Reading(at(20), 5906), Reading(at(20), 5906))
    rule = {"loss": (), "certain": False, "day": DAY_BATTLES[1:]}

    assert verdict(*reads, **rule).confirmed is None
    later = Reading(at(30), 5906)
    assert verdict(*reads, later, **rule).confirmed == (5906, later)
    copies = (*reads, later, Reading(at(40), 5940), Reading(at(40), 5940))
    assert verdict(*copies, **rule).confirmed == (5906, later)
    undone = verdict(*copies, Reading(at(50), 5940), **rule)
    assert undone.confirmed is None
    assert undone.corrected is not None and undone.corrected.reading == Reading(at(50), 5940)
