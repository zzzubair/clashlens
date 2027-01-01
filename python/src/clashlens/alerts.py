"""Host-side, standard-library-only private alerts for ./ops alert-check."""

from __future__ import annotations

import base64
import fcntl
import hashlib
import http.client
import json
import math
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from uuid import uuid4

# systemd's structured automatic-restart event, independent of log language.
RESTART_MESSAGE = "5eb03494b6584870a536b337290809b3"
CONDITIONS = {
    "tracker": (
        "No successful official API fetch for ten minutes outside the Reset pause",
        "./ops logs collector",
    ),
    "disk": (
        "Spool capacity or a data filesystem is above 80% full",
        "./ops queue-status",
    ),
    "restarts": (
        "A Clash Lens service restarted more than three times in one hour",
        "./ops logs",
    ),
    "backup": (
        "The backup check failed or found a stale backup",
        "./ops backup-status",
    ),
    "reads": ("A private player-data read failed", "./ops logs api"),
    "collection": (
        "A player check is more than ten minutes overdue, so collection is slow or stalled",
        "./ops logs collector",
    ),
    "leaderboard": (
        (
            "For five minutes, over 5% of Live Leaderboard players were last updated"
            " over ten minutes ago, or one player over 20 minutes ago"
        ),
        "./ops queue-status",
    ),
    "failures": (
        (
            "A new permanent failure of a processing job or raw-response upload in the last 24 hours"
            " (recovery means no new permanent failure for 24 hours, not that anything was repaired)"
        ),
        "./ops failed-items",
    ),
    "failed_work": (
        (
            "Failed processing jobs or raw-response uploads are waiting for a person;"
            " they count until retried, replayed or accepted"
        ),
        "./ops failed-items",
    ),
    "processing": (
        (
            "Daily result calculations have waited at least 15 minutes, or ordinary work"
            " excluding publication builds has waited at least 30 minutes"
        ),
        "./ops logs worker",
    ),
    "uploads": (
        "A raw response has waited over 15 minutes to be uploaded to the archive",
        "./ops logs collector",
    ),
    "publication": (
        (
            "The latest Reset's frozen leaderboard was not readable by 05:30 UTC, or an"
            " earlier Reset's board or army results are over an hour past their publication time"
        ),
        "./ops logs worker",
    ),
    "reset": (
        "Early warning: the Reset is behind its 05:30 UTC board target",
        "./ops queue-status, then ./ops logs worker",
    ),
    "left_out": (
        (
            "A Reset's Daily board published without more than 50 players whose day"
            " result was unfinished, and has not been rebuilt with them"
        ),
        "./ops queue-status, then ./ops logs worker",
    ),
    "completeness": (
        (
            "Over 10 players who battled in Legend I today or yesterday are still"
            " untracked an hour after their first battle was saved"
        ),
        "./ops logs worker",
    ),
    "battle_day": (
        (
            "A Legend day today or yesterday has 9 attacks or 9 defenses, or a battle"
            " report is stamped 05:03:40-05:07:00 UTC: the game's no-attack window"
            " after the Reset may have changed, so battles may be in the wrong day"
        ),
        "./ops logs worker",
    ),
    "unnamed_armies": (
        "Players are using an army with no name: over 3% of a Legend day's attacks are in Other, or over 1% are one unnamed army",
        "have the army named in army_types.py; nothing on the server needs repair",
    ),
    "health": (
        "Early warning: a container may soon be restarted by its health check",
        "./ops status, then ./ops logs",
    ),
    "warning": (
        "Early warning: work is falling behind",
        "./ops status, then ./ops logs",
    ),
    "monitoring": (
        (
            "A disk, restart-history, Live Leaderboard, Reset publication, Reset progress,"
            " untracked battler, battle-day or unnamed army check has been unreadable for at least 10 minutes"
        ),
        "journalctl --user -u clashlens-alert.service --since '30 minutes ago' --no-pager",
    ),
    "deploy": (
        "A deploy failed and left Clash Lens stopped",
        "./ops status and ./ops logs, then ./ops up once fixed",
    ),
    # Checked from outside the server by --uptime, not by alert-check.
    "site": (
        "The Clash Lens website or its health check stopped answering, checked from outside the server",
        "ssh fedora, then ./ops status",
    ),
}


WORK_NAMES = {
    "process_observation": "saved API responses",
    "replay_observation": "replayed API responses",
    "reconcile_ranked_day": "daily result calculations",
    "redecode_army": "army re-decoding",
    "reconcile_pass": "nightly re-check steps",
}

# Checks that would otherwise stay unknown, and so hide their own problem,
# without any warning. Other unreadable checks already have their own.
UNREADABLE = {
    "Spool or data filesystem usage unavailable; disk alert cannot clear",
    "Restart history unavailable; run ./ops logs",
    "Live Leaderboard freshness unavailable; run ./ops logs api",
    "Reset publication status unavailable; run ./ops logs api",
    "Reset publication status unavailable; run ./ops logs website",
    "Reset progress unavailable; run ./ops logs worker",
    "Untracked Legend I battler count unavailable; run ./ops logs worker",
    "Battle-day check unavailable; run ./ops logs worker",
    "Unnamed army share unavailable; run ./ops logs worker",
}

# A recovery is sent only after this long without the problem, so a problem
# that comes back sooner continues the same incident.
RECOVERY_HOLD = 900
# The Live Leaderboard alerts only when staleness is widespread or one player
# is badly behind, and stays so for LEADERBOARD_HOLD seconds of checks.
LEADERBOARD_STALE_SHARE = 0.05
LEADERBOARD_OLDEST = 1200
LEADERBOARD_HOLD = 300
UNTRACKED_BATTLER_LIMIT = 10
OTHER_ARMIES_LIMIT, UNNAMED_ARMY_LIMIT = 3, 1
# Some of these checks cover every recent player, so a successful reading is
# shared across a quarter hour (:00, :15, :30, :45 UTC), not taken every minute.
SLOW_PROBE_INTERVAL = 900
# The early warning. Podman kills a container after six failed health checks
# in a row, about three minutes, so two failures leave time to act. Overdue
# work normally reaches 35 minutes after a Reset (6 Oct 2026), hence the
# higher limit 05:00-07:00 UTC. A normal Reset hour saves 420-2,700
# responses a minute; 7 Oct's stall saved 17-44.
WARNING_HEALTH_STREAK = 2
WARNING_OVERDUE = 600
WARNING_RESET_OVERDUE = 2700
WARNING_RESET_SAVED_PER_MINUTE = 100
# Raw proof waits on 8 Oct 2026 reached 76.5 minutes after the Reset; a raw
# response not yet in the archive is lost with the server's disk.
WARNING_UPLOAD_WAIT = 300
UPLOAD_WAIT = 900
# Work of any kind waiting this long, however often it was claimed and retried,
# while none of its kind finished meanwhile is stalled, however busy the worker
# threads look.
NO_PROGRESS = 120
# PostgreSQL replays its change log after a crash; the health check waits.
WARNING_DATABASE_STARTING = 300
HEALTH_CONTAINERS = ("clashlens-collector", "clashlens-python-worker", "clashlens-postgres")
HEALTH_FORMAT = (
    '{{.Name}} {{if eq .Name "clashlens-postgres"}}{{.State.Health.Status}} {{.State.StartedAt.Unix}}'
    "{{else}}{{.State.Health.FailingStreak}}{{end}}"
)
# Minutes after the Reset: collection done, projected inputs, inputs frozen,
# board readable. Battle logs wait for 05:07:20 (collector_reset), and a
# Season's opening Reset adds a league history each, at least 3 minutes of
# six keys. Freezing by 05:25 leaves five minutes to publish by 05:30.
RESET_COLLECTED_MINUTES = 12
RESET_PROJECTED_MINUTES = 15
RESET_FROZEN_MINUTES = 25
RESET_READABLE_MINUTES = 30
# Collector numbers sampled longer ago than this are unknown.
METRICS_MAX_AGE = 300
# board_deadline.MAX_UNFINISHED: this check runs on the host without the
# worker's imports.
BOARD_MAX_UNFINISHED = 50
# The nightly re-check's line (reconcile_pass), once a day from this time,
# after the morning pass has usually finished, with its checks' names.
RECONCILE_LINE_AT = "12:00"
RECONCILE_CHECKS = {"recount": "recount", "chain": "chain", "ledger": "ledger",
                    "copies": "battle copies", "missing_day": "missing days",
                    "board": "board rows"}


class CheckError(Exception):
    """A fixed, secret-free diagnostic safe for the journal."""


def command(args: list[str], timeout: int = 15) -> subprocess.CompletedProcess:
    with subprocess.Popen(
        args,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    ) as process:
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            # backup-status is a shell command; also stop its host-side children.
            os.killpg(process.pid, signal.SIGKILL)
            process.communicate()
            raise
        return subprocess.CompletedProcess(args, process.returncode, stdout, stderr)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request(
    url: str, *, payload: dict | None = None, headers: dict | None = None
) -> bytes:
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(url, data=data, headers=headers or {})
    req.add_header(
        "User-Agent", "ClashLens-Alerts/1.0 (+https://github.com/zzzubair/clashlens)"
    )
    if payload is not None:
        req.add_header("Content-Type", "application/json")
    # Do not send a secret URL or signed request through ambient proxies/redirects.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    # Each connect and read has its own 10 seconds, not the whole request, and a
    # run has no overall limit but the alert service's. Any broken answer is a
    # CheckError, so a failing check never stops the others.
    try:
        with opener.open(req, timeout=10) as response:
            if not 200 <= response.status < 300:
                raise CheckError("HTTP check failed")
            return response.read(1024 * 1024)
    except http.client.HTTPException:
        raise CheckError("HTTP check failed") from None


def private_read_probe(origin: str = "http://127.0.0.1:8000") -> None:
    """Run inside the API container; no keys or response data leave it."""
    if json.loads(request(origin + "/readyz")).get("ready") is not True:
        raise CheckError("Private API is not ready")
    result = signed_read(
        origin, "/v1/players/search?q=clashlens-alert-read-check&limit=1"
    )
    if not isinstance(result.get("results"), list) or not isinstance(
        result.get("users"), list
    ):
        raise CheckError("Private API player read returned an invalid response")


def signed_read(origin: str, target: str) -> dict:
    """A private API read signed as the website signs it, inside the API container."""
    from clashlens.hmac_proof import (
        AUDIENCE,
        PROOF_VERSION,
        SigningInput,
        load_secret_file,
        sign,
    )

    encode = lambda value: (
        base64.urlsafe_b64encode(value.encode()).rstrip(b"=").decode()
    )
    now = int(time.time())
    value = SigningInput(
        PROOF_VERSION,
        encode(os.environ.get("CLASHLENS_HMAC_CALLER", "typescript-website")),
        encode(os.environ.get("CLASHLENS_HMAC_KEY_ID", "current")),
        AUDIENCE,
        "GET",
        encode(target),
        hashlib.sha256(b"").hexdigest(),
        str(now),
        str(now + 30),
        str(uuid4()),
        "",
        "",
    )
    key = load_secret_file(os.environ["CLASHLENS_HMAC_SECRET_FILE"])
    fields = {
        "proof-version": value.proof_version,
        "caller": value.caller_b64url,
        "key-id": value.key_id_b64url,
        "issued-at": value.issued_at,
        "expires-at": value.expires_at,
        "request-id": value.request_id,
        "provider": "",
        "provider-subject": "",
        "signature": sign(key, value),
    }
    return json.loads(
        request(
            origin + target, headers={"X-ClashLens-" + k: v for k, v in fields.items()}
        )
    )


def leaderboard_freshness_probe(now: datetime | None = None) -> None:
    """Run inside the API container; prints two counts and the oldest age."""
    from clashlens import api_leaderboard
    from clashlens.api_db import ApiDatabase

    now = now or datetime.now(UTC)
    url = Path(os.environ["CLASHLENS_DATABASE_URL_FILE"]).read_text().strip()
    database = ApiDatabase(url, max_size=1)
    try:
        # The same query and Last updated rule the Live Leaderboard uses.
        board = api_leaderboard.get_live_leaderboard(database, limit=1, now=now)
    finally:
        database.close()
    sources = board["source_observations"]
    oldest = sources["oldest_observed_at"]
    age = 0 if oldest is None else (now - datetime.fromisoformat(oldest)).total_seconds()
    print(sources["stale_count"], board["total_entries"], max(0, int(age)))


def publication_probe() -> None:
    """Run inside the API container; prints how many Resets are unpublished.

    A Reset counts when no generation of it has published both its frozen
    leaderboard and its army results an hour after its target time, or when
    a Reset since the first one has no generation at all 70 minutes after it.
    """
    from clashlens.api_db import ApiDatabase

    url = Path(os.environ["CLASHLENS_DATABASE_URL_FILE"]).read_text().strip()
    database = ApiDatabase(url, max_size=1)
    try:
        print(
            database.scalar(
                """
                WITH resets AS (
                    SELECT boundary_at, min(target_at) AS target_at,
                           bool_or(snapshot_state IN ('published', 'superseded'))
                           AND bool_or(army_state IN ('published', 'superseded')) AS done
                    FROM boundary_publication_generations GROUP BY boundary_at
                ), expected AS (
                    SELECT generate_series(
                        (SELECT min(boundary_at) FROM resets),
                        clock_timestamp() - interval '70 minutes', interval '24 hours'
                    ) AS boundary_at
                )
                SELECT (SELECT count(*) FROM resets WHERE NOT done
                          AND target_at < clock_timestamp() - interval '1 hour')
                     + (SELECT count(*) FROM expected
                        WHERE boundary_at NOT IN (SELECT boundary_at FROM resets))
                """
            )
        )
    finally:
        database.close()


def reset_probe(served: str, read_at: str) -> None:
    """Run inside the worker container; updates the latest Reset's record.

    Prints that Reset, its captured members, those whose Reset collection
    ended, when its board's inputs froze and it was first readable, and its
    newest board's members waiting for a result and failed for good, or 0.
    ``served`` is the Reset of the board the website's public page showed at
    ``read_at``, both 0 when it showed none or could not be read. Then the
    newest Reset whose newest frozen board left out more than
    ``BOARD_MAX_UNFINISHED`` members, and how many, both 0 for none, the
    count -1 when it could not be read.
    """
    import psycopg

    from clashlens import reset_acceptance

    url = Path(os.environ["CLASHLENS_DATABASE_URL_FILE"]).read_text().strip()
    readable = datetime.fromtimestamp(int(served), UTC) if int(served) else None
    with psycopg.connect(url) as connection:
        record = reset_acceptance.refresh(
            connection,
            readable_boundary=readable,
            readable_at=datetime.fromtimestamp(int(read_at), UTC) if readable else None,
        )
        connection.commit()
        # The newest board's members still without a result, and those whose
        # day calculation failed for good (board_deadline), so an alert says
        # what the board waits for; a slow count leaves them unknown, as 0.
        waiting, left_out = (0, 0), (0, -1)
        try:
            connection.execute("SET statement_timeout = '5s'")
            waiting = record and connection.execute(
                """
                SELECT count(*) FILTER (WHERE snapshot_status = 'pending'),
                       count(*) FILTER (WHERE snapshot_status = 'failed')
                FROM boundary_publication_generation_members
                WHERE generation_id = (
                    SELECT id FROM boundary_publication_generations
                    WHERE boundary_at = %s ORDER BY generation DESC LIMIT 1)
                """,
                (record["boundary_at"],),
            ).fetchone()
            # Members the deadline left out unfinished (board_deadline), not
            # those whose Reset reading failed, until a rebuilt board has
            # them. 18 ms over 14 Resets' 622 boards on 14 Oct 2026.
            left_out = connection.execute(
                """
                SELECT extract(epoch FROM generation.boundary_at)::bigint, left_out.count
                FROM (
                    SELECT DISTINCT ON (boundary_at) id, boundary_at
                    FROM boundary_publication_generations
                    WHERE snapshot_manifest_id IS NOT NULL
                    ORDER BY boundary_at DESC, generation DESC
                ) AS generation
                CROSS JOIN LATERAL (
                    SELECT count(*) FROM boundary_publication_generation_members AS member
                    WHERE member.generation_id = generation.id
                      AND member.status = 'unavailable'
                      AND member.snapshot_status = 'unavailable'
                      AND NOT EXISTS (
                          SELECT FROM reset_baseline_evidence AS reading
                          WHERE reading.player_id = member.player_id
                            AND reading.boundary_at = generation.boundary_at
                            AND reading.state = 'failed')
                ) AS left_out
                WHERE left_out.count > %s
                ORDER BY generation.boundary_at DESC LIMIT 1
                """,
                (BOARD_MAX_UNFINISHED,),
            ).fetchone() or (0, 0)
        except psycopg.Error:
            connection.rollback()
    if record is None:
        print(0, 0, 0, 0, 0, 0, 0, *left_out)
        return
    epoch = lambda value: 0 if value is None else int(value.timestamp())
    print(
        epoch(record["boundary_at"]),
        record["captured_count"],
        record["collected_count"] + record["not_collected_count"],
        epoch(record["inputs_frozen_at"]),
        epoch(record["readable_at"]),
        *waiting,
        *left_out,
    )


def website_daily_board(origin: str) -> int:
    """The Reset, in Unix seconds, of the Daily leaderboard the website's
    public page shows at its public address ``origin``, or 0 when it shows
    none yet.

    The page shows the newest frozen board, with its Reset under the At Reset
    heading, only once the website has read that board from the API and accepted it,
    so a board the website cannot reach, rejects or fails to show does not
    count. Until 13 Oct 2026 it redirected to the board's own address instead.
    """
    if not origin:
        raise CheckError("No public website address; set CLASHLENS_PUBLIC_ORIGIN")
    try:
        page = request(origin + "/leaderboards/tracked?view=daily&page=1")
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return 0
        raise
    # website/app/routes/tracked-leaderboard.tsx; its unit test pins this markup.
    # The "Leaderboard at" heading before the Oct 2026 redesign still matches, so
    # the website and this check can ship in either order.
    heading = re.search(
        r'(?:<time class="local-time board-reset"'
        r'|<h1 id="leaderboard-title">Leaderboard at <time) [^>]*\bdatetime="([^"]+)"',
        page.decode(errors="replace"),
        re.IGNORECASE,
    )
    if not heading:
        raise CheckError("Daily leaderboard page did not show the board")
    reset = datetime.fromisoformat(heading[1])
    if reset.utcoffset() != timedelta(0) or reset.time().isoformat() != "05:00:00":
        raise CheckError("Daily leaderboard page showed an invalid Reset")
    return int(reset.timestamp())


def completeness_probe() -> None:
    """Run inside the worker container; prints how many recent battlers are untracked.

    Counts players in Legend I battles of the current or previous Legend day
    who are not tracked although their first such battle was saved over an
    hour ago, long enough for discovery to have checked them. Players with a
    saved profile showing a lower tier observed after the time of their
    latest such battle, such as Monday demotions, are left out.

    Keep the inactive sides before looking up reports. OFFSET 0 keeps
    PostgreSQL from turning keyed lookups into joins over all history.
    """
    import psycopg

    url = Path(os.environ["CLASHLENS_DATABASE_URL_FILE"]).read_text().strip()
    with psycopg.connect(url) as connection:
        print(
            connection.execute(
                """
                WITH untracked AS MATERIALIZED (
                    SELECT side.player_id, battle.id, battle.created_at
                    FROM legend_battles AS battle
                    CROSS JOIN LATERAL (VALUES (battle.attacker_player_id),
                                               (battle.defender_player_id))
                        AS side (player_id)
                    CROSS JOIN LATERAL (
                        SELECT 1 FROM players WHERE id = side.player_id AND NOT active OFFSET 0
                    ) AS inactive
                    WHERE battle.ranked_day_start >= date_bin(
                          interval '24 hours', statement_timestamp(),
                          timestamptz '2000-01-01 05:00+00') - interval '24 hours'
                )
                SELECT count(*) FROM (
                    SELECT battle.player_id, max(report.battle_timestamp) AS last_battle_at
                    FROM untracked AS battle
                    CROSS JOIN LATERAL (
                        SELECT battle_timestamp FROM battle_evidence
                        WHERE battle_id = battle.id OFFSET 0
                    ) AS report
                    GROUP BY battle.player_id
                    HAVING min(battle.created_at) < clock_timestamp() - interval '1 hour'
                ) AS seen
                WHERE NOT EXISTS (
                    SELECT 1
                    FROM player_profile_versions AS demoted
                    JOIN player_profile_effects AS demoted_seen
                      ON demoted_seen.profile_version_id = demoted.id
                    WHERE demoted.player_id = seen.player_id
                      AND demoted.eligibility_state = 'ineligible'
                      AND demoted_seen.observed_at > seen.last_battle_at
                    OFFSET 0
                )
                """
            ).fetchone()[0]
        )


def battle_day_probe() -> None:
    """Run inside the worker container; prints how many signs of a battle in
    the wrong day the current and previous Legend days show.

    A report belongs to the day of its stamp less five minutes
    (``domain.BATTLE_DAY_GRACE``): the game lets no new-day attack start until
    about 05:07:20 and every ended-day attack had ended by 05:03:38 at all 11
    Resets from 29 September to 9 October 2026. A day with a 9th attack or
    defense, or a report stamped 05:03:40-05:07:00 after either day's Reset,
    means that window moved.

    Both conditions repeat the predicates of migration 0157's indexes
    exactly, so PostgreSQL starts from those indexes and fetches only the few
    rows they list, of any day, then keeps those of these days. A plan that
    starts from the recent battles or saved days instead read about 164,000
    day versions and 525,000 reports a run in production in December 2026,
    past the alert's 25-second limit.
    """
    import psycopg

    url = Path(os.environ["CLASHLENS_DATABASE_URL_FILE"]).read_text().strip()
    with psycopg.connect(url) as connection:
        print(
            connection.execute(
                """
                WITH since AS NOT MATERIALIZED (
                    SELECT date_bin(interval '24 hours', statement_timestamp(),
                                    timestamptz '2000-01-01 05:00+00')
                           - interval '24 hours' AS day_start
                )
                SELECT (
                    SELECT count(DISTINCT (player_id, ranked_day_start))
                    FROM ranked_day_versions CROSS JOIN since
                    WHERE ranked_day_end > since.day_start
                      AND (attack_count > 8 OR defense_count > 8)
                ) + (
                    SELECT count(*)
                    FROM battle_evidence AS evidence
                    JOIN legend_battles AS battle ON battle.id = evidence.battle_id
                    CROSS JOIN since
                    WHERE battle.ranked_day_start >= since.day_start - interval '24 hours'
                      AND evidence.battle_timestamp >= since.day_start
                      AND evidence.battle_timestamp - date_bin(
                              interval '1 day', evidence.battle_timestamp,
                              timestamptz '2000-01-01 05:00:00+00')
                          BETWEEN interval '3 minutes 40 seconds' AND interval '7 minutes'
                )
                """
            ).fetchone()[0]
        )


def reconcile_probe() -> None:
    """Run inside the worker container; prints the nightly re-check's last
    24 hours: new findings of each check in ``RECONCILE_CHECKS`` order,
    recalculations queued, findings still there after their recalculation,
    then of the findings open now, those whose recalculation failed, and all."""
    import psycopg

    url = Path(os.environ["CLASHLENS_DATABASE_URL_FILE"]).read_text().strip()
    since = "clock_timestamp() - interval '1 day'"
    with psycopg.connect(url) as connection:
        found = dict(connection.execute(
            f"SELECT check_name, count(*) FROM reconcile_findings"
            f" WHERE found_at > {since} GROUP BY check_name").fetchall())
        totals = connection.execute(
            f"SELECT count(*) FILTER (WHERE fix_queued_at > {since}),"
            f" count(*) FILTER (WHERE escalated_at > {since}),"
            " count(*) FILTER (WHERE resolved_at IS NULL AND EXISTS ("
            "SELECT 1 FROM python_processing_jobs_worker AS job"
            " WHERE job.deduplication_key = 'reconcile:pass:' || finding.id"
            " AND job.state IN ('failed', 'cancelled'))),"
            " count(*) FILTER (WHERE resolved_at IS NULL)"
            " FROM reconcile_findings AS finding").fetchone()
    print(*(found.get(name, 0) for name in RECONCILE_CHECKS), *totals)


def reconcile_line(counts: list[int]) -> str:
    found = dict(zip(RECONCILE_CHECKS.values(), counts, strict=False))
    queued, escalated, failed, open_findings = counts[len(found):len(found) + 4]
    return (
        f"Clash Lens nightly re-check, last 24 hours: {sum(found.values())} new problems"
        f" ({', '.join(f'{name} {count}' for name, count in found.items())});"
        f" {queued} recalculations queued; {escalated} still wrong after their"
        f" recalculation; {open_findings} open, {failed} of them with a failed"
        " recalculation. Next step: the operations runbook, Nightly re-check line."
    )


def elapsed_without_reset(start: float, end: float) -> float:
    # More than a day is already far over the ten-minute threshold.
    start = max(start, end - 86400)
    elapsed = max(0, end - start)
    boundary = datetime.fromtimestamp(start, UTC).replace(
        hour=5, minute=0, second=0, microsecond=0
    )
    for offset in (0, 1):
        stop = (boundary + timedelta(days=offset)).timestamp()
        elapsed -= max(0, min(end, stop) - max(start, stop - 300))
    return elapsed


def read_webhook(path: Path) -> str:
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "r") as handle:
            info = os.fstat(handle.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_uid != os.getuid()
            ):
                raise ValueError
            url = handle.read(4096).strip()
        if not re.fullmatch(
            r"https://discord\.com/api/webhooks/[0-9]+/[A-Za-z0-9._-]+(?:\?wait=true)?",
            url,
        ):
            raise ValueError
        return url
    except (OSError, ValueError):
        raise CheckError(
            "Webhook file is missing or invalid; use a service-owned mode-600 Discord webhook file"
        ) from None


def save_state(path: Path, state: dict) -> None:
    fd, temporary = tempfile.mkstemp(prefix=".alerts-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as handle:
            json.dump(state, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


class Incident(StrEnum):
    """Where one alert condition stands, from its entry in alerts.json.

    HEALTHY           no alert open
    ALERT_PENDING     an alert is saved ("pending") but not yet delivered
    ALERTED           the alert was delivered and the problem is still seen
    CLEARING          alerted, and checks have been clear since "clear_since"
    RECOVERY_PENDING  a recovery is saved but not yet delivered

    Each run's findings move it: True (a problem) takes HEALTHY to
    ALERT_PENDING; False (clear) takes ALERTED to CLEARING, and CLEARING to
    RECOVERY_PENDING once clear for RECOVERY_HOLD seconds after the alert
    went out (`hold_recoveries`); True again in CLEARING goes back to
    ALERTED. None (a check that could not run) never recovers an incident:
    it drops "clear_since", so CLEARING goes back to ALERTED and the clear
    time starts over. Delivering to Discord (`deliver`) takes ALERT_PENDING
    to ALERTED and RECOVERY_PENDING to HEALTHY.

    Owner: `run`, one at a time under alerts.lock. Every move is saved to
    alerts.json before Discord is called, so a failed delivery or a crash
    retries the saved one on the next run. The delivered move is saved only
    after Discord answers, so a crash between the post and that save sends
    the same message again on the next run. Time while ./ops had the stack stopped ("resumed_at") never counts
    as clear time.
    """

    HEALTHY = "healthy"
    ALERT_PENDING = "alert_pending"
    ALERTED = "alerted"
    CLEARING = "clearing"
    RECOVERY_PENDING = "recovery_pending"


_PENDING = frozenset({Incident.ALERT_PENDING, Incident.RECOVERY_PENDING})


def incident_state(incident: dict) -> Incident:
    pending = incident.get("pending")
    if pending:
        return Incident.ALERT_PENDING if pending["active"] else Incident.RECOVERY_PENDING
    if not incident["active"]:
        return Incident.HEALTHY
    return Incident.CLEARING if "clear_since" in incident else Incident.ALERTED


class BackupHealth(StrEnum):
    """What one run's `./ops backup-status` says about backups.

    HEALTHY    it passed: the timer is on, the last scheduled backup did not
               fail, every delta has its full backup, the newest is under a
               day old, and change-log archiving is on with uploads on time
    FAILING    it ran and failed: the backup incident opens at once
    UNCHECKED  it could not run or timed out, for under BACKUP_UNCHECKED_HOLD
               seconds since it first could not (or since ./ops last started
               the stack): no finding, so it neither alerts nor recovers
    UNCHECKED_TOO_LONG  it could not run for BACKUP_UNCHECKED_HOLD seconds or
               more: the incident opens, dated from when it first could not

    "backup_failing_since" in alerts.json is when it first could not run; it
    survives restarts, and only HEALTHY clears it. The incident itself then
    follows `Incident`.
    """

    HEALTHY = "healthy"
    FAILING = "failing"
    UNCHECKED = "unchecked"
    UNCHECKED_TOO_LONG = "unchecked_too_long"


BACKUP_UNCHECKED_HOLD = 900
BACKUP_FINDING = {
    BackupHealth.HEALTHY: False,
    BackupHealth.FAILING: True,
    BackupHealth.UNCHECKED: None,
    BackupHealth.UNCHECKED_TOO_LONG: True,
}


def backup_health(passed: bool | None, state: dict, now: float) -> BackupHealth:
    """`passed` is None when the check could not run."""
    if passed is None:
        since = state.setdefault("backup_failing_since", now)
        if now - max(since, state.get("resumed_at", 0)) >= BACKUP_UNCHECKED_HOLD:
            return BackupHealth.UNCHECKED_TOO_LONG
        return BackupHealth.UNCHECKED
    if passed:
        state.pop("backup_failing_since", None)
        return BackupHealth.HEALTHY
    return BackupHealth.FAILING


def hold_recoveries(state: dict, findings: dict[str, bool | None], now: float) -> None:
    """Keep an alerted incident open until RECOVERY_HOLD seconds of clear checks
    after its alert was delivered."""
    for name, active in findings.items():
        incident = state.setdefault("incidents", {}).setdefault(name, {"active": False})
        if incident.get("clear_since", now) < state.get("resumed_at", 0):
            del incident["clear_since"]  # Stopped time is not clear time.
        stage = incident_state(incident)
        if active is False and stage in (
            Incident.ALERT_PENDING, Incident.ALERTED, Incident.CLEARING
        ):
            start = max(
                incident.setdefault("clear_since", now), incident.get("alerted_at", 0)
            )
            if stage is Incident.ALERT_PENDING or now - start < RECOVERY_HOLD:
                findings[name] = None
        else:
            incident.pop("clear_since", None)


def deliver(
    state: dict, findings: dict[str, bool | None], now: float, path: Path, webhook: str
) -> bool:
    failed = False
    incidents = state.setdefault("incidents", {})
    for name, active in findings.items():
        incident = incidents.setdefault(name, {"active": False})
        for _ in range(2):  # Retry saved transition, then report a subsequent recovery.
            if incident_state(incident) not in _PENDING:
                if active is None or active == incident["active"]:
                    break
                if active:
                    incident["since"] = (
                        max(
                            state.get("backup_failing_since", now),
                            state.get("resumed_at", 0),
                        )
                        if name == "backup"
                        else now
                    )
                # A recovery reports when the problem first cleared.
                at = now if active else incident.pop("clear_since", now)
                incident["pending"] = {"active": active, "at": at}
                detail = state.get("details", {}).get(name)
                if active and detail:
                    incident["pending"]["detail"] = detail
                save_state(path, state)
            pending = incident["pending"]
            since = datetime.fromtimestamp(incident["since"], UTC).isoformat()
            at = datetime.fromtimestamp(pending["at"], UTC).isoformat()
            description, step = CONDITIONS[name]
            if pending.get("detail"):
                description += f". {pending['detail']}"
            content = (
                f"Clash Lens alert: {description}. First observed {since}. Next step: {step}."
                if pending["active"]
                else f"Clash Lens recovered at {at}: {description}. Incident first observed {since}. Next step: {step}."
            )
            try:
                request(
                    webhook,
                    payload={"content": content, "allowed_mentions": {"parse": []}},
                )
            except (OSError, ValueError, CheckError):
                print(
                    "alert-check: Discord delivery failed; pending change will retry next run. Check journalctl --user -u clashlens-alert.service",
                    file=sys.stderr,
                )
                failed = True
                break
            incident["active"] = pending["active"]
            if pending["active"]:
                incident["alerted_at"] = time.time()
            del incident["pending"]
            save_state(path, state)
    return not failed


def army_shares(output: str) -> list[list]:
    """``army_types.unnamed_armies`` as its probe prints it."""
    shares = [[str(group), int(attacks), int(other), int(most), str(name)]
              for group, attacks, other, most, name in json.loads(output)]
    if any(attacks <= 0 for _group, attacks, *_counts in shares):
        raise ValueError
    return shares


def observe(
    config: dict, state: dict, now: float, root: Path, send: Callable[[dict], None]
) -> tuple[dict, list[str]]:
    findings = dict.fromkeys(CONDITIONS)
    errors = []
    podman = os.environ.get("PODMAN_BIN", "podman")
    metrics = {}
    metrics_read = False
    try:
        body = request(
            f"http://127.0.0.1:{int(config['health_port'])}/metrics"
        ).decode()
        for line in body.splitlines():
            parts = line.split()
            if len(parts) == 2 and "{" not in parts[0] and not parts[0].startswith("#"):
                value = float(parts[1])
                if not math.isfinite(value) or value < 0:
                    raise ValueError
                metrics[parts[0]] = value
        # The collector answers from its last database sample, which ages
        # while its refresh cannot finish: an old one is unknown, not healthy.
        sampled = metrics.get("clashlens_collector_metrics_sample_timestamp_seconds")
        if sampled is not None and now - sampled > METRICS_MAX_AGE:
            metrics.clear()
            raise ValueError
        age = metrics.get("clashlens_collector_last_success_age_seconds")
        if age is not None:
            state["last_success"] = now - age
        elif "clashlens_collector_active_players" not in metrics:
            raise ValueError
        metrics_read = "clashlens_collector_pending_processing" in metrics
    except (OSError, ValueError, CheckError):
        errors.append(
            "Collector metrics unavailable; fetch-gap clock continues and spool usage is unknown"
        )
    last = max(state.setdefault("last_success", now), state.get("resumed_at", 0))
    findings["tracker"] = elapsed_without_reset(last, now) >= 600
    overdue = metrics.get("clashlens_collector_oldest_due_age_seconds")
    reset_total = metrics.get("clashlens_collector_reset_total")
    reset_terminal = metrics.get("clashlens_collector_reset_terminal")
    if overdue is not None and reset_total is not None and reset_terminal == reset_total:
        findings["collection"] = overdue >= 600
    clock = datetime.fromtimestamp(now, UTC).strftime("%H:%M")
    if metrics_read:
        prefix = "clashlens_collector_"
        recent = []
        for kind, count in (("processing", "processing"), ("upload", "uploads")):
            age = metrics.get(f"{prefix}newest_failed_{kind}_age_seconds")
            if age is None and metrics.get(f"{prefix}failed_{count}") != 0:
                recent.append(None)
            else:
                recent.append(age is not None and age < 86400)
        findings["failures"] = (
            True if True in recent else None if None in recent else False
        )
        for name, kind, limit in (
            ("processing", "processing", 1800),
            ("uploads", "upload", UPLOAD_WAIT),
        ):
            age = metrics.get(f"{prefix}oldest_pending_{kind}_age_seconds")
            findings[name] = None if age is None else age >= limit
        # Daily result calculations are ordinary work with a shorter limit.
        if metrics.get(f"{prefix}oldest_job_reconcile_ranked_day_age_seconds", 0) >= 900:
            findings["processing"] = True
        age, work = max(
            (
                (age, name.removeprefix(f"{prefix}oldest_job_").removesuffix("_age_seconds"))
                for name, age in metrics.items()
                if name.startswith(f"{prefix}oldest_job_")
                and not name.startswith(f"{prefix}oldest_job_build_")
            ),
            default=(0, None),
        )
        state["details"] = {}
        if work:
            state["details"]["processing"] = (
                f"Oldest waiting: {WORK_NAMES.get(work, work)}, {int(age // 60)} minutes"
            )
        jobs, uploads = (metrics.get(f"{prefix}failed_{kind}") for kind in ("processing", "uploads"))
        findings["failed_work"] = None if None in (jobs, uploads) else jobs + uploads > 0
        if findings["failed_work"]:
            oldest = max(
                metrics.get(f"{prefix}oldest_failed_{kind}_age_seconds", 0)
                for kind in ("processing", "upload")
            )
            state["details"]["failed_work"] = (
                f"Outstanding: {int(jobs)} processing jobs and {int(uploads)} raw-response"
                f" uploads; the oldest failed {int(oldest // 3600)} hours ago"
            )

    findings["warning"] = early_warning(metrics if metrics_read else {}, state, clock)

    together = [HEALTH_CONTAINERS]
    def check_health() -> None:
        # Sent before and between the slow checks below: Podman kills about
        # three minutes in, and each slow check may take 25 seconds.
        findings["health"] = health_warning(podman, state, together)
        send({"health": findings["health"]})

    check_health()

    names = (
        ("clashlens_spool_bytes", "max_bytes"),
        ("clashlens_spool_objects", "max_objects"),
    )
    disk_known = all(name in metrics for name, _ in names)
    disk_full = any(
        metrics.get(name, 0) > 0.8 * int(config[cap]) for name, cap in names
    )
    paths = [config["spool_root"]]
    try:
        volume = command(
            [
                podman,
                "volume",
                "inspect",
                "--format",
                "{{.Mountpoint}}",
                "clashlens-postgres-data",
            ]
        )
        if volume.returncode or not volume.stdout.strip():
            raise ValueError
        paths.append(volume.stdout.strip())
    except (OSError, ValueError, subprocess.SubprocessError):
        disk_known = False
    for path in paths:
        try:
            usage = shutil.disk_usage(path)
            disk_full |= usage.used / usage.total > 0.8
        except OSError:
            disk_known = False
    findings["disk"] = True if disk_full else (False if disk_known else None)
    if not disk_known:
        errors.append(
            "Spool or data filesystem usage unavailable; disk alert cannot clear"
        )

    try:
        # No unit-name pattern here: journalctl matches it against every unit
        # in the whole journal, which took over 15 seconds on production.
        result = command(
            [
                os.environ.get("JOURNALCTL_BIN", "journalctl"),
                "--user",
                "--since",
                "1 hour ago",
                "--no-pager",
                "--output=json",
                "--output-fields=USER_UNIT",
                f"MESSAGE_ID={RESTART_MESSAGE}",
            ]
        )
        if result.returncode:
            raise ValueError
        counts: dict[str, int] = {}
        for line in result.stdout.splitlines():
            unit = json.loads(line).get("USER_UNIT", "")
            # Preview units share the prefix but are not production services.
            if re.fullmatch(r"clashlens-(?!preview-)[a-z0-9-]+\.service", unit):
                counts[unit] = counts.get(unit, 0) + 1
        findings["restarts"] = any(count > 3 for count in counts.values())
    except (OSError, ValueError, subprocess.SubprocessError):
        errors.append("Restart history unavailable; run ./ops logs")
    check_health()

    passed: bool | None = None
    try:
        passed = command([str(root / "ops"), "backup-status"], 25).returncode == 0
    except (OSError, subprocess.SubprocessError) as error:
        errors.append(
            "Backup check timed out after 25 seconds; run ./ops backup-status"
            if isinstance(error, subprocess.TimeoutExpired)
            else "Backup check could not run; run ./ops backup-status"
        )
    else:
        if not passed:
            errors.append("Backup check failed; run ./ops backup-status")
    findings["backup"] = BACKUP_FINDING[backup_health(passed, state, now)]
    check_health()

    probe = [
        podman,
        "exec",
        "clashlens-python-api",
        "python",
        "-m",
        "clashlens.alerts",
        "--probe",
    ]
    try:
        findings["reads"] = command(probe, 25).returncode != 0
    except (OSError, subprocess.SubprocessError):
        findings["reads"] = True
    check_health()

    def run_probe(service: str, arguments: list[str], count: int, unavailable: str, read=None):
        try:
            container = f"clashlens-python-{service}"
            result = command([podman, "exec", container, *probe[3:-1], *arguments], 25)
            values = read(result.stdout) if read else [int(value) for value in result.stdout.split()]
            # A newer probe may print more values than this check reads.
            if result.returncode or len(values) < count:
                raise ValueError
        except (OSError, TypeError, ValueError, subprocess.SubprocessError):
            errors.append(f"{unavailable} unavailable; run ./ops logs {service}")
            values = None
        check_health()
        return values

    board = run_probe("api", ["--leaderboard"], 3, "Live Leaderboard freshness")
    # 04:55-05:15 UTC ordinary checks pause while the Reset sweep refreshes
    # every player, normally by 05:10, so only one player over 20 minutes
    # counts. After 05:15 the usual limits hold even if the sweep has not
    # finished: a late sweep leaves live pages stale, which is the problem.
    reset_window = "04:55" <= clock < "05:15"
    if board is None:
        state.pop("leaderboard_stale_since", None)
    elif board[2] > LEADERBOARD_OLDEST or (
        not reset_window and board[0] > LEADERBOARD_STALE_SHARE * board[1]
    ):
        since = max(
            state.setdefault("leaderboard_stale_since", now),
            state.get("resumed_at", 0),
        )
        findings["leaderboard"] = True if now - since >= LEADERBOARD_HOLD else None
    else:
        state.pop("leaderboard_stale_since", None)
        findings["leaderboard"] = False
    # The board counts as readable only once the website's public Daily
    # leaderboard page shows it at the address visitors use.
    try:
        served = website_daily_board(config["public_origin"])
        read_at = int(time.time())
    except Exception:  # noqa: BLE001 - any page failure leaves only this check unknown.
        errors.append("Reset publication status unavailable; run ./ops logs website")
        served = read_at = None
    publication = run_probe("api", ["--publication"], 1, "Reset publication status")
    # The worker's database role writes the Reset's record and reads battles;
    # the API's does neither.
    record = run_probe(
        "worker",
        ["--reset", str(served or 0), str(read_at if served else 0)],
        5,
        "Reset progress",
    )
    findings["reset"], late = reset_stages(record, served, metrics, state, now)
    findings["left_out"] = left_out_warning(record, state)
    if publication is not None:
        findings["publication"] = publication[0] > 0 or late
    elif late:
        findings["publication"] = True

    def slow_probe(argument: str, unavailable: str, count: int = 1, read=None):
        # A failed reading is not kept, so the next check retries it.
        last = state.setdefault("slow_probes", {}).get(argument)
        if last and last["at"] // SLOW_PROBE_INTERVAL == now // SLOW_PROBE_INTERVAL:
            return last["values"]
        values = run_probe("worker", [argument], count, unavailable, read)
        if values is not None:
            state["slow_probes"][argument] = {"at": now, "values": values}
        return values

    completeness = slow_probe("--completeness", "Untracked Legend I battler count")
    if completeness is not None:
        findings["completeness"] = completeness[0] > UNTRACKED_BATTLER_LIMIT
    battle_day = slow_probe("--battle-day", "Battle-day check")
    if battle_day is not None:
        findings["battle_day"] = battle_day[0] > 0
    if armies := slow_probe("--unnamed-armies", "Unnamed army share", 0, army_shares):
        findings["unnamed_armies"] = any(
            other * 100 > OTHER_ARMIES_LIMIT * attacks or most * 100 > UNNAMED_ARMY_LIMIT * attacks
            for _group, attacks, other, most, _name in armies)
        state.setdefault("details", {})["unnamed_armies"] = "Now: " + "; ".join(
            f"{group}: {other:,} of {attacks:,} attacks in Other ({other / attacks:.2%}),"
            f" its most used army {name}, {most:,} ({most / attacks:.2%})"
            for group, attacks, other, most, name in armies)
    today = datetime.fromtimestamp(now, UTC).strftime("%Y-%m-%d")
    if clock >= RECONCILE_LINE_AT and state.get("reconcile_line_day") != today:
        counts = run_probe("worker", ["--reconcile-pass"], len(RECONCILE_CHECKS) + 4,
                           "Nightly re-check counts")
        try:
            if counts is not None:
                request(read_webhook(Path(config["webhook_file"])), payload={
                    "content": reconcile_line(counts), "allowed_mentions": {"parse": []}})
                state["reconcile_line_day"] = today
        except (OSError, ValueError, CheckError):
            errors.append("Nightly re-check line not delivered; the next run retries it")
    # Each unreadable check keeps its own first-failure time; one readable
    # run restarts its ten minutes.
    failing = state.get("monitoring_failing_since", {})
    failing = {error: failing.get(error, now) for error in errors if error in UNREADABLE}
    state["monitoring_failing_since"] = failing
    if failing:
        since = max(min(failing.values()), state.get("resumed_at", 0))
        findings["monitoring"] = True if now - since >= 600 else None
    else:
        findings["monitoring"] = False
    findings.pop("site")
    return findings, errors


def health_warning(podman: str, state: dict, together: list) -> bool | None:
    """Warn before a health-check kill: 7 Oct 2026 had none.

    A kill is its own condition, so an open backlog warning never hides one.
    One call reads all of ``together``, or else each is read alone. A call that
    times out empties it, so a run waits for the one call only once."""
    reasons, health = [], {}
    for names in (*together, *((name,) for name in HEALTH_CONTAINERS)):
        if names[0] in health:
            continue
        try:
            inspect = [podman, "inspect", "--format", HEALTH_FORMAT, *names]
            result, read = command(inspect, 5 if len(names) > 1 else 15), {}
            for name, *values in map(str.split, result.stdout.splitlines()):
                if name == "clashlens-postgres":
                    status, started = values
                    read[name] = time.time() - int(started) if status == "starting" else 0
                else:
                    [read[name]] = map(int, values)
            if result.returncode == 0 and set(read) == set(names):
                health |= read
        except subprocess.TimeoutExpired:
            together.clear()
        except (OSError, ValueError, subprocess.SubprocessError):
            continue
    for name in HEALTH_CONTAINERS[:2]:
        if health.get(name, 0) >= WARNING_HEALTH_STREAK:
            reasons.append(f"{name} failed its last {health[name]} health checks")
    # A database still starting is replaying its change log after a crash; its
    # startup check stops it only once the replay stops advancing.
    if (starting := health.get("clashlens-postgres", 0)) >= WARNING_DATABASE_STARTING:
        reasons.append(
            f"clashlens-postgres has been starting for {int(starting // 60)} minutes,"
            " probably replaying its change log; ./ops logs postgres shows its progress"
        )
    if reasons:
        state.setdefault("details", {})["health"] = "Now: " + "; ".join(reasons)
    return True if reasons else (None if len(health) < len(HEALTH_CONTAINERS) else False)


def reset_stages(
    record: list[int] | None,
    served: int | None,
    metrics: dict,
    state: dict,
    now: float,
) -> tuple[bool | None, bool]:
    """Warn while the latest Reset is behind its 05:30 board target.

    Returns the warning and whether the board missed 05:30. ``record`` is the
    Reset probe's output: the Reset, its captured members, those whose Reset
    collection ended, and when the board's inputs froze and it was first
    readable (0 if not yet). ``served`` is the Reset of the board the website
    shows now, None if it could not be read.
    """
    start = datetime.fromtimestamp(now, UTC).replace(
        hour=5, minute=0, second=0, microsecond=0
    )
    if start.timestamp() > now:
        start -= timedelta(days=1)
    boundary, minutes = int(start.timestamp()), (now - start.timestamp()) / 60
    # Reset work left in the last ten minutes, to project when it finishes.
    remaining = metrics.get("clashlens_collector_reset_work_remaining")
    samples = [sample for sample in state.get("reset_work", []) if now - sample[0] < 600]
    if remaining is not None:
        samples.append([now, remaining])
    state["reset_work"] = samples
    if served == boundary or (record is not None and record[0] == boundary and record[4]):
        return False, False
    # A board that could not be read by 05:30 missed it too.
    late = minutes >= RESET_READABLE_MINUTES
    blocked = []
    if record is not None and record[0] == boundary:
        waiting, failed = (list(record[5:7]) + [0, 0])[:2]
        if waiting:
            blocked.append(f"the board waits for {waiting:,} players' day results" + (
                f", more than the {BOARD_MAX_UNFINISHED} it may publish without at 05:30;"
                " at 06:00 it publishes without them all"
                if waiting > BOARD_MAX_UNFINISHED else ""))
        if failed:
            blocked.append(f"{failed:,} players' day calculations failed for good")
    if late:
        state.setdefault("details", {})["publication"] = (
            f"Now: the {start:%Y-%m-%d} 05:00 UTC board was not readable at 05:30"
            + ("; the website check could not read it" if served is None else "")
            + "".join(f"; {reason}" for reason in blocked)
        )
    if minutes < RESET_COLLECTED_MINUTES:
        return False, late
    if record is None:
        return None, late
    swept, captured, ended, frozen = record[:4]
    reasons, unknown = [], False
    if swept != boundary:
        reasons.append("Reset collection has not started")
    elif ended < captured:
        reasons.append(f"Reset collection has ended for {ended:,} of {captured:,} players")
    if swept == boundary and frozen:
        pass  # Inputs frozen; publication is checked at 05:30.
    elif minutes >= RESET_FROZEN_MINUTES:
        reasons.append("the board's inputs were not frozen by 05:25")
        reasons += blocked
    elif minutes >= RESET_PROJECTED_MINUTES:
        if remaining is None or len(samples) < 2:
            unknown = True
        elif remaining > 0:
            (first_at, first), (last_at, last) = samples[0], samples[-1]
            pace = (first - last) / (last_at - first_at) if last_at > first_at else 0
            finish = now + remaining / pace if pace > 0 else math.inf
            if finish > boundary + RESET_FROZEN_MINUTES * 60:
                when = (
                    f"about {datetime.fromtimestamp(finish, UTC):%H:%M}"
                    if finish < math.inf
                    else "never at the pace of the last few minutes"
                )
                reasons.append(
                    f"{int(remaining):,} Reset jobs are left and would finish {when},"
                    " after the 05:25 input target"
                )
    if reasons:
        state.setdefault("details", {})["reset"] = "Now: " + "; ".join(reasons)
    return (True if reasons else (None if unknown else False)), late


def left_out_warning(record: list[int] | None, state: dict) -> bool | None:
    """Alert while a Reset's newest board left out more than
    ``BOARD_MAX_UNFINISHED`` players whose day was unfinished: past 06:00
    the board publishes without them all (board_deadline). ``record`` is the
    Reset probe's output; an older probe's, without the count, is unknown."""
    if record is None or len(record) < 9 or record[8] < 0:
        return None
    reset, count = record[7:9]
    if count <= BOARD_MAX_UNFINISHED:
        return False
    state.setdefault("details", {})["left_out"] = (
        f"Now: the {datetime.fromtimestamp(reset, UTC):%Y-%m-%d} 05:00 UTC board left"
        f" out {count:,} players"
    )
    return True


def early_warning(metrics: dict, state: dict, clock: str) -> bool | None:
    """Warn before a stalled Reset or a growing backlog."""
    reasons, unknown = [], False
    prefix = "clashlens_collector_"
    age = metrics.get(f"{prefix}oldest_pending_processing_age_seconds")
    limit = WARNING_RESET_OVERDUE if "05:00" <= clock < "07:00" else WARNING_OVERDUE
    if age is None:
        unknown = True
    elif age >= limit:
        reasons.append(f"the oldest overdue job has waited {int(age // 60)} minutes")
    upload = metrics.get(f"{prefix}oldest_pending_upload_age_seconds")
    if upload is None:
        unknown = True
    elif upload >= WARNING_UPLOAD_WAIT:
        reasons.append(
            f"a raw response has waited {int(upload // 60)} minutes to be uploaded"
        )
    # Busy or idle threads do not count: only finished work of the kind waiting.
    for name, waiting in sorted(metrics.items()):
        work = re.fullmatch(f"{prefix}waiting_job_(.+)_age_seconds", name)
        if work is None or waiting < NO_PROGRESS:
            continue
        if f"{prefix}completed_jobs_2m" not in metrics:
            unknown = True
        elif not metrics.get(f"{prefix}completed_job_{work[1]}_2m"):
            reasons.append(
                f"{WORK_NAMES.get(work[1], work[1])} have waited {int(waiting // 60)} minutes"
                " and none finished in the last 2 minutes"
            )
    # Responses saved in the collector's sampled minute, once it is all in 05:00-06:00.
    saved = metrics.get("clashlens_collector_responses_saved_last_minute")
    sampled = metrics.get("clashlens_collector_metrics_sample_timestamp_seconds")
    if "05:00" <= clock < "06:00":
        hours = {datetime.fromtimestamp(t, UTC).hour for t in (sampled - 60, sampled)} if sampled is not None else None
        if saved is None or hours != {5}:
            unknown = True
        elif saved < WARNING_RESET_SAVED_PER_MINUTE:
            reasons.append(f"only {int(saved)} responses a minute were saved in the Reset hour")
    if reasons:
        state.setdefault("details", {})["warning"] = "Now: " + "; ".join(reasons)
    return True if reasons else (None if unknown else False)


def observe_site(
    config: dict, state: dict, now: float, _root: Path | None, _send: Callable
) -> tuple[dict, list[str]]:
    """Alert once the site has failed every check for two minutes."""
    try:
        for url in config["urls"]:
            request(url)
    except (OSError, ValueError, CheckError):
        since = state.setdefault("site_failing_since", now)
        return {"site": True if now - since >= 120 else None}, [
            "Website or health check did not answer"
        ]
    state.pop("site_failing_since", None)
    return {"site": False}, []


def run(config: dict, state_dir: Path, root: Path | None, check=observe) -> int:
    state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    with os.fdopen(
        os.open(
            state_dir / "alerts.lock", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600
        ),
        "w",
    ) as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise CheckError("Another alert check is running") from None
        intent = state_dir / "alert-intent"
        # ./ops writes stopped while it deliberately stops or starts the
        # stack, running once it is up, and failed when an up left it stopped.
        intended = intent.read_text().strip() if intent.exists() else ""
        if intended == "stopped":
            return 0
        webhook = read_webhook(Path(config["webhook_file"]))
        path = state_dir / "alerts.json"
        state = json.loads(path.read_text()) if path.exists() else {}
        now = time.time()
        if intent.exists():
            state["resumed_at"] = intent.stat().st_mtime

        def send(findings: dict) -> None:
            taken = time.time()
            hold_recoveries(state, findings, taken)
            save_state(path, state)
            deliver(state, findings, taken, path, webhook)

        findings, errors = check(config, state, now, root, send)
        if "site" not in findings:  # Not the outside check.
            findings["deploy"] = intended == "failed"
        hold_recoveries(state, findings, now)
        save_state(path, state)
        delivered = deliver(state, findings, now, path, webhook)
        for error in errors:
            print(f"alert-check: {error}", file=sys.stderr)
        return 0 if delivered and not errors else 1


def main() -> int:
    try:
        if sys.argv[1:] == ["--probe"]:
            private_read_probe()
            return 0
        if sys.argv[1:] == ["--leaderboard"]:
            leaderboard_freshness_probe()
            return 0
        if sys.argv[1:] == ["--publication"]:
            publication_probe()
            return 0
        if sys.argv[1:2] == ["--reset"] and len(sys.argv) == 4:
            reset_probe(*sys.argv[2:])
            return 0
        if sys.argv[1:] == ["--completeness"]:
            completeness_probe()
            return 0
        if sys.argv[1:] == ["--battle-day"]:
            battle_day_probe()
            return 0
        if sys.argv[1:] == ["--unnamed-armies"]:
            from clashlens.army_types import unnamed_armies_probe
            unnamed_armies_probe()
            return 0
        if sys.argv[1:] == ["--reconcile-pass"]:
            reconcile_probe()
            return 0
        if sys.argv[1:2] == ["--uptime"] and len(sys.argv) > 4:
            state_dir, webhook, *urls = sys.argv[2:]
            return run(
                {"webhook_file": webhook, "urls": urls},
                Path(state_dir),
                None,
                observe_site,
            )
        state_dir, root, webhook, health, spool, max_bytes, max_objects, origin = sys.argv[1:]
        return run(
            {
                "webhook_file": webhook,
                "health_port": health,
                "public_origin": origin,
                "spool_root": spool,
                "max_bytes": max_bytes,
                "max_objects": max_objects,
            },
            Path(state_dir),
            Path(root),
        )
    except CheckError as error:
        print(f"alert-check: {error}", file=sys.stderr)
    except Exception:  # noqa: BLE001 - never disclose secrets in exception text.
        # Exception strings from HTTP, subprocesses or state may contain secrets.
        print(
            "alert-check: check failed; inspect configuration, state permissions and service journal",
            file=sys.stderr,
        )
    return 1


if __name__ == "__main__":
    sys.exit(main())
