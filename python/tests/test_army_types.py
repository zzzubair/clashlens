from __future__ import annotations

from itertools import permutations

import pytest

from clashlens.army_analytics import ArmyAnalyticsSelection
from clashlens.army_types import (
    BARCH,
    DRAGON_RIDER,
    DRAGONS,
    ELECTRO_DRAGON,
    FIREBALL_SUPER_MINION,
    HOG_RIDER,
    HYBRID,
    HYDRA,
    LAVALOON,
    MASS_BALLOON,
    OTHER,
    PEKKA_TITAN,
    ROCKET_BALLOON,
    ROOT_RIDER,
    SUPER_ARCHER_RUIN_WITCH,
    SUPER_BOWLER,
    SUPER_BOWLER_SUPER_YETI,
    SUPER_WITCH,
    SUPER_YETI,
    THROWER,
    THROWER_RUIN_WITCH,
    UNREADABLE,
    VARIANTS,
    army_composition,
    army_group,
    classify,
    variant,
)


def army(**troops: int) -> list[list]:
    return [[f"troop:{number.removeprefix('t')}", count] for number, count in troops.items()]


@pytest.mark.parametrize(
    ("troops", "expected"),
    [
        # 9 Throwers (144) and 5 Healers (70): Thrower clearly leads.
        (army(t132=9, t7=5), THROWER),
        # 8 Dragons and 6 Dragon Riders make Hydra, though neither leads clearly.
        (army(t8=8, t65=6, t1=2), HYDRA),
        # A published Fireball Super Minion army: Healers lead it by camp space.
        (army(t84=5, t57=8, t7=5, t1=4, t4=6), FIREBALL_SUPER_MINION),
        # Sir Moose's Super Archer army: 10 Super Archers, 4 Ruin Witches.
        (army(t27=10, t7=6, t109=4, t53=2, t28=1), SUPER_ARCHER_RUIN_WITCH),
        # Ice Hound counts like Lava Hound for LavaLoon.
        (army(t5=27, t76=3, t10=5), LAVALOON),
        (army(t65=8, t63=3, t57=7, t1=4), DRAGON_RIDER),
        # Healers and Ice Golems close behind do not stop a main troop leading.
        (army(t80=5, t7=5, t58=2, t28=2, t82=2, t1=2), SUPER_BOWLER),
        (army(t110=4, t7=5, t57=6, t58=3, t4=5, t1=4), ROOT_RIDER),
        (army(t66=5, t109=2, t7=5), SUPER_WITCH),
        # Throwers and Ruin Witches nearly level, Healers aside.
        (army(t132=7, t109=4, t7=8), THROWER_RUIN_WITCH),
        # Throwers clearly ahead of 3 Ruin Witches stay Thrower.
        (army(t132=10, t109=3, t7=5), THROWER),
    ],
)
def test_names_the_main_army_types(troops, expected) -> None:
    assert classify(troops) == expected


@pytest.mark.parametrize(
    "troops",
    [
        # Only support troops.
        army(t7=10, t1=20),
        # Throwers lead the main troops but hold under 35% of their space.
        army(t132=4, t6=10, t12=5, t3=8, t7=5),
        # Throwers and Ruin Witches nearly level, but only 2 Ruin Witches.
        army(t132=3, t109=2),
        # Throwers and Ruin Witches lead together under 50% of the main space.
        army(t132=4, t109=3, t3=12, t12=7, t6=12),
        # Throwers and Super Bowlers hold equal space.
        army(t132=15, t80=8),
        # Fewer than 3 of the leading troop.
        army(t81=2, t1=10),
        # LavaLoon and Fireball Super Minion both match.
        army(t5=12, t17=1, t84=4, t57=8),
        # A leader with no type of its own: Super Dragon.
        army(t81=4, t1=10),
    ],
)
def test_anything_no_type_fits_is_other(troops) -> None:
    assert classify(troops) == OTHER


def test_an_unknown_or_empty_army_is_unreadable() -> None:
    assert classify(army(t132=9, t9999=1)) == UNREADABLE
    assert classify([]) == UNREADABLE


def test_the_same_troops_get_the_same_type_however_they_are_listed() -> None:
    assert classify([["troop:132", 4], ["troop:7", 5], ["troop:132", 5]]) == THROWER
    assert classify(list(reversed(army(t132=9, t7=5)))) == THROWER
    # Ruin Witches and Valkyries hold equal space behind the Throwers.
    tied = army(t132=7, t109=4, t12=13)
    assert {classify(order) for order in permutations(tied)} == {THROWER_RUIN_WITCH}


def test_army_types_count_attacks_only() -> None:
    values = {
        "season": "current", "start_day": 1, "end_day": 1, "population": "top-100",
        "category": "army-types", "sort": "usage-rate",
    }
    assert ArmyAnalyticsSelection.parse(lens="offense", **values).category == "army-types"
    with pytest.raises(ValueError):
        ArmyAnalyticsSelection.parse(lens="defense", **values)


def heroes(**equipment: tuple[int, ...]) -> list[dict]:
    hero_ids = {"queen": 1, "warden": 2, "prince": 6, "duke": 7}
    return [{"hero": f"hero:{hero_ids[name]}", "pet": None,
             "equipment": [f"equipment:{item}" for item in items]}
            for name, items in equipment.items()]


def name(type_id: int, variant_id: int) -> str:
    return {v: n for v, n, _items in VARIANTS[type_id]}.get(variant_id, "Other")


@pytest.mark.parametrize(
    ("type_id", "equipment", "expected"),
    [
        # Revenge Deck + Fire Heart on the Duke.
        (HYDRA, heroes(duke=(60, 52), warden=(22, 19)), "Revenge Hydra"),
        (HYDRA, heroes(duke=(60, 53)), "Revenge Backpack Hydra"),
        (HYDRA, heroes(duke=(53, 52)), "Backpack Hydra"),
        # The Queen's Monolith Arrow names a Super Bowler before the Duke does.
        (SUPER_BOWLER, heroes(queen=(16, 15), duke=(56, 59)), "Monolith Super Bowler"),
        (SUPER_BOWLER, heroes(queen=(17, 15), duke=(56, 59)), "Electro Fangs Super Bowler"),
        # The Prince's Portal Pendant names a LaLo before the Warden's Fireball.
        (LAVALOON, heroes(prince=(61, 49), warden=(22, 4)), "Portal Pendant LaLo"),
        (LAVALOON, heroes(warden=(22, 4)), "Fireball LaLo"),
        # Fireball first on a Thrower, whatever the Duke carries.
        (THROWER, heroes(warden=(22, 19), duke=(60, 53)), "Fireball Thrower"),
        # No listed item, or the item on the wrong hero: the type's Other.
        (HYDRA, heroes(duke=(52, 59)), "Other"),
        (HYDRA, heroes(warden=(60, 53)), "Other"),
        (HYDRA, [], "Other"),
    ],
)
def test_hero_equipment_names_the_variant(type_id, equipment, expected) -> None:
    assert name(type_id, variant(type_id, equipment)) == expected


def test_types_without_variants_and_every_variant_id_is_used_once() -> None:
    assert variant(DRAGONS, heroes(duke=(60, 53))) == 0
    assert variant(OTHER, heroes(duke=(60, 53))) == 0
    ids = [v for listed in VARIANTS.values() for v, _name, _items in listed]
    assert len(ids) == len(set(ids)) and 0 not in ids



# Armies saved on 16 Nov 2026, the day Squads came out.
@pytest.mark.parametrize(
    ("troops", "expected"),
    [
        # 4 Dragon Squads bring 8 Dragons and 8 Dragon Riders: Hydra.
        (army(t205=4, t23=1, t1=2), HYDRA),
        # 3 Dragon Squads and 3 Dragons: 9 Dragons and 6 Dragon Riders.
        (army(t205=3, t8=3, t57=4, t1=3), HYDRA),
        # Balloon Squads bring the Balloons, an Ice Hound the hound: LaLo.
        (army(t199=9, t76=3, t63=4, t1=5, t10=2, t12=1, t23=1, t0=1), LAVALOON),
        # A Healer Squad behind 9 Throwers stays Thrower.
        (army(t132=9, t203=1, t109=3, t26=3, t28=2, t5=2, t58=1, t1=2, t10=1), THROWER),
        # 3 Miner Squads and a Hog Rider Squad bring 30 Miners and 12 Hog
        # Riders: Hybrid.
        (army(t202=3, t201=1, t203=1, t57=4, t28=1, t5=1), HYBRID),
    ],
)
def test_a_squad_counts_as_its_members(troops, expected) -> None:
    assert classify(troops) == expected


@pytest.mark.parametrize(
    ("troops", "expected"),
    [
        pytest.param(army(t204=4, t203=1, t200=1, t97=1, t58=1, t197=1, t5=1, t10=1, t1=1),
                     PEKKA_TITAN, id="most-used-army"),
        pytest.param(army(t204=3, t203=1, t195=4, t58=2, t28=2, t23=1, t12=1, t197=1, t53=1,
                          t5=1, t3=1, t1=3), PEKKA_TITAN, id="three-squads"),
        pytest.param(army(t147=4, t204=3, t109=2, t97=1, t12=1), SUPER_YETI,
                     id="behind-super-yetis"),
        pytest.param(army(t80=5, t203=1, t204=1, t58=2, t28=3, t97=1, t12=1, t53=1),
                     SUPER_BOWLER, id="behind-super-bowlers"),
        pytest.param(army(t95=5, t7=5, t109=2, t97=1, t28=2, t58=1, t5=2, t1=5, t3=1), OTHER,
                     id="electro-titans-without-a-pekka"),
    ],
)
def test_pekka_titans_name_an_army_only_when_they_lead_it(troops, expected) -> None:
    """Until 25 December 2026 armies led by P.E.K.K.A Titan Squads were Other,
    35% of the Top 1,000's attacks that Season. Naming them must leave every
    army that already had a name as it was, and Electro Titans with no
    P.E.K.K.A stay Other. These are armies saved that Season."""
    assert classify(troops) == expected


@pytest.mark.parametrize(
    ("troops", "expected"),
    [
        pytest.param(army(t202=2, t201=2, t195=1, t203=1, t28=3, t82=2, t58=1, t12=1, t5=2,
                          t1=2, t10=2), HYBRID, id="more-hog-riders-than-miners"),
        pytest.param(army(t202=2, t109=2, t150=4, t200=1, t7=4, t26=4, t1=1), OTHER,
                     id="miners-without-hog-riders"),
        pytest.param(army(t201=6, t97=1, t82=2, t12=1, t24=1, t11=1, t6=1, t1=5, t10=2),
                     HOG_RIDER, id="hog-riders-and-one-miner"),
        pytest.param(army(t199=19, t63=3, t10=1, t1=1), MASS_BALLOON,
                     id="balloons-and-inferno-dragons"),
        pytest.param(army(t199=17, t63=3, t57=4, t10=1, t1=1), MASS_BALLOON,
                     id="balloons-and-rocket-balloons"),
        pytest.param(army(t199=8, t76=2, t8=2, t59=1, t23=3, t12=1, t53=1, t5=1, t1=7, t10=3),
                     LAVALOON, id="balloons-behind-hounds"),
        pytest.param(army(t59=8, t57=9, t76=1), ELECTRO_DRAGON,
                     id="electro-dragons-and-rocket-balloons"),
        pytest.param(army(t59=7, t199=5, t76=1, t23=2, t1=2), ELECTRO_DRAGON,
                     id="electro-dragons-and-balloons"),
        pytest.param(army(t195=23, t4=3, t1=1), BARCH, id="barch-squads"),
        pytest.param(army(t195=20, t58=2, t12=1, t28=1, t1=6), BARCH,
                     id="barch-squads-and-a-valkyrie"),
        pytest.param(army(t195=18, t57=4, t58=2, t23=1, t28=1, t1=2), ROCKET_BALLOON,
                     id="barch-squads-behind-rocket-balloons"),
        pytest.param(army(t195=15, t199=4, t197=2, t58=1, t82=2, t5=2, t55=2, t1=2, t10=1),
                     BARCH, id="barch-squads-and-balloon-squads"),
        pytest.param(army(t205=2, t8=1, t202=2, t201=1, t7=1, t1=4), HYDRA,
                     id="made-up-dragon-squads-beside-miners-and-hog-riders"),
        pytest.param(army(t80=4, t147=3, t7=4, t58=2, t97=1, t5=2, t4=3, t10=2, t1=1),
                     SUPER_BOWLER_SUPER_YETI, id="super-bowlers-level-with-super-yetis"),
        pytest.param(army(t57=9, t7=5, t150=3, t84=4, t123=2, t58=2, t53=1, t82=2, t4=5, t1=4,
                          t10=1), FIREBALL_SUPER_MINION, id="super-minions-with-furnaces"),
    ],
)
def test_names_the_other_armies_people_use(troops, expected) -> None:
    """Players must find the armies they use by name. These are armies saved in
    December 2026 (one is made up, where noted by its id): the ones that were
    in Other, and beside each the nearest one that must keep its own answer."""
    assert classify(troops) == expected


def test_a_squad_shares_its_camp_space_among_its_members() -> None:
    # Trained one by one, 4 Dragons and 4 Dragon Riders (180) hold 50.7% of
    # this army beside 5 Super Bowlers and a P.E.K.K.A (175): Hydra.
    assert classify(army(t8=4, t65=4, t80=5, t9=1)) == HYDRA
    # As 2 Dragon Squads they hold the Squads' 170, 49.3%, so the Super
    # Bowlers' 150 lead instead.
    assert classify(army(t205=2, t80=5, t9=1)) == SUPER_BOWLER


def test_a_squad_keeps_its_own_id_in_example_groups() -> None:
    composition = army_composition(army(t205=4, t23=1, t1=2), [], [])
    # The Squads hold 340 of 352: one entry, never its members. The Baby
    # Dragon's 10 and the Archers' 2 are under 5%, so fillers.
    assert army_group(composition)[0] == ("troop:205",)
