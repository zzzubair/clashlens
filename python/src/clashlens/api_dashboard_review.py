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
corrected attacks at once. Army types are the ones the worker saved.
"""

from __future__ import annotations

import re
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
from .army_decoder import CURRENT_DECODES, DECODER_VERSION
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

_LABELS_SQL = f"""
SELECT decode.battle_id, decode.raw_code, decode.status, label.type_id, label.variant_id
FROM {CURRENT_DECODES} AS decode
LEFT JOIN army_package_types AS label
  ON label.exact_army_id = decode.exact_army_id AND label.rules_version = %s
WHERE decode.perspective = 'attacker'
"""


def get_review_queue(
    database: ApiDatabase, tag: str, *, days: int, army: int | None, now: datetime
) -> dict[str, Any] | None:
    """The review lists over the last ``days`` finished days, None for an
    unknown tag.

    ``days`` names each day as ``complete``, ``partial`` when a battle or
    reading may be missing or wrong, or ``missing`` without a saved log.
    ``armies`` counts every attack in the window by army type, to choose
    ``army`` from. An attack whose army has no saved type yet has ``army``
    None and its share code; ``attacks_without_army`` counts them, which
    ``armies`` and the ``army`` list leave out. ``lists`` holds battle ids in review order and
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
        saved = {number: _day(logs.get(start)) for number, start in starts.items()}
        labels = _labels(connection, [
            event for _state, events in saved.values() for event in events
        ])
    window, attacks = [], []
    for number, (state, events) in saved.items():
        window.append({
            "day": number,
            "ranked_day_start": starts[number].isoformat(),
            "state": state,
            "attacks": len(events),
        })
        attacks += [
            {**event, "day": number, "army": _army(labels.get(event["battle_id"]))}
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
        "attacks_without_army": sum(attack["army"] is None for attack in attacks),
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


def _labels(connection: Any, events: list[dict[str, Any]]) -> dict[str, tuple[int, int]]:
    """Each attack's saved army type and variant by battle id, without the
    attacks whose army has no label under the current rules yet or was saved
    from another share code than the one the attack shows. A battle id that
    is not a database number has no saved army to look up."""
    codes = {
        int(event["battle_id"]): event.get("army_share_code")
        for event in events
        if re.fullmatch("[1-9][0-9]{0,17}", event["battle_id"])
    }
    rows = connection.execute(
        _LABELS_SQL, (DECODER_VERSION, list(codes), army_types.RULES_VERSION)
    ).fetchall()
    return {
        str(battle_id): (
            (army_types.UNREADABLE, army_types.OTHER_VARIANT)
            if text_value(status) == "failed" else (type_id, variant_id)
        )
        for battle_id, code, status, type_id, variant_id in rows
        if text_value(code) == codes[battle_id]
        and (type_id is not None or text_value(status) == "failed")
    }


def _army(label: tuple[int, int] | None) -> dict[str, Any] | None:
    """A saved label's names, the variant's only for a type that has them."""
    if label is None:
        return None
    type_id, variant_id = label
    return {
        "type_id": type_id,
        "name": army_types.TYPE_NAMES[type_id],
        "variant": next(
            (name for listed, name, _items in army_types.VARIANTS.get(type_id, ())
             if listed == variant_id),
            None,
        ),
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
            if attack["army"] is not None and attack["army"]["type_id"] == army
        ],
    }


def _armies(attacks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each army type's attacks and misses, most used first."""
    rows: dict[int, dict[str, Any]] = {}
    for attack in attacks:
        if attack["army"] is None:
            continue
        type_id = attack["army"]["type_id"]
        row = rows.setdefault(type_id, {
            "type_id": type_id, "name": attack["army"]["name"],
            "attacks": 0, "misses": 0,
        })
        row["attacks"] += 1
        row["misses"] += attack["stars"] < 3
    return sorted(rows.values(), key=lambda row: (-row["attacks"], row["type_id"]))
