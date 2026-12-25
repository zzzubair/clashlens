"""The response fields Clash Lens uses, and the collector's change test.

The collector hashes the listed fields plus whether a new ranked tier name
has been proven by the daily game list. That lets identical profile bytes
count again after a rename, without treating an unranked or unknown tier as
proof. Other differences outside these fields are ignored. When a response
counts as changed, the full raw body is still stored and archived
exactly as before. A Reset baseline always counts as changed;
that rule lives in ``collector_db.record_response``.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Container
from typing import Any

from .answer_body import read_json
from .profile import built_in_name, ranked_tier

# The profile fields Clash Lens uses, per the standing decision on issue #110.
# Everything else in the body (donations, achievements, troop and equipment
# lists, clan details beyond identity) is ignored for the change test, and so
# is legendStatistics.currentSeason.rank: it moves whenever other players
# battle and nothing reads it.
PROFILE_FIELDS = (
    "tag",
    "name",
    "trophies",
    "leagueTier",
    "currentLeagueSeasonId",
    "previousLeagueSeasonId",
    "expLevel",
    "bestTrophies",
    "legendStatistics",
    "role",
)
PROFILE_CLAN_FIELDS = ("tag", "name")

# Only Legend entries count, and only the listed fields on them, per the
# standing decision on issue #110. Other entry types and every other field
# (loot, donations, town-hall levels, trophies) are ignored.
BATTLE_LOG_ENTRY_FIELDS = (
    "attack",
    "stars",
    "destructionPercentage",
    "battleTime",
    "battleTimestamp",
    "armyShareCode",
    "opponentPlayerTag",
    "opponentName",
)

_FIELD_ENDPOINTS = {"profile", "battle_log"}


def content_fingerprint(
    endpoint: str,
    body: bytes,
    *,
    http_status: int,
    response_hash: str,
    tier_names: Container[tuple[int, str]] = (),
) -> str:
    """Digest of the fields Clash Lens uses, else the raw body digest.

    Endpoints without a field list, error responses, and unparseable bodies
    fall back to the raw-response digest so their behaviour is unchanged.
    A new name can arrive in profiles before the daily list. Count its first
    proven sighting as changed even when the player has done nothing since.
    """
    if not 200 <= http_status < 300 or endpoint not in _FIELD_ENDPOINTS:
        return response_hash
    try:
        payload = read_json(body)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return response_hash
    projection = (
        _profile_projection(payload)
        if endpoint == "profile"
        else _battle_log_projection(payload)
    )
    if projection is None:
        return response_hash
    if endpoint == "profile" and tier_names:
        tier = projection.get("leagueTier")
        if isinstance(tier, dict):
            number, name = tier.get("id"), tier.get("name")
            if (type(number) is int and ranked_tier(number) and isinstance(name, str)
                    and name and not built_in_name(number, name) and (number, name) in tier_names):
                projection["listed_tier_name"] = True
    canonical = json.dumps(projection, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _profile_projection(payload: Any) -> dict[str, Any] | None:
    if not isinstance(payload, dict):
        return None
    clan = payload.get("clan")
    stats = payload.get("legendStatistics")
    season = stats.get("currentSeason") if isinstance(stats, dict) else None
    if isinstance(season, dict) and "rank" in season:
        # Drop only the rank, so profiles without one keep their fingerprint.
        stats = stats | {
            "currentSeason": {k: v for k, v in season.items() if k != "rank"}
        }
    return {
        name: payload.get(name) for name in PROFILE_FIELDS
    } | {
        "legendStatistics": stats,
        "clan": (
            {name: clan.get(name) for name in PROFILE_CLAN_FIELDS}
            if isinstance(clan, dict)
            else clan
        ),
    }


def is_unrecognised_battle_row(entry: Any) -> bool:
    """A battle-log row Clash Lens cannot classify: not an object, a type
    that is not text, or one that spells "legend" other than exactly. The
    game's other modes are plain text types and are ignored on purpose; this
    shape is a gap, so it must count as a change and be recorded."""
    if not isinstance(entry, dict):
        return True
    kind = entry.get("battleType")
    return not isinstance(kind, str) or (
        kind != "legend" and kind.strip().lower() == "legend"
    )


def _battle_log_projection(payload: Any) -> list[Any] | None:
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict) and isinstance(payload.get("items"), list):
        items = payload["items"]
    else:
        return None
    # A row Clash Lens cannot classify is part of the content: a new one
    # must not read as an unchanged answer, or its gap is never recorded.
    return [
        {"unrecognised": entry}
        if is_unrecognised_battle_row(entry)
        else {name: entry.get(name) for name in BATTLE_LOG_ENTRY_FIELDS}
        for entry in items
        if is_unrecognised_battle_row(entry) or entry.get("battleType") == "legend"
    ]
