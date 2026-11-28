from __future__ import annotations

import pytest

from clashlens.source_observation_contract import (
    get_source_observation_contract,
    validate_source_observation_contract,
)

LEGACY = {"supercell-source-parser-v1", "supercell-source-parser-v2"}


@pytest.mark.parametrize("endpoint, source, default, supported", [
    ("profile", "profile", "supercell-profile-parser-v3",
     LEGACY | {"supercell-profile-parser-v3", "supercell-profile-parser-v4"}),
    ("battle_log", "battle-log", "supercell-battle-parser-v3",
     LEGACY | {"supercell-battle-parser-v3"}),
    ("global_player_rankings", "global-player-rankings", "supercell-source-parser-v2", LEGACY),
    ("league_history", "league-history", "supercell-league-history-parser-v1",
     {"supercell-league-history-parser-v1"}),
])
def test_each_endpoint_accepts_its_installed_parsers(endpoint, source, default, supported):
    version, schema = f"{source}-v1", f"{source}-schema-v1"
    contract = get_source_observation_contract(endpoint)
    assert contract is not None
    assert (contract.endpoint, contract.endpoint_version, contract.schema_version) == (
        endpoint, version, schema,
    )
    assert contract.default_parser_version == default
    assert contract.supported_parser_versions == supported
    for parser in supported:
        assert validate_source_observation_contract(endpoint, version, schema, parser) is None
    if endpoint != "battle_log":
        assert validate_source_observation_contract(
            endpoint, version, schema, "supercell-battle-parser-v3",
        ) == "unsupported_parser_version"


@pytest.mark.parametrize("endpoint, version, schema, parser, category", [
    ("future_endpoint", "future-v1", "future-schema-v1",
     "supercell-source-parser-v1", "unsupported_endpoint"),
    ("profile", "profile-v99", "profile-schema-v99",
     "supercell-source-parser-v99", "unsupported_endpoint_version"),
    ("battle_log", "battle-log-v1", "battle-log-schema-v99",
     "supercell-source-parser-v99", "unsupported_schema_version"),
    ("global_player_rankings", "global-player-rankings-v1", "global-player-rankings-schema-v1",
     "supercell-source-parser-v99", "unsupported_parser_version"),
])
def test_source_observation_contract_rejects_in_validation_order(endpoint, version, schema, parser, category):
    assert validate_source_observation_contract(endpoint, version, schema, parser) == category
