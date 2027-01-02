from __future__ import annotations

import json
import re
from collections.abc import Container
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .answer_body import read_json
from .domain import (
    DomainRuleError,
    validate_profile_season_anchor,
    validate_season_anchor,
)
from .source_observation_contract import PROFILE_SOURCE_OBSERVATION_CONTRACT

SCHEMA_VERSION = PROFILE_SOURCE_OBSERVATION_CONTRACT.schema_version
PARSER_VERSION = PROFILE_SOURCE_OBSERVATION_CONTRACT.default_parser_version
PROFILE_PARSER_VERSION = "supercell-profile-parser-v3"
# The same reader, for re-reading profiles v3 judged before the Legend tiers'
# rename was read (``source_observation_contract``).
RENAMED_TIER_PARSER_VERSION = "supercell-profile-parser-v4"
PROFILE_PARSER_VERSIONS = (PROFILE_PARSER_VERSION, RENAMED_TIER_PARSER_VERSION)
SUPPORTED_PARSER_VERSIONS = (
    PROFILE_SOURCE_OBSERVATION_CONTRACT.supported_parser_versions
)
LEGEND_I_TIER_ID = 105000036
LEGEND_I_TIER_NAME = "Legend I"
# The original spellings still prove archived readings. The daily list can
# add names, not decide what a new number means. Unranked (105000000)
# stays uncertain even though the list includes it.
RECOGNIZED_NON_LEGEND_TIERS_V1 = {
    105000001: "Skeleton League 1", 105000002: "Skeleton League 2", 105000003: "Skeleton League 3",
    105000004: "Barbarian League 4", 105000005: "Barbarian League 5", 105000006: "Barbarian League 6",
    105000007: "Archer League 7", 105000008: "Archer League 8", 105000009: "Archer League 9",
    105000010: "Wizard League 10", 105000011: "Wizard League 11", 105000012: "Wizard League 12",
    105000013: "Valkyrie League 13", 105000014: "Valkyrie League 14", 105000015: "Valkyrie League 15",
    105000016: "Witch League 16", 105000017: "Witch League 17", 105000018: "Witch League 18",
    105000019: "Golem League 19", 105000020: "Golem League 20", 105000021: "Golem League 21",
    105000022: "P.E.K.K.A League 22", 105000023: "P.E.K.K.A League 23", 105000024: "P.E.K.K.A League 24",
    105000025: "Titan League 25", 105000026: "Titan League 26", 105000027: "Titan League 27",
    105000028: "Dragon League 28", 105000029: "Dragon League 29", 105000030: "Dragon League 30",
    105000031: "Electro League 31", 105000032: "Electro League 32", 105000033: "Electro League 33",
    105000034: "Legend III", 105000035: "Legend II",
}
# The game renamed its three Legend tiers on 16 November 2026, between 12:21
# and 12:31 UTC: the same IDs, named as below. Each ID takes its old name or
# this one, so older saved responses read as before; the tiers below Legend
# III kept their names.
RENAMED_LEGEND_TIERS = {
    105000034: "Legend League III", 105000035: "Legend League II",
    LEGEND_I_TIER_ID: "Legend League I",
}
_PLAYER_TAG_RE = re.compile(r"^#[0289PYLQGRJCUV]+$")


class ProfileParseError(ValueError):
    def __init__(self, category: str, message: str) -> None:
        super().__init__(f"{category}: {message}")
        self.category = category


class PlayerProfileV1(BaseModel):
    model_config = ConfigDict(
        alias_generator=None,
        extra="ignore",
        populate_by_name=True,
    )

    tag: str
    name: str
    trophies: int = Field(ge=0)
    league_tier: Any = Field(default=None, alias="leagueTier")
    current_league_season_id: Any = Field(default=None, alias="currentLeagueSeasonId")
    previous_league_season_id: Any = Field(default=None, alias="previousLeagueSeasonId")
    exp_level: int | None = Field(default=None, alias="expLevel")
    best_trophies: int | None = Field(default=None, alias="bestTrophies")


class LowerLeagueProfileV1(PlayerProfileV1):
    """A profile naming a recognized tier below Legend I whose only fault is a
    negative trophy count, as one Legend II profile reported -179. The raw
    count is kept; it is never a Legend I score."""

    trophies: int


@dataclass(frozen=True, slots=True)
class ParsedProfile:
    normalized_tag: str
    name: str
    trophies: int
    league_tier_id: int
    league_tier_name: str
    eligibility_state: str
    eligibility_reason: str
    source_contract_state: str
    current_league_season_id: str | None
    previous_league_season_id: str | None
    season_anchor_state: str
    season_anchor_current_id: str | None
    season_anchor_previous_id: str | None
    observed_at: datetime
    endpoint_version: str
    schema_version: str
    parser_version: str
    profile_json: dict[str, Any]


def normalize_player_tag(value: str) -> str:
    normalized = value.strip().upper()
    if not _PLAYER_TAG_RE.fullmatch(normalized):
        raise ProfileParseError(
            "invalid_player_tag", "profile tag is not a valid normalized player tag"
        )
    return normalized


def parse_profile(
    body: bytes,
    *,
    expected_tag: str,
    observed_at: datetime,
    endpoint_version: str,
    parser_version: str = PARSER_VERSION,
    tier_names: Container[tuple[int, str]] = (),
) -> ParsedProfile:
    if parser_version not in SUPPORTED_PARSER_VERSIONS:
        raise ProfileParseError(
            "unsupported_parser_version", "profile parser version is not installed"
        )
    try:
        payload = read_json(body)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ProfileParseError(
            "malformed_json", "profile body is not valid JSON"
        ) from error
    if not isinstance(payload, dict):
        raise ProfileParseError(
            "unsupported_profile_schema", "profile JSON must be an object"
        )
    try:
        profile = PlayerProfileV1.model_validate(payload)
    except ValidationError as error:
        if not _negative_lower_league_trophies(payload, error, tier_names):
            raise ProfileParseError(
                "unsupported_profile_schema", "profile does not match profile-schema-v1"
            ) from error
        profile = LowerLeagueProfileV1.model_validate(payload)

    expected_normalized = normalize_player_tag(expected_tag)
    try:
        source_normalized = normalize_player_tag(profile.tag)
    except ProfileParseError as error:
        raise ProfileParseError(
            "source_identity_mismatch", "profile tag is invalid"
        ) from error
    if source_normalized != expected_normalized:
        raise ProfileParseError(
            "source_identity_mismatch",
            f"profile tag {source_normalized} does not match expected observation tag {expected_normalized}",
        )
    if observed_at.tzinfo is None or observed_at.utcoffset() is None:
        raise ProfileParseError(
            "invalid_observation_time", "observation time must include a UTC offset"
        )
    observed_utc = observed_at.astimezone(UTC)
    (
        league_tier_id,
        league_tier_name,
        eligibility,
        eligibility_reason,
        tier_contract_state,
    ) = _classify_league_tier(profile.league_tier, tier_names)
    current_season = _source_season_id(profile.current_league_season_id)
    previous_season = _source_season_id(profile.previous_league_season_id)
    season_anchor_state = "valid"
    season_anchor = None
    try:
        if current_season is None:
            raise DomainRuleError(
                "invalid_season_anchor",
                "profile current season is missing or malformed",
            )
        if parser_version in PROFILE_PARSER_VERSIONS:
            season_anchor = validate_profile_season_anchor(
                current_season, observed_at=observed_utc
            )
        else:
            if previous_season is None:
                raise DomainRuleError(
                    "invalid_season_anchor",
                    "profile season values are missing or malformed",
                )
            season_anchor = validate_season_anchor(current_season, previous_season)
    except DomainRuleError:
        season_anchor_state = "conflict"
    source_contract_state = (
        "accepted"
        if tier_contract_state == "accepted" and season_anchor_state == "valid"
        else "conflict"
    )
    return ParsedProfile(
        normalized_tag=source_normalized,
        name=profile.name,
        trophies=profile.trophies,
        league_tier_id=league_tier_id,
        league_tier_name=league_tier_name,
        eligibility_state=eligibility,
        eligibility_reason=eligibility_reason,
        source_contract_state=source_contract_state,
        current_league_season_id=current_season,
        previous_league_season_id=previous_season,
        season_anchor_state=season_anchor_state,
        season_anchor_current_id=(season_anchor.current_id if season_anchor else None),
        season_anchor_previous_id=(
            season_anchor.previous_id if season_anchor else None
        ),
        observed_at=observed_utc,
        endpoint_version=endpoint_version,
        schema_version=SCHEMA_VERSION,
        parser_version=parser_version,
        profile_json=payload,
    )


def _negative_lower_league_trophies(
    payload: dict[str, Any], error: ValidationError, tier_names: Container[tuple[int, str]]
) -> bool:
    """Whether a negative trophy count, on a recognized tier below Legend I,
    is the profile's only fault."""
    return all(
        detail["type"] == "greater_than_equal" and detail["loc"] == ("trophies",)
        for detail in error.errors()
    ) and _classify_league_tier(payload.get("leagueTier"), tier_names)[3] == "confirmed_non_legend_i"


def ranked_tier(tier_id: int) -> bool:
    return tier_id == LEGEND_I_TIER_ID or tier_id in RECOGNIZED_NON_LEGEND_TIERS_V1


def built_in_name(tier_id: int, name: str) -> bool:
    original = (LEGEND_I_TIER_NAME if tier_id == LEGEND_I_TIER_ID
                else RECOGNIZED_NON_LEGEND_TIERS_V1.get(tier_id))
    return name in (original, RENAMED_LEGEND_TIERS.get(tier_id))


def _classify_league_tier(
    value: Any, tier_names: Container[tuple[int, str]]
) -> tuple[int, str, str, str, str]:
    if value is None:
        return 0, "", "uncertain", "missing_league_tier", "conflict"
    if not isinstance(value, dict):
        return 0, "", "uncertain", "malformed_league_tier", "conflict"
    tier_id = value.get("id")
    tier_name = value.get("name")
    if isinstance(tier_id, bool) or not isinstance(tier_id, int):
        return 0, "", "uncertain", "malformed_league_tier", "conflict"
    if not isinstance(tier_name, str) or not tier_name:
        return tier_id, "", "uncertain", "malformed_league_tier", "conflict"
    if not ranked_tier(tier_id):
        return tier_id, tier_name, "uncertain", "unknown_tier_id", "conflict"
    if not built_in_name(tier_id, tier_name) and (tier_id, tier_name) not in tier_names:
        return tier_id, tier_name, "uncertain", "known_tier_name_conflict", "conflict"
    if tier_id == LEGEND_I_TIER_ID:
        return tier_id, tier_name, "eligible", "confirmed_legend_i", "accepted"
    return tier_id, tier_name, "ineligible", "confirmed_non_legend_i", "accepted"


def _source_string(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _source_season_id(value: Any) -> str | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return str(value)
    return _source_string(value)
