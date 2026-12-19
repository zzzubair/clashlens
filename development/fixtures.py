"""Local Clash API and disk-archive fixtures used by ``./dev``."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import signal
import tempfile
import threading
from datetime import UTC, datetime, time, timedelta
from email.utils import formatdate
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import pairwise
from pathlib import Path
from statistics import median
from time import monotonic, sleep
from typing import ClassVar
from urllib.parse import parse_qs, unquote, urlsplit

TAG_ALPHABET = "0289PYLQGRJCUV"
BOOTSTRAP_SEASON_START = 1_783_918_800
SEASON_SECONDS = 28 * 24 * 60 * 60
ARCHIVE_BUCKET = "evidence"
ARCHIVE_MARKER_KEY = "clashlens/archive-instance.json"
ARCHIVE_MARKER_BODY = b'{"fixture":"clashlens-dev-archive-v1"}\n'
VERIFY_TOKEN_PREFIX = "VERIFY-"
LOOKUP_TAGS = {"#LQQP": "eligible", "#LQQY": "ineligible", "#LQQG": "uncertain", "#LQQJ": "failed", "#LQQC": "season_zero"}


def encoded_tag(prefix: str, value: int) -> str:
    encoded = ""
    while value:
        value, remainder = divmod(value, len(TAG_ALPHABET))
        encoded = TAG_ALPHABET[remainder] + encoded
    return prefix + encoded.rjust(4, "0")


def tag_for(index: int) -> str:
    if index == 0:
        return "#2PP"
    return encoded_tag("#Q", index)


def tags_for(count: int) -> tuple[str, ...]:
    if count < 1 or count > 13_500:
        raise ValueError("synthetic population must be between 1 and 13500 players")
    return tuple(tag_for(index) for index in range(count))


def current_season_id(now: datetime | None = None) -> int:
    observed = now or datetime.now(UTC)
    elapsed = max(0, int(observed.timestamp()) - BOOTSTRAP_SEASON_START)
    return BOOTSTRAP_SEASON_START + elapsed // SEASON_SECONDS * SEASON_SECONDS


def completed_legend_battle_time(now: datetime | None = None) -> datetime:
    observed = (now or datetime.now(UTC)).astimezone(UTC)
    reset = observed.replace(hour=5, minute=0, second=0, microsecond=0)
    if observed < reset:
        reset -= timedelta(days=1)
    return reset - timedelta(hours=17)


def season_opening_attack_time(now: datetime | None = None) -> datetime | None:
    """When each synthetic player's one attack of a Season's first Legend day
    finished, or None on any other day and in that day's first ten minutes."""
    observed = (now or datetime.now(UTC)).astimezone(UTC)
    season_start = datetime.fromtimestamp(current_season_id(observed), UTC)
    attack_at = season_start + timedelta(minutes=10)
    if not attack_at <= observed < season_start + timedelta(days=1):
        return None
    return attack_at


def legend_trophies(index: int, now: datetime | None = None) -> int:
    observed = (now or datetime.now(UTC)).astimezone(UTC)
    if not 0 <= observed.timestamp() - current_season_id(observed) < 24 * 60 * 60:
        return 7_000 - index % 1_500
    # Every Legend I player restarts the Season on 5,000, and Clash Lens hides
    # first-day trophies that day's battles cannot explain. One attack moves
    # at most 40, so the top 40 stay in a clear order and the rest tie.
    if season_opening_attack_time(observed) is None:
        return 5_000
    return 5_000 + max(0, 40 - index)


def legend_attack(
    index: int, population: tuple[str, ...], battle_at: datetime
) -> dict[str, object]:
    opponent = (index + 1) % len(population)
    return {
        "battleType": "legend",
        "attack": True,
        # Real shape: battleTime is epoch seconds, battleTimestamp the
        # text form; both are present on live Legend entries.
        "battleTime": int(battle_at.timestamp()),
        "battleTimestamp": battle_at.strftime("%Y%m%dT%H%M%S.000Z"),
        "stars": 3,
        "destructionPercentage": 100,
        "opponentPlayerTag": population[opponent],
        "opponentName": f"Synthetic Clasher {opponent + 1:03d}",
        "opponentTownHallLevel": 18,
        "lootedResources": [
            {"resource": "gold", "amount": 525_000},
            {"resource": "elixir", "amount": 525_000},
            {"resource": "darkElixir", "amount": 4_000},
        ],
        "extraLootedResources": [],
        "availableLoot": [
            {"resource": "gold", "amount": 1_000_000},
            {"resource": "elixir", "amount": 1_000_000},
            {"resource": "darkElixir", "amount": 8_000},
        ],
        # A Legend attack saved on 16 November 2026: 4 Dragon Squads.
        "armyShareCode": (
            "h1p9e48_17-2m1p16e4_34-6p17e49_43-7p4e52_60i1x8-1x76d2x70"
            "u4x205-1x188-1x23-2x1s3x120-1x2-3x5-1x9-1x98"
        ),
    }


# Live responses carry many fields Clash Lens ignores. Padding with them keeps
# trial parsing, hashing and disk costs near live traffic, which on 2026-10-01
# averaged about 23 KB per profile and 74 KB per battle log.
_RESOURCES = ("Gold", "Elixir", "DarkElixir", "Gold2", "Elixir2", "Medals")
PROFILE_PADDING = {
    "achievements": [
        {
            "name": f"Synthetic Achievement {index}",
            "stars": 3,
            "value": 1_000 + index,
            "target": 1_000,
            "info": "Synthetic achievement description of typical length",
            "completionInfo": f"Synthetic progress record {index}",
            "village": "home",
        }
        for index in range(62)
    ],
    "troops": [
        {
            "name": f"Synthetic Troop {index}",
            "level": 10,
            "maxLevel": 12,
            "village": "home",
        }
        for index in range(82)
    ],
    "heroEquipment": [
        {
            "name": f"Synthetic Gear {index}",
            "level": 20,
            "maxLevel": 27,
            "village": "home",
        }
        for index in range(42)
    ],
    "spells": [
        {
            "name": f"Synthetic Spell {index}",
            "level": 11,
            "maxLevel": 13,
            "village": "home",
        }
        for index in range(18)
    ],
}
# Defenses won; the collector reads it to spot a defense that moves no trophies.
UNBREAKABLE = {"name": "Unbreakable", "value": 1_767, "village": "home"}
NON_LEGEND_BATTLES = [
    {
        "battleType": "homeVillage",
        "attack": index % 2 == 0,
        "armyShareCode": "h0p9e14_32-1p16e17_48u2x28-2x58-5x80s5x35-2x2",
        "opponentPlayerTag": "#2PP",
        "opponentName": "Synthetic Opponent",
        "opponentTownHallLevel": 17,
        "stars": 2,
        "destructionPercentage": 58,
        "lootedResources": [
            {"name": name, "amount": 10_000 + index} for name in _RESOURCES[:3]
        ],
        "extraLootedResources": [
            {"name": name, "amount": 0} for name in _RESOURCES[:3]
        ],
        "availableLoot": [
            {"name": f"{name}{suffix}", "amount": 0}
            for suffix in ("", "Banked", "Event", "Ore", "Crafting")
            for name in _RESOURCES
        ],
        "battleTime": BOOTSTRAP_SEASON_START - index * 3_600,
        "battleTimestamp": "20260101T000000.000Z",
    }
    # Live logs hold at most 50 entries; trial mutations insert one more.
    for index in range(48)
]


def ranking_payload(tags: tuple[str, ...]) -> dict[str, object]:
    return {
        "items": [
            {
                "tag": tag,
                "name": f"Synthetic Clasher {index + 1:03d}",
                "rank": index + 1,
                "trophies": legend_trophies(index),
                "leagueTier": {"id": 105000036, "name": "Legend I"},
            }
            for index, tag in enumerate(tags[:200])
        ],
        "paging": {"cursors": {}},
    }


def profile_payload(tag: str, index: int) -> dict[str, object]:
    season = current_season_id()
    trophies = legend_trophies(index)
    return {
        "tag": tag,
        "name": f"Synthetic Clasher {index + 1:03d}",
        "expLevel": 250 + index % 40,
        "trophies": trophies,
        "bestTrophies": 7_100 - index % 1_500,
        "leagueTier": {"id": 105000036, "name": "Legend I"},
        "currentLeagueSeasonId": season,
        # Deliberately seven days back: parser v3 must derive the 28-day
        # Legend season rather than trusting this weekly tournament field.
        "previousLeagueSeasonId": season - 7 * 24 * 60 * 60,
        "clan": {"tag": "#2CLAN", "name": "Synthetic Clan"},
        "role": "member",
        "legendStatistics": {
            "legendTrophies": 200 + index % 500,
            "currentSeason": {"trophies": trophies},
        },
        # The collector skips the battle log while these counts stay the same.
        "attackWins": int(season_opening_attack_time() is not None),
        "defenseWins": 0,
        **PROFILE_PADDING,
        "achievements": [*PROFILE_PADDING["achievements"], UNBREAKABLE],
    }


def battle_log_payload(
    tag: str, index: int, population: tuple[str, ...]
) -> dict[str, object]:
    opening_attack_at = season_opening_attack_time()
    if opening_attack_at is None:
        return {
            "items": [
                legend_attack(index, population, completed_legend_battle_time()),
                *NON_LEGEND_BATTLES,
            ]
        }
    # Drop one old entry so a trial mutation still stays within 50.
    return {
        "items": [
            legend_attack(index, population, opening_attack_at),
            legend_attack(index, population, completed_legend_battle_time()),
            *NON_LEGEND_BATTLES[:-1],
        ]
    }


def league_history_payload(index: int) -> dict[str, object]:
    season = current_season_id()
    return {
        "items": [
            {
                # Like the real API: the ended Season is named by its end.
                "leagueSeasonId": str(season),
                "leagueTrophies": 5_812 - index % 400,
                "leagueTierId": 105000036,
                "placement": index % 400 + 1,
                "attackWins": 6,
                "attackLosses": 2,
                "attackStars": 21,
                "defenseWins": 5,
                "defenseLosses": 3,
                "defenseStars": 18,
                "maxBattles": 8,
            }
        ]
    }


def group_tag_for(group: int) -> str:
    return encoded_tag("#G", group)


def group_member_tags(group_tag: str) -> tuple[str, ...]:
    """The 100 members of a synthetic League group named by ``group_tag_for``,
    or none for any other tag."""
    body = group_tag.upper().removeprefix("#G")
    if group_tag.upper() == body or not body or set(body) - set(TAG_ALPHABET):
        return ()
    group = 0
    for character in body:
        group = group * len(TAG_ALPHABET) + TAG_ALPHABET.index(character)
    return tuple(encoded_tag("#R", group * 100 + member) for member in range(100))


def league_group_payload(
    tags: tuple[str, ...], week_start: datetime, asked: str, now: datetime
) -> dict[str, object]:
    """A League group's standings as ``asked`` asks for them. Every half hour
    of the week some members win and lose; the table stops at the week's end.
    A member's answer also holds that member's latest attack and defense, as
    the game writes them; a player outside the group gets the standings
    alone."""
    week_end = week_start + timedelta(days=7)
    halves = int((min(now, week_end) - week_start).total_seconds() // 1800)
    members = []
    for index, tag in enumerate(tags):
        attack_wins = halves * (index % 4) // 16
        defense_losses = halves * (index % 3) // 24
        members.append(
            {
                "playerTag": tag,
                "playerName": f"Synthetic Group Clasher {index + 1:03d}",
                "leagueTrophies": 1_000 + index * 7 % 200 + 30 * (attack_wins - defense_losses),
                "attackWinCount": attack_wins,
                "attackLoseCount": halves // 48,
                "defenseWinCount": halves // 24,
                "defenseLoseCount": defense_losses,
                **({"clanTag": "#2PYLQ", "clanName": "Synthetic Clan"} if index % 2 == 0 else {}),
            }
        )
    members.sort(key=lambda member: (-int(member["leagueTrophies"]), member["playerTag"]))
    asker = tags.index(asked) if asked in tags else None
    battle_at = (week_start + timedelta(minutes=30 * halves - 10)).strftime("%Y-%m-%dT%H:%M:%SZ")
    logs = [] if asker is None or not halves else [
        {
            "opponentPlayerTag": tags[(asker + offset) % len(tags)],
            "opponentName": f"Synthetic Group Clasher {(asker + offset) % len(tags) + 1:03d}",
            "stars": stars,
            "destructionPercentage": destruction,
            "trophies": trophies,
            "creationTime": battle_at,
        }
        for offset, stars, destruction, trophies in ((1, 3, 100, 30), (-1, 2, 81, 12))
    ]
    return {"members": members, "attackLogs": logs[:1], "defenseLogs": logs[1:]}


class QuietHandler(BaseHTTPRequestHandler):
    server_version = "ClashLensDevelopmentFixture/1"
    protocol_version = "HTTP/1.1"

    def log_message(self, _format: str, *_args: object) -> None:
        return

    def send_json(self, status: int, payload: object) -> None:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)


class ClashHandler(QuietHandler):
    """Season lists retain game ranks and trophies, with shortened pages and local tags."""

    season_lists: ClassVar[dict] = json.loads(Path(__file__).with_name("season_lists.json").read_bytes())
    population: tuple[str, ...] = ()
    tag_indexes: ClassVar[dict[str, int]] = {}
    trial_generation: ClassVar[int] = 0
    trial_requests: ClassVar[dict[tuple[str, str], list[float]]] = {}
    trial_lock: ClassVar[threading.Lock] = threading.Lock()
    trial_started_at: ClassVar[float] = 0.0
    # Field-compaction trial knobs: per-tag per-endpoint modes set through
    # /_trial/mutate. "ignored" varies bytes the collector does not read,
    # "relevant" changes a field the fingerprint covers, "non_legend" adds a
    # battle-log entry the Legend filter drops.
    trial_mutations: ClassVar[dict[str, dict[str, str]]] = {}
    trial_mutation_ticks: ClassVar[dict[str, int]] = {}

    @classmethod
    def reset_trial_requests(cls) -> None:
        with cls.trial_lock:
            cls.trial_requests = {}
            cls.trial_mutations = {}
            cls.trial_mutation_ticks = {}
            cls.trial_generation += 1
            cls.trial_started_at = monotonic()

    @classmethod
    def record_trial_request(cls, endpoint: str, tag: str) -> None:
        with cls.trial_lock:
            history = cls.trial_requests.setdefault((endpoint, tag), [])
            history.append(monotonic())
            del history[:-32]

    @classmethod
    def mutation_tick(cls, tag: str) -> int:
        with cls.trial_lock:
            tick = cls.trial_mutation_ticks.get(tag, 0) + 1
            cls.trial_mutation_ticks[tag] = tick
            return tick

    @classmethod
    def mutation_for(cls, tag: str, endpoint: str) -> str | None:
        with cls.trial_lock:
            return cls.trial_mutations.get(tag, {}).get(endpoint)

    @classmethod
    def set_mutations(cls, tag: str, modes: dict[str, str]) -> None:
        allowed = {"ignored", "relevant", "non_legend", "clear"}
        if not modes or any(
            endpoint not in ("profile", "battle_log") or mode not in allowed
            for endpoint, mode in modes.items()
        ):
            raise ValueError("unknown mutation mode")
        with cls.trial_lock:
            current = cls.trial_mutations.setdefault(tag, {})
            for endpoint, mode in modes.items():
                if mode == "clear":
                    current.pop(endpoint, None)
                else:
                    current[endpoint] = mode

    @classmethod
    def trial_summary(cls) -> dict[str, object]:
        summary: dict[str, object] = {"players": len(cls.population)}
        with cls.trial_lock:
            snapshot = {
                key: tuple(history) for key, history in cls.trial_requests.items()
            }
            started_at = cls.trial_started_at
        measured_at = monotonic()
        for endpoint in ("profile", "battle_log", "league_history"):
            histories = [
                history
                for (seen_endpoint, _tag), history in snapshot.items()
                if seen_endpoint == endpoint
            ]
            gaps = [history[0] - started_at for history in histories]
            gaps.extend(
                later - earlier
                for history in histories
                for earlier, later in pairwise(history)
            )
            gaps.extend(measured_at - history[-1] for history in histories)
            summary[endpoint] = {
                "requests": sum(map(len, histories)),
                "revisited_players": sum(len(history) > 1 for history in histories),
                "median_gap_seconds": median(gaps) if gaps else 0,
                "worst_gap_seconds": max(gaps, default=0),
            }
        return summary

    def do_GET(self) -> None:
        path = unquote(urlsplit(self.path).path)
        if path == "/healthz":
            self.send_json(200, {"ok": True, "players": len(self.population)})
            return
        if self.headers.get("Authorization", "").startswith("Bearer ") is False:
            self.send_json(401, {"reason": "accessDenied"})
            return
        if path == "/_trial/stats":
            self.send_json(200, type(self).trial_summary())
            return
        if path == "/v1/locations/global/rankings/players":
            self.send_json(200, ranking_payload(self.population))
            return
        seasons = "/v1/leagues/29000022/seasons/"
        if path == seasons.rstrip("/"):
            self.send_json(200, {"items": [{"id": label} for label in self.season_lists]})
            return
        if path.startswith(seasons):
            query = parse_qs(urlsplit(self.path).query)
            pages = self.season_lists.get(path.removeprefix(seasons), {})
            page = pages.get(query.get("after", [""])[0])
            if page is None or query.get("limit") != ["25000"]:
                self.send_json(404, {"reason": "notFound"})
            else:
                self.send_json(200, page)
            return
        if path.startswith("/v1/leaguegroup/"):
            self.send_league_group(path)
            return
        prefix = "/v1/players/"
        if not path.startswith(prefix):
            self.send_json(404, {"reason": "notFound"})
            return
        suffix = path[len(prefix) :]
        battle_log = suffix.endswith("/battlelog")
        league_history = suffix.endswith("/leaguehistory")
        tag = (
            suffix[: -len("/battlelog")]
            if battle_log
            else suffix[: -len("/leaguehistory")] if league_history else suffix
        )
        index = self.tag_indexes.get(tag.upper())
        lookup = LOOKUP_TAGS.get(tag.upper())
        if lookup is not None:
            if battle_log or league_history:
                self.send_json(200, {"items": [], "paging": {"cursors": {}}})
            else:
                sleep(2)  # Keep first-lookup progress observable in browser checks.
                if lookup == "failed":
                    self.send_json(503, {"reason": "maintenance"})
                else:
                    payload = profile_payload(tag.upper(), 0)
                    payload["name"] = f"Lookup {lookup} Clasher"
                    payload["townHallLevel"] = 1
                    if lookup == "ineligible":
                        payload["leagueTier"] = {"id": 105000035, "name": "Legend II"}
                    elif lookup == "uncertain":
                        payload.pop("leagueTier")
                    elif lookup == "season_zero":
                        # Legend I but no Season, as 1,357 players were on 2026-10-03.
                        # At 5,000 they have not played yet and get a normal page,
                        # so this one shows another total to be explained.
                        payload.update(
                            name="Lookup Season 0 Clasher",
                            trophies=5_123,
                            currentLeagueSeasonId=0,
                        )
                    self.send_json(200, payload)
            return
        if index is None:
            self.send_json(404, {"reason": "notFound"})
        elif battle_log:
            tag = tag.upper()
            type(self).record_trial_request("battle_log", tag)
            payload = battle_log_payload(tag, index, self.population)
            mutation = type(self).mutation_for(tag, "battle_log")
            battle_at = completed_legend_battle_time() + timedelta(minutes=30)
            if mutation == "relevant":
                # Deterministic extra Legend entry: every mutated fetch carries
                # the same fingerprint, so exactly one observation is stored.
                payload["items"].insert(
                    0,
                    {
                        "battleType": "legend",
                        "attack": True,
                        "battleTime": int(battle_at.timestamp()),
                        "battleTimestamp": battle_at.strftime("%Y%m%dT%H%M%S.000Z"),
                        "stars": 2,
                        "destructionPercentage": 80,
                        "opponentPlayerTag": self.population[
                            (index + 2) % len(self.population)
                        ],
                        "opponentName": f"Synthetic Clasher {(index + 2) % len(self.population) + 1:03d}",
                        "opponentTownHallLevel": 18,
                        "lootedResources": [{"resource": "gold", "amount": 400_000}],
                        "armyShareCode": "u1x0-2x1",
                    },
                )
            elif mutation == "non_legend":
                payload["items"].insert(
                    0,
                    {
                        "battleType": "friendly",
                        "attack": True,
                        "battleTime": int(battle_at.timestamp()),
                        "battleTimestamp": battle_at.strftime("%Y%m%dT%H%M%S.000Z"),
                        "stars": 3,
                        "destructionPercentage": 100,
                        "opponentPlayerTag": self.population[
                            (index + 3) % len(self.population)
                        ],
                    },
                )
            elif mutation == "ignored":
                payload["ignoredTrialMarker"] = type(self).mutation_tick(tag)
            if type(self).trial_generation:
                payload["_trialGeneration"] = type(self).trial_generation
            self.send_json(200, payload)
        elif league_history:
            type(self).record_trial_request("league_history", tag.upper())
            self.send_json(200, league_history_payload(index))
        else:
            tag = tag.upper()
            type(self).record_trial_request("profile", tag)
            payload = profile_payload(tag, index)
            mutation = type(self).mutation_for(tag, "profile")
            if mutation == "relevant":
                payload["trophies"] += 1
            elif mutation == "ignored":
                payload["donations"] = type(self).mutation_tick(tag)
                payload["achievements"] = [
                    {"name": "Trial Marker", "value": payload["donations"]},
                    UNBREAKABLE,
                ]
            if type(self).trial_generation:
                payload["_trialGeneration"] = type(self).trial_generation
            self.send_json(200, payload)

    def send_league_group(self, path: str) -> None:
        """Like the game: the asking player's tag is required and the week is
        named by its Monday Reset in Unix seconds and has begun. A player
        outside the group gets its standings without battles."""
        group_tag, _, week = path.removeprefix("/v1/leaguegroup/").partition("/")
        asked = parse_qs(urlsplit(self.path).query).get("playerTag", [""])[0].upper()
        if not asked:
            self.send_json(
                400, {"reason": "badRequest", "message": "Required parameter 'playerTag' missing"}
            )
            return
        now = datetime.now(UTC)
        week_start = datetime.fromtimestamp(int(week), UTC) if week.isdigit() and len(week) <= 10 else None
        if week_start is None or (week_start.weekday(), week_start.time()) != (0, time(5)) or week_start > now:
            self.send_json(500, {"reason": "unknownException"})
            return
        tags = group_member_tags(group_tag)
        if not tags:
            self.send_json(404, {"reason": "notFound"})
            return
        self.send_json(200, league_group_payload(tags, week_start, asked, now))

    def do_POST(self) -> None:
        path = unquote(urlsplit(self.path).path)
        if self.headers.get("Authorization", "").startswith("Bearer ") is False:
            self.send_json(401, {"reason": "accessDenied"})
            return
        if path == "/_trial/reset":
            type(self).reset_trial_requests()
            self.send_json(200, {"ok": True, "generation": type(self).trial_generation})
            return
        if path == "/_trial/mutate":
            try:
                length = int(self.headers.get("Content-Length", "0"))
                request = json.loads(self.rfile.read(length))
                tag = str(request["tag"]).upper()
                modes = request["modes"]
            except (ValueError, KeyError, TypeError):
                self.send_json(400, {"ok": False})
                return
            if tag not in self.tag_indexes:
                self.send_json(404, {"ok": False})
                return
            try:
                type(self).set_mutations(tag, modes)
            except ValueError:
                self.send_json(400, {"ok": False})
                return
            self.send_json(200, {"ok": True})
            return
        prefix = "/v1/players/"
        suffix = "/verifytoken"
        if not path.startswith(prefix) or not path.endswith(suffix):
            self.send_json(404, {"reason": "notFound"})
            return
        tag = path[len(prefix) : -len(suffix)].upper()
        if tag not in self.tag_indexes:
            self.send_json(404, {"reason": "notFound"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length))
        except (ValueError, json.JSONDecodeError):
            self.send_json(400, {"status": "invalid"})
            return
        expected = VERIFY_TOKEN_PREFIX + tag[1:]
        self.send_json(
            200,
            {
                "tag": tag,
                "token": body.get("token"),
                "status": "ok" if body.get("token") == expected else "invalid",
            },
        )


def archive_path(root: Path, raw_path: str) -> Path | None:
    path = unquote(urlsplit(raw_path).path).strip("/")
    bucket, separator, key = path.partition("/")
    if bucket != ARCHIVE_BUCKET:
        return None
    if not separator:
        return root
    parts = key.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        return None
    return root.joinpath(*parts)


def s3_error(handler: BaseHTTPRequestHandler, status: int, code: str) -> None:
    body = f"<Error><Code>{code}</Code></Error>".encode("ascii")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/xml")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    if handler.command != "HEAD":
        handler.wfile.write(body)


class ArchiveHandler(QuietHandler):
    root = Path("/data")

    def do_HEAD(self) -> None:
        self.read_object(include_body=False)

    def do_GET(self) -> None:
        if urlsplit(self.path).path == "/healthz":
            self.send_json(200, {"ok": True})
            return
        self.read_object(include_body=True)

    def read_object(self, *, include_body: bool) -> None:
        target = archive_path(self.root, self.path)
        if target == self.root:
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if target is None or not target.is_file():
            s3_error(self, 404, "NoSuchKey")
            return
        body = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("ETag", f'"{hashlib.md5(body).hexdigest()}"')
        self.send_header("X-Amz-Meta-Sha256", hashlib.sha256(body).hexdigest())
        self.send_header(
            "Last-Modified", formatdate(target.stat().st_mtime, usegmt=True)
        )
        self.end_headers()
        if include_body:
            self.wfile.write(body)

    def do_PUT(self) -> None:
        target = archive_path(self.root, self.path)
        if target is None or target == self.root:
            s3_error(self, 400, "InvalidURI")
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            s3_error(self, 400, "InvalidRequest")
            return
        body = self.rfile.read(length)
        # Consume the upload before refusing it so the next request on this
        # connection does not start with unread bytes from this body.
        # Raw responses stay write-once even without the conditional header.
        if target.exists():
            s3_error(self, 412, "PreconditionFailed")
            return
        content_md5 = self.headers.get("Content-MD5")
        if content_md5 and content_md5 != base64.b64encode(
            hashlib.md5(body).digest()
        ).decode("ascii"):
            s3_error(self, 400, "BadDigest")
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(dir=target.parent, prefix=".upload-")
        try:
            with os.fdopen(descriptor, "wb") as output:
                output.write(body)
                output.flush()
                os.fsync(output.fileno())
            try:
                # A hard link publishes the complete temporary file but fails
                # atomically if another request won the same content address.
                os.link(temporary, target)
            except FileExistsError:
                s3_error(self, 412, "PreconditionFailed")
                return
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        self.send_response(200)
        self.send_header("ETag", f'"{hashlib.md5(body).hexdigest()}"')
        self.send_header("Content-Length", "0")
        self.end_headers()


def serve(handler: type[BaseHTTPRequestHandler], host: str, port: int) -> None:
    # As a container's first process, SIGTERM is ignored unless handled, so
    # stopping the stack would wait out podman's timeout.
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    server = ThreadingHTTPServer((host, port), handler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Clash Lens local-development fixtures"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    for name, default_port in (("clash", 8080), ("archive", 9000)):
        service = subparsers.add_parser(name)
        service.add_argument("--host", default="127.0.0.1")
        service.add_argument("--port", type=int, default=default_port)
    subparsers.choices["clash"].add_argument("--players", type=int, default=200)
    subparsers.choices["archive"].add_argument(
        "--root", type=Path, default=Path("/data")
    )
    manifest = subparsers.add_parser("manifest")
    manifest.add_argument("--players", type=int, required=True)
    manifest.add_argument("--output", type=Path, required=True)
    arguments = parser.parse_args()

    if arguments.command == "manifest":
        body = "".join(f"{tag}\n" for tag in tags_for(arguments.players))
        if (
            arguments.output.exists()
            and arguments.output.read_text(encoding="utf-8") != body
        ):
            raise SystemExit("refusing to replace a different synthetic population")
        arguments.output.parent.mkdir(parents=True, exist_ok=True)
        arguments.output.write_text(body, encoding="utf-8")
        return
    if arguments.command == "clash":
        population = tags_for(arguments.players)
        handler = type(
            "ConfiguredClashHandler",
            (ClashHandler,),
            {
                "population": population,
                "tag_indexes": {tag: i for i, tag in enumerate(population)},
            },
        )
        serve(handler, arguments.host, arguments.port)
        return
    arguments.root.mkdir(parents=True, exist_ok=True)
    marker = arguments.root / ARCHIVE_MARKER_KEY
    marker.parent.mkdir(parents=True, exist_ok=True)
    if not marker.exists():
        marker.write_bytes(ARCHIVE_MARKER_BODY)
    handler = type(
        "ConfiguredArchiveHandler", (ArchiveHandler,), {"root": arguments.root}
    )
    serve(handler, arguments.host, arguments.port)


if __name__ == "__main__":
    main()
