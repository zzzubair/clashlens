"""Current profile details outside the historical profile change test."""

from __future__ import annotations

import json
import os
from datetime import datetime
from typing import Any

from .profile import parse_profile
from .source_observation_contract import PROFILE_SOURCE_OBSERVATION_CONTRACT


def enabled() -> bool:
    return os.environ.get("CLASHLENS_PROFILE_EXTRAS_ENABLED") == "true"


def _levels(items: Any) -> dict[str, int]:
    if not isinstance(items, list):
        return {}
    return {
        item["name"]: item["level"] for item in items
        if isinstance(item, dict) and isinstance(item.get("name"), str)
        and type(item.get("level")) is int and item["level"] >= 0
    }


def extract(body: bytes, tag: str, at: datetime) -> str | None:
    """An unusable optional detail must not prevent saving the original bytes."""
    try:
        profile = parse_profile(
            body, expected_tag=tag, observed_at=at,
            endpoint_version=PROFILE_SOURCE_OBSERVATION_CONTRACT.endpoint_version,
        ).profile_json
        details = {key: profile[key] for key in (
            "currentLeagueGroupTag", "previousLeagueGroupTag", "townHallLevel",
            "legendStatistics", "bestTrophies", "expLevel", "role",
        ) if key in profile}
        clan = profile.get("clan")
        if isinstance(clan, dict):
            details["clan"] = {k: clan[k] for k in ("badgeUrls", "clanLevel") if k in clan}
        for field in ("heroes", "heroEquipment"):
            if field in profile:
                details[field] = _levels(profile[field])
        encoded = json.dumps(details, allow_nan=False, ensure_ascii=False, separators=(",", ":"))
        if "\\u0000" in encoded or len(encoded.encode()) > 4096:
            return None
        return encoded
    except (ValueError, RecursionError):
        return None


def store(connection: Any, handoff: Any) -> None:
    """The profile confirmation already holds the player lock (migration 0040).

    Check the last successful poll, not just the last change to these fields:
    after A, B, B, a delayed A between the two Bs must not replace the last B.
    Skip even a row lock on an identical copy.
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
        ON CONFLICT (player_id) DO UPDATE
        SET observed_at = EXCLUDED.observed_at, response_hash = EXCLUDED.response_hash,
            details = EXCLUDED.details
        WHERE player_profile_extras.observed_at <= EXCLUDED.observed_at
        """,
        {"player": handoff.player_id, "tag": handoff.normalized_tag,
         "at": handoff.response_completed_at, "hash": handoff.response_hash,
         "details": handoff.profile_extras},
    )
