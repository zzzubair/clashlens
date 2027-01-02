from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable, Mapping
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from threading import Lock
from typing import Any, Literal, Protocol

from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from psycopg.errors import QueryCanceled, TransactionTimeout
from psycopg_pool import PoolTimeout
from pydantic import Field

from . import (
    api_accounts,
    api_analytics,
    api_dashboard,
    api_dashboard_incoming,
    api_dashboard_legends,
    api_dashboard_peers,
    api_dashboard_review,
    api_dashboard_setups,
    api_discord_alerts,
    api_groups,
    api_leaderboard,
    api_live_clan,
    api_player_lookup,
    api_players,
    api_season_finals,
    api_status,
    api_verification,
    army_types,
    login_sessions,
    profile_extras,
    provider_membership,
)
from .accounts import normalize_display_name, normalize_group_name, normalize_username
from .api_db import ApiDatabase
from .api_http import (
    ALLOWED_PROVIDERS,
    ApiError,
    StrictBody,
    api_error_response,
    authorize,
    json_safe,
    operation_response,
    raw_request_target,
    request_binding,
    safe_tag,
    safe_uuid,
)
from .api_player_presentation import calendar_payload, season_bounds_payload
from .army_analytics import (
    ArmyAnalyticsSelection,
    ArmyAnalyticsUnavailable,
    ArmyTypesPreparing,
    CurrentSeasonEmpty,
)
from .clashking import get_past_seasons
from .db import CONTRACT_VERSION
from .domain import SEASON_DAY_COUNT, ranked_day_for
from .hmac_proof import InvalidProof, VerifiedProof, verify_proof
from .operating import ApiMetrics, elapsed
from .shared_copy import CopyBusy
from .verification import (
    OfficialVerificationResponse,
    VerificationOutcome,
    VerificationTransportError,
    classify_official_response,
    classify_transport_ambiguity,
)

_MAX_SUPPORTED_BODY_BYTES = 16 * 1024 * 1024
_DEFAULT_MAX_RESPONSE_BYTES = 1024 * 1024
_DEFAULT_FRESHNESS_SECONDS = 900

class OfficialVerifier(Protocol):
    def verify(
        self, normalized_tag: str, player_token: str
    ) -> OfficialVerificationResponse: ...

    def player(
        self, normalized_tag: str, *, timeout_seconds: float
    ) -> OfficialVerificationResponse: ...


class AccountCreateBody(StrictBody):
    username: str = Field(min_length=1, max_length=80)
    display_name: str = Field(min_length=1, max_length=80)


class AccountUpdateBody(AccountCreateBody):
    preferences: dict[str, Any] = Field(default_factory=dict)


class TagBody(StrictBody):
    tag: str = Field(min_length=4, max_length=16)


class GroupBody(StrictBody):
    name: str = Field(min_length=1, max_length=80)
    # A group holds no more players than its comparison can show. Leaving
    # tags out keeps a group's players; the website adds and removes them one
    # at a time.
    tags: list[str] | None = Field(
        default=None, max_length=api_groups.MAX_COMPARED_MEMBERS
    )


class ProviderLinkBody(StrictBody):
    provider_subject: str = Field(min_length=1, max_length=255)


class LoginSessionBody(StrictBody):
    # SHA-256 of the signed login cookie that started the login, which renewed
    # cookies carry, unpadded base64url.
    session: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$")


class LoginSessionCheckBody(LoginSessionBody):
    # When the login signed in, its first cookie's issue time, in Unix
    # milliseconds, so a login made before its sign-in connection was removed
    # is refused on every browser, however recently its cookie was renewed.
    issued_at_ms: int = Field(ge=0, le=253_402_300_799_999)


class ProviderUnlinkBody(ProviderLinkBody):
    # The login to end in the same transaction, when it used this provider.
    session: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{43}$")


class DefaultPlayerBody(StrictBody):
    tag: str = Field(min_length=1, max_length=16)


class AttackAlertBody(StrictBody):
    on: bool
    # Which switch: the player's attack alerts or its Legend day summary, each
    # naming the player, or the account's dark attack alert picture.
    alert: Literal["attack", "day_summary", "dark_picture"] = "attack"
    tag: str | None = Field(default=None, min_length=1, max_length=16)


class RequestBodyTooLarge(ValueError):
    pass


def create_app(
    database: ApiDatabase,
    *,
    keys: Mapping[tuple[str, str], bytes],
    clock: Callable[[], int | float] = time.time,
    now: Callable[[], datetime] | None = None,
    max_body_bytes: int = 64 * 1024,
    max_response_bytes: int = _DEFAULT_MAX_RESPONSE_BYTES,
    verification_client: OfficialVerifier | None = None,
    official_credential_fingerprint: str | None = None,
    verification_cooldown_seconds: int = 5,
    api_metrics: ApiMetrics | None = None,
    dashboard_enabled: bool = False,
) -> FastAPI:
    if not 1 <= max_body_bytes <= _MAX_SUPPORTED_BODY_BYTES:
        raise ValueError("max_body_bytes exceeds the supported maximum")
    if not 1 <= max_response_bytes <= _MAX_SUPPORTED_BODY_BYTES:
        raise ValueError("max_response_bytes exceeds the supported maximum")
    if not 1 <= verification_cooldown_seconds <= 300:
        raise ValueError("verification cooldown is outside the supported range")
    if not keys:
        raise ValueError("at least one private API HMAC key is required")
    caller_counts: dict[str, int] = {}
    for (caller, key_id), key in keys.items():
        if not caller or not key_id:
            raise ValueError("HMAC caller and key ID must not be empty")
        if len(key) != 32:
            raise ValueError("each private API HMAC key must contain exactly 32 bytes")
        caller_counts[caller] = caller_counts.get(caller, 0) + 1
        if caller_counts[caller] > 2:
            raise ValueError("a caller may have only current and previous HMAC keys")

    production_database = database
    army_reader = api_analytics.ArmyAnalyticsReader(database.pool)
    current_time = now or (lambda: datetime.fromtimestamp(int(clock()), tz=UTC))
    operating_metrics = api_metrics or ApiMetrics()
    freshness_lock = Lock()
    live_board = api_leaderboard.LiveBoardCache()
    compared_days = api_groups.KeptDays()
    dashboard_board = api_dashboard.DashboardBoard(live_board)
    dashboard_army_days = api_dashboard.ArmyDays()
    average_days = api_dashboard_legends.SharedRead(
        "dashboard_average_day", api_dashboard_legends.AverageDays().read
    )
    field_days = api_dashboard_legends.SharedRead(
        "dashboard_field_movers", api_dashboard_legends.FieldDays().read
    )
    peer_bands = api_dashboard_peers.PeerBands()
    incoming_armies = api_dashboard_incoming.IncomingArmies()
    setup_days = api_dashboard_legends.SharedRead(
        "dashboard_setups", api_dashboard_setups.SetupDays().read
    )
    known_players = api_players.KnownPlayerNames()
    live_clans = api_live_clan.LiveClans(
        database,
        verification_client,
        official_credential_fingerprint,
        cooldown_seconds=verification_cooldown_seconds,
    )
    freshness_refresh_after = 0.0
    leaderboard_metrics: dict[str, Any] = {}

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        database.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.exception_handler(ApiError)
    async def api_error_handler(_request: Request, error: ApiError) -> JSONResponse:
        return api_error_response(error)

    @app.exception_handler(CopyBusy)
    async def copy_busy_handler(_request: Request, _error: CopyBusy) -> JSONResponse:
        return api_error_response(ApiError(503, "busy"))

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(
        _request: Request, _error: RequestValidationError
    ) -> JSONResponse:
        return JSONResponse(status_code=422, content={"error": "invalid_request"})

    @app.exception_handler(Exception)
    async def safe_error_handler(_request: Request, error: Exception) -> JSONResponse:
        if isinstance(error, ApiError):
            return api_error_response(error)
        return JSONResponse(status_code=503, content={"error": "service_unavailable"})

    @app.middleware("http")
    async def proof_middleware(request: Request, call_next):
        request_started = time.perf_counter()
        request.state.arrived = time.monotonic()

        def observed(
            response: Response,
            response_bytes: int,
            *,
            response_size_limited: bool = False,
        ) -> Response:
            operating_metrics.record(
                request.url.path,
                response.status_code,
                elapsed(request_started),
                response_bytes,
                response_size_limited=response_size_limited,
            )
            return response

        try:
            body = await _read_limited_body(request, max_body_bytes)
        except RequestBodyTooLarge:
            response = JSONResponse(
                status_code=413,
                content={"error": "request_body_too_large"},
            )
            return observed(response, len(response.body))
        if request.url.path not in {"/livez", "/readyz"}:
            try:
                proof = verify_proof(
                    headers=request.scope.get("headers", []),
                    method=request.method,
                    raw_target=raw_request_target(request),
                    body=body,
                    keys=keys,
                    now=int(clock()),
                )
            except InvalidProof:
                response = JSONResponse(
                    status_code=401, content={"error": "invalid_proof"}
                )
                return observed(response, len(response.body))
            request.state.proof = proof
        try:
            response = await call_next(request)
        except Exception:
            operating_metrics.record(
                request.url.path,
                503,
                elapsed(request_started),
                0,
            )
            raise
        chunks: list[bytes] = []
        response_size = 0
        async for chunk in response.body_iterator:
            encoded = chunk.encode("utf-8") if isinstance(chunk, str) else chunk
            response_size += len(encoded)
            if response_size > max_response_bytes:
                limited = JSONResponse(
                    status_code=503,
                    content={"error": "response_too_large"},
                )
                return observed(
                    limited,
                    response_size,
                    response_size_limited=True,
                )
            chunks.append(encoded)
        headers = dict(response.headers)
        headers.pop("content-length", None)
        bounded = Response(
            content=b"".join(chunks),
            status_code=response.status_code,
            headers=headers,
            media_type=response.media_type,
            background=response.background,
        )
        return observed(bounded, response_size)

    @app.get("/livez")
    def live() -> dict[str, bool]:
        return {"live": True}

    @app.get("/readyz")
    def ready() -> JSONResponse:
        try:
            is_ready = database.is_ready(expected_contract_version=CONTRACT_VERSION)
        except Exception:  # noqa: BLE001 - readiness fails closed without disclosure.
            is_ready = False
        return JSONResponse(
            status_code=200 if is_ready else 503,
            content={"ready": is_ready},
        )

    @app.get("/operatorz")
    def operator(request: Request) -> dict[str, Any]:
        nonlocal freshness_refresh_after, leaderboard_metrics
        proof: VerifiedProof = request.state.proof
        if (
            proof.caller != "typescript-website"
            or proof.provider
            or proof.provider_subject
        ):
            raise ApiError(403, "caller_operation_not_authorized")
        pool_health = getattr(database, "pool_health", dict)()
        with freshness_lock:
            if time.monotonic() >= freshness_refresh_after:
                leaderboard_metrics = api_leaderboard.live_freshness_metrics(
                    production_database, now=current_time()
                )
                freshness_refresh_after = time.monotonic() + 30
            relay = getattr(verification_client, "relay_snapshot", None)
            return {
                **operating_metrics.snapshot(pool_health),
                "live_leaderboard": leaderboard_metrics,
                **({} if relay is None else {"player_verification_relay": relay()}),
            }

    @app.get("/v1/status")
    def update_status(request: Request) -> JSONResponse:
        authorize(request, "status.read", production_database)
        return JSONResponse(
            content=api_status.get_update_status(
                production_database, now=current_time()
            )
        )

    @app.get("/v1/players/search")
    def search_players(
        request: Request,
        q: str = Query(min_length=1, max_length=80),
        limit: int = Query(default=50, ge=1, le=50),
    ) -> JSONResponse:
        authorize(request, "player.read", production_database)
        return JSONResponse(
            status_code=200,
            content={
                "query": q,
                "known_only": True,
                "users": api_accounts.search_public_users(
                    production_database, q, limit=limit
                ),
                "results": api_players.search_known_players(production_database,
                    q,
                    now=current_time(),
                    freshness_seconds=_DEFAULT_FRESHNESS_SECONDS,
                    limit=limit,
                    names=known_players,
                ),
            },
        )

    @app.get("/v1/players/{tag}")
    def player(
        tag: str, request: Request, battles: bool = Query(default=True),
        goal_rank: int | None = Query(default=None, ge=1, le=10000),
        dashboard: bool = Query(default=False),
    ) -> JSONResponse:
        authorize(request, "player.read", production_database)
        normalized_tag = safe_tag(tag)
        # Read the clock before waiting for a connection, as freshness is
        # measured from when the request arrived.
        now = current_time()
        with production_database.pool.connection() as connection:
            result = api_players.read_player_page(
                connection,
                normalized_tag,
                now=now,
                freshness_seconds=_DEFAULT_FRESHNESS_SECONDS,
                battles=battles,
                goal_rank=goal_rank,
                dashboard=dashboard,
                **({"battle_details": True} if battles and profile_extras.enabled() else {}),
            )
        if result is None:
            raise ApiError(404, "player_not_found")
        return JSONResponse(status_code=200, content=json_safe(result))

    @app.get("/v1/players/{tag}/clan")
    async def player_live_clan(tag: str, request: Request) -> JSONResponse:
        await asyncio.to_thread(authorize, request, "player.read", production_database)
        normalized_tag = safe_tag(tag)
        clan = await asyncio.to_thread(live_clans.read, normalized_tag)
        content: dict[str, Any] = {"tag": normalized_tag, "live": clan.live}
        if clan.live:
            content["clan"] = (
                None if clan.tag is None else {"name": clan.name, "tag": clan.tag}
            )
        else:
            content["reason"] = clan.reason
        return JSONResponse(content=content, headers={"Cache-Control": "no-store"})

    @app.get("/v1/players/{tag}/today")
    def player_today(
        tag: str, request: Request, wait_for_board: bool = Query(default=False)
    ) -> JSONResponse:
        authorize(request, "player.read", production_database)
        if not dashboard_enabled:
            raise ApiError(404, "dashboard_disabled")
        result = api_dashboard.get_player_today(
            production_database,
            dashboard_board,
            safe_tag(tag),
            now=current_time(),
            board_wait=api_dashboard.BOARD_WAIT_SECONDS if wait_for_board else 0,
        )
        if result is None:
            raise ApiError(404, "player_not_found")
        return JSONResponse(content=json_safe(result))

    @app.get("/v1/players/{tag}/bases")
    def player_bases(
        tag: str, request: Request, day: int = Query(ge=1, le=SEASON_DAY_COUNT)
    ) -> JSONResponse:
        authorize(request, "player.read", production_database)
        if not dashboard_enabled:
            raise ApiError(404, "dashboard_disabled")
        try:
            result = api_dashboard.get_player_bases(
                production_database, dashboard_board, safe_tag(tag),
                day_number=day, now=current_time(),
            )
        except ValueError:
            raise ApiError(422, "invalid_request") from None
        except api_dashboard.PastDayBusy:
            raise ApiError(503, "busy") from None
        if result is None:
            raise ApiError(404, "player_not_found")
        return JSONResponse(content=json_safe(result))

    @app.get("/v1/players/{tag}/armies")
    def player_armies(
        tag: str,
        request: Request,
        lens: Literal["offense", "defense"] = Query(),
        days: int | Literal["season"] = Query(),
    ) -> JSONResponse:
        authorize(request, "player.read", production_database)
        if not dashboard_enabled:
            raise ApiError(404, "dashboard_disabled")
        allowed = (
            days in api_dashboard.OFFENSE_ARMY_DAYS if lens == "offense"
            else days != "season" and 1 <= days <= SEASON_DAY_COUNT
        )
        if not allowed:
            raise ApiError(422, "invalid_request")
        result = api_dashboard.get_player_armies(
            production_database, dashboard_army_days, safe_tag(tag),
            lens=lens, days=days, now=current_time(),
        )
        if result is None:
            raise ApiError(404, "player_not_found")
        return JSONResponse(content=json_safe(result))

    @app.get("/v1/players/{tag}/armies/seasons")
    def player_army_seasons(tag: str, request: Request) -> JSONResponse:
        authorize(request, "player.read", production_database)
        if not dashboard_enabled:
            raise ApiError(404, "dashboard_disabled")
        result = api_dashboard.get_player_army_seasons(
            production_database, safe_tag(tag), now=current_time()
        )
        if result is None:
            raise ApiError(404, "player_not_found")
        return JSONResponse(content=json_safe(result))

    @app.get("/v1/dashboard/average-day")
    def dashboard_average_day(request: Request) -> JSONResponse:
        authorize(request, "player.read", production_database)
        if not dashboard_enabled:
            raise ApiError(404, "dashboard_disabled")
        return JSONResponse(content=json_safe(
            api_dashboard_legends.average_day_payload(
                average_days, production_database, current_time()
            )
        ))

    @app.get("/v1/dashboard/field-movers")
    def dashboard_field_movers(
        request: Request, days: int = Query()
    ) -> JSONResponse:
        authorize(request, "player.read", production_database)
        if not dashboard_enabled:
            raise ApiError(404, "dashboard_disabled")
        if days not in api_dashboard_legends.MOVER_DAYS:
            raise ApiError(422, "invalid_request")
        return JSONResponse(content=json_safe(
            api_dashboard_legends.field_movers_payload(
                field_days, production_database, days, current_time()
            )
        ))

    @app.get("/v1/players/{tag}/attacks/review")
    def player_attack_review(
        tag: str,
        request: Request,
        days: int = Query(),
        army: int | None = Query(default=None),
    ) -> JSONResponse:
        authorize(request, "player.read", production_database)
        if not dashboard_enabled:
            raise ApiError(404, "dashboard_disabled")
        if days not in api_dashboard_review.REVIEW_DAYS or (
            army is not None
            and army not in army_types.TYPE_NAMES.keys() - api_dashboard_review.UNNAMED_TYPES
        ):
            raise ApiError(422, "invalid_request")
        result = api_dashboard_review.get_review_queue(
            production_database, safe_tag(tag), days=days, army=army, now=current_time()
        )
        if result is None:
            raise ApiError(404, "player_not_found")
        return JSONResponse(content=json_safe(result))

    @app.get("/v1/players/{tag}/peers")
    def player_peers(tag: str, request: Request, days: int = Query()) -> JSONResponse:
        authorize(request, "player.read", production_database)
        if not dashboard_enabled:
            raise ApiError(404, "dashboard_disabled")
        if days not in api_dashboard_peers.PEER_DAYS:
            raise ApiError(422, "invalid_request")
        result = api_dashboard_peers.peers_payload(
            peer_bands, production_database, safe_tag(tag), days=days, now=current_time()
        )
        if result is None:
            raise ApiError(404, "player_not_found")
        return JSONResponse(content=json_safe(result))

    @app.get("/v1/players/{tag}/incoming-armies")
    def player_incoming_armies(
        tag: str,
        request: Request,
        projected_rank: int | None = Query(default=None, ge=1),
    ) -> JSONResponse:
        authorize(request, "player.read", production_database)
        if not dashboard_enabled:
            raise ApiError(404, "dashboard_disabled")
        result = api_dashboard_incoming.incoming_payload(
            incoming_armies,
            live_board,
            production_database,
            safe_tag(tag),
            projected_rank=projected_rank,
            now=current_time(),
        )
        if result is None:
            raise ApiError(404, "player_not_found")
        return JSONResponse(content=json_safe(result))

    @app.get("/v1/dashboard/armies/{part}")
    def dashboard_field_setups(
        part: Literal["pairs", "setups"], request: Request, days: int = Query()
    ) -> JSONResponse:
        authorize(request, "player.read", production_database)
        if not dashboard_enabled:
            raise ApiError(404, "dashboard_disabled")
        if days not in api_dashboard_legends.MOVER_DAYS:
            raise ApiError(422, "invalid_request")
        return JSONResponse(content=json_safe(
            api_dashboard_setups.field_payload(
                setup_days, production_database, part, days, current_time()
            )
        ))

    @app.get("/v1/players/{tag}/armies/setups")
    def player_army_setups(
        tag: str, request: Request, days: int | Literal["season"] = Query()
    ) -> JSONResponse:
        authorize(request, "player.read", production_database)
        if not dashboard_enabled:
            raise ApiError(404, "dashboard_disabled")
        if days not in api_dashboard.OFFENSE_ARMY_DAYS:
            raise ApiError(422, "invalid_request")
        result = api_dashboard_setups.get_player_setups(
            production_database, safe_tag(tag), days=days, now=current_time()
        )
        if result is None:
            raise ApiError(404, "player_not_found")
        return JSONResponse(content=json_safe(result))

    @app.get("/v1/players/{tag}/lookup")
    def player_lookup(tag: str, request: Request) -> JSONResponse:
        authorize(request, "player.read", production_database)
        return JSONResponse(content=api_player_lookup.get_lookup(
            production_database, safe_tag(tag)
        ))

    @app.post("/v1/players/{tag}/lookup")
    async def start_player_lookup(tag: str, request: Request) -> JSONResponse:
        context = await asyncio.to_thread(
            authorize, request, "refresh.submit", production_database
        )
        if await request.body():
            raise ApiError(422, "invalid_request")
        normalized_tag = safe_tag(tag)
        result = await asyncio.to_thread(
            api_player_lookup.submit_lookup,
            production_database,
            request_binding(request, context, "refresh.submit", {"tag": normalized_tag}),
            normalized_tag=normalized_tag,
        )
        return operation_response(result)

    @app.get("/v1/players/{tag}/seasons")
    def player_seasons(tag: str, request: Request) -> JSONResponse:
        authorize(request, "player.read", production_database)
        normalized_tag = safe_tag(tag)
        return JSONResponse(
            status_code=200,
            content=json_safe(
                {
                    "tag": normalized_tag,
                    "seasons": api_players.list_player_seasons(production_database, normalized_tag),
                }
            ),
        )

    @app.get("/v1/players/{tag}/past-seasons")
    def player_past_seasons(tag: str, request: Request) -> JSONResponse:
        authorize(request, "player.read", production_database)
        result = get_past_seasons(production_database, safe_tag(tag), now=current_time())
        if result is None:
            raise ApiError(404, "player_not_found")
        return JSONResponse(status_code=200, content=json_safe(result))

    @app.get("/v1/players/{tag}/seasons/{season_id}")
    def player_season(tag: str, season_id: str, request: Request) -> JSONResponse:
        authorize(request, "player.read", production_database)
        normalized_tag = safe_tag(tag)
        if not 1 <= len(season_id) <= 128:
            raise ApiError(422, "invalid_request")
        result = api_players.get_player_season_summary(production_database,
            normalized_tag, season_id
        )
        if result is None:
            raise ApiError(404, "season_not_found")
        return JSONResponse(status_code=200, content=json_safe(result))

    @app.get("/v1/players/{tag}/days/{day}")
    def player_day(tag: str, day: str, request: Request) -> JSONResponse:
        authorize(request, "player.read", production_database)
        normalized_tag = safe_tag(tag)
        try:
            legend_day = date.fromisoformat(day) if len(day) == 10 else None
        except ValueError:
            legend_day = None
        if legend_day is None:
            raise ApiError(422, "invalid_request")
        with production_database.pool.connection() as connection:
            result = api_players.read_saved_day_battles(
                connection, normalized_tag, legend_day, battle_details=profile_extras.enabled()
            )
        if result is None:
            raise ApiError(404, "player_not_found")
        return JSONResponse(status_code=200, content=json_safe(result))

    @app.post("/v1/players/{tag}/refresh")
    async def refresh(tag: str, request: Request) -> JSONResponse:
        context = await asyncio.to_thread(
            authorize, request, "refresh.submit", production_database
        )
        if await request.body():
            raise ApiError(422, "invalid_request")
        normalized_tag = safe_tag(tag)
        binding = request_binding(
            request,
            context,
            "refresh.submit",
            {"tag": normalized_tag},
        )
        result = await asyncio.to_thread(
            api_accounts.submit_refresh,
            production_database,
            binding,
            normalized_tag=normalized_tag,
            cooldown_seconds=30,
        )
        return operation_response(result)

    @app.get("/v1/refreshes/{refresh_id}")
    def refresh_status(refresh_id: str, request: Request) -> JSONResponse:
        authorize(request, "refresh.status", production_database)
        safe_uuid(refresh_id)
        result = api_accounts.get_refresh_status(production_database, refresh_id)
        if result is None:
            raise ApiError(404, "refresh_not_found")
        return JSONResponse(status_code=200, content=result)

    @app.get("/v1/leaderboards/live/search")
    def leaderboard_search(
        request: Request,
        q: str = Query(min_length=1, max_length=80),
    ) -> JSONResponse:
        authorize(request, "leaderboards.read", production_database)
        if not q.strip():
            raise ApiError(422, "invalid_request")
        return JSONResponse(
            content=api_leaderboard.search_live_leaderboard(
                production_database, q, now=current_time(), cache=live_board
            )
        )

    @app.get("/v1/leaderboards/finals")
    def season_finals(
        request: Request,
        season: str | None = Query(default=None, pattern=r"^[0-9]{1,11}$"),
        page: int = Query(default=1, ge=1, le=1_000_000),
        page_size: int = Query(default=50, ge=1, le=200),
        q: str | None = Query(default=None, pattern=r"^[^\x00]*[^\x00\s][^\x00]*$", max_length=80),
    ) -> JSONResponse:
        authorize(request, "leaderboards.read", production_database)
        result = api_season_finals.get_season_finals(
            production_database, season_id=season, page=page, page_size=page_size,
            query=q, now=current_time(),
        )
        if result is None:
            raise ApiError(404, "leaderboard_not_found")
        return JSONResponse(status_code=200, content=result)

    @app.get("/v1/leaderboards/{kind}")
    def leaderboard(
        kind: Literal["live", "frozen"],
        request: Request,
        limit: int = Query(default=100, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
        official_season_id: str | None = None,
        season_day_number: int | None = Query(default=None, ge=1, le=SEASON_DAY_COUNT),
        focus_tag: str | None = Query(default=None, max_length=16),
    ) -> JSONResponse:
        authorize(request, "leaderboards.read", production_database)
        if offset % limit or (official_season_id is None) != (
            season_day_number is None
        ):
            raise ApiError(422, "invalid_request")
        if kind == "live":
            if official_season_id is not None:
                raise ApiError(422, "invalid_request")
            result = api_leaderboard.get_live_leaderboard(production_database,
                limit=limit,
                offset=offset,
                now=current_time(),
                focus_tag=None if focus_tag is None else safe_tag(focus_tag),
                cache=live_board,
            )
        else:
            if focus_tag is not None:
                raise ApiError(422, "invalid_request")
            result = api_leaderboard.get_frozen_leaderboard(production_database,
                limit=limit,
                offset=offset,
                official_season_id=official_season_id,
                season_day_number=season_day_number,
                now=current_time(),
            )
        if result is None:
            raise ApiError(404, "leaderboard_not_found")
        return JSONResponse(status_code=200, content=result)

    @app.get("/v1/analytics/armies")
    def army_analytics(
        request: Request,
        season: str = Query(min_length=1, max_length=80),
        lens: str = Query(default="offense", max_length=16),
        start_day: int = Query(default=1, ge=1, le=SEASON_DAY_COUNT),
        end_day: int = Query(default=SEASON_DAY_COUNT, ge=1, le=SEASON_DAY_COUNT),
        population: str = Query(default="top-100", max_length=40),
        category: str = Query(default="troops", max_length=40),
        sort: str = Query(default="usage-rate", max_length=40),
        # Both together: that army type variant's example armies instead.
        type_id: int | None = Query(default=None, ge=1, le=32_767),
        variant_id: int | None = Query(default=None, ge=0, le=32_767),
    ) -> JSONResponse:
        authorize(request, "analytics.read", production_database)
        try:
            selection = ArmyAnalyticsSelection.parse(
                lens=lens,
                season=season,
                start_day=start_day,
                end_day=end_day,
                population=population,
                category=category,
                sort=sort,
            )
        except ValueError as error:
            raise ApiError(422, "invalid_army_analytics_selection") from error
        examples = None
        if type_id is not None or variant_id is not None:
            if type_id not in army_types.VARIANTS or variant_id not in {
                0, *(listed[0] for listed in army_types.VARIANTS[type_id])
            } or selection.category != army_types.CATEGORY:
                raise ApiError(422, "invalid_army_analytics_selection")
            examples = (type_id, variant_id)
        now = current_time()
        try:
            result = api_analytics.get_army_analytics(
                army_reader, selection, now=now, examples=examples
            )
        except CurrentSeasonEmpty as empty:
            content: dict[str, Any] = {"error": "no_completed_legend_days",
                                       "calendar": calendar_payload(now)}
            if empty.previous_season_id:
                content["previous_season_id"] = empty.previous_season_id
            return JSONResponse(status_code=404, content=content)
        except ArmyTypesPreparing as preparing:
            raise ApiError(404, "army_types_preparing") from preparing
        except ArmyAnalyticsUnavailable as unavailable:
            raise ApiError(
                404,
                "army_analytics_unavailable",
                detail="unavailable legend days: "
                + ",".join(str(day) for day in unavailable.affected_days),
                affected_days=unavailable.affected_days,
            ) from unavailable
        except (QueryCanceled, TransactionTimeout, PoolTimeout) as timeout:
            raise ApiError(503, "timeout") from timeout
        if result is None:
            raise ApiError(404, "army_analytics_unavailable")
        result["calendar"] = calendar_payload(now)
        return JSONResponse(status_code=200, content=json_safe(result))

    @app.get("/v1/analytics/armies/seasons")
    def army_seasons(request: Request) -> JSONResponse:
        authorize(request, "analytics.read", production_database)
        seasons = api_analytics.list_army_seasons(production_database)
        return JSONResponse(
            status_code=200,
            content={"seasons": seasons, "season_details": [
                bounds for season in seasons
                if (bounds := season_bounds_payload(season)) is not None
            ]},
        )

    @app.get("/v1/analytics/armies/seasons/{season_id}")
    def army_season_summary(
        season_id: str,
        request: Request,
        lens: str = Query(default="offense", max_length=16),
        category: str = Query(default="troops", max_length=40),
        sort: str = Query(default="usage-rate", max_length=40),
        offset: int = Query(default=0, ge=0, le=1_000_000),
        population: str = Query(default="top-1000", pattern=r"^top-\d{1,5}$"),
    ) -> JSONResponse:
        authorize(request, "analytics.read", production_database)
        # Historical army reads cover the whole season only: no day range
        # is accepted. Unit usage counts every tracked player, so only army
        # types read the population, a Top N of each day's board.
        try:
            selection = ArmyAnalyticsSelection.parse(
                lens=lens,
                season=season_id,
                start_day=1,
                end_day=SEASON_DAY_COUNT,
                population=population,
                category=category,
                sort=sort,
            )
        except ValueError as error:
            raise ApiError(422, "invalid_army_analytics_selection") from error
        result = api_analytics.get_army_season_summary(production_database,
            selection.season, selection.lens, selection.category, selection.sort,
            offset=offset, population=selection.population,
        )
        if result is None:
            raise ApiError(404, "army_analytics_unavailable")
        return JSONResponse(status_code=200, content=json_safe(result))

    @app.get("/v1/users/{username}")
    def public_user(username: str, request: Request) -> JSONResponse:
        authorize(request, "user.read", production_database)
        try:
            normalized_username = normalize_username(username)
        except ValueError as error:
            raise ApiError(404, "user_not_found") from error
        result = api_accounts.get_public_user(
            production_database,
            normalized_username,
            now=current_time(),
            live_board=live_board,
        )
        if result is None:
            raise ApiError(404, "user_not_found")
        return JSONResponse(status_code=200, content=result)

    @app.get("/v1/users/{username}/days")
    def public_user_days(username: str, request: Request) -> JSONResponse:
        authorize(request, "user.read", production_database)
        try:
            normalized_username = normalize_username(username)
        except ValueError as error:
            raise ApiError(404, "user_not_found") from error
        result = api_accounts.get_public_user_days(
            production_database, normalized_username, now=current_time()
        )
        if result is None:
            raise ApiError(404, "user_not_found")
        return JSONResponse(status_code=200, content=result)

    @app.post("/v1/account")
    def create_account(body: AccountCreateBody, request: Request) -> JSONResponse:
        context = authorize(
            request,
            "account.create",
            production_database,
            allow_unresolved_identity=True,
        )
        assert production_database is not None
        if context.account is not None:
            raise ApiError(409, "account_exists")
        try:
            username = normalize_username(body.username)
            display_name = normalize_display_name(body.display_name)
        except ValueError as error:
            raise ApiError(422, "invalid_request") from error
        binding = request_binding(
            request,
            context,
            "account.create",
            {"username": username, "display_name": display_name},
        )
        result = api_accounts.create_account(production_database,
            binding,
            username=username,
            normalized_username=username,
            display_name=display_name,
        )
        return operation_response(result)

    @app.get("/v1/account")
    def get_account(request: Request) -> JSONResponse:
        context = authorize(request, "account.read", production_database)
        assert production_database is not None and context.account is not None
        result = api_accounts.get_account(production_database, context.account.internal_id)
        if result is None:
            raise ApiError(404, "account_not_found")
        return JSONResponse(status_code=200, content=result)

    @app.get("/v1/account/season-finals/{season}")
    def account_season_finals(season: str, request: Request) -> JSONResponse:
        context = authorize(request, "account.read", production_database)
        assert production_database is not None and context.account is not None
        result = api_season_finals.get_account_finals(
            production_database, context.account.internal_id, season, now=current_time()
        )
        if result is None:
            raise ApiError(404, "leaderboard_not_found")
        return JSONResponse(
            status_code=200, content=result, headers={"Cache-Control": "private, no-store"}
        )

    # The website asks before trusting a login cookie and records logouts, so
    # a copied cookie stops working once its login has logged out or its
    # sign-in connection was removed.
    @app.post("/v1/account/session/check")
    def check_login_session(body: LoginSessionCheckBody, request: Request) -> JSONResponse:
        context = authorize(
            request, "session.check", production_database, allow_unresolved_identity=True
        )
        assert production_database is not None
        standing = login_sessions.login_standing(
            production_database,
            body.session,
            context.proof.provider,
            context.proof.provider_subject,
            body.issued_at_ms,
        )
        revoked = standing is not login_sessions.LoginStanding.ACTIVE
        return JSONResponse(status_code=200, content={"revoked": revoked})

    @app.post("/v1/account/session/revoke")
    def revoke_login_session(body: LoginSessionBody, request: Request) -> JSONResponse:
        authorize(
            request, "session.revoke", production_database, allow_unresolved_identity=True
        )
        assert production_database is not None
        login_sessions.revoke_login_session(production_database, body.session)
        return JSONResponse(status_code=200, content={"revoked": True})

    @app.patch("/v1/account")
    def update_account(body: AccountUpdateBody, request: Request) -> JSONResponse:
        context = authorize(request, "account.update", production_database)
        assert production_database is not None and context.account is not None
        try:
            username = normalize_username(body.username)
            display_name = normalize_display_name(body.display_name)
        except ValueError as error:
            raise ApiError(422, "invalid_request") from error
        try:
            # JSON as PostgreSQL stores it: no NaN or Infinity.
            preferences = json.dumps(
                body.preferences, separators=(",", ":"), allow_nan=False
            )
        except ValueError as error:
            raise ApiError(422, "invalid_request") from error
        if len(preferences.encode()) > 4096:
            raise ApiError(422, "invalid_request")
        result = api_accounts.update_account(production_database,
            request_binding(
                request,
                context,
                "account.update",
                {
                    "username": username,
                    "display_name": display_name,
                    "preferences": body.preferences,
                },
            ),
            username=username,
            normalized_username=username,
            display_name=display_name,
            preferences=body.preferences,
        )
        return operation_response(result)

    @app.get("/v1/account/groups")
    def groups(request: Request) -> JSONResponse:
        context = authorize(request, "groups.read", production_database)
        assert production_database is not None and context.account is not None
        now = current_time()
        return JSONResponse(
            status_code=200,
            content={
                "calendar": calendar_payload(now),
                "limits": api_groups.group_limits(),
                "groups": api_groups.list_groups(
                    production_database, context.account.internal_id, now=now
                ),
                "season": ranked_day_for(now).official_season_id,
            },
        )

    @app.post("/v1/account/groups")
    def create_group(body: GroupBody, request: Request) -> JSONResponse:
        context = authorize(request, "groups.write", production_database)
        assert production_database is not None
        name, normalized_name, tags = _group_values(body)
        tags = tags or []
        result = api_groups.create_group(production_database,
            request_binding(
                request,
                context,
                "groups.create",
                {"name": name, "tags": tags},
            ),
            name=name,
            normalized_name=normalized_name,
            normalized_tags=tags,
        )
        return operation_response(result)

    @app.patch("/v1/account/groups/{group_id}")
    def update_group(group_id: str, body: GroupBody, request: Request) -> JSONResponse:
        context = authorize(request, "groups.write", production_database)
        assert production_database is not None
        safe_uuid(group_id)
        name, normalized_name, tags = _group_values(body)
        result = api_groups.update_group(production_database,
            request_binding(
                request,
                context,
                "groups.update",
                {"group_id": group_id, "name": name, "tags": tags},
            ),
            group_id=group_id,
            name=name,
            normalized_name=normalized_name,
            normalized_tags=tags,
        )
        return operation_response(result)

    @app.delete("/v1/account/groups/{group_id}")
    def delete_group(group_id: str, request: Request) -> JSONResponse:
        context = authorize(request, "groups.write", production_database)
        assert production_database is not None
        safe_uuid(group_id)
        result = api_groups.delete_group(production_database,
            request_binding(request, context, "groups.delete", {"group_id": group_id}),
            group_id=group_id,
        )
        return operation_response(result)

    @app.post("/v1/account/groups/{group_id}/players")
    def add_group_player(
        group_id: str, body: TagBody, request: Request
    ) -> JSONResponse:
        context = authorize(request, "groups.write", production_database)
        assert production_database is not None
        safe_uuid(group_id)
        tag = safe_tag(body.tag)
        result = api_groups.add_group_player(production_database,
            request_binding(
                request, context, "groups.add_player", {"group_id": group_id, "tag": tag}
            ),
            group_id=group_id,
            normalized_tag=tag,
            now=current_time(),
        )
        return operation_response(result)

    @app.delete("/v1/account/groups/{group_id}/players/{tag}")
    def remove_group_player(group_id: str, tag: str, request: Request) -> JSONResponse:
        context = authorize(request, "groups.write", production_database)
        assert production_database is not None
        safe_uuid(group_id)
        normalized_tag = safe_tag(tag)
        result = api_groups.remove_group_player(production_database,
            request_binding(
                request,
                context,
                "groups.remove_player",
                {"group_id": group_id, "tag": normalized_tag},
            ),
            group_id=group_id,
            normalized_tag=normalized_tag,
        )
        return operation_response(result)

    @app.get("/v1/account/groups/{group_id}/comparison")
    def group_comparison(
        group_id: str, request: Request, days: int = Query(default=7)
    ) -> JSONResponse:
        context = authorize(request, "groups.read", production_database)
        assert production_database is not None and context.account is not None
        if days not in api_groups.COMPARISON_DAYS:
            raise ApiError(422, "invalid_request")
        try:
            result = api_groups.get_group_comparison(production_database,
                context.account.internal_id,
                safe_uuid(group_id),
                days=days,
                now=current_time(),
                freshness_seconds=_DEFAULT_FRESHNESS_SECONDS,
                kept_days=compared_days,
            )
        except api_groups.GroupTooLarge as error:
            raise ApiError(
                422,
                "group_too_large",
                detail=f"{error.member_count} players; compare at most "
                f"{api_groups.MAX_COMPARED_MEMBERS}",
            ) from error
        if result is None:
            raise ApiError(404, "group_not_found")
        return JSONResponse(status_code=200, content=result)

    @app.get("/v1/account/comparisons")
    def group_comparisons(request: Request, days: int = Query(default=7)) -> JSONResponse:
        context = authorize(request, "groups.read", production_database)
        assert production_database is not None and context.account is not None
        if days not in api_groups.COMPARISON_DAYS:
            raise ApiError(422, "invalid_request")
        return JSONResponse(
            content=api_groups.get_group_comparisons(
                production_database,
                context.account.internal_id,
                days=days,
                now=current_time(),
                freshness_seconds=_DEFAULT_FRESHNESS_SECONDS,
                kept_days=compared_days,
            )
        )

    @app.get("/v1/account/summary")
    def summary(request: Request) -> JSONResponse:
        context = authorize(request, "summary.read", production_database)
        assert production_database is not None and context.account is not None
        result = api_accounts.get_multi_account_summary(production_database,
            context.account.internal_id
        )
        if result is None:
            raise ApiError(404, "account_not_found")
        return JSONResponse(status_code=200, content=result)

    @app.post("/v1/account/default-player")
    def set_default_player(body: DefaultPlayerBody, request: Request) -> JSONResponse:
        context = authorize(request, "account.update", production_database)
        assert production_database is not None and context.account is not None
        normalized_tag = safe_tag(body.tag)
        result = api_accounts.set_default_player(production_database,
            request_binding(request, context, "account.update", {"default_player": normalized_tag}),
            normalized_tag=normalized_tag,
        )
        return operation_response(result)

    @app.delete("/v1/account/players/{tag}")
    def unlink_player(tag: str, request: Request) -> JSONResponse:
        context = authorize(request, "account.update", production_database)
        assert production_database is not None and context.account is not None
        normalized_tag = safe_tag(tag)
        result = api_accounts.unlink_player(production_database,
            request_binding(request, context, "account.update", {"unlink_player": normalized_tag}),
            normalized_tag=normalized_tag,
        )
        return operation_response(result)

    @app.get("/v1/account/discord-alerts")
    def attack_alerts(request: Request) -> JSONResponse:
        context = authorize(request, "account.read", production_database)
        assert production_database is not None and context.account is not None
        return JSONResponse(
            status_code=200,
            content=api_discord_alerts.get_attack_alerts(
                production_database, context.account.internal_id
            ),
        )

    @app.post("/v1/account/discord-alerts")
    def set_attack_alert(body: AttackAlertBody, request: Request) -> JSONResponse:
        context = authorize(request, "account.update", production_database)
        assert production_database is not None and context.account is not None
        if body.alert == "dark_picture":
            return operation_response(api_discord_alerts.set_dark_picture(
                production_database,
                request_binding(request, context, "account.update", {"dark_picture": body.on}),
                on=body.on,
            ))
        normalized_tag = safe_tag(body.tag or "")
        if body.alert == "day_summary":
            return operation_response(api_discord_alerts.set_day_summary(
                production_database,
                request_binding(request, context, "account.update",
                         {"day_summary": normalized_tag, "on": body.on}),
                normalized_tag=normalized_tag,
                on=body.on,
            ))
        result = api_discord_alerts.set_attack_alert(production_database,
            request_binding(request, context, "account.update",
                     {"attack_alert": normalized_tag, "on": body.on}),
            normalized_tag=normalized_tag,
            on=body.on,
        )
        return operation_response(result)

    @app.post("/v1/account/providers/{provider}")
    def link_provider(
        provider: str, body: ProviderLinkBody, request: Request
    ) -> JSONResponse:
        context = authorize(request, "providers.link", production_database)
        assert production_database is not None and context.account is not None
        if provider not in ALLOWED_PROVIDERS:
            raise ApiError(404, "provider_not_found")
        result = provider_membership.link_provider(production_database,
            request_binding(
                request,
                context,
                "providers.link",
                # The fresh subject joins the idempotency binding: a reused
                # request ID with another subject conflicts instead of
                # replaying the first outcome.
                {"provider": provider, "provider_subject": body.provider_subject},
            ),
            account_id=context.account.internal_id,
            provider=provider,
            provider_subject=body.provider_subject,
        )
        return operation_response(result)

    @app.delete("/v1/account/providers/{provider}")
    def unlink_provider(
        provider: str, body: ProviderUnlinkBody, request: Request
    ) -> JSONResponse:
        context = authorize(request, "providers.unlink", production_database)
        assert production_database is not None and context.account is not None
        if provider not in ALLOWED_PROVIDERS:
            raise ApiError(404, "provider_not_found")
        result = provider_membership.unlink_provider(production_database,
            request_binding(
                request,
                context,
                "providers.unlink",
                {
                    "provider": provider,
                    "provider_subject": body.provider_subject,
                    "session": body.session,
                },
            ),
            account_id=context.account.internal_id,
            provider=provider,
            provider_subject=body.provider_subject,
            ended_session=body.session,
        )
        return operation_response(result)

    @app.post("/v1/players/{tag}/verifytoken")
    async def verify_player_token(tag: str, request: Request) -> JSONResponse:
        context = await asyncio.to_thread(
            authorize, request, "player_links.verify", production_database
        )
        assert production_database is not None and context.account is not None
        normalized_tag = safe_tag(tag)
        binding = request_binding(
            request,
            context,
            "player_links.verify",
            {"tag": normalized_tag},
        )
        reservation = await asyncio.to_thread(
            api_verification.reserve_verification,
            production_database,
            binding,
            normalized_tag=normalized_tag,
        )
        if not reservation.fresh:
            assert reservation.result is not None
            return operation_response(reservation.result)
        try:
            token = _strict_verification_token(await request.body(), request.headers)
        except ApiError:
            result = await asyncio.to_thread(
                api_verification.complete_invalid_verification_request,
                production_database,
                binding,
                completed_at=current_time(),
            )
            return operation_response(result)
        if verification_client is None or official_credential_fingerprint is None:
            result = await asyncio.to_thread(
                api_verification.complete_verification,
                production_database,
                binding,
                normalized_tag=normalized_tag,
                outcome=VerificationOutcome.UNAVAILABLE,
                account_id=context.account.internal_id,
                completed_at=current_time(),
            )
            return operation_response(result)
        permit = await asyncio.to_thread(
            api_verification.acquire_official_permit,
            production_database,
            official_credential_fingerprint,
        )
        if not permit.granted:
            result = await asyncio.to_thread(
                api_verification.complete_verification,
                production_database,
                binding,
                normalized_tag=normalized_tag,
                outcome=VerificationOutcome.UNAVAILABLE,
                account_id=context.account.internal_id,
                completed_at=current_time(),
            )
            return operation_response(result)
        try:
            official_response = await asyncio.to_thread(
                verification_client.verify, normalized_tag, token
            )
            classification = classify_official_response(
                official_response.http_status, official_response.body
            )
        except VerificationTransportError:
            classification = classify_transport_ambiguity()
        except Exception:  # noqa: BLE001 - never repeat an ambiguous source call.
            classification = classify_transport_ambiguity()
        try:
            await asyncio.to_thread(
                api_verification.apply_official_key_action,
                production_database,
                official_credential_fingerprint,
                classification.key_action,
                cooldown_seconds=verification_cooldown_seconds,
            )
        except Exception:  # noqa: BLE001 - close the durable reservation safely.
            result = await asyncio.to_thread(
                api_verification.complete_verification,
                production_database,
                binding,
                normalized_tag=normalized_tag,
                outcome=VerificationOutcome.UNAVAILABLE,
                account_id=context.account.internal_id,
                completed_at=current_time(),
            )
            return operation_response(result)
        result = await asyncio.to_thread(
            api_verification.complete_verification,
            production_database,
            binding,
            normalized_tag=normalized_tag,
            outcome=classification.outcome,
            account_id=context.account.internal_id,
            completed_at=current_time(),
        )
        return operation_response(result)

    # A local import: the crew routes reuse this module's request checks.
    from .api_crews_http import register_crew_routes

    register_crew_routes(
        app,
        database=production_database,
        current_time=current_time,
        enabled=dashboard_enabled,
    )
    from .api_day_image import register_day_image_route

    register_day_image_route(
        app,
        database=production_database,
        live_board=live_board,
        current_time=current_time,
        enabled=dashboard_enabled,
    )
    from .api_overlays import register_overlay_routes

    register_overlay_routes(app, database=production_database)
    from .api_view_as import register_view_as_routes

    register_view_as_routes(app, database=production_database, current_time=current_time)
    return app


def _group_values(body: GroupBody) -> tuple[str, str, list[str] | None]:
    try:
        name = normalize_group_name(body.name)
        tags = None if body.tags is None else sorted({safe_tag(tag) for tag in body.tags})
    except ValueError as error:
        raise ApiError(422, "invalid_request") from error
    return name, name.casefold(), tags


def _strict_verification_token(body: bytes, headers: Mapping[str, str]) -> str:
    content_type = headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "application/json":
        raise ApiError(422, "invalid_request")

    def reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate key")
            result[key] = value
        return result

    try:
        decoded = json.loads(body.decode("utf-8"), object_pairs_hook=reject_duplicates)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
        raise ApiError(422, "invalid_request") from error
    if not isinstance(decoded, dict) or set(decoded) != {"token"}:
        raise ApiError(422, "invalid_request")
    token = decoded["token"]
    if (
        not isinstance(token, str)
        or not 1 <= len(token) <= 512
        or not token.isascii()
        or any(
            character.isspace() or not character.isprintable() for character in token
        )
    ):
        raise ApiError(422, "invalid_request")
    return token


async def _read_limited_body(request: Request, limit: int) -> bytes:
    content_lengths = [
        value
        for name, value in request.scope.get("headers", [])
        if name.lower() == b"content-length"
    ]
    if content_lengths:
        try:
            declared_lengths = [int(value) for value in content_lengths]
        except (TypeError, ValueError) as error:
            raise RequestBodyTooLarge from error
        if len(set(declared_lengths)) != 1:
            raise RequestBodyTooLarge
        if declared_lengths[0] < 0 or declared_lengths[0] > limit:
            raise RequestBodyTooLarge
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > limit:
            raise RequestBodyTooLarge
        body.extend(chunk)
    request._body = bytes(body)
    return bytes(body)
