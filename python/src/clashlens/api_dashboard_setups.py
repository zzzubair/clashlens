"""Dashboard numbers about what attacks carried: Equipment-pair watch and the
Castle-and-siege toolbox (issue #737).

Equipment-pair watch is how often the Top 10,000's heroes attacked with each
two pieces of equipment over the last 3 or 7 counted Legend days, with how
those attacks ended, how many players used the pair, and its use beside the
same number of days before. The days, the players and when there is nothing to
compare are Field meta movers' (api_dashboard_legends). Two shares are given
because they answer different questions: ``share`` is of all readable attacks,
``hero_share`` of the readable attacks with that hero. Only use is compared
between the two runs, never results.

The Castle-and-siege toolbox is the attackers' own Clan Castle troops together
with the siege machine of the same attack, for the same Top 10,000 or for one
player's own attacks. It says what the army code listed: not the defenders'
castle, not Clan Castle spells, and not that the siege machine was used. A
code that lists no castle troops or no siege machine does not prove the castle
or the slot was empty, so those attacks are counted apart and make no setup.

A group of fewer than MINIMUM_ATTACKS attacks gives its counts without
averages. An army that could not be read counts in ``attacks`` only, and
``disagreements`` counts the attacks the other side reported differently.

On 23 December 2026 the first 2,500 players of a day not in memory took 6
seconds to read for the setups and the pairs' players, in statements of at most
2 seconds, so a whole day can take about 25. A day is read once in the
background and kept, so no request waits for one.
"""

from __future__ import annotations

from array import array
from collections.abc import Callable
from datetime import UTC, datetime
from itertools import chain
from typing import Any, Literal, NamedTuple

from . import army_rank_bands
from .api_dashboard import covered_army_days
from .api_dashboard_legends import (
    FIELD,
    MOVER_DAYS,
    CountedDays,
    SharedRead,
    windows,
)
from .api_db import ApiDatabase
from .api_player_presentation import calendar_payload
from .army_analytics import army_relationships
from .army_decoder import with_unnamed_ids
from .catalog import unit_label
from .db_rows import text_value
from .domain import RANKED_DAY_DURATION, RankedDay, ranked_day_for

MINIMUM_ATTACKS = 30
LONGEST_LIST = 50
_PLAYERS_READ_AT_ONCE = 500

_BOARD = """
SELECT player_id FROM leaderboard_snapshot_entries
WHERE snapshot_id = %s AND position BETWEEN 1 AND 10000
ORDER BY player_id
"""
_ATTACKS = """
FROM army_analytics_battle_facts_with_armies AS fact
WHERE fact.is_current AND fact.lens = 'offense'
  AND fact.official_season_id = (SELECT %s::text)
  AND fact.season_day_number = ANY((SELECT %s::integer[])::integer[])
  AND fact.population_player_id = ANY((SELECT %s::bigint[])::bigint[])
"""
_SETUPS = f"""
SELECT fact.army_state, fact.unresolved_components, fact.cc_troops, fact.siege,
       fact.stars, count(*), sum(fact.destruction_percentage),
       count(*) FILTER (WHERE fact.perspective_disagreement)
{_ATTACKS} GROUP BY 1, 2, 3, 4, 5
"""
_PAIR_PLAYERS = f"""
SELECT fact.army_state, fact.unresolved_components, fact.heroes,
       array_agg(DISTINCT fact.population_player_id)
{_ATTACKS} GROUP BY 1, 2, 3
"""

_Castle = tuple[tuple[str, int], ...]
_Siege = tuple[str, ...]


class _Results(NamedTuple):
    """Attacks by stars, 0 to 3, and their destruction added up."""

    stars: tuple[int, int, int, int]
    destruction: int

    @property
    def attacks(self) -> int:
        return sum(self.stars)


_NONE = _Results((0, 0, 0, 0), 0)


def _add[Key](groups: dict[Key, _Results], key: Key, more: _Results) -> None:
    seen = groups.get(key, _NONE)
    groups[key] = _Results(
        tuple(map(sum, zip(seen.stars, more.stars, strict=True))),
        seen.destruction + more.destruction,
    )


class _PairDay(NamedTuple):
    """One day of the worker's saved totals: each hero's readable attacks,
    and those with each full pair, by "hero|equipment,equipment"."""

    attacks: int
    disagreements: int
    readable: int
    heroes: dict[str, int]
    pairs: dict[str, _Results]


class _Carried(NamedTuple):
    """Attacks by the castle troops and siege machines their codes listed;
    an empty side was not listed."""

    attacks: int
    disagreements: int
    setups: dict[tuple[_Castle, _Siege], _Results]


class _CarriedDay(NamedTuple):
    carried: _Carried
    pair_players: dict[str, array[int]]


def _pair_day(
    connection: Any, _today: RankedDay, number: int, snapshot_id: int
) -> _PairDay | None:
    """None for a day saved in the older format, which the worker counts
    again."""
    saved = [
        army_rank_bands.read_rank_band_totals(
            connection, {number: snapshot_id},
            lens="offense", category=category, population=FIELD,
        )
        for category in ("heroes", "hero-equipment")
    ]
    if None in saved:
        return None
    heroes, pairs = (totals for totals, _digest in saved)
    return _PairDay(
        attacks=heroes["facts"],
        disagreements=heroes["disagreements"],
        readable=heroes["usable"],
        heroes={hero: row[0] for hero, row in heroes["rows"].items()},
        pairs={
            pair: _Results(tuple(row[1:5]), row[6])
            for pair, row in pairs["rows"].items()
        },
    )


def _carried_day(
    connection: Any, today: RankedDay, number: int, snapshot_id: int
) -> _CarriedDay:
    """Read a slice of the board at a time: PostgreSQL then looks up those
    players' attacks instead of scanning the day's, and no statement is long."""
    board = [row[0] for row in connection.execute(_BOARD, (snapshot_id,)).fetchall()]
    reads = [
        (today.official_season_id, [number], board[first:first + _PLAYERS_READ_AT_ONCE])
        for first in range(0, len(board), _PLAYERS_READ_AT_ONCE)
    ]
    carried = _carried(connection, reads)
    players: dict[str, set[int]] = {}
    for read in reads:
        for state, unnamed, heroes, used_by in connection.execute(
            _PAIR_PLAYERS, read
        ).fetchall():
            army = _army(state, unnamed, heroes=heroes)
            for pair in army_relationships(army, "hero-equipment") if army else ():
                players.setdefault(pair, set()).update(used_by)
    return _CarriedDay(
        carried, {pair: array("q", used_by) for pair, used_by in players.items()}
    )


def _army(state: Any, unnamed: Any, **parts: Any) -> dict[str, Any] | None:
    """These parts of an army as the worker counts them, older partial armies
    with the units they kept apart; None for one that could not be read."""
    state = text_value(state)
    if state not in {"decoded", "partial"}:
        return None
    return with_unnamed_ids(
        {"army_state": state, "unresolved_components": unnamed, **parts}
    )


def _carried(
    connection: Any, reads: list[tuple[str, list[int], list[int]]]
) -> _Carried:
    attacks = disagreements = 0
    setups: dict[tuple[_Castle, _Siege], _Results] = {}
    for read in reads:
        for (
            state, unnamed, castle, siege, stars, count, destruction, disagreed
        ) in connection.execute(_SETUPS, read).fetchall():
            attacks += count
            disagreements += disagreed
            army = _army(state, unnamed, cc_troops=castle, siege=siege)
            if army is None:
                continue
            by_stars = [0, 0, 0, 0]
            by_stars[stars] = count
            _add(
                setups,
                (
                    tuple(sorted(
                        (unit, quantity) for unit, quantity, *_ in army["cc_troops"]
                    )),
                    tuple(sorted({unit for unit, *_ in army["siege"]})),
                ),
                _Results(tuple(by_stars), int(destruction)),
            )
    return _Carried(attacks, disagreements, setups)


class SetupDays:
    """Both field reads over each run of days, from one moment of the
    database. Days before the newest run need only the saved totals."""

    def __init__(self) -> None:
        self._pairs = CountedDays(_pair_day)
        self._carried = CountedDays(_carried_day)

    def read(self, database: ApiDatabase, now: datetime) -> dict[str, Any]:
        today = ranked_day_for(now)
        with database.pool.connection() as connection, connection.transaction():
            connection.execute(
                "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
            )
            pairs = self._pairs.newest(connection, today, 2 * max(MOVER_DAYS))
            carried = self._carried.newest(connection, today, max(MOVER_DAYS))
        return {
            str(size): {
                "pairs": _pair_watch(pairs, carried, size),
                "setups": _field_setups(carried, size),
            }
            for size in MOVER_DAYS
        }


def _result(results: _Results, total: int) -> dict[str, Any]:
    attacks = results.attacks
    enough = attacks >= MINIMUM_ATTACKS
    stars = sum(number * count for number, count in enumerate(results.stars))
    return {
        "attacks": attacks,
        "share": attacks / total,
        "star_counts": list(results.stars),
        "average_stars": stars / attacks if enough else None,
        "average_destruction": results.destruction / attacks if enough else None,
    }


def _unit(typed_id: str) -> dict[str, str]:
    return {"id": typed_id, "name": unit_label(typed_id)}


def _pair_watch(
    days: dict[int, _PairDay], carried: dict[int, _CarriedDay], size: int
) -> dict[str, Any] | None:
    """Pairs most used first, those only used before included. ``players`` is
    None unless every day of the run could be read for them.

    A hero's ``without_pair`` attacks listed fewer than two pieces, so they
    are in the hero's attacks and in no pair."""
    if not days:
        return None
    now, before = windows(days, size)
    used, heroes, readable = _added(now)
    earlier = None if before is None else _added(before)
    known = now.keys() <= carried.keys()
    rows = []
    paired: dict[str, int] = {}
    for key in used.keys() | (earlier[0].keys() if earlier else set()):
        hero, _, equipment = key.partition("|")
        results = used.get(key, _NONE)
        paired[hero] = paired.get(hero, 0) + results.attacks
        row = {
            "hero": _unit(hero),
            "equipment": [_unit(item) for item in equipment.split(",")],
            "players": len(set(chain.from_iterable(
                carried[number].pair_players.get(key, ()) for number in now
            ))) if known else None,
            **_result(results, readable),
            "hero_share": _share(results.attacks, heroes.get(hero, 0)),
            "before": None,
            "change": None,
            "hero_change": None,
        }
        if earlier is not None:
            attacks = earlier[0].get(key, _NONE).attacks
            then = {
                "attacks": attacks,
                "share": attacks / earlier[2],
                "hero_share": _share(attacks, earlier[1].get(hero, 0)),
            }
            row["before"] = then
            row["change"] = row["share"] - then["share"]
            if row["hero_share"] is not None and then["hero_share"] is not None:
                row["hero_change"] = row["hero_share"] - then["hero_share"]
        rows.append((-results.attacks, key, row))
    return {
        "now": _coverage(now),
        "before": None if before is None else _coverage(before),
        "heroes": [
            {**_unit(hero), "attacks": attacks,
             "without_pair": attacks - paired.get(hero, 0)}
            for hero, attacks in sorted(
                heroes.items(), key=lambda item: (-item[1], item[0])
            )
        ],
        "rows": [row for *_order, row in sorted(rows, key=lambda row: row[:2])],
    }


def _coverage(days: dict[int, _PairDay]) -> dict[str, Any]:
    return {
        "days": list(days),
        "attacks": sum(day.attacks for day in days.values()),
        "readable_attacks": sum(day.readable for day in days.values()),
        "disagreements": sum(day.disagreements for day in days.values()),
    }


def _share(attacks: int, total: int) -> float | None:
    return attacks / total if total else None


def _added(
    days: dict[int, _PairDay]
) -> tuple[dict[str, _Results], dict[str, int], int]:
    pairs: dict[str, _Results] = {}
    heroes: dict[str, int] = {}
    for day in days.values():
        for pair, results in day.pairs.items():
            _add(pairs, pair, results)
        for hero, attacks in day.heroes.items():
            heroes[hero] = heroes.get(hero, 0) + attacks
    return pairs, heroes, sum(day.readable for day in days.values())


def _field_setups(
    days: dict[int, _CarriedDay], size: int
) -> dict[str, Any] | None:
    if not days:
        return None
    last = max(days)
    chosen = [number for number in days if number > last - size]
    setups: dict[tuple[_Castle, _Siege], _Results] = {}
    for number in chosen:
        for key, results in days[number].carried.setups.items():
            _add(setups, key, results)
    return {"days": chosen, **_toolbox(_Carried(
        sum(days[number].carried.attacks for number in chosen),
        sum(days[number].carried.disagreements for number in chosen),
        setups,
    ))}


def _toolbox(carried: _Carried) -> dict[str, Any]:
    """The setups, the castle troops alone and the siege machines alone, each
    most used first and as shares of the readable attacks."""
    castles: dict[_Castle, _Results] = {}
    sieges: dict[_Siege, _Results] = {}
    for (castle, siege), results in carried.setups.items():
        _add(castles, castle, results)
        _add(sieges, siege, results)
    readable = sum(results.attacks for results in carried.setups.values())
    return {
        "attacks": carried.attacks,
        "readable_attacks": readable,
        "disagreements": carried.disagreements,
        "castle_not_listed": castles.pop((), _NONE).attacks,
        "siege_not_listed": sieges.pop((), _NONE).attacks,
        "setups": _listed(
            {key: results for key, results in carried.setups.items() if all(key)},
            readable, lambda key: {"castle": _castle(key[0]), "siege": _sieges(key[1])},
        ),
        "castles": _listed(castles, readable, lambda key: {"castle": _castle(key)}),
        "sieges": _listed(sieges, readable, lambda key: {"siege": _sieges(key)}),
    }


def _castle(castle: _Castle) -> list[dict[str, Any]]:
    return [{**_unit(unit), "quantity": quantity} for unit, quantity in castle]


def _sieges(siege: _Siege) -> list[dict[str, str]]:
    return [_unit(unit) for unit in siege]


def _listed[Key](
    groups: dict[Key, _Results], readable: int, shown: Callable[[Key], dict[str, Any]]
) -> dict[str, Any]:
    """The LONGEST_LIST most used; ``left_out`` counts the rest."""
    ordered = sorted(groups.items(), key=lambda item: (-item[1].attacks, item[0]))
    rest = ordered[LONGEST_LIST:]
    return {
        "rows": [
            {**shown(key), **_result(results, readable)}
            for key, results in ordered[:LONGEST_LIST]
        ],
        "left_out": {
            "groups": len(rest),
            "attacks": sum(results.attacks for _key, results in rest),
        },
    }


def field_payload(
    shared: SharedRead, database: ApiDatabase, part: Literal["pairs", "setups"],
    days: int, now: datetime,
) -> dict[str, Any]:
    """``part`` is "pairs" or "setups"; it is None before the Season has a
    counted day, and while ``ready`` is false because this Season's first read
    has not finished. ``membership`` is as for Field meta movers."""
    result = shared.ready(database, now)
    return {
        "calendar": calendar_payload(now),
        "ready": result is not None,
        "days": days,
        "population": FIELD,
        "membership": "each-day",
        part: None if result is None else result[str(days)][part],
    }


def get_player_setups(
    database: ApiDatabase, tag: str, *, days: int | Literal["season"], now: datetime
) -> dict[str, Any] | None:
    """One player's own setups over the last ``days`` finished Legend days of
    this Season, or with "season" all of them; None for an unknown tag. The
    answer's ``days`` is how many that is: fewer early in a Season (#736).

    Only the days in ``covered_days`` count: those whose newest saved daily
    log is Complete and shows exactly the attacks and armies in the army
    records, so a corrected day waits until its records are rebuilt. Without one,
    ``setups`` is None, never zeros."""
    ranked_day = ranked_day_for(now)
    finished = ranked_day.day_number - 1
    span = finished if days == "season" else min(int(days), finished)
    with database.pool.connection() as connection, connection.transaction():
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        player = connection.execute(
            "SELECT id FROM players WHERE normalized_tag = %s", (tag,)
        ).fetchone()
        if player is None:
            return None
        covered = covered_army_days(
            connection, int(player[0]),
            [ranked_day.start - offset * RANKED_DAY_DURATION
             for offset in range(span, 0, -1)],
            counted=False, matched=True,
        )
        carried = _carried(connection, [(
            ranked_day.official_season_id,
            [day.day_number for day in covered], [int(player[0])],
        )])
    return {
        "tag": tag,
        "calendar": calendar_payload(now),
        "days": span,
        "covered_days": [day.start.astimezone(UTC).isoformat() for day in covered],
        "setups": _toolbox(carried) if covered else None,
    }
