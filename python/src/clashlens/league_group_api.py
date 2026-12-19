"""The Legend II and III group reader's own key, client and answers.

The reader and the group finder share one API key (``normal-6``, set as
``normal-6=secret`` in ``CLASHLENS_LEAGUE_GROUP_API_KEY``) and one client: at
most ``CLASHLENS_LEAGUE_GROUPS_PER_SECOND`` request starts a second between
them (10 by default and at most; 0 turns both off, the freeze fallback). The
key is never one of Legend I's, whose own limits know nothing of these
requests. The client is a sibling of Legend I's: same API and relay, but its
own four connections and its own provider-outage pause, so its failures never
pause Legend I. Legend I's pause does stop it: ``gate`` refuses every group
request, before it starts, while that pause lasts, while the spool is closed
to new answers, while the collector stops or in the daily quiet hours
(``quiet_hours``). Without a key, with a rate outside 1 to 10, with another
key's label or secret, or without room for its connections in the
collector's relay share, ``collector.group_keys`` and
``collector.group_client`` stay None and nothing here runs; Legend I runs on.

A group answer (``parse_group``) lists up to 100 members in the game's own
order, which is their place, and the attack and defense logs of the member
whose tag asked for it.
"""

from __future__ import annotations

import json
import os
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import TYPE_CHECKING, Any

from .collector_http import GROUP_CONNECTIONS, KeyPool, ProviderFailure, parse_api_keys
from .profile import ProfileParseError, normalize_player_tag
from .spool_health import SpoolState

if TYPE_CHECKING:
    from .collector import Collector

RATE_SETTING = "CLASHLENS_LEAGUE_GROUPS_PER_SECOND"
KEY_SETTING = "CLASHLENS_LEAGUE_GROUP_API_KEY"
KEY_LABEL = "normal-6"
MAX_PER_SECOND = 10
QUIET_FROM = time(4, 30)
QUIET_UNTIL = time(7, 30)
MAX_MEMBERS = 100
_SMALLINT = 32_767


def now() -> datetime:
    return datetime.now(UTC)


def quiet_hours(at: datetime) -> bool:
    """The daily window, 04:30 to 07:30 UTC, around the Reset and its boards."""
    return QUIET_FROM <= at.astimezone(UTC).time() < QUIET_UNTIL


def gate(
    collector: Collector, clock: Callable[[], datetime] = now
) -> Callable[[], Awaitable[None]]:
    """The key pool's last check before each group request starts."""

    async def open_now() -> None:
        if (
            collector.client.provider_outage.active
            or collector.spool_health.state is not SpoolState.WRITABLE
            or collector.stopping.is_set()
            or quiet_hours(clock())
        ):
            raise ProviderFailure("league_groups_paused", retryable=False)

    return open_now


def attach(collector: Collector, clock: Callable[[], datetime] = now) -> None:
    """Give the collector its group key pool and client from the settings."""
    if collector.group_keys is not None:
        return
    try:
        rate = int(os.environ.get(RATE_SETTING, str(MAX_PER_SECOND)))
        keys = parse_api_keys(os.environ.get(KEY_SETTING, ""))
    except ValueError as error:
        _print("refused", error=type(error).__name__)
        return
    if rate == 0 or not keys:
        _print("off")
        return
    if not 0 < rate <= MAX_PER_SECOND or len(keys) != 1:
        _print("refused", error="setting_out_of_range")
        return
    legend_i = (*collector.regular_keys.keys, *collector.interactive_keys.keys)
    if keys[0].label != KEY_LABEL or any(
        key.label == keys[0].label or key.value == keys[0].value for key in legend_i
    ):
        _print("refused", error="not_its_own_key")
        return
    try:
        client = collector.client.sibling(GROUP_CONNECTIONS)
    except ValueError:
        _print("refused", error="relay_share_full")
        return
    collector.group_client = client
    collector.group_keys = KeyPool(
        keys,
        starts_per_second=rate,
        concurrency_per_key=GROUP_CONNECTIONS,
        before_start=gate(collector, clock),
    )
    _print("on", per_second=rate, key=keys[0].label)


def _print(status: str, **fields: Any) -> None:
    print(json.dumps({"event": "league_groups", "status": status, **fields}), flush=True)


class GroupAnswerError(ValueError):
    """A group answer that cannot be read. It saves no read, standings,
    battles or final table; the reader keeps only its bytes."""


@dataclass(frozen=True, slots=True)
class Member:
    tag: str
    name: str
    clan_tag: str | None
    clan_name: str | None
    trophies: int
    attack_wins: int
    attack_losses: int
    defense_wins: int
    defense_losses: int
    place: int
    tied: bool

    @property
    def standing(self) -> tuple[int, int, int, int, int, int, bool]:
        """What a Standings change compares: trophies, place, wins, losses and
        whether another member has the same trophies."""
        return (
            self.trophies, self.place, self.attack_wins, self.attack_losses,
            self.defense_wins, self.defense_losses, self.tied,
        )


@dataclass(frozen=True, slots=True)
class Battle:
    attack: bool
    opponent_tag: str
    battle_at: datetime
    stars: int
    destruction: int
    trophies: int


@dataclass(frozen=True, slots=True)
class GroupAnswer:
    members: tuple[Member, ...]
    battles: tuple[Battle, ...]


def parse_group(body: bytes) -> GroupAnswer:
    try:
        payload = json.loads(body)
        listed = payload["members"]
        logs = [(True, payload.get("attackLogs", [])), (False, payload.get("defenseLogs", []))]
        if not isinstance(listed, list) or not 0 < len(listed) <= MAX_MEMBERS:
            raise GroupAnswerError("members must list 1 to 100 players")
        rows = [_member(entry) for entry in listed]
        battles = tuple(
            _battle(attack, entry)
            for attack, entries in logs
            for entry in _list(entries)
        )
    except GroupAnswerError:
        raise
    except (ValueError, KeyError, TypeError, AttributeError, ProfileParseError) as error:
        raise GroupAnswerError(type(error).__name__) from error
    if len({row["tag"] for row in rows}) != len(rows):
        raise GroupAnswerError("a member is listed twice")
    trophies = Counter(row["trophies"] for row in rows)
    members = tuple(
        Member(**row, place=index + 1, tied=trophies[row["trophies"]] > 1)
        for index, row in enumerate(rows)
    )
    return GroupAnswer(members, battles)


def _member(entry: dict[str, Any]) -> dict[str, Any]:
    clan_tag, clan_name = entry.get("clanTag"), entry.get("clanName")
    if (clan_tag is None) != (clan_name is None):
        raise GroupAnswerError("a member's clan needs both tag and name")
    name = entry["playerName"]
    if not isinstance(name, str) or (clan_name is not None and not isinstance(clan_name, str)):
        raise GroupAnswerError("names must be text")
    return {
        "tag": normalize_player_tag(entry["playerTag"]),
        "name": name,
        "clan_tag": None if clan_tag is None else normalize_player_tag(clan_tag),
        "clan_name": clan_name,
        "trophies": _count(entry["leagueTrophies"], 0, 2**31 - 1),
        "attack_wins": _count(entry["attackWinCount"], 0, _SMALLINT),
        "attack_losses": _count(entry["attackLoseCount"], 0, _SMALLINT),
        "defense_wins": _count(entry["defenseWinCount"], 0, _SMALLINT),
        "defense_losses": _count(entry["defenseLoseCount"], 0, _SMALLINT),
    }


def _battle(attack: bool, entry: dict[str, Any]) -> Battle:
    """One of the asking member's battles. The game writes its time as
    2026-12-14T19:22:53Z, sometimes with milliseconds, unlike the battle
    log's 20261214T192253.000Z."""
    battle_at = datetime.fromisoformat(entry["creationTime"])
    if battle_at.utcoffset() != timedelta(0):
        raise GroupAnswerError("battle times must be in UTC")
    return Battle(
        attack=attack,
        opponent_tag=normalize_player_tag(entry["opponentPlayerTag"]),
        battle_at=battle_at.astimezone(UTC),
        stars=_count(entry["stars"], 0, 3),
        destruction=_count(entry["destructionPercentage"], 0, 100),
        trophies=_count(entry["trophies"], -_SMALLINT - 1, _SMALLINT),
    )


def _list(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        raise GroupAnswerError("logs must be lists")
    return value


def _count(value: Any, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise GroupAnswerError("a number is missing or out of range")
    return value
