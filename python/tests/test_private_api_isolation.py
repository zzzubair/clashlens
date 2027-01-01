from __future__ import annotations

from urllib.parse import quote
from uuid import uuid4

import pytest
from api_migration_support import migrated_production_database
from fastapi.testclient import TestClient
from private_api_support import NOW, NOW_SECONDS, TS_CURRENT, json_body, signed_headers

from clashlens.api import create_app
from clashlens.api_db import ApiDatabase
from clashlens.api_player_presentation import calendar_payload


@pytest.fixture(params=[("google", "google"), ("google", "discord")])
def accounts(database_url, request):
    """Two independently authenticated subjects, backed by the real schema/API."""
    with migrated_production_database(
        database_url, include_compact_collector=True
    ) as connection_info:
        database = ApiDatabase(connection_info)
        app = create_app(
            database=database,
            keys={("typescript-website", "current"): TS_CURRENT},
            clock=lambda: NOW_SECONDS,
            now=lambda: NOW,
        )
        try:
            with TestClient(app) as client:
                owners = []
                for index, provider in enumerate(request.param):
                    owner = {
                        "provider": provider,
                        "subject": f"isolation-subject-{index}",
                        "username": f"privateowner{index}",
                        "tag": ("#2PP", "#8PY")[index],
                        "name": f"Secret group {index}",
                    }
                    created = call(
                        client,
                        owner,
                        "POST",
                        "/v1/account",
                        {
                            "username": owner["username"],
                            "display_name": owner["username"],
                        },
                    )
                    assert created.status_code == 201
                    assert (
                        call(client, owner, "GET", "/v1/account").json()["username"]
                        == owner["username"]
                    )
                    owner["request_id"] = str(uuid4())
                    group = call(
                        client,
                        owner,
                        "POST",
                        "/v1/account/groups",
                        {
                            "name": owner["name"],
                            "tags": [owner["tag"]],
                        },
                        request_id=owner["request_id"],
                    )
                    assert group.status_code == 201
                    owner["group"] = group.json()
                    owners.append(owner)
                yield client, owners
        finally:
            database.close()


def call(client, owner, method, target, value=None, *, request_id=None, headers=None):
    body = b"" if value is None else json_body(value)
    proof = signed_headers(
        target,
        method=method,
        body=body,
        provider=owner["provider"],
        subject=owner["subject"],
        request_id=request_id,
    )
    return client.request(
        method, target, content=body, headers={**proof, **(headers or {})}
    )


def assert_private_state(client, owner):
    listed = call(client, owner, "GET", "/v1/account/groups").json()
    # The Season holding 2027-04-06, which opened at 2027-03-22 05:00 UTC.
    assert listed["season"] == "1805691600"
    groups = listed["groups"]
    assert [
        {key: group[key] for key in ("group_id", "name", "tags")} for group in groups
    ] == [owner["group"]]
    assert [player["tag"] for player in groups[0]["players"]] == owner["group"]["tags"]


def test_direct_reads_ignore_guessed_owner_and_do_not_publish_membership(accounts):
    client, owners = accounts
    for owner, other in (owners, owners[::-1]):
        assert_private_state(client, owner)
        query = f"?account_id=1&username={other['username']}&group_id={other['group']['group_id']}"
        for target in (
            "/v1/account",
            "/v1/account/groups",
            "/v1/account/summary",
        ):
            expected = call(client, owner, "GET", target)
            forged = call(
                client,
                owner,
                "GET",
                target + query,
                headers={
                    "X-Account-Id": "1",
                    "X-User-Id": other["username"],
                },
            )
            assert expected.status_code == forged.status_code == 200
            assert forged.json() == expected.json()
        public = call(client, owner, "GET", f"/v1/users/{other['username']}")
        assert public.json() == {
            "username": other["username"],
            "display_name": other["username"],
            "verified_players": [],
            "calendar": calendar_payload(NOW),
        }
        assert call(client, owner, "GET", "/v1/account/summary").json() == {
            "username": owner["username"],
            "display_name": owner["username"],
            "verified_players": [],
            "default_player": None,
            "next_default_player": None,
        }
        # Searching a public username must not disclose private counts or labels.
        search = call(client, owner, "GET", f"/v1/players/search?q={other['username']}")
        assert search.json()["users"] == [
            {
                "username": other["username"],
                "display_name": other["username"],
                "linked_player_count": 0,
            }
        ]
        for query in (other["tag"], other["name"]):
            search = call(client, owner, "GET", f"/v1/players/search?q={quote(query)}")
            assert search.status_code == 200
            assert search.json()["users"] == []


def test_guessed_group_ids_and_replayed_requests_cannot_read_or_change_other_account(
    accounts,
):
    client, owners = accounts
    for owner, other in (owners, owners[::-1]):
        unknown_id = str(uuid4())
        for method in ("GET", "PATCH", "DELETE"):
            body = (
                {"name": "Stolen", "tags": [owner["tag"]]}
                if method == "PATCH"
                else None
            )
            responses = [
                call(client, owner, method, f"/v1/account/groups/{group_id}", body)
                for group_id in (other["group"]["group_id"], unknown_id)
            ]
            assert (
                responses[0].status_code
                == responses[1].status_code
                == (405 if method == "GET" else 404)
            )
            assert responses[0].json() == responses[1].json()
        for method, suffix, body in (
            ("POST", "/players", {"tag": owner["tag"]}),
            ("DELETE", f"/players/{quote(other['tag'])}", None),
        ):
            responses = [
                call(client, owner, method, f"/v1/account/groups/{group_id}{suffix}", body)
                for group_id in (other["group"]["group_id"], unknown_id)
            ]
            assert responses[0].status_code == responses[1].status_code == 404
            assert responses[0].json() == responses[1].json()
        replay = call(
            client,
            owner,
            "POST",
            "/v1/account/groups",
            {
                "name": other["name"],
                "tags": [other["tag"]],
            },
            request_id=other["request_id"],
        )
        assert replay.status_code == 409
        assert replay.json() == {"error": "request_id_conflict"}
        assert_private_state(client, other)

        # A name is unique only within one account, so conflicts cannot reveal
        # the names that another account has used.
        own_copy = call(
            client,
            owner,
            "POST",
            "/v1/account/groups",
            {
                "name": other["name"],
                "tags": [owner["tag"]],
            },
        )
        assert own_copy.status_code == 201
        own_id = own_copy.json()["group_id"]
        assert (
            call(
                client,
                owner,
                "PATCH",
                f"/v1/account/groups/{own_id}",
                {
                    "name": "Renamed",
                    "tags": [],
                },
            ).status_code
            == 200
        )
        assert (
            call(client, owner, "DELETE", f"/v1/account/groups/{own_id}").status_code
            == 200
        )
        assert_private_state(client, owner)
        assert_private_state(client, other)


def test_group_comparison_reads_only_the_owning_accounts_group(accounts):
    client, owners = accounts
    shared = [f"#2Y{a}{b}" for a in "0289P" for b in "QGR"]
    assert len(shared) == 15
    for owner in owners:
        created = call(
            client,
            owner,
            "POST",
            "/v1/account/groups",
            {"name": f"Watch {owner['username']}", "tags": [*shared, owner["tag"]]},
        )
        assert created.status_code == 201
        owner["watch_id"] = created.json()["group_id"]
    for owner, other in (owners, owners[::-1]):
        own = call(
            client, owner, "GET", f"/v1/account/groups/{owner['watch_id']}/comparison"
        )
        assert own.status_code == 200
        assert own.json()["name"] == f"Watch {owner['username']}"
        assert sorted(player["tag"] for player in own.json()["players"]) == sorted(
            [*shared, owner["tag"]]
        )
        # Another account's group ID reads exactly like an ID nobody has, even
        # with forged account hints or a shared set of public player tags.
        responses = [
            call(
                client,
                owner,
                "GET",
                f"/v1/account/groups/{group_id}/comparison?days=7&account_id=1",
                headers={"X-Account-Id": "1", "X-User-Id": other["username"]},
            )
            for group_id in (
                other["watch_id"],
                other["group"]["group_id"],
                str(uuid4()),
            )
        ]
        assert {response.status_code for response in responses} == {404}
        assert all(
            response.json() == {"error": "group_not_found"} for response in responses
        )
        assert other["username"] not in own.text
        listing = call(client, owner, "GET", "/v1/account/groups?previews=true&account_id=1")
        assert listing.status_code == 200
        assert {group["name"] for group in listing.json()["groups"]} == {
            owner["name"], f"Watch {owner['username']}"
        }
        assert sorted(row["tag"] for row in listing.json()["previews"]["players"]) == sorted(
            [*shared, owner["tag"]]
        )
        assert other["watch_id"] not in listing.text
        theirs = call(
            client, other, "GET", f"/v1/account/groups/{other['watch_id']}/comparison"
        )
        assert theirs.json()["name"] == f"Watch {other['username']}"


def test_group_mutations_cannot_name_another_account(accounts):
    client, owners = accounts
    for owner, other in (owners, owners[::-1]):
        injected = call(
            client,
            owner,
            "POST",
            "/v1/account/groups",
            {"name": "Injected", "tags": [other["tag"]], "account_id": 1},
        )
        assert injected.status_code == 422
        assert_private_state(client, owner)
        assert_private_state(client, other)


def test_private_endpoints_require_signed_identity(accounts):
    client, owners = accounts
    for owner, other in (owners, owners[::-1]):
        group_path = f"/v1/account/groups/{other['group']['group_id']}"
        endpoints = [
            ("GET", "/v1/account", None),
            ("GET", "/v1/account/summary", None),
            ("GET", "/v1/account/groups", None),
            ("POST", "/v1/account/groups", {"name": "Intruder", "tags": []}),
            ("PATCH", group_path, {"name": "Intruder", "tags": []}),
            ("DELETE", group_path, None),
            ("POST", f"{group_path}/players", {"tag": other["tag"]}),
            ("DELETE", f"{group_path}/players/{quote(other['tag'])}", None),
            ("GET", f"{group_path}/comparison", None),
            ("POST", "/v1/account/default-player", {"tag": other["tag"]}),
            ("DELETE", f"/v1/account/players/{quote(other['tag'])}", None),
            ("GET", "/v1/account/discord-alerts", None),
            ("POST", "/v1/account/discord-alerts", {"tag": other["tag"], "on": True}),
            ("GET", "/v1/account/obs-overlay", None),
            ("POST", "/v1/account/obs-overlay", {"tag": other["tag"], "settings": {}}),
            ("POST", "/v1/account/obs-overlay/link", {"replaces": "a" * 22}),
        ]
        for method, target, value in endpoints:
            body = b"" if value is None else json_body(value)
            unsigned = client.request(method, target, content=body)
            assert unsigned.status_code == 401
            anonymous = client.request(
                method,
                target,
                content=body,
                headers=signed_headers(target, method=method, body=body),
            )
            assert anonymous.status_code == 403
            proof = signed_headers(
                target,
                method=method,
                body=body,
                provider=owner["provider"],
                subject=owner["subject"],
            )
            other_proof = signed_headers(
                target,
                method=method,
                body=body,
                provider=other["provider"],
                subject=other["subject"],
            )
            proof["X-ClashLens-Provider-Subject"] = other_proof[
                "X-ClashLens-Provider-Subject"
            ]
            assert (
                client.request(method, target, content=body, headers=proof).status_code
                == 401
            )
        assert_private_state(client, other)


def test_default_player_is_only_ever_the_accounts_own_verified_player(accounts):
    client, owners = accounts
    owner, other = owners
    # Neither account has verified a player, so no tag can become the default.
    for tag in (owner["tag"], other["tag"]):
        refused = call(client, owner, "POST", "/v1/account/default-player", {"tag": tag})
        assert refused.status_code == 404
        assert refused.json() == {"error": "player_not_verified"}
    malformed = call(client, owner, "POST", "/v1/account/default-player", {"tag": "#AB!"})
    assert malformed.status_code == 422
    for account in owners:
        summary = call(client, account, "GET", "/v1/account/summary").json()
        assert summary["default_player"] is None


def test_attack_alerts_are_only_ever_for_the_accounts_own_verified_players(accounts):
    client, owners = accounts
    owner, other = owners
    for tag in (owner["tag"], other["tag"]):
        refused = call(
            client, owner, "POST", "/v1/account/discord-alerts", {"tag": tag, "on": True}
        )
        assert refused.status_code == 404
        assert refused.json() == {"error": "player_not_verified"}
    turned_on = call(
        client, owner, "POST", "/v1/account/discord-alerts",
        {"alert": "dark_picture", "on": True},
    )
    assert turned_on.status_code == 200
    no_tag = call(client, owner, "POST", "/v1/account/discord-alerts", {"on": True})
    assert no_tag.status_code == 422
    for account, dark_picture in zip(owners, (True, False), strict=True):
        alerts = call(client, account, "GET", "/v1/account/discord-alerts").json()
        assert alerts["players"] == [] and alerts["undelivered"] is None
        assert alerts["dark_picture"] is dark_picture


def test_an_overlay_only_ever_shows_the_accounts_own_verified_player(accounts):
    client, owners = accounts
    owner, other = owners
    theirs = call(client, other, "GET", "/v1/account/obs-overlay").json()
    for tag in (owner["tag"], other["tag"]):
        refused = call(
            client, owner, "POST", "/v1/account/obs-overlay", {"tag": tag, "settings": {}}
        )
        assert refused.status_code == 404
        assert refused.json() == {"error": "player_not_verified"}
    # Another account's link cannot be replaced, and reading it by its
    # private link gives only what the overlay shows.
    call(client, owner, "POST", "/v1/account/obs-overlay/link", {"replaces": theirs["link"]})
    target = f"/v1/overlays/{theirs['link']}"
    shown = client.get(target, headers=signed_headers(target))
    assert shown.json() == {
        "kind": "obs-overlay-link", "settings": theirs["settings"], "version": 1, "tag": None,
        "settings_contract": theirs["settings_contract"],
    }
    unknown = f"/v1/overlays/{'b' * 22}"
    assert client.get(unknown, headers=signed_headers(unknown)).status_code == 404
