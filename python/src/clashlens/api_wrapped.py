"""Season Wrapped: one player's finished Season told card by card.

Everything comes from saved records. The Season summary
(``player_season_summaries``) gives the 28 days, totals and ranks and is
kept for good; battle detail (daily logs and army records) gives attack
times, armies and opponents only while it is still kept. A card whose
records are gone is left out, never filled with zeros.

League comparisons read every tracked player's summary of the same Season
once and keep the sorted values in memory, per Season (``LeagueFigures``).
"""

from __future__ import annotations

import bisect
import math
from collections import Counter
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from threading import Lock
from time import monotonic
from typing import Any

from . import army_types, season_lists
from .api_db import ApiDatabase
from .api_player_presentation import (
    json_array,
    screen_events,
    summary_bounds_payload,
    withhold_unsupported_entries,
)
from .api_players import NEWEST_PROFILE_JOIN, get_player_season_summary
from .db_rows import text_value
from .domain import (
    RANKED_DAY_DURATION,
    SEASON_DAY_COUNT,
    DomainRuleError,
    allocate_trophies,
)
from .season_history import _LEGEND_I_TIER_ID, page_history_rows

MIN_BATTLES = 8
PERSONA_BATTLES = 56
PERFECT_DAY_GAIN = 320
CORRECTION_WINDOW = timedelta(days=8)
FRESH_SECONDS = 600
SETTLED_SECONDS = 6 * 3600
CACHED_SEASONS = 4
LEAGUE_ARMY_POPULATION = "top-10000"
LATE_HOURS = 3
LEAGUE_WAIT_SECONDS = 5


def _one_decimal(value: float) -> str:
    """One decimal, a tie rounded up as the website's toFixed does, so 16.25
    reads 16.3 in the Legend Persona and on the poster alike."""
    return str(Decimal(value).quantize(Decimal("0.1"), ROUND_HALF_UP))


class LeagueBusy(Exception):
    """Another Season's league comparison is being read."""


def _percent(share: float) -> int:
    """A share as a whole percent, rounded down as the website does, so 199
    of 200 never reads as all of them."""
    return math.floor(share * 100 + 1e-9)


def _star_total(stars: dict[str, Any]) -> int | None:
    values = [stars.get(str(star)) for star in range(4)]
    return None if any(value is None for value in values) else sum(values)


def three_star_rate(stars: dict[str, Any]) -> float | None:
    """Share of attacks with three stars, from attacks with known stars."""
    total = _star_total(stars)
    if total is None or total < MIN_BATTLES:
        return None
    return stars["3"] / total


def held_rate(stars: dict[str, Any]) -> float | None:
    """Share of defenses the attacker did not three-star."""
    total = _star_total(stars)
    if total is None or total < MIN_BATTLES:
        return None
    return (total - stars["3"]) / total


def loss_per_defense(loss: int | None, count: int | None) -> float | None:
    if loss is None or count is None or count < MIN_BATTLES:
        return None
    return loss / count


def final_trophies(tracked: int | None, official: int | None) -> int | None:
    """The game's own Season-end total once saved, else the tracked Day 28 EOD."""
    return official if official is not None else tracked


def _histogram(values: list[float], edges: list[float]) -> list[dict[str, Any]]:
    """Counts between consecutive edges; the first and last buckets also hold
    everything below and above them."""
    counts = [0] * (len(edges) - 1)
    for value in values:
        index = bisect.bisect_right(edges, value) - 1
        counts[min(max(index, 0), len(counts) - 1)] += 1
    return [
        {"from": edges[index], "to": edges[index + 1], "count": count}
        for index, count in enumerate(counts)
    ]


def _trophy_edges(values: list[int]) -> list[float]:
    """Buckets of 50 or 100 trophies from the 1st to the 99th percentile."""
    low = values[int(len(values) * 0.01)]
    high = values[min(len(values) - 1, int(len(values) * 0.99))]
    width = 50 if high - low <= 1200 else 100
    first = math.floor(low / width) * width
    last = max(first + width, math.ceil((high + 1) / width) * width)
    return [float(edge) for edge in range(first, last + 1, width)]


def _rate_edges() -> list[float]:
    return [step / 20 for step in range(21)]


def _loss_edges() -> list[float]:
    return [float(step * 2) for step in range(21)]


class _Distribution:
    """One league figure's sorted values, for percentiles and a histogram."""

    def __init__(self, values: list[float], edges: list[float]) -> None:
        self.values = sorted(values)
        self.edges = edges
        self.histogram = _histogram(self.values, edges) if self.values else []

    def payload(self, yours: float | None, *, lower_is_better: bool = False) -> dict[str, Any] | None:
        if not self.values:
            return None
        count = len(self.values)
        result: dict[str, Any] = {
            "players": count,
            "average": sum(self.values) / count,
            "histogram": self.histogram,
            "yours": yours,
            "beats_percent": None,
            "bucket": None,
        }
        if yours is None:
            return result
        if lower_is_better:
            beaten = count - bisect.bisect_right(self.values, yours)
        else:
            beaten = bisect.bisect_left(self.values, yours)
        result["beats_percent"] = math.floor(100 * beaten / count)
        index = bisect.bisect_right(self.edges, yours) - 1
        result["bucket"] = min(max(index, 0), len(self.histogram) - 1)
        return result


class LeagueFigures:
    """Every tracked player's final trophies, 3-star rate and trophies lost a
    defense for a finished Season, final trophies by the same sweep-then-list
    rule as ``page_history_rows``, kept in memory for at most
    ``CACHED_SEASONS`` Seasons: about 15,000 numbers each, under 2 MB.

    A Season still in its correction week is read again after 10 minutes,
    an older one after 6 hours, so corrected summaries show up without a
    restart. One read runs at a time, so the reads hold one database
    connection between them. Others wait without one, at most
    ``LEAGUE_WAIT_SECONDS``, then raise ``LeagueBusy``; a Season already
    read never waits.
    """

    def __init__(self, clock=monotonic, wait_seconds: float = LEAGUE_WAIT_SECONDS) -> None:
        self._clock = clock
        self._wait_seconds = wait_seconds
        self._lock = Lock()
        self._reading = Lock()
        self._seasons: dict[str, tuple[float, dict[str, _Distribution]]] = {}

    def _kept(self, season_id: str) -> dict[str, _Distribution] | None:
        with self._lock:
            cached = self._seasons.get(season_id)
        return cached[1] if cached is not None and cached[0] > self._clock() else None

    def read(
        self, database: ApiDatabase, season_id: str, season_end: datetime, now: datetime
    ) -> dict[str, _Distribution]:
        """Call this without holding a database connection."""
        if (figures := self._kept(season_id)) is not None:
            return figures
        read = self._reading.acquire(timeout=self._wait_seconds)
        try:
            if (figures := self._kept(season_id)) is not None:
                return figures
            if not read:
                raise LeagueBusy(season_id)
            with database.pool.connection() as connection:
                figures = _league_figures(connection, season_id, season_end)
            settled = now >= season_end + CORRECTION_WINDOW
            expires = self._clock() + (SETTLED_SECONDS if settled else FRESH_SECONDS)
            with self._lock:
                self._seasons.pop(season_id, None)
                self._seasons[season_id] = (expires, figures)
                while len(self._seasons) > CACHED_SEASONS:
                    del self._seasons[next(iter(self._seasons))]
            return figures
        finally:
            if read:
                self._reading.release()


def _league_figures(
    connection: Any, season_id: str, season_end: datetime
) -> dict[str, _Distribution]:
    """Final trophies follow the player page's checks for everyone: a history
    row read before the Season ended is no finish, and a tracked Day 28 whose
    battles are not all there is withheld. Day 28 is only unpacked for
    players without the game's own total."""
    finals: list[float] = []
    offense: list[float] = []
    defense: list[float] = []
    held: list[float] = []
    for row in connection.execute(
        """
        SELECT summary.end_trophies, official.trophies,
               summary.attack_star_0, summary.attack_star_1,
               summary.attack_star_2, summary.attack_star_3,
               summary.defense_star_0, summary.defense_star_1,
               summary.defense_star_2, summary.defense_star_3,
               summary.defense_loss, summary.defense_count,
               CASE WHEN official.trophies IS NULL THEN jsonb_path_query_array(
                   summary.daily_entries, '$[*] ? (@.season_day_number == $day)',
                   jsonb_build_object('day', %s::int)) END
        FROM player_season_summaries AS summary
        LEFT JOIN player_league_history_entries AS history
          ON history.player_id = summary.player_id
         AND history.league_season_id = %s
         AND history.league_tier_id = %s
         AND history.observed_at >= %s
        LEFT JOIN players AS player ON player.id = summary.player_id
        LEFT JOIN season_list_finishes AS finish
          ON finish.normalized_tag = player.normalized_tag
         AND finish.season_end = %s AND %s
        CROSS JOIN LATERAL (
            SELECT CASE WHEN history.league_trophies >= 0 THEN history.league_trophies
                        WHEN history.placement >= 1
                             AND history.placement <> finish.placement THEN NULL
                        ELSE finish.trophies END AS trophies
        ) AS official
        WHERE summary.official_season_id = %s
        """,
        (SEASON_DAY_COUNT, str(int(season_end.timestamp())), _LEGEND_I_TIER_ID,
         season_end, season_end, season_lists.enabled(), season_id),
    ).fetchall():
        unsupported = SEASON_DAY_COUNT in withhold_unsupported_entries(json_array(row[12]))
        final = final_trophies(None if unsupported else row[0], row[1])
        if final is not None:
            finals.append(float(final))
        attack = {str(star): row[2 + star] for star in range(4)}
        defended = {str(star): row[6 + star] for star in range(4)}
        if (rate := three_star_rate(attack)) is not None:
            offense.append(rate)
        if (rate := held_rate(defended)) is not None:
            held.append(rate)
        if (loss := loss_per_defense(row[10], row[11])) is not None:
            defense.append(loss)
    return {
        "final_trophies": _Distribution(
            finals, _trophy_edges(sorted(int(value) for value in finals)) if finals else []
        ),
        "offense": _Distribution(offense, _rate_edges()),
        "held": _Distribution(held, _rate_edges()),
        "defense": _Distribution(defense, _loss_edges()),
    }


def finished_seasons(
    connection: Any, player_id: int, tag: str, now: datetime
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The player's ended Seasons with a saved summary, newest first: those
    whose official in-game final rank is saved, which Wrapped covers, and
    those still waiting for it, which it does not."""
    placed = {
        history["official_season_id"]
        for history in page_history_rows(connection, tag)
        if history["final_placement"] is not None
    }
    ready, waiting = [], []
    for season_id, start, end in connection.execute(
        """
        SELECT official_season_id, season_start, season_end
        FROM player_season_summaries WHERE player_id = %s
        """,
        (player_id,),
    ).fetchall():
        bounds = summary_bounds_payload(text_value(season_id), start, end)
        if bounds["season_end"] is None or datetime.fromisoformat(bounds["season_end"]) > now:
            continue
        season = {
            "official_season_id": text_value(season_id),
            "season_start": bounds["season_start"],
            "season_end": bounds["season_end"],
        }
        (ready if season["official_season_id"] in placed else waiting).append(season)
    for seasons in (ready, waiting):
        seasons.sort(key=lambda season: season["season_end"], reverse=True)
    return ready, waiting


def _day_state(entry: dict[str, Any] | None, kind: str | None) -> str:
    """The Weekly league record decides first. A day is played only when a
    battle is saved for it, and unplayed only when its full log shows none."""
    if kind == "outside":
        return "outside"
    if entry is None:
        return "missing"
    attacks, defenses = entry.get("attack_count"), entry.get("defense_count")
    if attacks or defenses:
        return "played"
    if (attacks, defenses) == (0, 0) and entry.get("net_change") is not None:
        return "unplayed"
    return "missing"


DAY_FIELDS = {
    "net_change": "net_change", "eod": "end_trophies", "eod_change": "eod_change",
    "attack_count": "attack_count", "defense_count": "defense_count",
    "attack_gain": "attack_gain", "defense_loss": "defense_loss",
    "reset_rank": "reset_rank",
}


def _days(summary: dict[str, Any]) -> list[dict[str, Any]]:
    """All 28 days, each saying whether it was played, left unplayed (a
    shield or a day off), outside Legend I, or has no saved result. A day
    outside Legend I carries no numbers, whatever was saved for it."""
    kinds = (summary.get("season_shape") or {}).get("kinds") or []
    saved = {
        entry["season_day_number"]: entry
        for entry in summary["daily_entries"]
        if entry.get("season_day_number") is not None
    }
    days = []
    for number in range(1, SEASON_DAY_COUNT + 1):
        entry = saved.get(number)
        state = _day_state(entry, kinds[number - 1] if len(kinds) >= number else None)
        shown = {} if entry is None or state == "outside" else entry
        days.append({
            "day": number,
            "state": state,
            **{name: shown.get(field) for name, field in DAY_FIELDS.items()},
            "complete": shown.get("state") == "Complete"
            and shown.get("coverage") == "complete",
        })
    return days


def _rhythm(days: list[dict[str, Any]]) -> dict[str, Any]:
    """The Season's highlights, only from played days whose trophies are
    supported: a day with battles missing from its log earns none. ``partial``
    says a day or some of its battles is missing, so every total, average and
    best or worst here is only the recorded one."""
    known = [day for day in days if day["state"] == "played" and day["net_change"] is not None]
    best = max(known, key=lambda day: (day["net_change"], -day["day"]), default=None)
    worst = min(known, key=lambda day: (day["net_change"], day["day"]), default=None)
    gaining = {day["day"] for day in known if day["net_change"] > 0}
    streak = longest = 0
    for day in days:
        streak = streak + 1 if day["day"] in gaining else 0
        longest = max(longest, streak)
    full_defense = [
        day for day in known
        if day["defense_count"] == 8 and day["defense_loss"] is not None
    ]
    best_defense = min(
        full_defense, key=lambda day: (day["defense_loss"], day["day"]), default=None
    )
    return {
        "partial": any(
            day["state"] == "missing" or (day["state"] == "played" and day["net_change"] is None)
            for day in days
        ),
        "best_day": None if best is None else {"day": best["day"], "net_change": best["net_change"]},
        "worst_day": None if worst is None or worst is best
        else {"day": worst["day"], "net_change": worst["net_change"]},
        "longest_positive_streak": longest,
        "perfect_days": [day["day"] for day in known if day["attack_gain"] == PERFECT_DAY_GAIN],
        "played_days": sum(day["state"] == "played" for day in days),
        "unplayed_days": sum(day["state"] == "unplayed" for day in days),
        "missing_days": sum(day["state"] == "missing" for day in days),
        "outside_days": sum(day["state"] == "outside" for day in days),
        "full_attack_days": sum(day["attack_count"] == 8 for day in known),
        "best_defense_day": None if best_defense is None else {
            "day": best_defense["day"], "defenses": 8,
            "trophies_lost": best_defense["defense_loss"],
        },
    }


def _battle_detail(
    connection: Any, player_id: int, season_id: str
) -> dict[str, Any] | None:
    """Every attack's time, in Unix seconds for the viewer's own time zone,
    from the Season's newest saved daily logs; None once they are no longer
    kept."""
    logs = connection.execute(
        """
        SELECT DISTINCT ON (ranked_day_start) ranked_day_end, battles
        FROM api_player_daily_logs
        WHERE player_id = %s AND official_season_id = %s
        ORDER BY ranked_day_start, version DESC
        """,
        (player_id, season_id),
    ).fetchall()
    if not logs:
        return None
    times: list[int] = []
    late = 0
    seen: set[str] = set()
    for day_end, battles in logs:
        attacks, _defenses = screen_events(battles)
        for attack in attacks:
            if attack["battle_id"] in seen:
                continue
            seen.add(attack["battle_id"])
            at = datetime.fromisoformat(attack["battle_timestamp"])
            times.append(int(at.timestamp()))
            if day_end is not None and day_end - timedelta(hours=LATE_HOURS) <= at < day_end:
                late += 1
    return {
        "attack_count": len(times),
        "attack_times": sorted(times),
        "late_attacks": late,
        "late_hours": LATE_HOURS,
    }


def _league_type_rates(connection: Any, season_id: str) -> dict[int, float]:
    """Each army type's three-star rate in the Top 10,000's saved Season. Empty
    when it was counted under other army rules than the player's attacks: a
    finished Season keeps the names it was saved with."""
    row = connection.execute(
        """
        SELECT type_rows FROM army_type_season_summaries
        WHERE official_season_id = %s AND population = %s AND rules_version = %s
        """,
        (season_id, LEAGUE_ARMY_POPULATION, army_types.RULES_VERSION),
    ).fetchone()
    totals: dict[int, list[int]] = {}
    for type_id, _variant, attacks, _one, _two, three, *_rest in (row[0] if row else []):
        total = totals.setdefault(int(type_id), [0, 0])
        total[0] += int(attacks)
        total[1] += int(three)
    return {type_id: three / attacks for type_id, (attacks, three) in totals.items() if attacks}


def _armies(
    connection: Any, player_id: int, season_id: str, season_start: datetime
) -> dict[str, Any] | None:
    """The player's most used army types and Variants on offense, and the
    army type that took most trophies from them on defense."""
    if not army_types.rules_ready(connection):
        return None
    days = {
        number: season_start + (number - 1) * RANKED_DAY_DURATION
        for number in range(1, SEASON_DAY_COUNT + 1)
    }
    rows = army_types.read_type_rows(
        connection, season_id=season_id, days=days, member_ids=[player_id], trophy_range=None,
    )
    by_type: dict[int, list[int]] = {}
    variants: dict[int, Counter[int]] = {}
    for type_id, variant_id, attacks, _one, _two, three, *_rest in rows:
        if type_id == army_types.UNREADABLE:
            continue
        total = by_type.setdefault(type_id, [0, 0])
        total[0] += attacks
        total[1] += three
        variants.setdefault(type_id, Counter())[variant_id] += attacks
    readable = sum(total[0] for total in by_type.values())
    league = _league_type_rates(connection, season_id) if readable else {}
    offense = []
    for type_id, (attacks, three) in sorted(
        by_type.items(), key=lambda item: (-item[1][0], item[0])
    )[:3]:
        names = {variant_id: name for variant_id, name, _items in army_types.VARIANTS.get(type_id, ())}
        top_variant = None
        if names:
            variant_id, used = variants[type_id].most_common(1)[0]
            if variant_id in names:
                top_variant = {"name": names[variant_id], "attacks": used}
        offense.append({
            "type_id": type_id,
            "name": army_types.TYPE_NAMES.get(type_id, f"Type {type_id}"),
            "attacks": attacks,
            "share": attacks / readable,
            "three_star_rate": three / attacks,
            "league_three_star_rate": league.get(type_id),
            "variant": top_variant,
        })
    lost: dict[int, list[int]] = {}
    for _lens, type_id, stars, destruction, battles in army_types.read_type_outcomes(
        connection, season_id=season_id, day_numbers=list(days), lens="defense",
        player_id=player_id,
    ):
        if type_id == army_types.UNREADABLE:
            continue
        try:
            loss = allocate_trophies(stars, destruction).defender_loss
        except DomainRuleError:
            continue
        total = lost.setdefault(type_id, [0, 0, 0])
        total[0] += battles
        total[1] += loss * battles
        total[2] += battles if stars == 3 else 0
    toughest = None
    if lost:
        type_id, (defenses, trophies, triples) = max(
            lost.items(), key=lambda item: (item[1][1], -item[0])
        )
        toughest = {
            "type_id": type_id,
            "name": army_types.TYPE_NAMES.get(type_id, f"Type {type_id}"),
            "defenses": defenses, "trophies_lost": trophies, "three_stars": triples,
        }
    if not offense and toughest is None:
        return None
    return {"offense": offense, "offense_attacks": readable, "toughest_defense": toughest}


def _persona(
    season: dict[str, Any], league: dict[str, Any], detail: dict[str, Any] | None,
    armies: dict[str, Any] | None,
) -> dict[str, Any]:
    """The first playstyle the Season's numbers earn, with the numbers that earned it."""
    rhythm = season["rhythm"]
    recorded = "recorded " if rhythm["partial"] else ""
    attacks = _star_total(season["attack_stars"]) or 0
    defenses = season["totals"]["defense_count"] or 0
    offense = league.get("offense") or {}
    defense = league.get("defense") or {}
    off_beats = offense.get("beats_percent")
    def_beats = defense.get("beats_percent")
    if armies and armies["offense"] and armies["offense_attacks"] >= PERSONA_BATTLES:
        top = armies["offense"][0]
        if top["share"] >= 0.8:
            return {"key": "one_trick", "name": "One-Trick Master",
                    "reason": f"{_percent(top['share'])}% of your {armies['offense_attacks']:,} "
                              f"attacks with a known army used {top['name']}."}
    if def_beats is not None and def_beats >= 85 and defenses >= PERSONA_BATTLES:
        return {"key": "brick_wall", "name": "Brick Wall",
                "reason": f"You lost {_one_decimal(defense['yours'])} trophies a {recorded}defense, "
                          f"fewer than {def_beats}% of players."}
    if off_beats is not None and off_beats >= 85 and attacks >= PERSONA_BATTLES:
        return {"key": "offense_machine", "name": "Offense Machine",
                "reason": f"You tripled {_percent(offense['yours'])}% of {attacks:,} attacks "
                          f"with known stars, "
                          f"more than {off_beats}% of players."}
    if (off_beats is not None and def_beats is not None and off_beats >= 60
            and def_beats <= 25 and attacks >= PERSONA_BATTLES):
        return {"key": "glass_cannon", "name": "Glass Cannon",
                "reason": f"Your 3-star rate beat {off_beats}% of players, "
                          f"your defense only {def_beats}%."}
    eods = {day["day"]: day["eod"] for day in season["days"]}
    start = season["start_trophies"]
    if start is not None and eods.get(21) is not None and eods.get(28) is not None:
        early, late = eods[21] - start, eods[28] - eods[21]
        if late >= 150 and late > early:
            return {"key": "late_surge", "name": "Late Surge",
                    "reason": f"{late:+,} trophies in the last 7 Legend days, "
                              f"against {early:+,} in the first 21."}
    if detail and detail["attack_count"] >= PERSONA_BATTLES:
        share = detail["late_attacks"] / detail["attack_count"]
        if share >= 0.4:
            return {"key": "reset_rusher", "name": "Reset Rusher",
                    "reason": f"{_percent(share)}% of your {detail['attack_count']:,} attacks with "
                              f"a saved time came in the last "
                              f"{LATE_HOURS} hours before Reset."}
    if rhythm["full_attack_days"] >= 24:
        return {"key": "iron_grinder", "name": "Iron Grinder",
                "reason": f"All 8 attacks on {rhythm['full_attack_days']} "
                          f"{recorded or f'of {SEASON_DAY_COUNT} '}Legend days."}
    played = rhythm["played_days"]
    return {"key": "legend", "name": "Legend",
            "reason": f"Played {played} {recorded}Legend day{'s' if played != 1 else ''} "
                      "this Season."}


def get_player_wrapped(
    database: ApiDatabase,
    figures: LeagueFigures,
    tag: str,
    season_id: str | None,
    *,
    now: datetime,
) -> dict[str, Any] | None:
    """The player's Wrapped for ``season_id``, or their newest Season that
    has ended and has its official in-game final rank saved.

    None for an unknown player. Without such a Season, or when ``season_id``
    is still waiting for its official rank, the page has no ``season`` and
    ``waiting`` lists the ended Seasons still waiting. Raises ``LookupError``
    for a Season that is not one of theirs or has not ended.
    """
    with database.pool.connection() as connection:
        player = connection.execute(
            f"""
            SELECT player.id, profile.name, profile.clan
            FROM players AS player
            {NEWEST_PROFILE_JOIN}
            WHERE player.normalized_tag = %s
            """,
            (tag,),
        ).fetchone()
        if player is None:
            return None
        player_id = int(player[0])
        seasons, waiting = finished_seasons(connection, player_id, tag, now)
    result: dict[str, Any] = {
        "kind": "season-wrapped",
        "tag": tag,
        "name": None if player[1] is None else text_value(player[1]),
        "clan": None if player[2] is None else text_value(player[2]),
        "seasons": seasons,
        "waiting": waiting,
        "season": None,
    }
    if season_id is None:
        if not seasons:
            return result
        season_id = seasons[0]["official_season_id"]
    elif any(season["official_season_id"] == season_id for season in waiting):
        return result
    elif not any(season["official_season_id"] == season_id for season in seasons):
        raise LookupError(season_id)
    summary = get_player_season_summary(database, tag, season_id)
    if summary is None or summary.get("source") != "tracked_summary":
        raise LookupError(season_id)
    season_start = datetime.fromisoformat(summary["season_start"])
    season_end = datetime.fromisoformat(summary["season_end"])
    official = summary.get("official_history") or {}
    days = _days(summary)
    totals = {
        key: summary[key] for key in (
            "attack_count", "attack_gain", "attack_three_star_count",
            "defense_count", "defense_loss", "defense_three_star_count",
            "net_trophy_change",
        )
    }
    season = {
        "official_season_id": season_id,
        "season_start": summary["season_start"],
        "season_end": summary["season_end"],
        "coverage_state": summary["coverage_state"],
        "days_observed": summary["days_observed"],
        "start_trophies": summary["start_trophies"],
        "tracked_end_trophies": summary["end_trophies"],
        "official_end_trophies": official.get("eod_trophies"),
        "final_trophies": final_trophies(summary["end_trophies"], official.get("eod_trophies")),
        "official_final_rank": official.get("final_placement"),
        "tracked_final_rank": summary["final_rank"],
        "corrections_open": now < season_end + CORRECTION_WINDOW,
        "totals": totals,
        "attack_stars": summary["attack_stars"],
        "defense_stars": summary["defense_stars"],
        "days": days,
        "rhythm": _rhythm(days),
    }
    distributions = figures.read(database, season_id, season_end, now)
    with database.pool.connection() as connection, connection.transaction():
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        detail = _battle_detail(connection, player_id, season_id)
        armies = _armies(connection, player_id, season_id, season_start)
    league = {
        "final_trophies": distributions["final_trophies"].payload(
            None if season["final_trophies"] is None else float(season["final_trophies"])
        ),
        "offense": distributions["offense"].payload(three_star_rate(summary["attack_stars"])),
        "held": distributions["held"].payload(held_rate(summary["defense_stars"])),
        "defense": distributions["defense"].payload(
            loss_per_defense(totals["defense_loss"], totals["defense_count"]),
            lower_is_better=True,
        ),
    }
    result["season"] = season
    result["league"] = league
    result["detail"] = detail
    result["armies"] = armies
    result["persona"] = _persona(season, league, detail, armies)
    return result

