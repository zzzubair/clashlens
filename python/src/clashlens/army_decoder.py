from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

DECODER_VERSION = "army-decoder-v2"
# Saved armies hold the game's typed ids, never names: the unit list names
# them only when a page shows them, so a unit the list does not name yet is
# saved, counted and identified like any other. Siege machines share the troop
# ids and the army identity leaves them out, so the decoder keeps its own fixed
# list of them. A siege machine released later is saved and counted as a troop
# under its own id; adding it here would change the identity of armies saved
# afterwards, so it needs a new decoder version.
SIEGE_TROOP_IDS = frozenset(
    f"troop:{number}" for number in (51, 52, 62, 75, 87, 91, 92, 135, 188)
)

CURRENT_DECODES = """(
    SELECT DISTINCT ON (battle_id, perspective) *
    FROM battle_army_decodes
    WHERE is_active AND decoder_version = %s AND battle_id = ANY(%s::bigint[])
    ORDER BY battle_id, perspective, id DESC
)"""


@dataclass(frozen=True, slots=True)
class TroopFact:
    typed_id: str
    quantity: int
    origin: str


@dataclass(frozen=True, slots=True)
class SpellFact:
    typed_id: str
    quantity: int
    origin: str


@dataclass(frozen=True, slots=True)
class SiegeFact:
    typed_id: str
    quantity: int
    origin: str


@dataclass(frozen=True, slots=True)
class HeroFact:
    hero_typed_id: str
    pet_typed_id: str | None
    equipment_typed_ids: tuple[str, ...]
    raw_m: str | None


@dataclass(frozen=True, slots=True)
class DecodedArmy:
    home_troops: tuple[TroopFact, ...]
    cc_troops: tuple[TroopFact, ...]
    spells: tuple[SpellFact, ...]
    home_spells_raw: tuple[SpellFact, ...]
    cc_spells_raw: tuple[SpellFact, ...]
    siege: tuple[SiegeFact, ...]
    heroes: tuple[HeroFact, ...]
    raw_code: str
    decoder_version: str
    identity_hash: str


@dataclass(frozen=True, slots=True)
class DecodeFailure:
    raw_code: str | None
    category: str
    detail: str
    decoder_version: str


class DecodeError(Exception):
    def __init__(self, category: str, detail: str) -> None:
        super().__init__(detail)
        self.category = category
        self.detail = detail


_LEGAL_RE = re.compile(r"[0-9x_\-.husidpem]*")
_QTY_ID_RE = re.compile(r"^\d+x\d+$")
_SECTION_RE = re.compile(r"([husid])([^husid]*)")
_HERO_RE = re.compile(r"^(\d+)(?:m(\d+))?(?:p(\d+))?(?:e([\d_]+))?$")


def decode_army_share_code(raw_code: str | None) -> DecodedArmy | DecodeFailure:
    if raw_code is None:
        return DecodeFailure(
            None,
            "missing_army_share_code",
            "armyShareCode is missing",
            DECODER_VERSION,
        )
    if not isinstance(raw_code, str):
        return DecodeFailure(
            str(raw_code),
            "malformed",
            "armyShareCode must be text",
            DECODER_VERSION,
        )
    if raw_code == "":
        return DecodeFailure(
            "",
            "empty_army_share_code",
            "armyShareCode is empty",
            DECODER_VERSION,
        )
    try:
        return _decode(raw_code)
    except DecodeError as e:
        return DecodeFailure(
            raw_code,
            e.category,
            e.detail,
            DECODER_VERSION,
        )


def _guard_int(s: str, label: str) -> int:
    if len(s) > 7:
        raise DecodeError("malformed", f"huge integer {label}")
    try:
        v = int(s)
    except ValueError:
        raise DecodeError("malformed", f"invalid integer {label}") from None
    if v < 0 or v > 1_000_000:
        raise DecodeError("malformed", f"out of range {label}")
    return v


@lru_cache(maxsize=8192)
def _parse_entry(entry: str, ns: str) -> tuple[str, int]:
    """One counted unit. Armies are all different but share their entries, so
    the newest few thousand are kept; an entry always means the same."""
    if not _QTY_ID_RE.fullmatch(entry):
        for ch in entry:
            if ch.isalpha() and ch != "x":
                raise DecodeError("unknown_token", f"unknown char {ch} in {entry}")
        raise DecodeError("malformed", f"malformed entry {entry}")
    qty_s, id_s = entry.split("x", 1)
    qty = _guard_int(qty_s, "quantity")
    rid = _guard_int(id_s, "id")
    if qty <= 0 or qty > 1000:
        raise DecodeError("malformed", f"quantity {qty} out of range")
    return f"{ns}:{rid}", qty


def _parse_section(content: str, ns: str) -> list[tuple[str, int]]:
    if content == "":
        # An empty encoded section is structurally unsupported, never a usable
        # partial decode. The dedicated category keeps these codes distinct
        # from genuinely malformed ones in published evidence.
        raise DecodeError("structurally_unsupported", f"empty {ns} section")
    if content.startswith("-") or content.endswith("-") or "--" in content:
        raise DecodeError("malformed", f"empty entry in {ns}")
    # The encoded section names the id's kind: numbers overlap across kinds,
    # so "s1x58" is spell 58 even though troop 58 exists.
    out: list[tuple[str, int]] = []
    for entry in content.split("-"):
        if entry == "":
            raise DecodeError("malformed", f"empty entry in {ns}")
        out.append(_parse_entry(entry, ns))
    return out


def _split_sections(raw: str) -> dict[str, str]:
    if len(raw) > 2000:
        raise DecodeError("malformed", "share code too long")
    for ch in "" if _LEGAL_RE.fullmatch(raw) else raw:
        if ch.isalpha() and ch not in "husidpemx":
            raise DecodeError("unknown_token", f"unknown token {ch}")
        if ch not in "0123456789x_-.husidpem":
            raise DecodeError("malformed", f"illegal char {ch}")
    if not raw or raw[0] not in "husid":
        raise DecodeError("malformed", "must start with h/u/s/i/d")
    sections: dict[str, str] = {}
    pos = 0
    for m in _SECTION_RE.finditer(raw):
        letter, content = m.group(1), m.group(2)
        if letter in sections:
            raise DecodeError("malformed", f"duplicate section {letter}")
        sections[letter] = content
        pos = m.end()
    if pos != len(raw):
        raise DecodeError("malformed", f"trailing {raw[pos:]}")
    return sections


@lru_cache(maxsize=8192)
def _parse_hero(chip: str) -> HeroFact:
    """One hero with its pet and equipment, kept as ``_parse_entry`` is."""
    match = _HERO_RE.fullmatch(chip)
    if not match:
        for ch in chip:
            if ch.isalpha() and ch not in "pme":
                raise DecodeError(
                    "unknown_token", f"unknown hero suffix {ch} in {chip}"
                )
        raise DecodeError("malformed", f"malformed hero {chip}")
    hero_s, m_s, pet_s, equip_s = match.groups()
    hero_typed = f"hero:{_guard_int(hero_s, 'hero')}"
    pet_typed = None
    if pet_s is not None:
        pet_typed = f"pet:{_guard_int(pet_s, 'pet')}"
    equip_list: list[str] = []
    if m_s is not None:
        _guard_int(m_s, "m")
    if equip_s is not None:
        if equip_s.startswith("_") or equip_s.endswith("_") or "__" in equip_s:
            raise DecodeError("malformed", f"bad equipment {equip_s}")
        parts = equip_s.split("_")
        if len(parts) > 2:
            raise DecodeError("malformed", "equipment exceeds two")
        for part in parts:
            eq_typed = f"equipment:{_guard_int(part, 'equipment')}"
            if eq_typed in equip_list:
                raise DecodeError("malformed", f"duplicate equipment {eq_typed}")
            equip_list.append(eq_typed)
    return HeroFact(
        hero_typed, pet_typed, tuple(sorted(equip_list)),
        None if m_s is None else f"m{m_s}",
    )


def _parse_heroes(h_content: str) -> list[HeroFact]:
    """A repeated hero is refused as repeated, whatever else is wrong with it."""
    if h_content == "":
        raise DecodeError("structurally_unsupported", "empty hero section")
    heroes: dict[str, HeroFact] = {}
    for chip in h_content.split("-"):
        if chip == "":
            raise DecodeError("malformed", "empty hero entry")
        try:
            hero = _parse_hero(chip)
            typed = hero.hero_typed_id
        except DecodeError:
            match = _HERO_RE.fullmatch(chip)
            if not match or (typed := f"hero:{_guard_int(match[1], 'hero')}") not in heroes:
                raise
        if typed in heroes:
            raise DecodeError("malformed", f"duplicate hero {typed}")
        heroes[typed] = hero
    return list(heroes.values())


def _decode(raw: str) -> DecodedArmy:
    sections = _split_sections(raw)
    home_troops: list[TroopFact] = []
    cc_troops: list[TroopFact] = []
    home_spells: list[SpellFact] = []
    cc_spells: list[SpellFact] = []
    siege: list[SiegeFact] = []

    for letter, origin, troops in (
        ("u", "home", home_troops), ("i", "clan_castle", cc_troops)
    ):
        if letter not in sections:
            continue
        for typed, qty in _parse_section(sections[letter], "troop"):
            if typed in SIEGE_TROOP_IDS:
                siege.append(SiegeFact(typed, qty, origin))
            else:
                troops.append(TroopFact(typed, qty, origin))
    for letter, origin, spells in (
        ("s", "home", home_spells), ("d", "clan_castle", cc_spells)
    ):
        if letter not in sections:
            continue
        for typed, qty in _parse_section(sections[letter], "spell"):
            spells.append(SpellFact(typed, qty, origin))

    heroes = _parse_heroes(sections["h"]) if "h" in sections else []
    pooled = tuple(sorted(home_spells + cc_spells, key=lambda x: x.typed_id))

    from collections import Counter

    def agg_troops(facts: list[TroopFact]) -> list[tuple[str, int]]:
        c = Counter()
        for f in facts:
            c[f.typed_id] += f.quantity
        return sorted(c.items())

    def agg_spells(facts: tuple[SpellFact, ...]) -> list[tuple[str, int]]:
        c = Counter()
        for f in facts:
            c[f.typed_id] += f.quantity
        return sorted(c.items())

    payload = {
        "home_troops": agg_troops(home_troops),
        "spells": agg_spells(pooled),
        "heroes": sorted(
            (h.hero_typed_id, h.pet_typed_id, tuple(sorted(h.equipment_typed_ids)))
            for h in heroes
        ),
    }
    identity_hash = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return DecodedArmy(
        home_troops=tuple(home_troops),
        cc_troops=tuple(cc_troops),
        spells=pooled,
        home_spells_raw=tuple(home_spells),
        cc_spells_raw=tuple(cc_spells),
        siege=tuple(siege),
        heroes=tuple(sorted(heroes, key=lambda h: h.hero_typed_id)),
        raw_code=raw,
        decoder_version=DECODER_VERSION,
        identity_hash=identity_hash,
    )


_UNIT_SECTIONS = (("u", "troop"), ("i", "troop"), ("s", "spell"), ("d", "spell"))


def army_unit_ids(raw_code: str) -> set[str]:
    """Every unit in an army code: its troops, sieges, spells, heroes, pets
    and equipment, or none for a code ``decode_army_share_code`` refuses."""
    ids: set[str] = set()
    try:
        sections = _split_sections(raw_code)
        for letter, kind in _UNIT_SECTIONS:
            if letter in sections:
                ids.update(unit for unit, _ in _parse_section(sections[letter], kind))
        for hero in _parse_heroes(sections["h"]) if "h" in sections else ():
            ids.update((hero.hero_typed_id, *hero.equipment_typed_ids))
            if hero.pet_typed_id is not None:
                ids.add(hero.pet_typed_id)
    except DecodeError:
        return set()
    return ids


# Where an old partial army kept each unnamed id, by army code section.
_HOME_TROOPS_SECTION = "u"
_CLAN_CASTLE_TROOPS_SECTION = "i"
_HOME_SPELLS_SECTION = "s"
_CLAN_CASTLE_SPELLS_SECTION = "d"
_UNNAMED_SECTIONS = {
    _HOME_TROOPS_SECTION: ("home_troops", "troop"),
    _CLAN_CASTLE_TROOPS_SECTION: ("cc_troops", "troop"),
    _HOME_SPELLS_SECTION: ("spells", "spell"),
    _CLAN_CASTLE_SPELLS_SECTION: ("spells", "spell"),
}


def with_unnamed_ids(fact: dict[str, Any]) -> dict[str, Any]:
    """The army with every saved id in place, named or not.

    Armies saved before saving stopped depending on the unit list kept ids
    it did not name apart, in ``unresolved_components``, and were marked
    partial. Reading puts those ids back beside the others, so they count
    like any other unit and no saved army needs saving again.
    """
    unnamed = [
        item for item in fact.get("unresolved_components") or []
        if isinstance(item, dict) and item.get("numeric_id") is not None
    ]
    if not unnamed and fact.get("army_state", fact.get("status")) != "partial":
        return fact
    fact = {**fact, "unresolved_components": []}
    for key in ("army_state", "status"):
        if fact.get(key) == "partial":
            fact[key] = "decoded"
    heroes = {
        str(hero["hero"]): {**hero, "equipment": list(hero.get("equipment") or [])}
        for hero in fact.get("heroes") or []
        if isinstance(hero, dict) and hero.get("hero")
    }
    for item in unnamed:
        number, origin = item["numeric_id"], str(item.get("origin", ""))
        if item.get("section") in _UNNAMED_SECTIONS:
            field, kind = _UNNAMED_SECTIONS[item["section"]]
            entry = [f"{kind}:{number}", int(item.get("quantity", 1)), origin]
            fact[field] = [*(fact.get(field) or []), entry]
            continue
        # Hero section origins read "hero:<id>:pet" or "hero:<id>:equipment";
        # an unnamed hero itself ("hero") already has its own entry.
        if not origin.startswith("hero:"):
            continue
        hero_id, _, part = origin.removeprefix("hero:").partition(":")
        hero = heroes.setdefault(
            f"hero:{hero_id}", {"hero": f"hero:{hero_id}", "pet": None, "equipment": []}
        )
        if part == "pet":
            hero["pet"] = f"pet:{number}"
        elif part == "equipment":
            hero["equipment"] = sorted([*hero["equipment"], f"equipment:{number}"])
    fact["heroes"] = list(heroes.values())
    return fact
