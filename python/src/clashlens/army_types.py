"""Army types: one level-1 name for each distinct army, from its home troops,
and one variant inside it, from its heroes' equipment.

A distinct army is an ``exact_armies`` row: the same home troops, spells and
heroes with their pets and equipment share one row however many attacks used
it. Each gets one type and variant in ``army_package_types``; the worker saves each
completed Legend day's counts per player and distinct army in
``army_package_day_counts``; the Armies page and the dashboard's Armies on
offense card add those counts up by type. Defenses are counted the same way,
per defender and distinct army, in ``army_package_defense_day_counts``: a
defense's army is the attacker's, read from the defender's own battle report,
and the dashboard's Armies on defense card adds those up by type.

So a rule change relabels the distinct armies only (``RULES_VERSION``), and
a rename changes ``TYPE_NAMES`` or ``VARIANTS`` names only: the type and
variant ids saved with each army never change meaning.

The type comes from home troops weighted by camp space (count x housing
space). Heroes, pets, equipment, spells, siege machines and Clan Castle troops
never decide it. The variant comes from hero equipment only, by the hand-kept
list in ``VARIANTS``.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, time
from fractions import Fraction
from pathlib import Path
from time import monotonic
from typing import Any

import psycopg

from .army_decoder import DECODER_VERSION, with_unnamed_ids
from .catalog import CATALOG_VERSION, unit_label
from .domain import DomainRuleError, allocate_trophies

CATEGORY = "army-types"
RULES_VERSION = "army-types-v10"

OTHER, UNREADABLE = 1, 2
THROWER, HYDRA, SUPER_BOWLER, FIREBALL_SUPER_MINION = 3, 4, 5, 6
SUPER_YETI, DRAGON_RIDER, LAVALOON, RUIN_WITCH = 7, 8, 9, 10
SUPER_ARCHER_RUIN_WITCH, ROCKET_BALLOON, ROOT_RIDER, DRAGONS = 11, 12, 13, 14
SUPER_WITCH, THROWER_RUIN_WITCH, PEKKA_TITAN = 15, 16, 17
HYBRID, HOG_RIDER, MASS_BALLOON = 18, 19, 20
ELECTRO_DRAGON, BARCH, SUPER_BOWLER_SUPER_YETI = 21, 22, 23
TYPE_NAMES = {
    OTHER: "Other",
    UNREADABLE: "Unreadable",
    THROWER: "Thrower",
    HYDRA: "Hydra",
    SUPER_BOWLER: "Super Bowler",
    FIREBALL_SUPER_MINION: "Fireball Super Minion",
    SUPER_YETI: "Super Yeti",
    DRAGON_RIDER: "Dragon Rider",
    LAVALOON: "LaLo",
    RUIN_WITCH: "Fireball Ruin Witch",
    SUPER_ARCHER_RUIN_WITCH: "Super Archer + Ruin Witch",
    ROCKET_BALLOON: "Fireball Rocket Balloon",
    ROOT_RIDER: "Root Rider",
    DRAGONS: "Dragons",
    SUPER_WITCH: "Fireball Super Witch",
    THROWER_RUIN_WITCH: "Thrower + Ruin Witch",
    PEKKA_TITAN: "P.E.K.K.A Titan",
    HYBRID: "Hybrid",
    HOG_RIDER: "Hog Rider",
    MASS_BALLOON: "Mass Balloon",
    ELECTRO_DRAGON: "Electro Dragon",
    BARCH: "Barch",
    SUPER_BOWLER_SUPER_YETI: "Super Bowler + Super Yeti",
}

# Camp space per home troop, from the game data (49 troops, checked against
# ClashKing's data with 0 mismatches). An army with a troop missing here is
# Unreadable until its camp space is added.
CAMP_SPACE = {
    "troop:0": 1, "troop:1": 1, "troop:2": 1, "troop:3": 5, "troop:4": 2,
    "troop:5": 5, "troop:6": 4, "troop:7": 14, "troop:8": 20, "troop:9": 25,
    "troop:10": 2, "troop:11": 5, "troop:12": 8, "troop:13": 30,
    "troop:15": 12, "troop:17": 30, "troop:22": 6, "troop:23": 10,
    "troop:24": 6, "troop:26": 5, "troop:27": 12, "troop:28": 8,
    "troop:29": 10, "troop:53": 18, "troop:55": 3, "troop:56": 24,
    "troop:57": 8, "troop:58": 15, "troop:59": 30, "troop:63": 15,
    "troop:64": 20, "troop:65": 25, "troop:66": 40, "troop:76": 40,
    "troop:80": 30, "troop:81": 40, "troop:82": 6, "troop:83": 10,
    "troop:84": 12, "troop:95": 32, "troop:97": 20, "troop:98": 12,
    "troop:109": 26, "troop:110": 20, "troop:123": 16, "troop:132": 16,
    "troop:147": 35, "troop:150": 18, "troop:177": 40,
    "troop:195": 15, "troop:196": 25, "troop:197": 8, "troop:198": 12,
    "troop:199": 16, "troop:200": 55, "troop:201": 48, "troop:202": 48,
    "troop:203": 70, "troop:204": 44, "troop:205": 85, "troop:206": 24,
}

SQUADS = {
    "troop:195": (("troop:0", 15), ("troop:1", 15)),
    "troop:196": (("troop:3", 3), ("troop:6", 5)),
    "troop:197": (("troop:4", 5),),
    "troop:198": (("troop:10", 8),),
    "troop:199": (("troop:5", 4),),
    "troop:200": (("troop:13", 1), ("troop:15", 4)),
    "troop:201": (("troop:11", 12),),
    "troop:202": (("troop:24", 10),),
    "troop:203": (("troop:5", 1), ("troop:7", 5)),
    "troop:204": (("troop:9", 1), ("troop:95", 1)),
    "troop:205": (("troop:8", 2), ("troop:65", 2)),
    "troop:206": (("troop:23", 3),),
}


@dataclass(frozen=True)
class Combination:
    """A type made of several troops: each group of troops needs at least
    its count, and all of them together at least ``share`` percent of the
    army's camp space."""

    type_id: int
    minimums: tuple[tuple[tuple[str, ...], int], ...]
    share: int

    def matches(self, quantities: Counter[str], space: dict[str, int], total: int) -> bool:
        troops = {troop for group, _count in self.minimums for troop in group}
        return all(
            sum(quantities[troop] for troop in group) >= count
            for group, count in self.minimums
        ) and sum(space.get(troop, 0) for troop in troops) * 100 >= self.share * total


COMBINATIONS = (
    Combination(HYDRA, ((("troop:8",), 4), (("troop:65",), 2)), 50),
    Combination(LAVALOON, ((("troop:5",), 12), (("troop:17", "troop:76"), 1)), 40),
    Combination(FIREBALL_SUPER_MINION, ((("troop:84",), 4), (("troop:57",), 8)), 35),
    Combination(SUPER_ARCHER_RUIN_WITCH, ((("troop:27",), 8), (("troop:109",), 3)), 55),
)
LAST_COMBINATIONS = (
    Combination(HYBRID, ((("troop:24",), 5), (("troop:11",), 5)), 30),
    Combination(FIREBALL_SUPER_MINION,
                ((("troop:84",), 4), (("troop:57",), 7), (("troop:150",), 2)), 35),
    Combination(BARCH, ((("troop:0",), 100), (("troop:1",), 100)), 50),
)
SUPPORT_TROOPS = frozenset({
    "troop:7", "troop:123", "troop:58", "troop:13", "troop:17", "troop:76",
    "troop:97", "troop:82", "troop:4", "troop:28", "troop:1", "troop:0",
    "troop:2", "troop:55", "troop:10", "troop:23",
})
LEADER_TYPES = {
    "troop:132": THROWER,
    "troop:80": SUPER_BOWLER,
    "troop:147": SUPER_YETI,
    "troop:65": DRAGON_RIDER,
    "troop:109": RUIN_WITCH,
    "troop:57": ROCKET_BALLOON,
    "troop:110": ROOT_RIDER,
    "troop:8": DRAGONS,
    "troop:66": SUPER_WITCH,
    "troop:95": PEKKA_TITAN,
    "troop:11": HOG_RIDER,
    "troop:5": MASS_BALLOON,
    "troop:59": ELECTRO_DRAGON,
}
LEADER_MINIMUM, LEADER_SHARE, LEADER_MARGIN = 3, 35, 10
LEADING_PAIRS = {
    frozenset({"troop:132", "troop:109"}): THROWER_RUIN_WITCH,
    frozenset({"troop:95", "troop:9"}): PEKKA_TITAN,
    frozenset({"troop:59", "troop:57"}): ELECTRO_DRAGON,
    frozenset({"troop:59", "troop:5"}): ELECTRO_DRAGON,
    frozenset({"troop:80", "troop:147"}): SUPER_BOWLER_SUPER_YETI,
}
PAIR_MINIMUM, PAIR_SHARE = 3, 50
LAST_LEADING_TYPES = frozenset(
    {HOG_RIDER, MASS_BALLOON, ELECTRO_DRAGON, SUPER_BOWLER_SUPER_YETI})


def _camp_space(home_troops: Iterable[Any]) -> tuple[Counter[str], Counter[str]] | None:
    """How many of each troop an army brings and the camp space each fills,
    a Squad counted as its members; None when a troop's space is unknown."""
    quantities: Counter[str] = Counter()
    space: Counter[str] = Counter()
    for entry in home_troops:
        if not (isinstance(entry, (list, tuple)) and len(entry) >= 2 and int(entry[1]) > 0):
            continue
        troop, count = str(entry[0]), int(entry[1])
        if troop not in CAMP_SPACE:
            return None
        members = SQUADS.get(troop, ((troop, 1),))
        ordinary = sum(CAMP_SPACE[member] * each for member, each in members)
        for member, each in members:
            quantities[member] += count * each
            space[member] += Fraction(
                count * CAMP_SPACE[troop] * CAMP_SPACE[member] * each, ordinary)
    return quantities, space


def _main_troops(space: Counter[str]) -> list[tuple[str, Any]]:
    """The army's troops other than support, most camp space first."""
    return sorted(
        ((troop, used) for troop, used in space.items() if troop not in SUPPORT_TROOPS),
        key=lambda item: (-item[1], item[0]),
    )


def classify(home_troops: Iterable[Any]) -> int:
    """The type id for an army's home troops, as [troop id, count] pairs.

    ``LAST_COMBINATIONS`` are tried in order, before a type in
    ``LAST_LEADING_TYPES`` is given and after every other rule: they never take
    an army from an older name, and a few Balloons beside a majority of
    Barbarians and Archers do not name it.
    """
    army = _camp_space(home_troops)
    if army is None or not army[1]:
        return UNREADABLE
    quantities, space = army
    total = sum(space.values())
    matches = [rule.type_id for rule in COMBINATIONS if rule.matches(quantities, space, total)]
    if matches:
        return matches[0] if len(matches) == 1 else OTHER
    type_id = _leading_type(quantities, _main_troops(space))
    if type_id != OTHER and type_id not in LAST_LEADING_TYPES:
        return type_id
    return next((rule.type_id for rule in LAST_COMBINATIONS
                 if rule.matches(quantities, space, total)), type_id)


def _leading_type(quantities: Counter[str], ranked: list[tuple[str, Any]]) -> int:
    """The type named by the main troop, or two main troops, that lead."""
    if not ranked:
        return OTHER
    main_total = sum(used for _troop, used in ranked)
    leader, lead = ranked[0]
    second, runner_up = ranked[1] if len(ranked) > 1 else (leader, 0)
    if (
        lead != runner_up
        and quantities[leader] >= LEADER_MINIMUM
        and lead * 100 >= LEADER_SHARE * main_total
        and (lead - runner_up) * 100 >= LEADER_MARGIN * main_total
    ):
        if leader == "troop:95" and not quantities["troop:9"]:
            return OTHER
        return LEADER_TYPES.get(leader, OTHER)
    pair = LEADING_PAIRS.get(frozenset({leader, second}), OTHER)
    if (
        min(quantities[leader], quantities[second]) < PAIR_MINIMUM
        or (lead + runner_up) * 100 < PAIR_SHARE * main_total
    ):
        return OTHER
    return pair


OTHER_VARIANT = 0
QUEEN, WARDEN, PRINCE, DUKE = "hero:1", "hero:2", "hero:6", "hero:7"
MONOLITH, GIANT_ARROW, MAGIC_MIRROR = (
    (QUEEN, "equipment:16"), (QUEEN, "equipment:17"), (QUEEN, "equipment:39"))
FIREBALL, ETERNAL_TOME, LAVALOON_PUPPET = (
    (WARDEN, "equipment:22"), (WARDEN, "equipment:4"), (WARDEN, "equipment:41"))
PORTAL_PENDANT = (PRINCE, "equipment:61")
REVENGE, BACKPACK, FIRE_HEART = (
    (DUKE, "equipment:60"), (DUKE, "equipment:53"), (DUKE, "equipment:52"))
STUN_BLASTER, FLAME_BLOWER, ELECTRO_FANGS = (
    (DUKE, "equipment:56"), (DUKE, "equipment:57"), (DUKE, "equipment:59"))
VARIANTS: dict[int, tuple[tuple[int, str, tuple[tuple[str, str], ...]], ...]] = {
    THROWER: (
        (1, "Fireball Thrower", (FIREBALL,)),
        (2, "Revenge Backpack Thrower", (REVENGE, BACKPACK)),
        (3, "Revenge Thrower", (REVENGE,)),
        (4, "Backpack Thrower", (BACKPACK,)),
    ),
    HYDRA: (
        (5, "Revenge Backpack Hydra", (REVENGE, BACKPACK)),
        (6, "Revenge Hydra", (REVENGE,)),
        (7, "Backpack Hydra", (BACKPACK,)),
    ),
    SUPER_BOWLER: (
        (8, "Monolith Super Bowler", (MONOLITH,)),
        (9, "Electro Fangs Super Bowler", (ELECTRO_FANGS,)),
        (10, "Revenge Super Bowler", (REVENGE,)),
    ),
    FIREBALL_SUPER_MINION: (
        (11, "Revenge Super Minion", (REVENGE,)),
        (12, "Fire Heart Super Minion", (FIRE_HEART,)),
    ),
    SUPER_YETI: (
        (13, "Magic Mirror Super Yeti", (MAGIC_MIRROR,)),
        (14, "Giant Arrow Super Yeti", (GIANT_ARROW,)),
    ),
    DRAGON_RIDER: (
        (15, "Revenge Dragon Rider", (REVENGE,)),
        (16, "Backpack Dragon Rider", (BACKPACK,)),
        (17, "Electro Fangs Dragon Rider", (ELECTRO_FANGS,)),
    ),
    RUIN_WITCH: (
        (18, "Revenge Fireball Ruin Witch", (REVENGE,)),
        (19, "Backpack Fireball Ruin Witch", (BACKPACK,)),
    ),
    LAVALOON: (
        (20, "Portal Pendant LaLo", (PORTAL_PENDANT,)),
        (21, "Fireball LaLo", (FIREBALL,)),
        (22, "Lavaloon Puppet LaLo", (LAVALOON_PUPPET,)),
        (23, "Eternal Tome LaLo", (ETERNAL_TOME,)),
    ),
    THROWER_RUIN_WITCH: (
        (24, "Fireball Thrower + Ruin Witch", (FIREBALL,)),
        (25, "Revenge Thrower + Ruin Witch", (REVENGE,)),
    ),
    SUPER_ARCHER_RUIN_WITCH: (
        (26, "Revenge Backpack Super Archer + Ruin Witch", (REVENGE, BACKPACK)),
        (27, "Revenge Super Archer + Ruin Witch", (REVENGE,)),
        (28, "Backpack Super Archer + Ruin Witch", (BACKPACK,)),
    ),
    ROCKET_BALLOON: (
        (29, "Flame Blower Rocket Balloon", (FLAME_BLOWER,)),
        (30, "Stun Blaster Rocket Balloon", (STUN_BLASTER,)),
        (31, "Revenge Backpack Rocket Balloon", (REVENGE, BACKPACK)),
        (32, "Revenge Rocket Balloon", (REVENGE,)),
        (33, "Backpack Rocket Balloon", (BACKPACK,)),
    ),
    SUPER_WITCH: (
        (34, "Revenge Backpack Super Witch", (REVENGE, BACKPACK)),
        (35, "Revenge Super Witch", (REVENGE,)),
        (36, "Backpack Super Witch", (BACKPACK,)),
    ),
    ROOT_RIDER: (
        (37, "Flame Blower Root Rider", (FLAME_BLOWER,)),
        (38, "Stun Blaster Root Rider", (STUN_BLASTER,)),
        (39, "Revenge Backpack Root Rider", (REVENGE, BACKPACK)),
        (40, "Revenge Root Rider", (REVENGE,)),
        (41, "Backpack Root Rider", (BACKPACK,)),
    ),
}


def variant(type_id: int, heroes: Iterable[Any]) -> int:
    """The variant id for an army of ``type_id`` with these saved heroes."""
    carried = {
        (str(hero.get("hero")), str(item))
        for hero in heroes if isinstance(hero, dict)
        for item in hero.get("equipment") or ()
    }
    for variant_id, _name, items in VARIANTS.get(type_id, ()):
        if all(item in carried for item in items):
            return variant_id
    return OTHER_VARIANT


def variant_rule(type_id: int, variant_id: int) -> str:
    """A short line saying what puts an army of ``type_id`` in this variant,
    from ``VARIANTS``: the equipment it carries, and the equipment that would
    have named it an earlier variant first. A type's Other carries none of
    them."""
    listed = VARIANTS[type_id]
    position = next(
        (index for index, (listed_id, *_rest) in enumerate(listed) if listed_id == variant_id),
        len(listed),
    )
    carries = listed[position][2] if position < len(listed) else ()
    lacks: list[tuple[tuple[str, str], ...]] = []
    for _id, _name, items in listed[:position]:
        missing = tuple(item for item in items if item not in carries)
        if missing not in lacks:
            lacks.append(missing)
    alone = {missing[0] for missing in lacks if len(missing) == 1}
    without = [
        " and ".join(unit_label(equipment) for _hero, equipment in missing)
        for missing in lacks if len(missing) == 1 or not alone & set(missing)
    ]
    parts = []
    if carries:
        parts.append("with " + " and ".join(unit_label(equipment) for _hero, equipment in carries))
    if without:
        listed_without = ", ".join(without[:-1]) + " or " if len(without) > 1 else ""
        parts.append("without " + listed_without + without[-1])
    text = ", ".join(parts) or f"any {TYPE_NAMES[type_id]} army"
    return text[0].upper() + text[1:] + "."


FILLER_SHARE = 5
EXAMPLE_GROUPS = 3
LINK_ATTACKS = 200


def army_composition(
    home_troops: Iterable[Any], spells: Iterable[Any], heroes: Iterable[Any]
) -> tuple[tuple[Any, ...], ...]:
    """What makes a saved army distinct, the same for its older and newer
    saved forms: each troop and each spell (home and Clan Castle pooled) with
    its count added up, and each hero with its pet and equipment."""
    troops: Counter[str] = Counter()
    for entry in home_troops:
        troops[str(entry[0])] += int(entry[1])
    pooled: Counter[str] = Counter()
    for entry in spells:
        pooled[str(entry[0])] += int(entry[1])
    return (
        tuple(sorted(troops.items())),
        tuple(sorted(pooled.items())),
        tuple(sorted(
            (str(hero.get("hero")), str(hero.get("pet") or ""),
             tuple(sorted(map(str, hero.get("equipment") or ()))))
            for hero in heroes if isinstance(hero, dict)
        )),
    )


def army_group(composition: tuple[tuple[Any, ...], ...]) -> tuple[tuple[str, ...], ...]:
    """The group an ``army_composition`` falls in, for variant examples."""
    troops, spells, heroes = composition
    total = sum(CAMP_SPACE.get(troop, 0) * count for troop, count in troops)
    return (
        tuple(
            troop for troop, count in troops
            if CAMP_SPACE.get(troop, 0) * count * 100 >= FILLER_SHARE * total
        ),
        tuple(spell for spell, _count in spells),
        tuple(":".join((hero, *equipment)) for hero, _pet, equipment in heroes),
    )


def label_new_army(
    connection: Any,
    exact_army_id: int,
    home_troops: list[Any],
    spells: list[Any],
    heroes: list[Any],
) -> None:
    """Save a newly seen distinct army's type, variant and composition keys,
    as its attack arrives."""
    type_id = classify(home_troops)
    connection.execute(
        """
        INSERT INTO army_package_types (
            exact_army_id, type_id, variant_id, rules_version, composition_key, group_key)
        VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (exact_army_id) DO NOTHING
        """,
        (exact_army_id, type_id, variant(type_id, heroes), RULES_VERSION,
         *composition_keys(home_troops, spells, heroes)),
    )


def composition_keys(
    home_troops: Iterable[Any], spells: Iterable[Any], heroes: Iterable[Any]
) -> tuple[int, int]:
    """An army's ``army_composition`` and ``army_group`` as two numbers, the
    same for the same composition or group: what the variant examples count
    by, so opening a variant reads two numbers per army, not the army."""
    composition = army_composition(home_troops, spells, heroes)
    return _key(composition), _key(army_group(composition))


def _key(value: Any) -> int:
    text = json.dumps(value, separators=(",", ":")).encode()
    return int.from_bytes(hashlib.sha256(text).digest()[:8], "big", signed=True)


QUIET_START, QUIET_END = time(4, 30), time(7, 0)
LABEL_BATCH = 50_000
OFFENSE_CARD_DAYS = 7
DEFENSE_CARD_DAYS = 28
DEFENSE_PACE_SECONDS = 60
RETRY_SECONDS = 600
_retry_at = float("-inf")
_defense_at = float("-inf")


def refresh_army_types(database: Any, now: datetime | None = None) -> None:
    """Label distinct armies under the current rules, then count one Legend day.

    Runs on the worker's maintenance timer. The first run under a new
    ``RULES_VERSION`` labels every saved distinct army, ``LABEL_BATCH`` per
    run; then each run counts one completed day of the current Season, or of
    the last ``OFFENSE_CARD_DAYS``, whose counts are missing or older than the
    day, newest first. Once no attack count is due, it counts one day's
    defenses the same way, for the current Season or the last
    ``DEFENSE_CARD_DAYS``, at most once every ``DEFENSE_PACE_SECONDS``. A
    failure is reported and tried again after ``RETRY_SECONDS``.
    """
    global _retry_at, _defense_at
    current = (now or datetime.now(UTC)).astimezone(UTC).time()
    started = monotonic()
    if started < _retry_at or QUIET_START <= current < QUIET_END:
        return
    try:
        with database.pool.connection() as connection, connection.transaction():
            if not connection.execute(
                "SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 0))",
                ("army-type-counts",),
            ).fetchone()[0]:
                return
            event = _label(connection) or _count_day(connection, "offense")
            if event is None and started >= _defense_at:
                event = _count_day(connection, "defense")
                if event is not None:
                    _defense_at = monotonic() + DEFENSE_PACE_SECONDS
    except Exception as error:  # noqa: BLE001 - retried after RETRY_SECONDS
        _retry_at = monotonic() + RETRY_SECONDS
        print(json.dumps({"event": "army_types", "status": "failed",
                          "error": type(error).__name__}), flush=True)
        return
    if event is not None:
        print(json.dumps({**event, "event": "army_types",
                          "seconds": round(monotonic() - started, 1)}), flush=True)


def _label(connection: Any) -> dict[str, Any] | None:
    if connection.execute(
        "SELECT 1 FROM army_type_rule_versions WHERE rules_version = %s",
        (RULES_VERSION,),
    ).fetchone():
        return None
    connection.execute(
        "DELETE FROM army_type_rule_versions WHERE rules_version <> %s", (RULES_VERSION,)
    )
    armies = connection.execute(
        """
        SELECT army.id, army.home_troops, army.spells, army.heroes FROM exact_armies AS army
        LEFT JOIN army_package_types AS label ON label.exact_army_id = army.id
        WHERE label.exact_army_id IS NULL OR label.rules_version <> %s
        ORDER BY army.id LIMIT %s
        """,
        (RULES_VERSION, LABEL_BATCH),
    ).fetchall()
    labels = []
    for army_id, troops, spells, heroes in armies:
        type_id = classify(troops or [])
        labels.append((int(army_id), type_id, variant(type_id, heroes or []), RULES_VERSION,
                       *composition_keys(troops or [], spells or [], heroes or [])))
    with connection.cursor() as cursor:
        cursor.executemany(
            """
            INSERT INTO army_package_types (
                exact_army_id, type_id, variant_id, rules_version, composition_key,
                group_key)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (exact_army_id) DO UPDATE
            SET type_id = EXCLUDED.type_id, variant_id = EXCLUDED.variant_id,
                rules_version = EXCLUDED.rules_version,
                composition_key = EXCLUDED.composition_key, group_key = EXCLUDED.group_key
            """,
            labels,
        )
    if len(armies) < LABEL_BATCH:
        connection.execute(
            "INSERT INTO army_type_rule_versions (rules_version) VALUES (%s)",
            (RULES_VERSION,),
        )
    return {"status": "labelled", "armies": len(armies), "rules_version": RULES_VERSION}


def _facts(lens: str) -> str:
    """One row per attack or defense of a completed Legend day: the tracked
    attacker or defender, the distinct army (0 when unreadable; minus its
    decode id when an older partly read army has none), stars, destruction
    and the army's code."""
    return f"""
    SELECT fact.ranked_day_start, fact.population_player_id,
           COALESCE(CASE WHEN fact.army_state IN ('decoded', 'partial')
                         THEN COALESCE(decode.exact_army_id, -decode.id) END,
                    0) AS exact_army_id,
           fact.stars, fact.destruction_percentage, decode.raw_code
    FROM army_analytics_battle_facts AS fact
    LEFT JOIN battle_army_decodes_with_contents AS decode ON decode.id = fact.decode_id
    WHERE fact.is_current AND fact.lens = '{lens}'
      AND fact.official_season_id = %s
      AND fact.season_day_number = ANY(%s::integer[])
"""


_FACTS = _facts("offense")
_COUNTS = {
    "offense": ("army_package_day_counts", "attacks", "army_type_counted_days",
                OFFENSE_CARD_DAYS, "trophies"),
    "defense": ("army_package_defense_day_counts", "defenses",
                "army_type_defense_counted_days", DEFENSE_CARD_DAYS, "trophies_lost"),
}
THREE_STAR_TROPHIES = allocate_trophies(3, 100).attacker_gain
_TROPHIES_JOIN = """
    LEFT JOIN unnest(%s::integer[], %s::integer[], %s::integer[])
        AS moved (stars, destruction, trophies)
      ON moved.stars = fact.stars
     AND moved.destruction = fact.destruction_percentage"""


def _trophies(lens: str) -> tuple[list[int], list[int], list[int]]:
    """Trophies an attacker wins, or a defender loses, for each possible
    stars and destruction, from the game's Legend trophy table."""
    rows = []
    for stars in range(4):
        for destruction in range(101):
            try:
                allocation = allocate_trophies(stars, destruction)
            except DomainRuleError:
                continue
            rows.append((stars, destruction, allocation.attacker_gain
                         if lens == "offense" else allocation.defender_loss))
    return ([row[0] for row in rows], [row[1] for row in rows],
            [row[2] for row in rows])


def _count_day(connection: Any, lens: str) -> dict[str, Any] | None:
    counts_table, battles, counted_table, recent_days, trophies = _COUNTS[lens]
    day = connection.execute(
        f"""
        SELECT day.ranked_day_start, day.official_season_id,
               day.season_day_number, day.fact_input_hash
        FROM army_analytics_completed_days AS day
        LEFT JOIN {counted_table} AS counted
          ON counted.ranked_day_start = day.ranked_day_start
        CROSS JOIN (
            SELECT official_season_id, ranked_day_start
            FROM army_analytics_completed_days
            ORDER BY ranked_day_start DESC LIMIT 1) AS newest
        WHERE (day.official_season_id = newest.official_season_id
               OR day.ranked_day_start
                  > newest.ranked_day_start - %s * interval '1 day')
          AND counted.fact_input_hash IS DISTINCT FROM day.fact_input_hash
        ORDER BY day.ranked_day_start DESC LIMIT 1
        """,
        (recent_days,),
    ).fetchone()
    if day is None:
        return None
    ranked_day_start, season_id, day_number, marker = day
    connection.execute(
        f"DELETE FROM {counted_table} WHERE ranked_day_start = %s", (ranked_day_start,)
    )
    same = f"""saved.population_player_id = fresh.population_player_id
              AND saved.exact_army_id = fresh.exact_army_id
              AND saved.{battles} = fresh.{battles}
              AND saved.one_star = fresh.one_star
              AND saved.two_star = fresh.two_star
              AND saved.three_star = fresh.three_star
              AND saved.destruction = fresh.destruction
              AND saved.{trophies} IS NOT DISTINCT FROM fresh.{trophies}"""
    inserted = connection.execute(
        f"""
        WITH fresh AS MATERIALIZED (
            SELECT ranked_day_start, population_player_id, exact_army_id,
                   count(*) AS {battles},
                   count(*) FILTER (WHERE fact.stars = 1) AS one_star,
                   count(*) FILTER (WHERE fact.stars = 2) AS two_star,
                   count(*) FILTER (WHERE fact.stars = 3) AS three_star,
                   sum(destruction_percentage) AS destruction,
                   COALESCE(sum(moved.trophies), 0) AS {trophies}
            FROM ({_facts(lens)}) AS fact{_TROPHIES_JOIN}
            GROUP BY 1, 2, 3
        ), gone AS (
            DELETE FROM {counts_table} AS saved
            WHERE saved.ranked_day_start = %s
              AND NOT EXISTS (SELECT FROM fresh WHERE {same})
        ), added AS (
            INSERT INTO {counts_table} (
                ranked_day_start, population_player_id, exact_army_id,
                {battles}, one_star, two_star, three_star, destruction, {trophies}
            )
            SELECT * FROM fresh
            WHERE NOT EXISTS (
                SELECT FROM {counts_table} AS saved
                WHERE saved.ranked_day_start = fresh.ranked_day_start AND {same}
            )
        )
        SELECT count(*) FROM fresh
        """,
        (season_id, [int(day_number)], *_trophies(lens), ranked_day_start),
    ).fetchone()[0]
    connection.execute(
        f"INSERT INTO {counted_table} (ranked_day_start, fact_input_hash) VALUES (%s, %s)",
        (ranked_day_start, marker),
    )
    return {"status": "counted", "lens": lens, "official_season_id": str(season_id),
            "season_day_number": int(day_number), "rows": inserted}


def read_type_rows(
    connection: Any,
    *,
    season_id: str,
    days: dict[int, Any],
    member_ids: list[int] | None,
    trophy_range: tuple[int, int] | None,
    boards: tuple[dict[Any, int], int, int] | None = None,
) -> list[tuple[int, ...]]:
    """Attack totals per type and variant for the selected players and Legend days.

    ``days`` maps each day number to its ``ranked_day_start``. Counted days
    are added up from their saved counts; days not counted yet, and trophy
    ranges, which saved counts cannot split, are added up from the day's
    attacks. An older partly read army gets its type and variant from its
    saved home troops and heroes. ``boards`` (each day's board by
    ``ranked_day_start``, lowest and highest rank) selects each day's players
    from that day's board instead of ``member_ids``. Rows are (type id,
    variant id, attacks, one-star, two-star, three-star, destruction, trophies
    won), by type and variant id.
    """
    source, params = _selected_counts(
        connection, season_id=season_id, days=days, member_ids=member_ids,
        trophy_range=trophy_range, boards=boards,
    )
    rows = connection.execute(
        f"""
        SELECT CASE WHEN source.exact_army_id = 0 THEN {UNREADABLE}
                    ELSE label.type_id END,
               COALESCE(label.variant_id, {OTHER_VARIANT}),
               CASE WHEN source.exact_army_id < 0 THEN -source.exact_army_id END,
               sum(attacks), sum(one_star), sum(two_star), sum(three_star),
               sum(destruction), sum(trophies)
        FROM ({source}) AS source (
            population_player_id, exact_army_id, attacks, one_star, two_star,
            three_star, destruction, trophies, ranked_day_start)
        LEFT JOIN army_package_types AS label
          ON label.exact_army_id = source.exact_army_id
        GROUP BY 1, 2, 3
        """,
        params,
        prepare=False,
    ).fetchall()
    partial_ids = [row[2] for row in rows if row[2] is not None]
    partial = {
        decode_id: with_unnamed_ids({
            "home_troops": troops, "unresolved_components": unnamed, "heroes": heroes,
        })
        for decode_id, troops, unnamed, heroes in connection.execute(
            """
            SELECT id, home_troops, unresolved_components, heroes
            FROM battle_army_decodes WHERE id = ANY(%s::bigint[])
            """,
            (partial_ids,),
        ).fetchall()
    } if partial_ids else {}
    totals: dict[tuple[int, int], list[int]] = {}
    for type_id, variant_id, decode_id, *counts in rows:
        if decode_id in partial:
            army = partial[decode_id]
            type_id = classify(army["home_troops"])
            variant_id = variant(type_id, army["heroes"] or [])
        total = totals.setdefault((type_id or OTHER, int(variant_id)), [0] * 6)
        for index, value in enumerate(counts):
            total[index] += int(value)
    return [(*key, *total) for key, total in sorted(totals.items())]


def counted_days(connection: Any, starts: list[Any]) -> set[Any]:
    """Which of these Legend days (by ``ranked_day_start``) have saved attack
    counts made from the day's current completed-day marker."""
    return {
        row[0]
        for row in connection.execute(
            """
            SELECT counted.ranked_day_start
            FROM army_type_counted_days AS counted
            JOIN army_analytics_completed_days AS day
              ON day.ranked_day_start = counted.ranked_day_start
             AND day.fact_input_hash = counted.fact_input_hash
            WHERE counted.ranked_day_start = ANY(%s::timestamptz[])
            """,
            (starts,),
        ).fetchall()
    }


def _selected_counts(
    connection: Any,
    *,
    season_id: str,
    days: dict[int, Any],
    member_ids: list[int] | None,
    trophy_range: tuple[int, int] | None,
    boards: tuple[dict[Any, int], int, int] | None,
) -> tuple[str, list[Any]]:
    """The selected attacks as rows of (player, distinct army, attacks,
    one-star, two-star, three-star, destruction, trophies won, day), and their
    parameters: saved counts for counted days, the attacks themselves
    otherwise, as ``read_type_rows`` describes.

    Saved counts join a board one day at a time (OFFSET 0 keeps the planner to
    that): the newest days are often missing from the table's statistics, and
    a list of them was taken for one row, so each of their 137,000 rows was
    looked up on the boards (over 5 s on production on 1 January 2027). Run it
    with ``prepare=False``: a plan kept for any board size is slow for some.
    """
    counted = (
        counted_days(connection, list(days.values())) if trophy_range is None else set()
    )
    saved_days = [start for start in days.values() if start in counted]
    fact_days = [number for number, start in days.items() if start not in counted]
    members, member_params = _members(member_ids, boards)
    parts, params = [], []
    saved = """
            SELECT population_player_id, exact_army_id, attacks, one_star,
                   two_star, three_star, destruction, trophies, ranked_day_start"""
    if saved_days and boards is None:
        parts.append(
            f"""{saved}
            FROM army_package_day_counts
            WHERE ranked_day_start = ANY(%s::timestamptz[])
              AND {members.format("")}
            """
        )
        params += [saved_days, *member_params]
    elif saved_days:
        parts.append(
            f"""{saved}
            FROM unnest(%s::timestamptz[], %s::bigint[]) AS board (start, snapshot_id)
            CROSS JOIN LATERAL (
                SELECT counts.*
                FROM leaderboard_snapshot_entries AS entry
                JOIN army_package_day_counts AS counts
                  ON counts.ranked_day_start = board.start
                 AND counts.population_player_id = entry.player_id
                WHERE entry.snapshot_id = board.snapshot_id
                  AND entry.position BETWEEN %s AND %s
                OFFSET 0
            ) AS day_counts
            """
        )
        by_day, low, high = boards
        boarded = [start for start in saved_days if start in by_day]
        params += [boarded, [by_day[start] for start in boarded], low, high]
    if fact_days:
        facts, fact_params = _selected_facts(
            season_id, fact_days, member_ids=member_ids, trophy_range=trophy_range,
            boards=boards,
        )
        parts.append(
            f"""
            SELECT population_player_id, exact_army_id, 1, (fact.stars = 1)::int,
                   (fact.stars = 2)::int, (fact.stars = 3)::int,
                   destruction_percentage, COALESCE(moved.trophies, 0), ranked_day_start
            FROM ({facts}) AS fact{_TROPHIES_JOIN}
            """
        )
        params += [*fact_params, *_trophies("offense")]
    return " UNION ALL ".join(parts), params


def _members(
    member_ids: list[int] | None, boards: tuple[dict[Any, int], int, int] | None
) -> tuple[str, list[Any]]:
    """The selected players as a condition on a row's day and player, its
    table prefix left as ``{0}``, and its parameters."""
    if boards is None:
        return "{0}population_player_id = ANY(%s::bigint[])", [member_ids]
    return """({0}ranked_day_start, {0}population_player_id) IN (
        SELECT board.ranked_day_start, entry.player_id
        FROM unnest(%s::timestamptz[], %s::bigint[])
            AS board (ranked_day_start, snapshot_id)
        JOIN leaderboard_snapshot_entries AS entry
          ON entry.snapshot_id = board.snapshot_id
        WHERE entry.position BETWEEN %s AND %s)""", [
        list(boards[0]), list(boards[0].values()), boards[1], boards[2],
    ]


def _selected_facts(
    season_id: str,
    day_numbers: list[int],
    *,
    member_ids: list[int] | None,
    trophy_range: tuple[int, int] | None,
    boards: tuple[dict[Any, int], int, int] | None,
) -> tuple[str, list[Any]]:
    """The selected players' attacks on these Legend days, one row each as
    ``_facts`` gives them, and their parameters."""
    if trophy_range is None:
        members, filters = _members(member_ids, boards)
        fact_filter = members.format("fact.")
    else:
        fact_filter, filters = "fact.battle_time_trophies BETWEEN %s AND %s", [*trophy_range]
    return f"{_FACTS} AND {fact_filter}", [season_id, day_numbers, *filters]


def variant_examples(
    connection: Any,
    *,
    type_id: int,
    variant_id: int,
    season_id: str,
    days: dict[int, Any],
    member_ids: list[int] | None,
    trophy_range: tuple[int, int] | None,
    boards: tuple[dict[Any, int], int, int] | None = None,
) -> dict[str, Any]:
    """One variant's ``EXAMPLE_GROUPS`` most used groups of armies
    (``army_group``) in the selected attacks, most used first, and the line
    saying what decides the variant.

    Each group has its attacks, how many distinct armies it holds, and its
    example: its most used distinct army (``army_composition``), with that
    army's attacks and the Copy army code most of its ``LINK_ATTACKS`` newest
    selected attacks used. An older partly read army is read back as
    ``read_type_rows`` does and counts with the same army saved the newer way.
    """
    source, params = _selected_counts(
        connection, season_id=season_id, days=days, member_ids=member_ids,
        trophy_range=trophy_range, boards=boards,
    )
    columns = """population_player_id, exact_army_id, attacks, one_star, two_star,
                 three_star, destruction, trophies, ranked_day_start"""
    used: dict[int, int] = {}
    compositions: dict[int, int] = {}
    group_keys: dict[int, int] = {}
    for army_id, composition, group, attacks in connection.execute(
        f"""
        SELECT source.exact_army_id, label.composition_key, label.group_key,
               sum(source.attacks)
        FROM ({source}) AS source ({columns})
        LEFT JOIN army_package_types AS label
          ON label.exact_army_id = source.exact_army_id
        WHERE (label.type_id = %s AND label.variant_id = %s) OR source.exact_army_id < 0
        GROUP BY 1, 2, 3
        """,
        [*params, type_id, variant_id],
        prepare=False,
    ).fetchall():
        used[int(army_id)] = int(attacks)
        if composition is not None:
            compositions[int(army_id)] = int(composition)
            group_keys[int(composition)] = int(group)
    for decode_id, *saved in connection.execute(
        """
        SELECT id, home_troops, spells, heroes, unresolved_components
        FROM battle_army_decodes WHERE id = ANY(%s::bigint[])
        """,
        ([-army_id for army_id in used if army_id < 0],),
    ).fetchall():
        army = with_unnamed_ids(dict(zip(
            ("home_troops", "spells", "heroes", "unresolved_components"), saved, strict=True
        )))
        partial_type = classify(army["home_troops"] or [])
        partial_variant = variant(partial_type, army["heroes"] or [])
        if (partial_type or OTHER, partial_variant) == (type_id, variant_id):
            composition, group_keys[composition] = composition_keys(
                army["home_troops"] or [], army["spells"] or [], army["heroes"] or []
            )
            compositions[-int(decode_id)] = composition
    distinct: Counter[int] = Counter()
    for army_id, composition in compositions.items():
        distinct[composition] += used[army_id]
    groups: dict[int, list[Any]] = {}
    for composition, attacks in distinct.items():
        group = groups.setdefault(group_keys[composition], [0, 0, None, 0])
        group[0] += attacks
        group[1] += 1
        if group[2] is None or (-attacks, composition) < (-group[3], group[2]):
            group[2], group[3] = composition, attacks
    top = sorted(groups.values(), key=lambda group: (-group[0], group[2]))[:EXAMPLE_GROUPS]
    examples = {group[2] for group in top}
    example_ids = [army_id for army_id, composition in compositions.items()
                   if composition in examples]
    per_day: dict[int, Counter[tuple[Any, int]]] = {}
    for day, player_id, army_id, attacks in connection.execute(
        f"""
        SELECT ranked_day_start, population_player_id, exact_army_id, sum(attacks)
        FROM ({source}) AS source ({columns})
        WHERE exact_army_id = ANY(%s::bigint[])
        GROUP BY 1, 2, 3
        """,
        [*params, example_ids],
        prepare=False,
    ).fetchall():
        per_day.setdefault(compositions[int(army_id)], Counter())[
            (day, int(player_id))] += int(attacks)
    numbers = {start: number for number, start in days.items()}
    chosen: dict[tuple[int, int], set[int]] = {}
    for composition, player_days in per_day.items():
        counted = 0
        for (day, player_id), attacks in sorted(
            player_days.items(), key=lambda item: (-numbers[item[0][0]], -item[1], item[0][1])
        ):
            if counted >= LINK_ATTACKS:
                break
            chosen.setdefault((numbers[day], player_id), set()).add(composition)
            counted += attacks
    trophies, trophy_params = (
        ("", []) if trophy_range is None
        else (" AND fact.battle_time_trophies BETWEEN %s AND %s", [*trophy_range])
    )
    battles = {
        int(decode_id): (int(number), int(player_id))
        for decode_id, number, player_id in connection.execute(
            f"""
            SELECT fact.decode_id, fact.season_day_number, fact.population_player_id
            FROM unnest(%s::integer[], %s::bigint[]) AS chosen (number, player_id)
            JOIN army_analytics_battle_facts AS fact
              ON fact.is_current AND fact.lens = 'offense'
             AND fact.official_season_id = %s
             AND fact.season_day_number = chosen.number
             AND fact.population_player_id = chosen.player_id
            WHERE fact.army_state IN ('decoded', 'partial')
              AND fact.decode_id IS NOT NULL{trophies}
            """,
            [[key[0] for key in chosen], [key[1] for key in chosen], season_id,
             *trophy_params],
        ).fetchall()
    }
    votes: Counter[tuple[int, str]] = Counter()
    for decode_id, army_id, code in connection.execute(
        """
        SELECT id, COALESCE(exact_army_id, -id), raw_code FROM battle_army_decodes_with_contents
        WHERE id = ANY(%s::bigint[]) AND raw_code IS NOT NULL
          AND COALESCE(exact_army_id, -id) = ANY(%s::bigint[])
        """,
        (sorted(battles), example_ids),
    ).fetchall():
        composition = compositions[int(army_id)]
        if composition in chosen[battles[int(decode_id)]]:
            votes[(composition, str(code))] += 1
    codes: dict[int, str] = {}
    for (composition, code), _battles in sorted(
        votes.items(), key=lambda vote: (-vote[1], vote[0][1])
    ):
        codes.setdefault(composition, code)
    return {
        "kind": "army-variant-examples",
        "type_id": type_id, "variant_id": variant_id,
        "rule": variant_rule(type_id, variant_id),
        "groups": [
            {"attacks": attacks, "armies": armies, "example_attacks": example_attacks,
             "army_share_code": str(codes[key])}
            for attacks, armies, key, example_attacks in top if key in codes
        ],
    }


def read_type_outcomes(
    connection: Any,
    *,
    season_id: str,
    day_numbers: list[int],
    lens: str,
    player_id: int,
) -> list[tuple[str, int, int, int, int]]:
    """One tracked player's attacks or defenses per type, stars and
    destruction on completed Legend days; a defense's type is the attacker's
    army. Rows are (lens, type id, stars, destruction, battles).

    The Season id sits in a subquery to hide it from the query planner. The
    table's statistics can be older than the Season; the planner then takes a
    Season it does not know for an almost empty one and reads every player's
    battles in it (over 5 s on production on 23 December 2026) instead of
    finding this player's (0.2 s).
    """
    totals: Counter[tuple[str, int, int, int]] = Counter()
    for fact_lens, type_id, troops, unnamed, stars, destruction, battles in connection.execute(
        f"""
        SELECT fact.lens,
               CASE WHEN decode.id IS NULL
                      OR fact.army_state NOT IN ('decoded', 'partial')
                    THEN {UNREADABLE} ELSE label.type_id END,
               CASE WHEN decode.exact_army_id IS NULL THEN decode.home_troops END,
               CASE WHEN decode.exact_army_id IS NULL
                    THEN decode.unresolved_components END,
               fact.stars, fact.destruction_percentage, count(*)
        FROM army_analytics_battle_facts AS fact
        LEFT JOIN battle_army_decodes AS decode ON decode.id = fact.decode_id
        LEFT JOIN army_package_types AS label
          ON label.exact_army_id = decode.exact_army_id
        WHERE fact.is_current AND fact.official_season_id = (SELECT %s::text)
          AND fact.season_day_number = ANY(%s::integer[])
          AND fact.lens = %s AND fact.population_player_id = %s
        GROUP BY 1, 2, 3, 4, 5, 6
        """,
        (season_id, day_numbers, lens, player_id),
    ).fetchall():
        if type_id != UNREADABLE and troops is not None:
            type_id = classify(with_unnamed_ids(
                {"home_troops": troops, "unresolved_components": unnamed}
            )["home_troops"])
        key = (str(fact_lens), int(type_id or OTHER), int(stars), int(destruction))
        totals[key] += int(battles)
    return [(*key, battles) for key, battles in sorted(totals.items())]


def read_day_totals(
    connection: Any, days: list[datetime], lens: str = "offense"
) -> dict[datetime, dict[int, list[int]]]:
    """Every tracked player's attacks or defenses per type on counted Legend
    days, from the saved counts: [attacks, three-star attacks], or
    [defenses, three-star defenses, trophies lost], by day and type id.
    """
    counts_table, battles, _counted, _recent, _trophies_column = _COUNTS[lens]
    lost = ", sum(saved.trophies_lost)" if lens == "defense" else ""
    totals: dict[datetime, dict[int, list[int]]] = {day: {} for day in days}
    for day, type_id, troops, unnamed, *counts in connection.execute(
        f"""
        SELECT saved.ranked_day_start,
               CASE WHEN saved.exact_army_id = 0 THEN {UNREADABLE}
                    ELSE label.type_id END,
               decode.home_troops, decode.unresolved_components,
               sum(saved.{battles}), sum(saved.three_star){lost}
        FROM {counts_table} AS saved
        LEFT JOIN army_package_types AS label
          ON label.exact_army_id = saved.exact_army_id
        LEFT JOIN battle_army_decodes AS decode ON decode.id = -saved.exact_army_id
        WHERE saved.ranked_day_start = ANY(%s::timestamptz[])
        GROUP BY 1, 2, 3, 4
        """,
        (days,),
    ).fetchall():
        if troops is not None:
            type_id = classify(with_unnamed_ids(
                {"home_troops": troops, "unresolved_components": unnamed}
            )["home_troops"])
        total = totals[day].setdefault(type_id or OTHER, [0] * len(counts))
        for index, value in enumerate(counts):
            total[index] += int(value)
    return totals


def unnamed_armies(connection: Any) -> list[tuple[str, int, int, int, str]]:
    """What no name covers on the newest completed Legend day, for the Top 1,000
    and for all tracked players: the group, its attacks, those in Other, those
    with its most used unnamed army, and that army's two largest main troops.
    Empty until the day's current battles are counted and every army has its
    type under these rules.

    An older partly read army has no saved type and counts as named.
    """
    if not rules_ready(connection):
        return []
    day, snapshot = connection.execute(
        """
        SELECT day.ranked_day_start, (
            SELECT id FROM leaderboard_snapshots
            WHERE snapshot_kind = 'frozen' AND state = 'published'
              AND boundary_at = day.ranked_day_start + interval '1 day'
            ORDER BY version DESC LIMIT 1)
        FROM army_analytics_completed_days AS day
        ORDER BY day.ranked_day_start DESC LIMIT 1
        """
    ).fetchone() or (None, None)
    if day is None or not counted_days(connection, [day]):
        return []
    totals: Counter[str] = Counter()
    unnamed: dict[str, Counter[str]] = {"Top 1,000": Counter(), "All tracked players": Counter()}
    for troops, *attacks in connection.execute(
        """
        SELECT army.home_troops, sum(saved.top_attacks), sum(saved.attacks)
        FROM (
            SELECT CASE WHEN label.type_id = %s THEN counts.exact_army_id END AS other_id,
                   sum(counts.attacks) AS attacks,
                   COALESCE(sum(counts.attacks) FILTER (WHERE entry.player_id IS NOT NULL),
                            0) AS top_attacks
            FROM army_package_day_counts AS counts
            LEFT JOIN army_package_types AS label
              ON label.exact_army_id = counts.exact_army_id
            LEFT JOIN leaderboard_snapshot_entries AS entry
              ON entry.snapshot_id = %s AND entry.position <= 1000
             AND entry.player_id = counts.population_player_id
            WHERE counts.ranked_day_start = %s
            GROUP BY 1
        ) AS saved
        LEFT JOIN exact_armies AS army ON army.id = saved.other_id
        GROUP BY 1
        """,
        (OTHER, snapshot, day),
    ).fetchall():
        army = None if troops is None else _camp_space(troops)
        name = army and (" + ".join(sorted(
            unit_label(troop) for troop, _used in _main_troops(army[1])[:2]
        )) or "support troops only")
        for (group, armies), count in zip(unnamed.items(), map(int, attacks), strict=True):
            totals[group] += count
            if name and count:
                armies[name] += count
    return [
        (group, totals[group], armies.total(), *max(
            ((count, name) for name, count in armies.items()), default=(0, "none")))
        for group, armies in unnamed.items() if totals[group]
    ]


def unnamed_armies_probe() -> None:
    """Run by the alert check inside the worker container; prints
    ``unnamed_armies`` as JSON."""
    url = Path(os.environ["CLASHLENS_DATABASE_URL_FILE"]).read_text().strip()
    with psycopg.connect(url) as connection:
        print(json.dumps(unnamed_armies(connection)))


def type_result(
    connection: Any,
    selection: Any,
    *,
    days: dict[int, Any],
    day_markers: dict[int, str],
    member_ids: list[int] | None,
    trophy_range: tuple[int, int] | None,
    boards: tuple[dict[Any, int], int, int] | None = None,
) -> tuple[dict[str, Any], str]:
    """The Armies page result for army types, and its evidence hash, which
    covers the selected days' completed-day markers and boards.

    Every attack counts once, under exactly one type, Other and Unreadable
    included, so the shares add up to 100%.
    """
    rows = read_type_rows(
        connection, season_id=selection.season, days=days,
        member_ids=member_ids, trophy_range=trophy_range, boards=boards,
    )
    result = type_view(rows, selection.sort, len(days))
    source_hash = hashlib.sha256(json.dumps(
        {"rules": RULES_VERSION, "rows": rows, "days": sorted(day_markers.items()),
         "selection": selection.as_dict(),
         "players": member_ids, "trophies": trophy_range,
         "boards": None if boards is None else sorted(boards[0].values())},
        separators=(",", ":"),
    ).encode()).hexdigest()
    return result, source_hash


def type_view(rows: list[Any], sort: str, days: int) -> dict[str, Any]:
    """The Armies page result for ``read_type_rows`` rows over ``days``
    Legend days, sorted by ``sort``. A past Season's saved rows read back
    through here too, so they take today's names."""
    total = sum(row[2] for row in rows)
    unreadable = sum(row[2] for row in rows if row[0] == UNREADABLE)
    sort_field = {
        "usage-rate": "usage_rate", "usage-count": "usage_count",
        "three-star-rate": "three_star_rate", "average-stars": "average_stars",
        "average-destruction": "average_destruction",
        "average-trophies": "average_trophies",
    }[sort]
    result_rows = sorted(
        type_result_rows(rows, total),
        key=lambda row: (-row[sort_field], row["type_id"]),
    )
    return {
        "kind": "army-analytics", "total_attacks": total,
        "usable_army_sample": total - unreadable,
        "army_states": {"fully_decoded": total - unreadable, "unreadable": unreadable},
        "army_states_sum_confirmed": True,
        "unknown_affected_attacks": 0, "unknown_component_occurrences": 0,
        "perspective_disagreement_count": 0,
        "missing_trophy_membership_evidence": 0,
        "collection_coverage": {"state": "complete", "completed_days": days},
        "freshness": {"state": "frozen"},
        "versions": {"decoder": DECODER_VERSION, "catalog": CATALOG_VERSION,
                     "analytics": RULES_VERSION},
        "rows": result_rows,
    }


def all_counted(
    connection: Any, days: list[tuple[datetime, str]], lens: str
) -> bool:
    """Whether every given (day start, completed-day marker) day has saved
    counts for ``lens`` made from that marker."""
    _table, _battles, counted_table, _recent, _trophies_column = _COUNTS[lens]
    counted = connection.execute(
        f"""
        SELECT count(*) FROM {counted_table} AS counted
        JOIN unnest(%s::timestamptz[], %s::text[]) AS day (start, marker)
          ON counted.ranked_day_start = day.start
         AND counted.fact_input_hash = day.marker
        """,
        ([start for start, _ in days], [marker for _, marker in days]),
    ).fetchone()[0]
    return counted == len(days)


def rules_ready(connection: Any) -> bool:
    """Whether every saved distinct army has its type under these rules."""
    return connection.execute(
        "SELECT 1 FROM army_type_rule_versions WHERE rules_version = %s",
        (RULES_VERSION,),
    ).fetchone() is not None


def type_result_rows(
    rows: list[tuple[int, ...]], total_attacks: int
) -> list[dict[str, Any]]:
    """Armies page rows, one per type, in the shape the unit rows use. A type
    with variants lists those its attacks used under ``variants``, most used
    first and its Other last, each with its share of the type."""
    types: dict[int, list[int]] = {}
    for type_id, _variant_id, *counts in rows:
        total = types.setdefault(type_id, [0] * 6)
        for index, value in enumerate(counts):
            total[index] += value
    result = []
    for type_id, counts in sorted(types.items()):
        row = _result_row(
            f"army-type:{type_id}", TYPE_NAMES.get(type_id, f"Type {type_id}"),
            counts, total_attacks,
        )
        result.append({**row, "type_id": type_id})
        if type_id not in VARIANTS:
            continue
        names = {variant_id: name for variant_id, name, _items in VARIANTS[type_id]}
        variants = []
        for row_type, variant_id, *variant_counts in rows:
            if row_type != type_id:
                continue
            variants.append({
                **_result_row(
                    f"army-variant:{type_id}:{variant_id}",
                    names.get(variant_id, f"Other {TYPE_NAMES[type_id]}"),
                    variant_counts, counts[0],
                ),
                "variant_id": variant_id,
            })
        variants.sort(key=lambda row: (row["variant_id"] == OTHER_VARIANT,
                                       -row["usage_count"], row["variant_id"]))
        result[-1]["variants"] = variants
    return result


def _result_row(
    key: str, label: str, counts: list[int], denominator: int
) -> dict[str, Any]:
    attacks, one, two, three, destruction, trophies = counts
    star_counts = [attacks - one - two - three, one, two, three]
    star_rates = [count / attacks if attacks else 0 for count in star_counts]
    return {
        "key": key, "label": label,
        "usage_count": attacks, "usage_denominator": denominator,
        "usage_rate": attacks / denominator if denominator else 0,
        "star_counts": star_counts, "star_rates": star_rates,
        "three_star_rate": star_rates[3],
        "average_stars": (one + 2 * two + 3 * three) / attacks if attacks else 0,
        "average_destruction": destruction / attacks if attacks else 0,
        "average_trophies": trophies / attacks if attacks else 0,
        "average_miss_trophies": (trophies - THREE_STAR_TROPHIES * three)
        / (attacks - three) if attacks > three else None,
        "unknown_excluded_attacks": 0,
    }
