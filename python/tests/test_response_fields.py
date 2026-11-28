from __future__ import annotations

import hashlib
import json

import pytest

from clashlens.response_fields import content_fingerprint


def _digest(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def _profile(**overrides: object) -> bytes:
    payload = {
        "tag": "#2PP",
        "name": "Synthetic Clasher",
        "trophies": 7000,
        "leagueTier": {"id": 105000036, "name": "Legend I"},
        "currentLeagueSeasonId": 1783918800,
        "previousLeagueSeasonId": 1781499600,
        "expLevel": 250,
        "bestTrophies": 7100,
        "clan": {"tag": "#2CLAN", "name": "Synthetic Clan"},
    }
    payload.update(overrides)
    return json.dumps(payload).encode()


def _battle_log(*items: object) -> bytes:
    return json.dumps({"items": list(items)}).encode()


def _legend_entry(**overrides: object) -> dict[str, object]:
    entry = {
        "battleType": "legend",
        "attack": True,
        "battleTime": 1785844800,
        "battleTimestamp": "20260804T120000.000Z",
        "stars": 3,
        "destructionPercentage": 100,
        "opponentPlayerTag": "#8PP",
        "opponentName": "Synthetic Defender",
        "lootedResources": [{"resource": "gold", "amount": 525000}],
    }
    entry.update(overrides)
    return entry


def _fingerprint(endpoint, body, status=200):
    return content_fingerprint(endpoint, body, http_status=status, response_hash=_digest(body))


@pytest.mark.parametrize("before, after, changed", [
    ({"donations": 4, "achievements": [{"name": "a"}]},
     {"donations": 9, "achievements": [{"name": "b"}]}, False),
    ({"trophies": 7000}, {"trophies": 6990}, True),
    ({"role": "member", "legendStatistics": {"legendTrophies": 100}},
     {"role": "leader"}, True),
    ({"role": "member", "legendStatistics": {"legendTrophies": 100}},
     {"legendStatistics": {"legendTrophies": 101}}, True),
    ({}, {"clan": {"tag": "#2CLAN", "name": "Renamed"}}, True),
    ({}, {"clan": {"tag": "#2CLAN", "name": "Synthetic Clan", "members": 42}}, False),
], ids=["donations", "trophies", "role", "legend-statistics", "clan-name", "clan-members"])
def test_profile_changes_that_affect_the_fingerprint(before, after, changed):
    first, second = _profile(**before), _profile(**after)
    assert first != second
    fingerprint = _fingerprint("profile", first)
    assert fingerprint != _digest(first)
    assert (fingerprint != _fingerprint("profile", second)) is changed


def test_current_season_rank_alone_does_not_change_the_fingerprint() -> None:
    def ranked(rank: int, trophies: int = 7000) -> bytes:
        season = {"rank": rank, "trophies": trophies}
        return _profile(
            trophies=trophies,
            legendStatistics={"legendTrophies": 100, "currentSeason": season},
        )

    assert _fingerprint("profile", ranked(812)) == _fingerprint("profile", ranked(790))
    assert _fingerprint("profile", ranked(812)) != _fingerprint("profile", ranked(790, trophies=7032))

    # Profiles without a rank keep the fingerprint stored before this rule.
    unranked = {"legendTrophies": 100, "currentSeason": {"trophies": 7000}}
    body = _profile(legendStatistics=unranked)
    old_projection = json.loads(body) | {
        "clan": {"tag": "#2CLAN", "name": "Synthetic Clan"},
        "role": None,
    }
    old_canonical = json.dumps(old_projection, sort_keys=True, separators=(",", ":"))
    assert _fingerprint("profile", body) == _digest(old_canonical.encode())


@pytest.mark.parametrize("first, second, changed", [
    ((_legend_entry(), {"battleType": "homeVillage", "stars": 1}),
     (_legend_entry(), {"battleType": "friendly", "stars": 3}), False),
    ((_legend_entry(),), (_legend_entry(stars=2),), True),
    ((_legend_entry(),), (_legend_entry(opponentTownHallLevel=19),), False),
], ids=["non-legend", "stars", "opponent-town-hall"])
def test_battle_log_changes_that_affect_the_fingerprint(first, second, changed):
    before = _fingerprint("battle_log", _battle_log(*first))
    after = _fingerprint("battle_log", _battle_log(*second))
    assert (before != after) is changed


@pytest.mark.parametrize("endpoint, status, body", [
    ("profile", 200, b"not-json"),
    ("profile", 429, _profile()),
    ("global_player_rankings", 200, _battle_log(_legend_entry())),
    ("league_history", 200, _battle_log(_legend_entry())),
])
def test_unprojected_bodies_keep_their_raw_digest(endpoint, status, body):
    assert _fingerprint(endpoint, body, status) == _digest(body)


def test_a_row_that_cannot_be_classified_changes_the_fingerprint() -> None:
    """A new malformed or unrecognised row must count as a change, or the
    collector records an unchanged answer and the gap is never processed
    (lab finding F5). A row of another mode in plain text still does not."""
    legend = _legend_entry()
    first = _battle_log(legend)
    with_null = _battle_log(legend, None)
    with_shouting = _battle_log(legend, {"battleType": "LEGEND", "stars": 3})
    with_other = _battle_log(legend, {"battleType": "homeVillage", "stars": 3})

    first_fp = _fingerprint("battle_log", first)
    fingerprints = {
        name: _fingerprint("battle_log", body)
        for name, body in (
            ("null", with_null), ("shouting", with_shouting), ("other", with_other)
        )
    }

    assert fingerprints["null"] != first_fp
    assert fingerprints["shouting"] != first_fp
    assert fingerprints["null"] != fingerprints["shouting"]
    assert fingerprints["other"] == first_fp
