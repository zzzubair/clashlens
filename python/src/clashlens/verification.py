from __future__ import annotations

import http.client
import json
import ssl
import threading
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from functools import partial
from pathlib import Path
from typing import Any, Final
from urllib.parse import quote, urlsplit

from .filesystem import read_small_file
from .http_transport import (
    InvalidCompressedBodyError,
    NoRedirectHandler,
    ResponseTooLargeError,
    decode_gzip_body,
    is_gzip_encoding,
)

OFFICIAL_API_ORIGIN: Final = "https://api.clashofclans.com"


class VerificationOutcome(StrEnum):
    VERIFIED = "verified"
    INVALID_TOKEN = "invalid_token"
    UNAVAILABLE = "verification_unavailable"


class KeyAction(StrEnum):
    NONE = "none"
    COOLDOWN = "cooldown"
    QUARANTINE = "quarantine"


@dataclass(frozen=True, slots=True)
class VerificationClassification:
    outcome: VerificationOutcome
    key_action: KeyAction


@dataclass(frozen=True, slots=True)
class OfficialVerificationResponse:
    http_status: int
    body: bytes


@dataclass(frozen=True, slots=True)
class OfficialVerificationRequest:
    method: str
    url: str
    proxy_url: str
    authorization: str
    body: bytes | None
    timeout_seconds: float
    max_body_bytes: int = 8192


class VerificationTransportError(RuntimeError):
    pass


class OfficialVerificationClient:
    def __init__(
        self,
        *,
        api_key: bytes,
        proxy_url: str,
        api_origin: str = OFFICIAL_API_ORIGIN,
        allow_insecure_test_origin: bool = False,
        timeout_seconds: float = 10.0,
        transport: Callable[[OfficialVerificationRequest], OfficialVerificationResponse]
        | None = None,
    ) -> None:
        parsed_origin = urlsplit(api_origin)
        if (
            parsed_origin.scheme not in {"http", "https"}
            or not parsed_origin.hostname
            or parsed_origin.username is not None
            or parsed_origin.password is not None
            or parsed_origin.path not in {"", "/"}
            or parsed_origin.query
            or parsed_origin.fragment
        ):
            raise ValueError("official API origin must be an absolute origin")
        normalized_origin = api_origin.rstrip("/")
        if normalized_origin != OFFICIAL_API_ORIGIN:
            if not allow_insecure_test_origin:
                raise ValueError("official API origin override requires test opt-in")
            if parsed_origin.hostname not in {"127.0.0.1", "localhost", "::1"}:
                raise ValueError("test official API origin must be loopback")
        if proxy_url:
            parsed_proxy = urlsplit(proxy_url)
            if (
                parsed_proxy.scheme not in {"http", "https"}
                or not parsed_proxy.hostname
                or parsed_proxy.username is not None
                or parsed_proxy.password is not None
            ):
                raise ValueError(
                    "a non-credentialed fixed-egress proxy URL is required"
                )
        elif parsed_origin.hostname not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError("a non-credentialed fixed-egress proxy URL is required")
        if not 0 < timeout_seconds <= 30:
            raise ValueError(
                "official verification timeout is outside the supported range"
            )
        try:
            authorization = "Bearer " + api_key.decode("ascii")
        except UnicodeDecodeError as error:
            raise ValueError("official API key must contain ASCII") from error
        self._proxy_url = proxy_url
        self._api_origin = normalized_origin
        self._authorization = authorization
        self._timeout_seconds = timeout_seconds
        self._transport = transport or partial(
            _urllib_transport, on_tunnel=self._count_tunnel
        )
        self._relay_lock = threading.Lock()
        self._relay = {
            "tunnels_open": 0,
            "requests": 0,
            "timeouts": 0,
            "admission_failures": 0,
            "reachable": None,
        }

    def relay_snapshot(self) -> dict[str, Any]:
        """Each verification opens its own relay tunnel and closes it after."""
        with self._relay_lock:
            return dict(self._relay)

    def _count_tunnel(self, change: int) -> None:
        with self._relay_lock:
            self._relay["tunnels_open"] += change

    def _send(
        self, request: OfficialVerificationRequest
    ) -> OfficialVerificationResponse:
        outcome = "other"
        try:
            response = self._transport(request)
            outcome = "answered"
            return response
        except VerificationTransportError as error:
            outcome = transport_outcome(error.__cause__)
            raise
        finally:
            with self._relay_lock:
                relay = self._relay
                relay["requests"] += 1
                if outcome in ("timeout", "relay_timeout"):
                    relay["timeouts"] += 1
                if outcome in ("relay_failure", "relay_timeout"):
                    relay["admission_failures"] += 1
                    relay["reachable"] = False
                elif outcome == "answered":
                    relay["reachable"] = True

    def verify(
        self, normalized_tag: str, player_token: str
    ) -> OfficialVerificationResponse:
        request = OfficialVerificationRequest(
            method="POST",
            url=(
                f"{self._api_origin}/v1/players/"
                f"{quote(normalized_tag, safe='')}/verifytoken"
            ),
            proxy_url=self._proxy_url,
            authorization=self._authorization,
            body=json.dumps(
                {"token": player_token}, separators=(",", ":"), ensure_ascii=False
            ).encode("utf-8"),
            timeout_seconds=self._timeout_seconds,
        )
        response = self._send(request)
        if response.http_status == 200:
            try:
                decoded = json.loads(response.body)
            except (UnicodeDecodeError, json.JSONDecodeError):
                decoded = None
            # Supercell echoes the tag and private player token. Bind those
            # echoes to this request, then remove them before classification.
            if (
                not isinstance(decoded, dict)
                or set(decoded) != {"tag", "token", "status"}
                or decoded["tag"] != normalized_tag
                or decoded["token"] != player_token
                or decoded["status"] not in ("ok", "invalid")
            ):
                raise VerificationTransportError(
                    "official verification response did not match the request"
                )
            return OfficialVerificationResponse(
                200,
                json.dumps({"status": decoded["status"]}, separators=(",", ":")).encode(),
            )
        return response

    def player(
        self, normalized_tag: str, *, timeout_seconds: float
    ) -> OfficialVerificationResponse:
        """Read one player's profile through the same relay and redirect refusal."""
        return self._send(
            OfficialVerificationRequest(
                method="GET",
                url=f"{self._api_origin}/v1/players/{quote(normalized_tag, safe='')}",
                proxy_url=self._proxy_url,
                authorization=self._authorization,
                body=None,
                timeout_seconds=min(timeout_seconds, self._timeout_seconds),
                max_body_bytes=256 * 1024,
            )
        )


_VALID_BODY: Final = {"status": "ok"}
_INVALID_BODY: Final = {"status": "invalid"}
_AUTH_FAILURE_BODIES: Final = (
    {"reason": "accessDenied", "message": "Invalid authorization"},
    {"reason": "accessDenied.invalidIp", "message": "Invalid IP address"},
)


def classify_official_response(
    http_status: int,
    body: bytes,
) -> VerificationClassification:
    try:
        decoded = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError):
        decoded = None

    if http_status == 200 and decoded == _VALID_BODY:
        return VerificationClassification(VerificationOutcome.VERIFIED, KeyAction.NONE)
    if http_status == 200 and decoded == _INVALID_BODY:
        return VerificationClassification(
            VerificationOutcome.INVALID_TOKEN, KeyAction.NONE
        )
    if http_status in (401, 403) and decoded in _AUTH_FAILURE_BODIES:
        return VerificationClassification(
            VerificationOutcome.UNAVAILABLE, KeyAction.QUARANTINE
        )
    if http_status == 429:
        return VerificationClassification(
            VerificationOutcome.UNAVAILABLE, KeyAction.COOLDOWN
        )
    return VerificationClassification(VerificationOutcome.UNAVAILABLE, KeyAction.NONE)


def classify_transport_ambiguity() -> VerificationClassification:
    return VerificationClassification(VerificationOutcome.UNAVAILABLE, KeyAction.NONE)


def load_official_api_key_file(path: str | Path) -> bytes:
    try:
        raw = read_small_file(path, 4098)
    except OSError as error:
        raise ValueError("official API key file could not be read") from error
    if raw.endswith(b"\r\n"):
        raw = raw[:-2]
    elif raw.endswith(b"\n"):
        raw = raw[:-1]
    try:
        decoded = raw.decode("ascii")
    except UnicodeDecodeError as error:
        raise ValueError("official API key file must contain ASCII") from error
    if (
        not decoded
        or len(decoded) > 4096
        or decoded != decoded.strip()
        or any(character.isspace() for character in decoded)
    ):
        raise ValueError("official API key file contains invalid bytes")
    return raw


def transport_outcome(cause: BaseException | None) -> str:
    # urllib wraps failures to connect, or to open the tunnel, in URLError.
    reason = getattr(cause, "reason", cause)
    wrapped = isinstance(cause, urllib.error.URLError)
    if isinstance(reason, TimeoutError):
        return "relay_timeout" if wrapped else "timeout"
    if wrapped and isinstance(reason, OSError) and not isinstance(reason, ssl.SSLError):
        return "relay_failure"
    return "other"


class _ExplicitProxyHandler(urllib.request.ProxyHandler):
    def proxy_open(self, request, proxy_url, _type):
        # Keep verification on the explicit proxy, regardless of NO_PROXY.
        proxy = urlsplit(proxy_url)
        original_type = request.type
        request.set_proxy(proxy.netloc, proxy.scheme)
        if original_type != proxy.scheme and original_type != "https":
            return self.parent.open(request, timeout=request.timeout)
        return None


def _read_bounded_body(
    stream: Any, content_encoding: str | None, max_body_bytes: int
) -> bytes:
    body = stream.read(max_body_bytes + 1)
    if len(body) > max_body_bytes:
        raise VerificationTransportError(
            "official verification response is too large"
        )
    if is_gzip_encoding(content_encoding):
        try:
            return decode_gzip_body(body, max_body_bytes)
        except ResponseTooLargeError:
            raise VerificationTransportError(
                "official verification response is too large"
            ) from None
        except InvalidCompressedBodyError:
            raise VerificationTransportError(
                "official verification response is invalid"
            ) from None
    return body


def _urllib_transport(
    request: OfficialVerificationRequest,
    on_tunnel: Callable[[int], None] | None = None,
) -> OfficialVerificationResponse:
    proxies = (
        {"http": request.proxy_url, "https": request.proxy_url}
        if request.proxy_url
        else {}
    )
    connected = False

    class Connection(http.client.HTTPSConnection):
        def connect(self) -> None:
            nonlocal connected
            super().connect()
            if on_tunnel is not None and not connected:
                connected = True
                on_tunnel(1)

    class Handler(urllib.request.HTTPSHandler):
        def https_open(self, req: urllib.request.Request) -> Any:
            return self.do_open(Connection, req, context=self._context)

    opener = urllib.request.build_opener(
        _ExplicitProxyHandler(proxies), NoRedirectHandler(), Handler()
    )
    http_request = urllib.request.Request(
        request.url,
        data=request.body,
        headers={
            "Authorization": request.authorization,
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Accept-Encoding": "gzip",
        },
        method=request.method,
    )
    try:
        with opener.open(http_request, timeout=request.timeout_seconds) as response:
            body = _read_bounded_body(
                response,
                response.headers.get("Content-Encoding"),
                request.max_body_bytes,
            )
            return OfficialVerificationResponse(int(response.status), body)
    except urllib.error.HTTPError as error:
        with error:
            body = _read_bounded_body(
                error,
                error.headers.get("Content-Encoding") if error.headers else None,
                request.max_body_bytes,
            )
        return OfficialVerificationResponse(int(error.code), body)
    except (OSError, urllib.error.URLError) as error:
        raise VerificationTransportError(
            "official verification transport is unavailable"
        ) from error
    finally:
        if connected and on_tunnel is not None:
            on_tunnel(-1)
