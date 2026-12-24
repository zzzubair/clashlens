from __future__ import annotations

import asyncio
import hashlib
import json
import math
import time
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from functools import partial
from itertools import batched
from typing import Any
from uuid import uuid4

import psycopg
from psycopg_pool import PoolTimeout

from . import (
    collector_commits,
    collector_intents,
    collector_liveness,
    collector_overlays,
    collector_reset,
    game_rankings,
    league_group_api,
    league_group_finding,
    league_group_reader,
    league_tiers,
    promotion_recheck,
    season_lists,
    weekly_eligibility,
)
from .archive import S3ArchiveReader
from .async_runtime import (
    drain_awaitable,
    drain_to_thread,
    retry_database,
    retry_delay,
    wait_or_stop,
)
from .battle_log_schedule import BattleLogSchedule
from .collector_db import (
    REVISIT_INTERVAL,
    CollectorDatabase,
    CollectorWork,
    ResponseHandoff,
    TransportFailure,
)
from .collector_http import (
    SAFE_RESPONSE_HEADERS,
    CollectionWindowClosed,
    FetchedResponse,
    KeyPool,
    OfficialApiClient,
    ProviderFailure,
    retry_after_seconds,
)
from .domain import RESET_COLLECTION_WINDOW
from .operating import SchedulingDelayMetrics
from .response_fields import content_fingerprint
from .spool import Spool, SpoolError
from .spool_health import SpoolHealth, SpoolState

_CLEANUP_BATCH_SIZE, _CLEANUP_LOOKUP_SIZE, _CLEANUP_IDLE_SECONDS = 64, 1024, 30.0
_SHUTDOWN_CLEANUP_SIZE = 32
_REGULAR_PARALLELISM = 256
_ORDINARY_INTENT_PARALLELISM = 32
_CLAIM_ROUND_SECONDS = 1.0
_KEY_RECHECK_SECONDS = 0.05
_ADMISSION_SECONDS = 2.0
_IDLE_INTENT_SECONDS = {True: 0.5, False: 2.0}


class Collector:
    def __init__(
        self,
        *,
        database: CollectorDatabase,
        spool: Spool,
        archive: S3ArchiveReader | None,
        client: OfficialApiClient,
        regular_keys: KeyPool,
        interactive_keys: KeyPool,
        archive_instance_id: str,
        collector_version: str,
        max_body_bytes: int,
        interactive_fingerprint: str | None = None,
        weekly_eligibility_enabled: bool = False,
        regular_parallelism: int = _REGULAR_PARALLELISM,
        uploads: Any | None = None,
    ) -> None:
        if regular_parallelism < 1:
            raise ValueError("regular parallelism must be positive")
        self.database = database
        self.spool = spool
        self.archive = archive
        self.client = client
        self.regular_keys = regular_keys
        self.interactive_keys = interactive_keys
        self.archive_instance_id = archive_instance_id
        self.collector_version = collector_version
        self.max_body_bytes = max_body_bytes
        self.interactive_fingerprint = interactive_fingerprint
        self.weekly_eligibility_enabled = weekly_eligibility_enabled
        self.regular_parallelism = regular_parallelism
        self.uploads = uploads
        self.tier_names = league_tiers.CollectorNames()
        self.battle_logs = BattleLogSchedule(self.tier_names)
        self.group_keys: KeyPool | None = None
        self.group_client: OfficialApiClient | None = None
        self.group_settled: set[tuple[str, datetime]] = set()
        self.noted_groups: dict[promotion_recheck.NamedGroup, promotion_recheck.Answer] = {}
        self.overlay_players = partial(collector_overlays.players_in_use, database)
        self._overlays: list[tuple[int, str]] = []
        self._overlays_after = 0.0
        self.outcomes: dict[str, int] = {}
        self.endpoint_outcomes: dict[tuple[str, str, str], int] = {}
        self.latency_seconds: dict[tuple[str, str], float] = {}
        self.refresh_latency_seconds = 0.0
        self.refresh_count = 0
        self.scheduling_delay = SchedulingDelayMetrics()
        self.regular_inflight = 0
        self._regular_admission_lock = asyncio.Lock()
        self.archive_health = "unconfigured" if archive is None else "unknown"
        self.spool_health = SpoolHealth(self._count)
        self.commits = collector_commits.SavedResponses(
            database=database,
            spool=spool,
            spool_health=self.spool_health,
            database_call=self.database_call,
            count=self._count,
        )
        self.stopping = asyncio.Event()
        self.intents = collector_intents.IntentExecutor(self)
        self._metrics_lock = asyncio.Lock()
        self._metrics_refresh_after = 0.0
        self._metrics_refresh: asyncio.Task[None] | None = None
        self._database_metrics: dict[str, int | float] = {}
        self.loop_passes: dict[str, float] = {}
        self.database_waits: dict[object, tuple[str, float]] = {}
        collector_liveness.mark(self, "start")

    async def database_call(self, operation: Any, *args: Any, **kwargs: Any) -> Any:
        return await retry_database(
            operation,
            *args,
            on_failure=self._count,
            wait_context=partial(collector_liveness.database_wait, self),
            **kwargs,
        )

    async def collect_player(
        self,
        work: CollectorWork,
        *,
        lane: str,
        endpoints: tuple[str, ...] = ("profile", "battle_log"),
        statuses: list[int] | None = None,
    ) -> list[str]:
        outage = getattr(self.client, "provider_outage", None)
        if not await self._spool_available() or (lane == "ordinary" and outage is not None and outage.paused):
            return ["capacity_paused"] * len(endpoints)
        pool = self.interactive_keys if lane == "interactive" else self.regular_keys
        regular_check = lane == "ordinary" and endpoints == ("profile", "battle_log")
        reuse_fresh_profile = (
            regular_check
            and work.profile_fresh_until is not None
            and datetime.now(UTC) < work.profile_fresh_until
        )
        profile_first = regular_check and not reuse_fresh_profile
        try:
            stack, reservations = await self._reserve_endpoints_safely(
                endpoints[:1] if profile_first else endpoints
            )
            self.scheduling_delay.record(lane, work.due_at, datetime.now(UTC))
            if profile_first:
                try:
                    return await self._collect_profile_first(work, pool, reservations[0])
                finally:
                    await drain_to_thread(stack.close)
            selected_endpoints = endpoints
            selected_reservations = reservations
            if reuse_fresh_profile:
                selected_endpoints = ("battle_log",)
                selected_reservations = (reservations[1],)
            in_order = lane == "reset"
            tasks = [
                asyncio.create_task(
                    self._collect_endpoint(
                        work,
                        endpoint,
                        lane,
                        pool,
                        reservation=reservation,
                    )
                )
                for endpoint, reservation in zip(
                    selected_endpoints, selected_reservations, strict=True
                )
                if not in_order
            ]
            try:
                outcomes = list(await asyncio.gather(*tasks))
                for endpoint, reservation in zip(selected_endpoints if in_order else (), selected_reservations):
                    outcomes.append(await self._collect_endpoint(work, endpoint, lane, pool, reservation=reservation, statuses=statuses))
                if (
                    reuse_fresh_profile
                    and work.profile_fresh_until is not None
                    and (
                        outcomes != ["recorded"]
                        or datetime.now(UTC) >= work.profile_fresh_until
                    )
                ):
                    profile_task = asyncio.create_task(
                        self._collect_endpoint(
                            work,
                            "profile",
                            lane,
                            pool,
                            reservation=reservations[0],
                        )
                    )
                    tasks.append(profile_task)
                    outcomes.insert(0, await profile_task)
                return outcomes
            except BaseException:
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await drain_awaitable(asyncio.gather(*tasks, return_exceptions=True))
                raise
            finally:
                await drain_to_thread(stack.close)
        except (OSError, SpoolError) as error:
            self.spool_health.record_failure(error)
            return ["capacity_paused"] * len(endpoints)

    async def _collect_profile_first(
        self, work: CollectorWork, pool: KeyPool, reservation: Any
    ) -> list[str]:
        """Fetch the profile, then the battle log only when it can have changed."""
        if not self.battle_logs.profile_due(
            work.normalized_tag, now=datetime.now(UTC)
        ):
            if not self.battle_logs.due(
                work.normalized_tag, profile_usable=True, now=datetime.now(UTC)
            ):
                return []
            return [
                await self._collect_endpoint(
                    work, "battle_log", "ordinary", pool, reservation=reservation
                )
            ]
        usable: list[bool] = []
        profile = await self._collect_endpoint(
            work, "profile", "ordinary", pool, reservation=reservation, usable=usable
        )
        if profile == "capacity_paused":
            return [profile]
        profile_usable = usable[-1:] == [True]
        if not self.battle_logs.due(
            work.normalized_tag, profile_usable=profile_usable, now=datetime.now(UTC)
        ):
            await self._defer_finished_player(work, profile_usable)
            return [profile]
        stack, reservations = await self._reserve_endpoints_safely(("battle_log",))
        try:
            battle_log = await self._collect_endpoint(
                work, "battle_log", "ordinary", pool, reservation=reservations[0]
            )
        finally:
            await drain_to_thread(stack.close)
        if battle_log != "capacity_paused":
            await self._defer_finished_player(work, profile_usable)
        return [profile, battle_log]

    async def _defer_finished_player(
        self, work: CollectorWork, profile_usable: bool
    ) -> None:
        """Check a Clasher who finished the Legend day less often until Reset."""
        until = self.battle_logs.finished_recheck_at(
            work.normalized_tag, profile_usable=profile_usable, now=datetime.now(UTC)
        )
        if (
            until is None
            or work.player_id is None
            or work.collector_work_id is not None
        ):
            return
        try:
            await self.database_call(
                self.database.defer_regular_check, work.player_id, until
            )
        except (psycopg.Error, PoolTimeout):
            pass

    async def _open_overlays(self, now: datetime) -> list[int]:
        """Players an open OBS overlay shows, less those who finished the
        Legend day, who keep the 8-minute check."""
        if time.monotonic() >= self._overlays_after:
            self._overlays_after = time.monotonic() + collector_overlays.REFRESH_SECONDS
            try:
                self._overlays = await self.database_call(self.overlay_players)
            except (psycopg.Error, PoolTimeout):
                self._overlays = []
        return [
            player_id
            for player_id, tag in self._overlays
            if self.battle_logs.finished_recheck_at(tag, profile_usable=True, now=now) is None
        ]

    def _reserve_endpoints(
        self, endpoints: tuple[str, ...]
    ) -> tuple[ExitStack, list[Any]]:
        stack = ExitStack()
        try:
            reservations = [
                stack.enter_context(self.spool.reserve(self.max_body_bytes))
                for _endpoint in endpoints
            ]
        except BaseException:
            stack.close()
            raise
        return stack, reservations

    async def _reserve_endpoints_safely(
        self, endpoints: tuple[str, ...]
    ) -> tuple[ExitStack, list[Any]]:
        task = asyncio.create_task(
            asyncio.to_thread(self._reserve_endpoints, endpoints)
        )
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            while not task.done():
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    continue
            if task.exception() is not None:
                raise asyncio.CancelledError from None
            stack, _reservations = task.result()
            await drain_to_thread(stack.close)
            raise

    async def collect_rankings(self) -> str:
        return await self._collect_endpoint(
            CollectorWork(None, "global", datetime.now(UTC)),
            "global_player_rankings",
            "ranking",
            self.regular_keys,
        )

    async def _collect_endpoint(
        self,
        work: CollectorWork,
        endpoint: str,
        lane: str,
        pool: KeyPool,
        *,
        reservation: Any | None = None,
        usable: list[bool] | None = None,
        statuses: list[int] | None = None,
    ) -> str:
        important = lane in {"interactive", "reset"} or endpoint == "global_player_rankings"
        attempts = 3 if important else 1
        pool_name = "interactive" if pool is self.interactive_keys else "regular"
        for attempt in range(attempts):
            if not await self._spool_available():
                return "capacity_paused"
            owned_reservation = reservation is None or attempt > 0
            current_reservation = None
            try:
                current_reservation = (
                    self.spool.reserve(self.max_body_bytes)
                    if owned_reservation
                    else reservation
                )
                if owned_reservation:
                    current_reservation.__enter__()
                started_at = datetime.now(UTC)
                try:
                    try:
                        if endpoint == "global_player_rankings":
                            response = await self.client.fetch_rankings(pool)
                        else:
                            response = await self.client.fetch_player(
                                pool,
                                work.normalized_tag,
                                endpoint,
                                **(
                                    {}
                                    if work.collect_before is None
                                    else {"start_before": work.collect_before}
                                ),
                            )
                    except asyncio.CancelledError as cancelled:
                        # Only cancelling this task stops it; a request's own
                        # cancellation is a retryable failure.
                        if asyncio.current_task().cancelling():
                            raise
                        raise ProviderFailure("request_cancelled", retryable=True) from cancelled
                except CollectionWindowClosed:
                    return "window_closed"
                except ProviderFailure as error:
                    await self.database_call(
                        self.database.record_transport_failure,
                        TransportFailure(
                            occurrence_key=str(uuid4()),
                            scope="global"
                            if endpoint == "global_player_rankings"
                            else "player",
                            identity_key="global"
                            if endpoint == "global_player_rankings"
                            else work.normalized_tag,
                            endpoint=endpoint,
                            player_id=work.player_id,
                            normalized_tag=None
                            if endpoint == "global_player_rankings"
                            else work.normalized_tag,
                            request_started_at=started_at,
                            failed_at=datetime.now(UTC),
                            failure_category=error.category,
                            retry_state=(
                                "bounded_retry"
                                if error.retryable and attempt + 1 < attempts
                                else "next_pass"
                            ),
                            key_label=getattr(error, "key_label", None) or "unassigned",
                        ),
                    )
                    self._count(error.category)
                    key = (endpoint, pool_name, error.category)
                    self.endpoint_outcomes[key] = self.endpoint_outcomes.get(key, 0) + 1
                    if not error.retryable or attempt + 1 == attempts:
                        return "transient" if error.retryable else "failed"
                    await asyncio.sleep(retry_delay(attempt))
                    continue
                if (
                    lane == "interactive"
                    and response.http_status == 429
                    and self.interactive_fingerprint is not None
                ):
                    await self.database_call(
                        self.database.cooldown_interactive_key,
                        self.interactive_fingerprint,
                        math.ceil(
                            retry_after_seconds(response.headers.get("retry-after"))
                        ),
                    )
                digest = hashlib.sha256(response.body).hexdigest()
                handoff = self._make_handoff(work, response, digest)
                if not await self.commits.save(
                    handoff, response.body, current_reservation,
                    allow_compaction=lane == "ordinary",
                ):
                    return "capacity_paused"
                self._count("recorded")
                if endpoint == "profile":
                    league_group_finding.note_profile(self, work.normalized_tag, response)
                noted = (
                    200 <= response.http_status < 300
                    and (lane != "ordinary" or work.collector_work_id is None)
                    and self.battle_logs.note_response(
                        work.normalized_tag,
                        endpoint,
                        response.body,
                        started_at=response.request_started_at,
                        completed_at=response.response_completed_at,
                    )
                )
                if usable is not None:
                    usable.append(noted)
                if statuses is not None:
                    statuses.append(response.http_status)
                outcome = f"http_{response.http_status}"
                key = (endpoint, pool_name, outcome)
                self.endpoint_outcomes[key] = self.endpoint_outcomes.get(key, 0) + 1
                elapsed = (
                    response.response_completed_at - response.request_started_at
                ).total_seconds()
                latency_key = (endpoint, pool_name)
                self.latency_seconds[latency_key] = self.latency_seconds.get(
                    latency_key, 0.0
                ) + max(0.0, elapsed)
                if (
                    lane == "interactive"
                    and response.http_status in {401, 403}
                    and self.interactive_fingerprint is not None
                ):
                    await asyncio.to_thread(
                        self.database.quarantine_interactive_key,
                        self.interactive_fingerprint,
                        reason=f"provider_http_{response.http_status}",
                    )
                terminal_status = (
                    response.http_status in {401, 403, 429}
                    or response.http_status >= 500
                )
                if terminal_status and (important or work.collector_work_id is not None):
                    if attempt + 1 < attempts:
                        await asyncio.sleep(retry_delay(attempt))
                        continue
                    return "failed" if response.http_status in {401, 403} else "transient"
                return "recorded"
            except (OSError, SpoolError) as error:
                self.spool_health.record_failure(error)
                return "capacity_paused"
            finally:
                if owned_reservation and current_reservation is not None:
                    try:
                        current_reservation.__exit__(None, None, None)
                    except (OSError, SpoolError) as error:
                        self.spool_health.record_failure(error)
        raise AssertionError("unreachable collector retry loop")

    def _make_handoff(
        self,
        work: CollectorWork,
        response: FetchedResponse,
        digest: str,
    ) -> ResponseHandoff:
        global_scope = response.endpoint == "global_player_rankings"
        return ResponseHandoff(
            occurrence_key=str(uuid4()),
            scope="global" if global_scope else "player",
            identity_key="global" if global_scope else work.normalized_tag,
            endpoint=response.endpoint,
            player_id=None if global_scope else work.player_id,
            normalized_tag=None if global_scope else work.normalized_tag,
            request_started_at=response.request_started_at,
            response_completed_at=response.response_completed_at,
            http_status=response.http_status,
            response_hash=digest,
            content_fingerprint=content_fingerprint(
                response.endpoint,
                response.body,
                http_status=response.http_status,
                response_hash=digest,
                tier_names=self.tier_names,
            ),
            byte_size=len(response.body),
            spool_key=f"sha256/{digest[:2]}/{digest}",
            collector_version=self.collector_version,
            key_label=response.key_label,
            evidence_headers={
                name.lower(): value
                for name, value in response.headers.items()
                if name.lower() in (*SAFE_RESPONSE_HEADERS, "content-encoding")
            },
            collector_work_id=work.collector_work_id,
        )

    def cleanup_uploaded(self, *, limit: int = _CLEANUP_LOOKUP_SIZE) -> tuple[int, int]:
        with collector_liveness.database_wait(self):
            candidates = self.database.deletable_hashes(limit=limit)
        deleted = 0
        for index, turn in enumerate(batched(candidates, _CLEANUP_BATCH_SIZE)):
            if index:
                collector_liveness.mark(self, "uploads")
                time.sleep(0.1)
            with self.spool.delete_unreferenced_batch() as delete:
                with collector_liveness.database_wait(self):
                    deleted += self.database.delete_spool_if_deletable(list(turn), delete)
        return deleted, len(candidates)

    async def run(
        self,
        stop_requested: asyncio.Event,
        *,
        health_host: str,
        health_port: int,
        rankings_enabled: bool = True,
        idle_seconds: float = 0.1,
    ) -> None:
        """Run admissions, intent work, uploads, cleanup, and health together."""
        self.stopping = stop_requested
        # Open health first: on 7 Oct 2026 a 60 s recovery read ran before it
        # opened, so every restart was killed again before it could answer.
        server = await asyncio.start_server(
            partial(collector_liveness.serve, self), health_host, health_port
        )
        tasks: list[asyncio.Task[None]] = []
        stop_task = asyncio.create_task(stop_requested.wait())
        try:
            await self.commits.recover()
            await drain_to_thread(self.spool.cleanup_stale, 60.0)
            if league_tiers.enabled():
                await league_tiers.check(self)
            tasks += [
                asyncio.create_task(self._regular_loop(stop_requested, idle_seconds)),
                asyncio.create_task(
                    self._intent_loop(stop_requested, rankings_enabled, idle_seconds)
                ),
                asyncio.create_task(self._upload_loop(stop_requested, idle_seconds)),
            ]
            if self.weekly_eligibility_enabled:
                tasks.append(asyncio.create_task(weekly_eligibility.run(self, stop_requested)))
            tasks.append(asyncio.create_task(promotion_recheck.run(self, stop_requested)))
            tasks.append(asyncio.create_task(game_rankings.run(self, stop_requested)))
            if league_tiers.enabled():
                tasks.append(asyncio.create_task(league_tiers.run(self, stop_requested)))
            tasks.append(asyncio.create_task(season_lists.run(self, stop_requested)))
            league_group_api.attach(self)
            tasks.append(asyncio.create_task(league_group_reader.run(self, stop_requested)))
            tasks.append(asyncio.create_task(
                league_group_finding.run(self, stop_requested, league_group_reader.quiet)
            ))
            done, _pending = await asyncio.wait(
                [*tasks, stop_task], return_when=asyncio.FIRST_COMPLETED
            )
            failed = next(
                (task for task in done if task is not stop_task and task.exception()),
                None,
            )
            if failed is not None:
                error = failed.exception()
                assert error is not None
                raise error
            stop_requested.set()
            outage = getattr(self.client, "provider_outage", None)
            if outage is not None:
                outage.stop()
            if self.group_client is not None:
                self.group_client.provider_outage.stop()
            await self.commits.stop()
            await asyncio.gather(*tasks)
            await drain_to_thread(self.commits.sweep_unreferenced)
        finally:
            async def finish() -> None:
                await self.commits.stop()
                stop_task.cancel()
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(stop_task, *tasks, return_exceptions=True)
                server.close()
                await server.wait_closed()

            await drain_awaitable(finish())

    async def _regular_loop(
        self, stop_requested: asyncio.Event, idle_seconds: float
    ) -> None:
        """Claims due players at once while keys could start more requests and
        players are due. Once a claim leaves no player due, or while requests
        wait for a key and under a quarter of the slots are free, one claim a
        second gathers the freed slots; the key queue is rechecked every 50 ms,
        so slots refill as soon as it drains. A claim that skipped a due player
        another update held is not caught up, so it is retried after
        `idle_seconds`. Due players wait under a second,
        so quiet players keep their 90 s checks. Claims ran 9.8 times a second
        before, nearly all for one or two players or none (Dec 2026 audit)."""
        pending: dict[asyncio.Task[list[str]], CollectorWork] = {}
        paused_tasks: set[asyncio.Task[list[str]]] = set()
        retry_work: list[CollectorWork] = []
        stop_wait = asyncio.create_task(stop_requested.wait())
        loop = asyncio.get_running_loop()
        next_round, caught_up = 0.0, False
        graceful = False
        try:
            while not stop_requested.is_set():
                collector_liveness.mark(self, "regular")
                for task in [task for task in pending if task.done()]:
                    item = pending.pop(task)
                    paused_tasks.discard(task)
                    self.regular_inflight -= 1
                    if "capacity_paused" in task.result():
                        retry_work.append(item)
                if retry_work:
                    await wait_or_stop(stop_requested, max(1.0, idle_seconds))
                    if stop_requested.is_set():
                        break
                    async with self._regular_admission_lock:
                        if await self.database_call(
                            self.database.regular_admission_open, datetime.now(UTC)
                        ):
                            for item in retry_work:
                                task = asyncio.create_task(
                                    self.collect_player(item, lane="ordinary")
                                )
                                pending[task] = item
                                paused_tasks.add(task)
                            self.regular_inflight += len(retry_work)
                    retry_work.clear()
                    continue
                if paused_tasks:
                    await asyncio.wait(
                        {*paused_tasks, stop_wait},
                        timeout=idle_seconds,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    continue
                hold = next_round - loop.time()
                if hold > 0 and (caught_up or (
                    self.regular_parallelism - len(pending) < max(1, self.regular_parallelism // 4)
                    and self.regular_keys.waiting
                )):
                    await asyncio.wait(
                        {*pending, stop_wait},
                        timeout=hold if caught_up else min(hold, _KEY_RECHECK_SECONDS),
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    continue
                next_round, caught_up = loop.time() + _CLAIM_ROUND_SECONDS, False
                work: list[CollectorWork] = []
                async with self._regular_admission_lock:

                    def admit(
                        items: list[CollectorWork], total: list[CollectorWork] = work
                    ) -> None:
                        for item in items:
                            pending[
                                asyncio.create_task(
                                    self.collect_player(item, lane="ordinary")
                                )
                            ] = item
                        total.extend(items)
                        self.regular_inflight += len(items)

                    claim_time = datetime.now(UTC)
                    available = self.regular_parallelism - len(pending)
                    overlays = await self._open_overlays(claim_time)
                    held = False
                    if overlays and available > 0:
                        claimed = await self.database_call(
                            self.database.claim_due_players,
                            limit=available,
                            now=claim_time,
                            only=overlays,
                            due_by=claim_time
                            + REVISIT_INTERVAL
                            - collector_overlays.OVERLAY_GAP,
                        )
                        held = getattr(claimed, "held", False)
                        admit(claimed)
                        available -= len(work)
                    repeat_inflight = sum(
                        not item.first_battle_pending for item in pending.values()
                    )
                    repeat_limit = min(
                        available,
                        max(1, self.regular_parallelism // 4) - repeat_inflight,
                    )
                    if repeat_limit > 0:
                        admit(
                            await self.database_call(
                                self.database.claim_due_players,
                                limit=repeat_limit,
                                now=claim_time,
                                first_battle_pending=False,
                            )
                        )
                    available = self.regular_parallelism - len(pending)
                    if available > 0:
                        claimed = await self.database_call(
                            self.database.claim_due_players,
                            limit=available,
                            now=claim_time,
                        )
                        held = held or getattr(claimed, "held", False)
                        caught_up = len(claimed) < available and not held
                        admit(claimed)
                if work:
                    continue
                if pending:
                    await asyncio.wait(
                        {*pending, stop_wait},
                        timeout=idle_seconds,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                else:
                    await wait_or_stop(stop_requested, idle_seconds)
            graceful = True
        finally:
            stop_wait.cancel()
            if not graceful:
                for task in pending:
                    if not task.done():
                        task.cancel()
            results = await drain_awaitable(
                asyncio.gather(stop_wait, *pending, return_exceptions=True)
            )
            pending_results = results[1:]
            self.regular_inflight -= len(pending_results)
            if graceful:
                failure = next(
                    (
                        result
                        for result in pending_results
                        if isinstance(result, BaseException)
                    ),
                    None,
                )
                if failure is not None:
                    raise failure

    async def _intent_loop(
        self,
        stop_requested: asyncio.Event,
        rankings_enabled: bool,
        idle_seconds: float,
    ) -> None:
        """Discovery admission runs at most every 2 s, and each lane group
        (Refreshes, or the rest) queries again only after one of its rows
        finishes, its last query started something, or 0.5 s (Refreshes) or
        2 s pass; the rest also at once when the Reset starts, when its
        profiles, battle logs and settlement checks come due, and when rankings
        are scheduled. Admission ran 3.2 times a second and intent queries 6.4,
        nearly all empty (Dec 2026 audit)."""
        active: dict[int, tuple[str, asyncio.Task[str]]] = {}
        slots = {
            "interactive": 6,
            "reset": self.regular_parallelism,
            "ordinary": _ORDINARY_INTENT_PARALLELISM,
        }
        scheduled_boundary: datetime | None = None
        next_rankings_at = datetime.min.replace(tzinfo=UTC)
        next_expiry_at = next_rankings_at
        # Discovery admission runs beside the picks, one at a time: after the
        # 9 Nov 2026 Monday Reset each took 30 to 60 s, so inside the pick it
        # held every Reset and settlement check behind it, and three timed out
        # in a row stopped the collector. The next starts once the last ended, 2 s or more after it began.
        admission: asyncio.Future[None] | None = None
        loop = asyncio.get_running_loop()
        next_admission = 0.0
        next_poll = {True: 0.0, False: 0.0}
        reset_wakes: list[datetime] = []
        graceful = False
        try:
            while not stop_requested.is_set():
                collector_liveness.mark(self, "intents")
                now = datetime.now(UTC)
                if admission is not None and admission.done():
                    error = admission.exception()
                    if not isinstance(error, (psycopg.Error, PoolTimeout)) and error is not None:
                        raise error
                    if error is not None:
                        self._count("discovery_admission_failed")
                        print(json.dumps({
                            "event": "discovery_admission", "status": "failed",
                            "error": type(error).__name__,
                        }), flush=True)
                    admission = None
                if admission is None and loop.time() >= next_admission:
                    next_admission = loop.time() + _ADMISSION_SECONDS
                    admission = asyncio.ensure_future(
                        asyncio.to_thread(self.database.admit_discovery_profiles, now)
                    )
                if rankings_enabled and now >= next_rankings_at:
                    if await self.database_call(
                        self.database.schedule_rankings_cycle, now
                    ):
                        next_poll[False] = 0.0
                    next_rankings_at = _next_five_minute_cycle(now)
                boundary = now.replace(hour=5, minute=0, second=0, microsecond=0)
                if now >= next_expiry_at:
                    expired = await self.database_call(
                        self.database.expire_settlement_checks, now
                    )
                    if expired == 0:
                        closes = boundary - timedelta(days=1) + RESET_COLLECTION_WINDOW
                        next_expiry_at = closes if closes > now else closes + timedelta(days=1)
                if now >= boundary and boundary != scheduled_boundary:
                    async with self._regular_admission_lock:
                        if self.regular_inflight == 0:
                            sweep_id = await self.database_call(
                                self.database.begin_reset,
                                boundary,
                                local_regular_inflight=0,
                            )
                            if sweep_id is not None:
                                scheduled_boundary = boundary
                                next_poll[False] = 0.0
                                reset_wakes = [boundary + offset for offset in (
                                    collector_reset.PROFILE_PASS_FROM,
                                    collector_reset.BATTLE_LOG_PASS_FROM,
                                    collector_reset.SETTLEMENT_DELAY,
                                )]
                if reset_wakes and now >= reset_wakes[0]:
                    reset_wakes = [at for at in reset_wakes if at > now]
                    next_poll[False] = 0.0
                for job_id, (lane, task) in list(active.items()):
                    if task.done():
                        await task
                        del active[job_id]
                        next_poll[lane == "interactive"] = 0.0
                for is_interactive, lanes in (
                    (True, ("interactive",)),
                    (False, ("reset", "ordinary")),
                ):
                    available = {
                        lane: slots[lane]
                        - sum(kind == lane for kind, _task in active.values())
                        for lane in lanes
                    }
                    if max(available.values()) <= 0 or loop.time() < next_poll[is_interactive]:
                        continue
                    intents = await self.database_call(
                        self.database.pending_intents,
                        limit=sum(slots[lane] for lane in lanes if lane != "reset"),
                        now=now,
                        interactive=is_interactive,
                        held=self.commits.held_work(),
                        reset_limit=slots["reset"],
                    )
                    if stop_requested.is_set():
                        break
                    started = False
                    for intent in intents:
                        lane = collector_intents.lane_for(intent)
                        if (
                            intent.work_id is not None
                            and intent.work_id not in active
                            and available[lane] > 0
                        ):
                            active[intent.work_id] = (
                                lane,
                                asyncio.create_task(self.intents.collect(intent)),
                            )
                            available[lane] -= 1
                            started = True
                            if max(available.values()) <= 0:
                                break
                    if not started:
                        next_poll[is_interactive] = loop.time() + _IDLE_INTENT_SECONDS[is_interactive]
                await wait_or_stop(stop_requested, idle_seconds)
            graceful = True
        finally:
            if admission is not None:
                await drain_awaitable(asyncio.gather(admission, return_exceptions=True))
            if not graceful:
                for _lane, task in active.values():
                    if not task.done():
                        task.cancel()
            if active:
                results = await drain_awaitable(
                    asyncio.gather(
                        *(task for _lane, task in active.values()),
                        return_exceptions=True,
                    )
                )
                if graceful:
                    failure = next(
                        (
                            result
                            for result in results
                            if isinstance(result, BaseException)
                        ),
                        None,
                    )
                    if failure is not None:
                        raise failure

    async def _upload_loop(
        self, stop_requested: asyncio.Event, idle_seconds: float
    ) -> None:
        """Keep the uploads process running and delete archived spool copies.

        A full spool skips the rest after a short clean-up, never the one after
        a cancelled one, which would hold a slow database at its limit all the time.
        """
        uploads = (
            None
            if self.uploads is None
            else asyncio.create_task(self.uploads.run(self, stop_requested))
        )
        last_sweep, next_cleanup, loop = 0.0, 0.0, asyncio.get_running_loop()
        retry_cancelled = 0.0
        try:
            while not stop_requested.is_set():
                collector_liveness.mark(self, "uploads")
                if self.spool_health.io_failed:
                    await wait_or_stop(stop_requested, max(1.0, idle_seconds))
                    continue
                try:
                    if loop.time() >= retry_cancelled and (
                        self.spool_health.capacity_exhausted or loop.time() >= next_cleanup
                    ):
                        try:
                            _, found = await asyncio.to_thread(self.cleanup_uploaded)
                            next_cleanup = loop.time() + _CLEANUP_IDLE_SECONDS * (
                                found < _CLEANUP_BATCH_SIZE
                            )
                        except psycopg.errors.QueryCanceled:
                            retry_cancelled = loop.time() + _CLEANUP_IDLE_SECONDS
                            self._count("spool_cleanup_timeout")
                    if time.monotonic() - last_sweep >= 60.0:
                        last_sweep = time.monotonic()
                        await asyncio.to_thread(self.spool.cleanup_stale, 60.0)
                        await asyncio.to_thread(self.commits.sweep_unreferenced)
                except (OSError, SpoolError) as error:
                    self.spool_health.record_failure(error)
                if self.spool_health.capacity_exhausted:
                    await self._spool_available()
                await wait_or_stop(stop_requested, max(1.0, idle_seconds))
            if uploads is not None:
                await drain_awaitable(asyncio.gather(uploads, return_exceptions=True))
            try:
                await drain_to_thread(self.cleanup_uploaded, limit=_SHUTDOWN_CLEANUP_SIZE)
            except psycopg.errors.QueryCanceled:
                self._count("spool_cleanup_timeout")
            except (OSError, SpoolError) as error:
                self.spool_health.record_failure(error)
        finally:
            if uploads is not None and not uploads.done():
                uploads.cancel()
                await drain_awaitable(asyncio.gather(uploads, return_exceptions=True))

    async def _refresh_metrics(self) -> None:
        try:
            self._database_metrics = await asyncio.to_thread(self.database.health_metrics)
        except psycopg.Error:
            pass
        finally:
            self._metrics_refresh = None

    async def health_response(self, path: str) -> tuple[int, str, bytes]:
        if path == "/livez":
            return collector_liveness.livez(self)
        if path not in {"/readyz", "/metrics"}:
            return 404, "text/plain", b"not found\n"
        spool_state = self.spool_health.state
        if spool_state is not SpoolState.WRITABLE:
            ready, reason = False, spool_state.value
        else:
            try:
                ready, reason = await asyncio.to_thread(self.spool.readiness)
            except (OSError, SpoolError) as error:
                self.spool_health.record_failure(error)
                ready, reason = False, SpoolState.IO_FAILED.value
            if reason.startswith("storage_error:"):
                self.spool_health.record_io_failure()
                ready, reason = False, SpoolState.IO_FAILED.value
        regular = self.regular_keys.health()
        interactive = self.interactive_keys.health()
        if path == "/readyz":
            try:
                await asyncio.to_thread(self._ping_database)
            except psycopg.Error:
                return 503, "text/plain", b"database_unavailable\n"
            healthy = ready and regular["healthy"] > 0 and interactive["healthy"] > 0
            if not ready:
                state = reason
            elif regular["healthy"] == 0:
                state = "regular_keys_unhealthy"
            elif interactive["healthy"] == 0:
                state = "interactive_key_unhealthy"
            else:
                state = "ready"
            body = state.encode() + b"\n"
            return (200 if healthy else 503), "text/plain", body
        async with self._metrics_lock:
            if time.monotonic() >= self._metrics_refresh_after and self._metrics_refresh is None:
                self._metrics_refresh_after = time.monotonic() + 30
                self._metrics_refresh = asyncio.create_task(self._refresh_metrics())
            refresh = self._metrics_refresh
        if not self._database_metrics and refresh is not None:
            await asyncio.wait([refresh])
        if not self._database_metrics:
            return 503, "text/plain", b"database_unavailable\n"
        database_metrics = self._database_metrics
        stats = None
        if not self.spool_health.io_failed:
            try:
                stats = await asyncio.to_thread(self.spool.stats)
            except (OSError, SpoolError) as error:
                self.spool_health.record_failure(error)
        lines = [
            f'clashlens_collector_keys_healthy{{pool="regular"}} {regular["healthy"]}',
            f'clashlens_collector_keys_healthy{{pool="interactive"}} {interactive["healthy"]}',
            f"clashlens_collector_regular_inflight {self.regular_inflight}",
            f"clashlens_collector_profile_extras_rejected_total {self.outcomes.get('profile_extras_rejected', 0)}",
            *self.spool_health.metric_lines(),
            f'clashlens_collector_archive_health{{state="{self.archive_health}"}} 1',
            *getattr(self.client, "metric_lines", list)(),
            *(() if self.uploads is None else self.uploads.metric_lines()),
        ]
        if league_tiers.enabled() and self.tier_names.last_read_ok is not None:
            lines.append(f"clashlens_collector_league_tiers_last_read_ok {int(self.tier_names.last_read_ok)}")
        for pool_name, pool in (
            ("regular", self.regular_keys),
            ("interactive", self.interactive_keys),
        ):
            for label, healthy, paused, starts in pool.key_health():
                key = f'{{pool="{pool_name}",key="{label}"}}'
                lines += [
                    f"clashlens_collector_key_healthy{key} {int(healthy)}",
                    f"clashlens_collector_key_paused{key} {int(paused)}",
                    (
                        "clashlens_collector_key_rate_limit_per_second"
                        f"{key} {pool.starts_per_second}"
                    ),
                    f"clashlens_collector_key_requests_started_total{key} {starts}",
                ]
        if stats is not None:
            lines.extend(
                [
                    f"clashlens_spool_bytes {stats['final_bytes']}",
                    f"clashlens_spool_objects {stats['final_objects']}",
                    f"clashlens_spool_reserved_bytes {stats['reserved_bytes']}",
                    f"clashlens_spool_free_bytes {stats['free_bytes']}",
                    f"clashlens_spool_free_inodes {stats['free_inodes']}",
                ]
            )
        for (endpoint, pool, outcome), count in sorted(self.endpoint_outcomes.items()):
            lines.append(
                "clashlens_collector_requests_total"
                f'{{endpoint="{endpoint}",pool="{pool}",outcome="{outcome}"}} {count}'
            )
        for (endpoint, pool), total in sorted(self.latency_seconds.items()):
            count = sum(
                value
                for (
                    seen_endpoint,
                    seen_pool,
                    outcome,
                ), value in self.endpoint_outcomes.items()
                if seen_endpoint == endpoint
                and seen_pool == pool
                and outcome.startswith("http_")
            )
            labels = f'endpoint="{endpoint}",pool="{pool}"'
            lines.append(
                f"clashlens_collector_response_latency_seconds_sum{{{labels}}} {total:.6f}"
            )
            lines.append(
                f"clashlens_collector_response_latency_seconds_count{{{labels}}} {count}"
            )
        lines.append(
            "clashlens_collector_refresh_latency_seconds_sum "
            f"{self.refresh_latency_seconds:.6f}"
        )
        lines.append(f"clashlens_collector_refresh_latency_seconds_count {self.refresh_count}")
        lines.extend(self.scheduling_delay.lines())
        for name, value in sorted(database_metrics.items()):
            lines.append(f"clashlens_collector_{name} {value}")
        return 200, "text/plain; version=0.0.4", ("\n".join(lines) + "\n").encode()

    def _ping_database(self) -> None:
        # PoolTimeout is a psycopg.Error, so a pool stuck for 2 s is unready.
        with self.database.pool.connection(timeout=2.0) as connection:
            connection.execute("SELECT 1")

    def _count(self, outcome: str) -> None:
        self.outcomes[outcome] = self.outcomes.get(outcome, 0) + 1

    async def _spool_available(self) -> bool:
        return await self.spool_health.collection_open(
            partial(asyncio.to_thread, self.spool.probe_writable, self.max_body_bytes)
        )


def _next_five_minute_cycle(now: datetime) -> datetime:
    rounded = now.astimezone(UTC).replace(second=0, microsecond=0)
    return rounded + timedelta(minutes=5 - rounded.minute % 5)
