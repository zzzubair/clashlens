from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

import pytest
from api_security_support import FakeDatabase
from crews_postgres_support import Site
from domain_test_support import as_api_role, domain_database
from fastapi.testclient import TestClient
from private_api_support import NOW, NOW_SECONDS, TS_CURRENT, json_body, signed_headers

from clashlens import api_crew_boards, api_crews
from clashlens.api import create_app
from clashlens.api_db import ApiDatabase

CREW = "00000000-0000-4000-8000-000000000001"
CODE = "A" * 22
ROUTES = [
    ("GET", "/v1/account/crews", None),
    ("POST", "/v1/account/crews", {"name": "x", "size": 50, "tags": ["#2PP"]}),
    ("GET", f"/v1/account/crews/{CREW}", None),
    ("GET", f"/v1/crews/{CREW}", None),
    ("GET", f"/v1/crews/{CREW}/boards?period=week", None),
    ("GET", "/v1/players/%232PP/crews", None),
    ("PATCH", f"/v1/account/crews/{CREW}", {"name": "x"}),
    ("DELETE", f"/v1/account/crews/{CREW}", None),
    ("POST", f"/v1/account/crews/{CREW}/players", {"tags": ["#2PP"]}),
    ("DELETE", f"/v1/account/crews/{CREW}/players/%232PP", None),
    ("PATCH", f"/v1/account/crews/{CREW}/members/akira", {"role": "admin"}),
    ("POST", f"/v1/account/crews/{CREW}/owner", {"username": "akira"}),
    ("DELETE", f"/v1/account/crews/{CREW}/members/me", None),
    ("POST", f"/v1/account/crews/{CREW}/invites", {}),
    ("DELETE", f"/v1/account/crews/{CREW}/invites/{CREW}", None),
    ("GET", f"/v1/account/crew-invites/{CODE}", None),
    ("GET", f"/v1/crew-invites/{CODE}", None),
    ("POST", f"/v1/account/crew-invites/{CODE}/accept", {"tags": ["#2PP"]}),
]


def call(client, username, method, target, value=None):
    """A request as ``username``, or signed out for None."""
    body = b"" if value is None else json_body(value)
    signed_in = {} if username is None else {
        "provider": "google", "subject": f"subject-{username}"
    }
    headers = signed_headers(target, method=method, body=body, **signed_in)
    return client.request(method, target, content=body, headers=headers)


@pytest.mark.parametrize("bad_body", [False, True])
def test_every_crew_route_is_missing_while_crews_are_off(bad_body: bool) -> None:
    app = create_app(
        FakeDatabase(),
        keys={("typescript-website", "current"): TS_CURRENT},
        clock=lambda: NOW_SECONDS,
    )
    with TestClient(app) as client:
        for method, target, value in ROUTES:
            # The switch answers before the request itself is checked.
            sent = {"unexpected": True} if bad_body and value is not None else value
            response = call(client, "akira", method, target, sent)
            assert (response.status_code, response.json()) == (
                404,
                {"error": "crews_disabled"},
            ), (method, target)


@pytest.fixture
def served(database_url: str):
    with domain_database(database_url) as connection_info:
        site = Site(connection_info)
        database = ApiDatabase(as_api_role(connection_info))
        app = create_app(
            database,
            keys={("typescript-website", "current"): TS_CURRENT},
            clock=lambda: NOW_SECONDS,
            now=lambda: NOW,
            dashboard_enabled=True,
        )
        try:
            with TestClient(app) as client:
                yield site, client
        finally:
            site.close()


def test_a_crew_made_and_joined_through_the_api(served) -> None:
    site, client = served
    for name, tags in (("akira", ["#2PP"]), ("bea", ["#8PY", "#9QQ"]), ("cleo", ["#PPP"])):
        site.account(name)
        for tag in tags:
            site.link(name, tag)

    def refused(value: dict[str, object]) -> str:
        response = call(client, "akira", "POST", "/v1/account/crews", value)
        assert response.status_code == 422
        return response.json()["error"]

    assert refused({"name": "Owls", "size": 1, "tags": ["#2PP"]}) == "invalid_crew_size"
    assert refused({"name": "Owls", "size": 101, "tags": ["#2PP"]}) == "invalid_crew_size"
    assert refused({"name": "  ", "tags": ["#2PP"]}) == "invalid_crew_name"
    assert refused({"name": "Owls", "tags": []}) == "invalid_request"

    created = call(client, "akira", "POST", "/v1/account/crews", {"name": " Owls ", "tags": ["#2PP"]})
    assert created.status_code == 201
    crew_id = created.json()["crew_id"]
    assert created.json() == {"crew_id": crew_id, "name": "Owls", "size": 50}
    limits = call(client, "akira", "GET", "/v1/account/crews").json()["limits"]
    contract = json.loads((Path(__file__).parents[2] / "testdata/w6-domain-contract.json").read_text())
    assert limits == contract["crews"]
    for size in (limits["min_size"], limits["max_size"], limits["default_size"]):
        updated = call(client, "akira", "PATCH", f"/v1/account/crews/{crew_id}", {"size": size})
        assert updated.status_code == 200
        assert updated.json()["size"] == size

    invite = call(client, "akira", "POST", f"/v1/account/crews/{crew_id}/invites", {})
    assert invite.status_code == 200
    code = invite.json()["code"]
    assert len(code) == 22 and invite.json()["open_places"] == 49

    preview = call(client, "bea", "GET", f"/v1/account/crew-invites/{code}").json()
    assert (preview["state"], preview["name"], preview["owner_display_name"]) == (
        "ok", "Owls", "Akira",
    )
    assert call(client, "bea", "GET", "/v1/account/crew-invites/short").status_code == 422
    accepted = call(
        client, "bea", "POST", f"/v1/account/crew-invites/{code}/accept", {"tags": ["#8PY", "#9QQ"]}
    )
    assert accepted.json() == {"crew_id": crew_id}

    crew = call(client, "bea", "GET", f"/v1/account/crews/{crew_id}").json()
    assert (crew["kind"], crew["used"], crew["my_role"]) == ("crew", 3, "member")
    assert [(member["username"], member["role"], member["you"]) for member in crew["members"]] == [
        ("akira", "owner", False),
        ("bea", "member", True),
    ]

    boards = call(client, "bea", "GET", f"/v1/crews/{crew_id}/boards").json()
    assert (boards["kind"], boards["period"], sorted(boards["boards"])) == (
        "crew-boards",
        "season",
        ["attackers", "best_defenders", "live", "streaks", "top", "worst_defenders"],
    )
    assert call(
        client, "bea", "GET", f"/v1/crews/{crew_id}/boards?period=month"
    ).json() == {"error": "invalid_request"}

    # A clasher outside the crew reads its member view as missing.
    assert call(client, "cleo", "GET", f"/v1/account/crews/{crew_id}").json() == {
        "error": "crew_not_found"
    }
    assert call(client, "cleo", "GET", f"/v1/account/crews/{uuid4()}").status_code == 404

    promoted = call(
        client, "akira", "PATCH", f"/v1/account/crews/{crew_id}/members/bea", {"role": "admin"}
    )
    assert promoted.json() == {"username": "bea", "display_name": "Bea", "role": "admin"}
    kicked = call(client, "akira", "DELETE", f"/v1/account/crews/{crew_id}/players/%238PY")
    assert kicked.json() == {"removed": True, "tag": "#8PY", "left_crew": False}
    resized = call(client, "bea", "PATCH", f"/v1/account/crews/{crew_id}", {"size": 1})
    assert resized.json() == {"error": "invalid_crew_size"}
    resized = call(client, "bea", "PATCH", f"/v1/account/crews/{crew_id}", {"size": 2})
    assert resized.json()["size"] == 2
    assert call(
        client, "bea", "PATCH", f"/v1/account/crews/{crew_id}", {"name": "A", "size": 3}
    ).json() == {"error": "invalid_request"}
    assert call(client, "bea", "DELETE", f"/v1/account/crews/{crew_id}/members/me").json() == {
        "left": True, "crew_id": crew_id,
    }
    listed = call(client, "akira", "GET", "/v1/account/crews").json()
    assert [(crew["used"], crew["size"]) for crew in listed["crews"]] == [(1, 2)]


def test_anyone_can_view_a_crew_but_not_who_runs_it(served, monkeypatch) -> None:
    site, client = served
    shared, read_boards = [], api_crew_boards.get_crew_boards
    monkeypatch.setattr(
        api_crew_boards, "get_crew_boards",
        lambda *args, **options: shared.append(options["kept"]) or read_boards(*args, **options),
    )
    for name, tags in (("akira", ["#2PP"]), ("bea", ["#8PY", "#9QQ"]), ("cleo", ["#PPP"])):
        site.account(name)
        for tag in tags:
            site.link(name, tag)
    crew_id = call(
        client, "akira", "POST", "/v1/account/crews", {"name": "Owls", "tags": ["#2PP"]}
    ).json()["crew_id"]
    code = call(client, "akira", "POST", f"/v1/account/crews/{crew_id}/invites", {}).json()[
        "code"
    ]
    call(client, "bea", "POST", f"/v1/account/crew-invites/{code}/accept", {"tags": ["#8PY"]})

    for viewer, role in ((None, None), ("cleo", None), ("bea", "member"), ("akira", "owner")):
        response = call(client, viewer, "GET", f"/v1/crews/{crew_id}")
        assert response.status_code == 200, viewer
        crew = response.json()
        assert (crew["kind"], crew["name"], crew["used"], crew["my_role"]) == (
            "crew-view", "Owls", 2, role,
        )
        assert crew["clashers"] == (None if role is None else 2)
        assert sorted(player["tag"] for player in crew["players"]) == ["#2PP", "#8PY"]
        assert set(crew["players"][0]) == {"tag", "name", "trophies", "status", "left_legend_i"}
        # Nothing names a Clash Lens account or an invite link. The crew's
        # random ID can spell "bea" in its hex, as on 14 Oct 2026.
        text = response.text.replace(crew_id, "")
        for secret in ("akira", "Akira", "bea", "Bea", "subject-", code, "invite"):
            assert secret not in text, (viewer, secret)

        boards = call(client, viewer, "GET", f"/v1/crews/{crew_id}/boards?period=today")
        assert boards.status_code == 200, viewer
        assert boards.json()["kind"] == "crew-boards"
        for secret in ("akira", "Akira", "subject-", code):
            assert secret not in boards.text, (viewer, secret)
    assert isinstance(shared[0], api_crew_boards.KeptMembers)
    assert all(kept is shared[0] for kept in shared) and len(shared) == 4

    assert call(client, None, "GET", f"/v1/crews/{uuid4()}").json() == {
        "error": "crew_not_found"
    }
    assert call(client, None, "GET", f"/v1/crews/{uuid4()}/boards").status_code == 404
    # Managing the crew still needs its owner.
    assert call(client, None, "GET", f"/v1/account/crews/{crew_id}").status_code == 403
    assert call(
        client, "cleo", "PATCH", f"/v1/account/crews/{crew_id}", {"name": "Mine"}
    ).json() == {"error": "crew_not_found"}
    assert call(
        client, None, "POST", f"/v1/account/crews/{crew_id}/invites", {}
    ).status_code == 403

    def crews_of(tag: str) -> object:
        return call(client, None, "GET", f"/v1/players/{tag.replace('#', '%23')}/crews").json()

    assert crews_of("#8PY") == {
        "kind": "player-crews", "tag": "#8PY", "crews": [{"crew_id": crew_id, "name": "Owls"}],
    }
    assert crews_of("#9QQ") == {"kind": "player-crews", "tag": "#9QQ", "crews": []}


def test_an_invite_shows_its_crew_before_sign_in(served) -> None:
    site, client = served
    for name, tags in (("akira", ["#2PP"]), ("bea", ["#8PY"])):
        site.account(name)
        for tag in tags:
            site.link(name, tag)
    crew_id = call(
        client, "akira", "POST", "/v1/account/crews", {"name": "Owls", "size": 2, "tags": ["#2PP"]}
    ).json()["crew_id"]
    code = call(client, "akira", "POST", f"/v1/account/crews/{crew_id}/invites", {}).json()[
        "code"
    ]

    preview = call(client, None, "GET", f"/v1/crew-invites/{code}")
    assert preview.status_code == 200
    body = preview.json()
    assert (body["state"], body["crew_id"], body["name"], body["owner_display_name"]) == (
        "ok", crew_id, "Owls", "Akira",
    )
    assert (body["used"], body["size"], body["in_crew"], body["accounts"]) == (1, 2, False, [])
    assert "subject-" not in preview.text
    # Signed in, the same address knows the clasher.
    mine = call(client, "akira", "GET", f"/v1/crew-invites/{code}").json()
    assert mine["in_crew"] is True and mine["crew_count"] == 1

    call(client, "bea", "POST", f"/v1/account/crew-invites/{code}/accept", {"tags": ["#8PY"]})
    assert call(client, None, "GET", f"/v1/crew-invites/{code}").json()["state"] == "full"

    invite_id = call(client, "akira", "GET", f"/v1/account/crews/{crew_id}").json()["invites"][0][
        "invite_id"
    ]
    call(client, "akira", "DELETE", f"/v1/account/crews/{crew_id}/invites/{invite_id}")
    for viewer in (None, "bea"):
        ended = call(client, viewer, "GET", f"/v1/crew-invites/{code}").json()
        assert (ended["state"], ended["crew_id"], ended["name"]) == ("ended", crew_id, "Owls")
        assert "owner_display_name" not in ended and ended["accounts"] == []

    unknown = call(client, None, "GET", f"/v1/crew-invites/{'B' * 22}").json()
    assert unknown == {
        "kind": "crew-invite", "state": "invalid", "in_crew": False, "crew_count": 0, "accounts": []
    }
    assert call(client, None, "GET", "/v1/crew-invites/short").status_code == 422


def test_a_crew_view_reads_the_crew_at_one_moment(served, monkeypatch) -> None:
    site, client = served
    for name, tag in (("akira", "#2PP"), ("bea", "#8PY")):
        site.account(name)
        site.link(name, tag)
    crew_id = call(
        client, "akira", "POST", "/v1/account/crews", {"name": "Owls", "tags": ["#2PP"]}
    ).json()["crew_id"]
    code = call(client, "akira", "POST", f"/v1/account/crews/{crew_id}/invites", {}).json()[
        "code"
    ]
    call(client, "bea", "POST", f"/v1/account/crew-invites/{code}/accept", {"tags": ["#8PY"]})
    players = api_crews._players

    def kicked_mid_read(connection, *rest):
        site.sql(
            "DELETE FROM crew_players WHERE player_id = "
            "(SELECT id FROM players WHERE normalized_tag = '#8PY')"
        )
        return players(connection, *rest)

    monkeypatch.setattr(api_crews, "_players", kicked_mid_read)
    crew = call(client, None, "GET", f"/v1/crews/{crew_id}").json()
    assert (crew["used"], sorted(player["tag"] for player in crew["players"])) == (
        2, ["#2PP", "#8PY"],
    )
    monkeypatch.setattr(api_crews, "_players", players)
    crew = call(client, None, "GET", f"/v1/crews/{crew_id}").json()
    assert (crew["used"], [player["tag"] for player in crew["players"]]) == (1, ["#2PP"])
