"""Training review queue: a player's own finished attacks worth another look.

Each list is one plain filter over the attacks saved for the last 3 or 7
finished Legend days of this Season, never a judgement of why an attack
missed: the saved result does not show that.

- ``close``: 2 stars with at least CLOSE_DESTRUCTION destruction, nearest to
  a triple first. On a sample of production's players for one Legend day in
  December 2026, that was 1 in 9 attacks, about 6 in a player's full 7 days.
- ``low``: 0 or 1 star, fewest trophies first. That was 1 attack in 11.
- ``army``: every attack short of 3 stars with one chosen army type, fewest
  trophies first; None until an army is chosen.

Equal results come newest first. The attacks are the ones the player page
lists, from each day's newest saved log, so a corrected day shows its
corrected attacks at once.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from . import army_types
from .api_db import ApiDatabase
from .api_player_presentation import (
    calendar_payload,
    json_array,
    screen_daily_log,
    screen_events,
)
from .army_decoder import DecodedArmy, decode_army_share_code
from .db_rows import text_value
from .domain import RANKED_DAY_DURATION, ranked_day_for

REVIEW_DAYS = (3, 7)
CLOSE_DESTRUCTION = 95
UNNAMED_TYPES = frozenset({army_types.OTHER, army_types.UNREADABLE})

_LOGS_SQL = """
SELECT DISTINCT ON (ranked_day_start) ranked_day_start, state, coverage,
       confidence, partial_reasons, attack_count, battles
FROM api_player_daily_logs
WHERE player_id = %s AND ranked_day_start >= %s AND ranked_day_start < %s
ORDER BY ranked_day_start, version DESC
"""


def get_review_queue(
    database: ApiDatabase, tag: str, *, days: int, army: int | None, now: datetime
) -> dict[str, Any] | None:
    """The review lists over the last ``days`` finished days, None for an
    unknown tag.

    ``days`` names each day as ``complete``, ``partial`` when a battle or
    reading may be missing or wrong, or ``missing`` without a saved log.
    ``armies`` counts every attack in the window by army type, to choose
    ``army`` from. ``lists`` holds battle ids in review order and
    ``attacks`` each listed attack once, newest first; one whose two sides
    report different results has ``perspective_disagreement`` true.
    """
    today = ranked_day_for(now)
    numbers = range(max(1, today.day_number - days), today.day_number)
    starts = {
        number: today.season_start + (number - 1) * RANKED_DAY_DURATION
        for number in numbers
    }
    with database.pool.connection() as connection:
        player = connection.execute(
            "SELECT id FROM players WHERE normalized_tag = %s", (tag,)
        ).fetchone()
        if player is None:
            return None
        logs = {
            row[0]: row[1:]
            for row in connection.execute(
                _LOGS_SQL,
                (player[0], starts.get(numbers.start, today.start), today.start),
            ).fetchall()
        }
    window, attacks = [], []
    for number, start in starts.items():
        state, events = _day(logs.get(start))
        window.append({
            "day": number,
            "ranked_day_start": start.isoformat(),
            "state": state,
            "attacks": len(events),
        })
        attacks += [
            {**event, "day": number, "army": _army(event.get("army_share_code"))}
            for event in events
        ]
    lists = review_lists(attacks, army)
    listed = {battle_id for battle_ids in lists.values() for battle_id in battle_ids or ()}
    return {
        "tag": tag,
        "calendar": calendar_payload(now),
        "days": window,
        "close_destruction": CLOSE_DESTRUCTION,
        "army": None if army is None else {
            "type_id": army, "name": army_types.TYPE_NAMES[army],
        },
        "lists": lists,
        "attacks": [
            attack for attack in _newest_first(attacks) if attack["battle_id"] in listed
        ],
        "armies": _armies(attacks),
    }


def _day(log: Any) -> tuple[str, list[dict[str, Any]]]:
    if log is None:
        return "missing", []
    state, coverage, confidence, reasons, attack_count, battles = log
    events, _defenses = screen_events(json_array(battles))
    screened = screen_daily_log(
        {
            "state": text_value(state),
            "coverage": text_value(coverage),
            "confidence": None if confidence is None else text_value(confidence),
            "partial_reasons": json_array(reasons),
        },
        "uncertain",
    )
    proven = (
        screened["completeness"]["state"] == "complete" and attack_count == len(events)
    )
    return "complete" if proven else "partial", events


def _army(code: str | None) -> dict[str, Any]:
    """An attack's army type, with its variant's name for a type that has
    variants."""
    army = decode_army_share_code(code)
    type_id, variant = army_types.UNREADABLE, None
    if isinstance(army, DecodedArmy):
        type_id = army_types.classify(
            (troop.typed_id, troop.quantity) for troop in army.home_troops
        )
        variant_id = army_types.variant(type_id, (
            {"hero": hero.hero_typed_id, "equipment": hero.equipment_typed_ids}
            for hero in army.heroes
        ))
        variant = next(
            (name for listed, name, _items in army_types.VARIANTS.get(type_id, ())
             if listed == variant_id),
            None,
        )
    return {
        "type_id": type_id, "name": army_types.TYPE_NAMES[type_id], "variant": variant,
    }


def _newest_first(attacks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        attacks,
        key=lambda attack: (
            datetime.fromisoformat(attack["battle_timestamp"]), attack["battle_id"],
        ),
        reverse=True,
    )


def review_lists(
    attacks: list[dict[str, Any]], army: int | None
) -> dict[str, list[str] | None]:
    """The battle ids each filter picks, in its own order."""
    missed = [attack for attack in _newest_first(attacks) if attack["stars"] < 3]
    worst_first = sorted(missed, key=lambda attack: attack["trophy_change"])
    close = [
        attack for attack in missed
        if attack["stars"] == 2
        and attack["destruction_percentage"] >= CLOSE_DESTRUCTION
    ]
    close.sort(key=lambda attack: -attack["destruction_percentage"])
    return {
        "close": [attack["battle_id"] for attack in close],
        "low": [attack["battle_id"] for attack in worst_first if attack["stars"] < 2],
        "army": None if army is None else [
            attack["battle_id"] for attack in worst_first
            if attack["army"]["type_id"] == army
        ],
    }


def _armies(attacks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each army type's attacks and misses, most used first."""
    rows: dict[int, dict[str, Any]] = {}
    for attack in attacks:
        type_id = attack["army"]["type_id"]
        row = rows.setdefault(type_id, {
            "type_id": type_id, "name": attack["army"]["name"],
            "attacks": 0, "misses": 0,
        })
        row["attacks"] += 1
        row["misses"] += attack["stars"] < 3
    return sorted(rows.values(), key=lambda row: (-row["attacks"], row["type_id"]))
