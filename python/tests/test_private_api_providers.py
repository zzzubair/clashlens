from __future__ import annotations

import json
import time
from contextlib import closing

import pytest
from api_migration_support import migrated_production_database
from fastapi.testclient import TestClient
from private_api_support import NOW, NOW_SECONDS, TS_CURRENT, signed_request

from clashlens.api import create_app
from clashlens.api_db import ApiDatabase


@pytest.fixture
def database(database_url):
    with migrated_production_database(database_url, include_compact_collector=True) as info:
        with closing(ApiDatabase(info)) as database:
            yield database


@pytest.fixture
def client(database):
    app = create_app(
        database=database,
        keys={("typescript-website", "current"): TS_CURRENT},
        clock=lambda: NOW_SECONDS,
        now=lambda: NOW,
    )
    with TestClient(app) as client:
        yield client


def _create_account(client: TestClient, *, provider: str, subject: str, username: str):
    target = "/v1/account"
    response = signed_request(
        client, "POST", target,
        body=b'{"username": "%s", "display_name": "%s"}'
        % (username.encode(), username.title().encode()),
        provider=provider, subject=subject,
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_discord_identity_creates_and_resolves_an_account(client) -> None:
    created = _create_account(
        client,
        provider="discord",
        subject="discord-subject-1001",
        username="discorduser",
    )
    assert created["providers"] == ["discord"]

    target = "/v1/account"
    resolved = signed_request(
        client, "GET", target, provider="discord",
        subject="discord-subject-1001",
    )
    assert resolved.status_code == 200
    assert resolved.json()["username"] == "discorduser"


def test_link_then_unlink_through_the_private_api_endpoints(client) -> None:
    _create_account(
        client,
        provider="google",
        subject="google-subject-1001",
        username="googleuser",
    )

    link_target = "/v1/account/providers/discord"
    link_body = b'{"provider_subject": "discord-subject-2002"}'
    linked = signed_request(
        client, "POST", link_target, body=link_body, provider="google",
        subject="google-subject-1001",
    )
    assert linked.status_code == 200
    assert linked.json() == {"providers": ["discord", "google"]}

    unlink_target = "/v1/account/providers/discord"
    unlink_body = b'{"provider_subject": "discord-subject-2002"}'
    unlinked = signed_request(
        client, "DELETE", unlink_target, body=unlink_body, provider="google",
        subject="google-subject-1001",
    )
    assert unlinked.status_code == 200
    assert unlinked.json() == {"providers": ["google"]}


def test_reused_request_id_with_another_subject_conflicts(
    client,
) -> None:
    """The fresh provider subject joins the idempotency binding, so a reused
    request ID carrying another subject conflicts instead of replaying."""
    _create_account(
        client,
        provider="google",
        subject="google-subject-idem",
        username="idemuser",
    )

    link_target = "/v1/account/providers/discord"
    link_body = b'{"provider_subject": "discord-subject-idem-a"}'
    linked = signed_request(
        client, "POST", link_target, body=link_body, provider="google",
        subject="google-subject-idem",
        request_id="00000000-0000-4000-8000-0000000abcde",
    )
    assert linked.status_code == 200

    replay_other_subject = signed_request(
        client, "POST", link_target,
        body=b'{"provider_subject": "discord-subject-idem-b"}',
        provider="google", subject="google-subject-idem",
        request_id="00000000-0000-4000-8000-0000000abcde",
    )
    assert replay_other_subject.status_code == 409
    assert replay_other_subject.json() == {"error": "request_id_conflict"}


def test_collision_final_provider_and_unknown_provider_fail_safely(
    client,
) -> None:
    _create_account(
        client,
        provider="google",
        subject="google-subject-a",
        username="usera",
    )
    _create_account(
        client,
        provider="discord",
        subject="discord-subject-b",
        username="userb",
    )

    # usera cannot claim the Discord identity owned by userb.
    link_target = "/v1/account/providers/discord"
    link_body = b'{"provider_subject": "discord-subject-b"}'
    collision = signed_request(
        client, "POST", link_target, body=link_body, provider="google",
        subject="google-subject-a",
    )
    assert collision.status_code == 409
    assert collision.json() == {"error": "provider_identity_conflict"}

    # The final identity cannot be removed.
    unlink_target = "/v1/account/providers/google"
    unlink_body = b'{"provider_subject": "google-subject-a"}'
    final = signed_request(
        client, "DELETE", unlink_target, body=unlink_body, provider="google",
        subject="google-subject-a",
    )
    assert final.status_code == 409
    assert final.json() == {"error": "final_provider"}

    # Only Google and Discord exist.
    unknown_target = "/v1/account/providers/email"
    unknown_body = b'{"provider_subject": "whatever"}'
    unknown = signed_request(
        client, "POST", unknown_target, body=unknown_body, provider="google",
        subject="google-subject-a",
    )
    assert unknown.status_code == 404
    assert unknown.json() == {"error": "provider_not_found"}


SUBJECTS = {"google": "google-subject-1001", "discord": "discord-subject-2002"}


def _session_call(
    client: TestClient,
    action: str,
    session: str,
    *,
    provider: str = "google",
    issued_at_ms: int | None = None,
):
    """Check or log out one login. A check sends the login cookie's issue
    time in milliseconds, a minute ago unless given."""
    target = f"/v1/account/session/{action}"
    fields = {"session": session}
    if action == "check":
        fields["issued_at_ms"] = (
            int(time.time() * 1000) - 60_000 if issued_at_ms is None else issued_at_ms
        )
    body = json.dumps(fields).encode()
    return signed_request(
        client, "POST", target, body=body, provider=provider,
        subject=SUBJECTS.get(provider, ""),
    )


def _change_provider(
    client: TestClient, method: str, provider: str, *, signed_in_with: str, session=None
):
    target = f"/v1/account/providers/{provider}"
    fields = {"provider_subject": SUBJECTS[provider]}
    if session is not None:
        fields["session"] = session
    body = json.dumps(fields).encode()
    return signed_request(
        client, method, target, body=body, provider=signed_in_with,
        subject=SUBJECTS[signed_in_with],
    )


def _removed_at(database: ApiDatabase, provider: str) -> int | None:
    with database.pool.connection() as connection:
        row = connection.execute(
            "SELECT floor(extract(epoch FROM removed_at) * 1000)::bigint"
            " FROM provider_identity_removals WHERE provider = %s",
            (provider,),
        ).fetchone()
    return None if row is None else int(row[0])


def test_logout_ends_only_that_login_and_old_logouts_are_dropped(client, database) -> None:
    ended, other = "a" * 43, "b" * 43
    assert _session_call(client, "check", ended).json() == {"revoked": False}
    for _ in range(2):  # Logging out twice is harmless.
        revoked = _session_call(client, "revoke", ended)
        assert revoked.status_code == 200
        assert revoked.json() == {"revoked": True}
    assert _session_call(client, "check", ended).json() == {"revoked": True}
    assert _session_call(client, "check", other).json() == {"revoked": False}

    # A login without a provider identity, or a malformed one, is refused.
    assert _session_call(client, "check", ended, provider="").status_code == 403
    assert _session_call(client, "revoke", other, provider="").status_code == 403
    assert _session_call(client, "check", "short").status_code == 422

    # A login cookie lasts 30 days, so a logout keeps ending its
    # login for 31 days and is deleted the next time someone logs
    # out after that.
    for age, revoked in (("30 days", True), ("32 days", False)):
        with database.pool.connection() as connection:
            connection.execute(
                "UPDATE login_session_revocations SET revoked_at ="
                " now() - %s::interval WHERE session_hash = %s",
                (age, ended),
            )
        assert _session_call(client, "revoke", other).status_code == 200
        assert _session_call(client, "check", ended).json() == {
            "revoked": revoked
        }
    assert _session_call(client, "check", other).json() == {"revoked": True}


def test_unlinking_the_login_provider_ends_that_login_in_the_same_transaction(
    client, database,
) -> None:
    _create_account(
        client,
        provider="google",
        subject="google-subject-1001",
        username="googleuser",
    )
    session = "c" * 43
    unlink_target = "/v1/account/providers/google"
    unlink_body = (
        b'{"provider_subject": "google-subject-1001", "session": "%s"}'
        % session.encode()
    )

    def unlink():
        return signed_request(
            client, "DELETE", unlink_target, body=unlink_body,
            provider="google", subject="google-subject-1001",
        )

    # A refused unlink changes nothing, so the login stays valid.
    assert unlink().json() == {"error": "final_provider"}
    assert _session_call(client, "check", session).json() == {"revoked": False}
    assert _removed_at(database, "google") is None

    link_target = "/v1/account/providers/discord"
    link_body = b'{"provider_subject": "discord-subject-2002"}'
    linked = signed_request(
        client, "POST", link_target, body=link_body, provider="google",
        subject="google-subject-1001",
    )
    assert linked.status_code == 200

    removed = unlink()
    assert removed.status_code == 200
    assert removed.json() == {"providers": ["discord"]}
    assert _session_call(client, "check", session).json() == {"revoked": True}


@pytest.mark.parametrize("removed", ["google", "discord"])
@pytest.mark.parametrize("signed_in_with", ["removed", "other"])
def test_removing_a_connection_ends_its_logins_on_every_browser(
    client, database, removed: str, signed_in_with: str
) -> None:
    other = "discord" if removed == "google" else "google"
    remover = removed if signed_in_with == "removed" else other
    _create_account(
        client, provider=other, subject=SUBJECTS[other], username="twologins"
    )
    assert (
        _change_provider(client, "POST", removed, signed_in_with=other).status_code
        == 200
    )
    # Two browsers signed in through the connection, and one through
    # the other connection.
    browser_a, browser_b, other_login = "a" * 43, "b" * 43, "o" * 43
    assert _session_call(client, "check", browser_b, provider=removed).json() == {
        "revoked": False
    }

    ended = browser_a if remover == removed else None
    removal = _change_provider(
        client, "DELETE", removed, signed_in_with=remover, session=ended
    )
    assert removal.status_code == 200, removal.text
    for browser in (browser_a, browser_b):
        assert _session_call(client, "check", browser, provider=removed).json() == {
            "revoked": True
        }
    assert _session_call(client, "check", other_login, provider=other).json() == {
        "revoked": False
    }

    # A login made after the removal works, and linking the
    # connection again never revives the older logins.
    removed_at = _removed_at(database, removed)
    assert removed_at is not None
    fresh = {"provider": removed, "issued_at_ms": removed_at + 1}
    assert _session_call(client, "check", "f" * 43, **fresh).json() == {
        "revoked": False
    }
    assert (
        _change_provider(client, "POST", removed, signed_in_with=other).status_code
        == 200
    )
    assert _session_call(client, "check", browser_b, provider=removed).json() == {
        "revoked": True
    }
    assert _session_call(client, "check", "f" * 43, **fresh).json() == {
        "revoked": False
    }
    # Without the issue time, the check refuses to answer.
    target = "/v1/account/session/check"
    body = json.dumps({"session": browser_b}).encode()
    missing = signed_request(
        client, "POST", target, body=body, provider=removed,
        subject=SUBJECTS[removed],
    )
    assert missing.status_code == 422


def test_removals_over_31_days_old_are_deleted_and_end_nothing(client, database) -> None:
    _create_account(
        client, provider="google", subject=SUBJECTS["google"], username="aged"
    )
    link = _change_provider(client, "POST", "discord", signed_in_with="google")
    assert link.status_code == 200
    unlink = _change_provider(client, "DELETE", "discord", signed_in_with="google")
    assert unlink.status_code == 200
    now_ms = int(time.time() * 1000)

    def age_discord_removal(days: int) -> dict[str, object]:
        with database.pool.connection() as connection:
            connection.execute(
                "UPDATE provider_identity_removals"
                " SET removed_at = now() - make_interval(days => %s)"
                " WHERE provider = 'discord'",
                (days,),
            )
        return {"provider": "discord", "issued_at_ms": now_ms - (days + 1) * 86_400_000}

    # A login cookie lasts 30 days, so a 30-day-old removal survives
    # the next removal and still ends logins from before it.
    old_login = age_discord_removal(30)
    link = _change_provider(client, "POST", "discord", signed_in_with="google")
    assert link.status_code == 200
    unlink = _change_provider(client, "DELETE", "google", signed_in_with="discord")
    assert unlink.status_code == 200
    assert _removed_at(database, "discord") is not None
    assert _session_call(client, "check", "d" * 43, **old_login).json() == {
        "revoked": True
    }

    # Once over 31 days old, the next removal deletes it, and it then
    # ends nothing.
    old_login = age_discord_removal(32)
    link = _change_provider(client, "POST", "google", signed_in_with="discord")
    assert link.status_code == 200
    unlink = _change_provider(client, "DELETE", "google", signed_in_with="discord")
    assert unlink.status_code == 200
    assert _removed_at(database, "discord") is None
    assert _removed_at(database, "google") is not None
    assert _session_call(client, "check", "d" * 43, **old_login).json() == {
        "revoked": False
    }


@pytest.mark.parametrize("removed", ["google", "discord"])
def test_a_login_in_the_same_second_as_a_removal_is_judged_by_millisecond(
    client, database, removed: str
) -> None:
    other = "discord" if removed == "google" else "google"
    _create_account(
        client, provider=other, subject=SUBJECTS[other], username="samesecond"
    )
    link = _change_provider(client, "POST", removed, signed_in_with=other)
    assert link.status_code == 200
    unlink = _change_provider(client, "DELETE", removed, signed_in_with=other)
    assert unlink.status_code == 200
    # Pin the removal to 200 milliseconds into a recent second.
    second = int(time.time()) - 10
    with database.pool.connection() as connection:
        connection.execute(
            "UPDATE provider_identity_removals"
            " SET removed_at = to_timestamp(%s) + interval '200 milliseconds'",
            (second,),
        )
    assert _removed_at(database, removed) == second * 1000 + 200

    def check(issued_at_ms: int) -> bool:
        response = _session_call(
            client, "check", "s" * 43, provider=removed, issued_at_ms=issued_at_ms
        )
        assert response.status_code == 200, response.text
        return response.json()["revoked"]

    assert check(second * 1000 + 800) is False
    assert check(second * 1000 + 201) is False
    assert check(second * 1000 + 200) is True
    assert check(second * 1000 + 100) is True
    assert check(second * 1000 - 1) is True
