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
    """An unusable optional detail must not prevent saving the original bytes."""
    try:
        profile = parse_profile(
            body, expected_tag=tag, observed_at=at,
            endpoint_version=PROFILE_SOURCE_OBSERVATION_CONTRACT.endpoint_version,
        ).profile_json
        details: dict[str, Any] = dict(_DETAILS.validate_python(profile, strict=True))
        for field in ("heroes", "heroEquipment"):
            if field in details:
                levels = {item["name"]: item["level"] for item in details[field]}
                if len(levels) != len(details[field]):
                    return None
                details[field] = levels
        encoded = json.dumps(details, allow_nan=False, ensure_ascii=False, separators=(",", ":"))
        if "\\u0000" in encoded or len(encoded.encode()) > 4096:
            return None
        return encoded
    except (ValueError, RecursionError):
        return None


def store(connection: Any, handoff: Any) -> None:
    """A later failure makes profile confirmation skip its player lock (0078).
    Lock the active row here too so a concurrent stop cannot miss this write.
    Check the last success, not the last change: after A, B, B a delayed A
    between the two Bs must not replace the last B.
    """
    connection.execute(
        """
        INSERT INTO player_profile_extras (player_id, observed_at, response_hash, details)
        SELECT p.id, %(at)s, %(hash)s, %(details)s::jsonb
        FROM players p JOIN collector_response_state s
          ON s.scope = 'player' AND s.identity_key = p.normalized_tag AND s.endpoint = 'profile'
        WHERE p.id = %(player)s AND p.normalized_tag = %(tag)s AND p.active
          AND s.last_success_at = %(at)s
          AND NOT EXISTS (SELECT FROM player_profile_extras e
                          WHERE e.player_id = p.id AND e.details = %(details)s::jsonb)
        FOR NO KEY UPDATE OF p
        ON CONFLICT (player_id) DO UPDATE
        SET observed_at = EXCLUDED.observed_at, response_hash = EXCLUDED.response_hash,
            details = EXCLUDED.details
        WHERE player_profile_extras.observed_at <= EXCLUDED.observed_at
        """,
        {"player": handoff.player_id, "tag": handoff.normalized_tag,
         "at": handoff.response_completed_at, "hash": handoff.response_hash,
         "details": handoff.profile_extras},
    )
