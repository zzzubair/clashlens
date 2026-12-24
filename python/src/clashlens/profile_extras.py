"""Current profile details outside the historical profile change test."""

from __future__ import annotations

import json
import os
from datetime import datetime
from typing import Annotated, Any, TypedDict

from pydantic import Field, NonNegativeInt, PositiveInt, TypeAdapter

from .profile import parse_profile
from .source_observation_contract import PROFILE_SOURCE_OBSERVATION_CONTRACT


def enabled() -> bool:
    return os.environ.get("CLASHLENS_PROFILE_EXTRAS_ENABLED") == "true"


_Text = Annotated[str, Field(pattern=r"\S")]
_GroupTag = Annotated[str, Field(pattern=r"^#[A-Z0-9]+$")]


class _Level(TypedDict):
    name: _Text
    level: NonNegativeInt


class _Clan(TypedDict, total=False):
    badgeUrls: dict[str, _Text]
    clanLevel: PositiveInt


class _Details(TypedDict, total=False):
    currentLeagueGroupTag: _GroupTag
    previousLeagueGroupTag: _GroupTag
    townHallLevel: PositiveInt
    legendStatistics: dict[str, NonNegativeInt | dict[str, str | NonNegativeInt]]
    bestTrophies: NonNegativeInt
    expLevel: NonNegativeInt
    role: _Text
    clan: _Clan | None
    heroes: list[_Level]
    heroEquipment: list[_Level]


_DETAILS = TypeAdapter(_Details)


def extract(body: bytes, tag: str, at: datetime) -> str | None:
    """None for an unreadable profile; raise ValueError for damaged optional fields."""
    try:
        profile = parse_profile(
            body, expected_tag=tag, observed_at=at,
            endpoint_version=PROFILE_SOURCE_OBSERVATION_CONTRACT.endpoint_version,
        ).profile_json
    except (ValueError, RecursionError):
        return None
    details: dict[str, Any] = dict(_DETAILS.validate_python(profile, strict=True))
    stats = details.get("legendStatistics", {})
    for name, value in stats.items():
        if name == "legendTrophies" and type(value) is not int:
            raise ValueError("invalid Legend trophies")
        if name.endswith("Season"):
            if not isinstance(value, dict) or ("id" in value and not isinstance(value["id"], str)):
                raise ValueError("invalid Season")
            if any(key in value and type(value[key]) is not int for key in ("rank", "trophies")):
                raise ValueError("invalid Season result")
    stats.pop("currentSeason", None)
    for field in ("heroes", "heroEquipment"):
        if field in details:
            levels = {item["name"]: item["level"] for item in details[field]}
            if len(levels) != len(details[field]):
                raise ValueError("ambiguous level")
            details[field] = levels
    encoded = json.dumps(details, allow_nan=False, ensure_ascii=False, separators=(",", ":"))
    if "\\u0000" in encoded or len(encoded.encode()) > 4096:
        raise ValueError("unusable profile details")
    return encoded


def store(connection: Any, handoffs: list[Any]) -> None:
    """A later failure makes profile confirmation skip its player lock (0078).
    Lock the active row here too so a concurrent stop cannot miss this write.
    Check the last success, not the last change: after A, B, B a delayed A
    between the two Bs must not replace the last B.
    """
    connection.execute(
        """
        INSERT INTO player_profile_extras (player_id, observed_at, response_hash, details)
        SELECT p.id, answer.at, answer.hash, answer.details::jsonb
        FROM unnest(%s::bigint[], %s::text[], %s::timestamptz[], %s::text[], %s::text[])
            AS answer (player_id, tag, at, hash, details)
        JOIN players p ON p.id = answer.player_id AND p.normalized_tag = answer.tag AND p.active
        JOIN collector_response_state s
          ON s.scope = 'player' AND s.identity_key = p.normalized_tag AND s.endpoint = 'profile'
         AND s.last_success_at = answer.at
        WHERE NOT EXISTS (SELECT FROM player_profile_extras e
                          WHERE e.player_id = p.id AND e.details = answer.details::jsonb)
        FOR NO KEY UPDATE OF p
        ON CONFLICT (player_id) DO UPDATE
        SET observed_at = EXCLUDED.observed_at, response_hash = EXCLUDED.response_hash,
            details = EXCLUDED.details
        WHERE player_profile_extras.observed_at <= EXCLUDED.observed_at
        """,
        (
            [handoff.player_id for handoff in handoffs],
            [handoff.normalized_tag for handoff in handoffs],
            [handoff.response_completed_at for handoff in handoffs],
            [handoff.response_hash for handoff in handoffs],
            [handoff.profile_extras for handoff in handoffs],
        ),
    )
