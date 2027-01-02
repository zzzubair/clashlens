"""A crew's boards: Live, Top players, Top attackers, Best and Worst
defenders, and Highest streaks.

Every board reads tracked data whatever date an account joined, and lists
anyone with data in the period; there is no other minimum. Boards only read
the current Season, so each one starts fresh at the Season's first Reset.

The average boards follow the player page's Season summary
(``website/app/lib/battle-statistics.ts``): finished Legend days only, each
recorded battle counted once, trophies divided by the days in the window with
a battle on that side. "Last 7 days" is the last seven finished days of this
Season, so it is shorter in the first week and empty on Day 1. Streaks count
only attacks Clash Lens saw, and today's too except over the last seven days.
Top players is the saved Reset board for today's Reset, in its order. Each
Live row also says what the account has won or lost today so far, as the
dashboard's Legend day card does (``api_player_presentation.net_so_far``).
"""

from __future__ import annotations

from datetime import UTC, datetime
from threading import Lock
from typing import Any

from . import api_crews
from .api_db import ApiDatabase
from .api_leaderboard import _LIVE_ORDER_SQL, _LIVE_PLAYERS_SQL
from .api_player_presentation import (
    battle_id_sort_key,
    json_array,
    net_so_far,
    screen_events,
)
from .api_players import MEMBER_JOINS
from .db_rows import text_value
from .domain import RANKED_DAY_DURATION, ranked_day_for
from .live_board import season_params

PERIODS = ("today", "week", "season")
_WEEK_DAYS = 7

_MEMBERS_SQL = """
-- Each member's day so far, and which saved copies their period comes from.
SELECT player.normalized_tag, log.*
FROM crew_players AS place
JOIN players AS player ON player.id = place.player_id
CROSS JOIN LATERAL (
    SELECT string_agg(day.written, ' ' ORDER BY day.ranked_day_start)
               FILTER (WHERE day.ranked_day_start <= %(last)s),
           max(day.attack_count) FILTER (WHERE day.ranked_day_start = %(today)s),
           max(day.attack_gain) FILTER (WHERE day.ranked_day_start = %(today)s),
           max(day.defense_count) FILTER (WHERE day.ranked_day_start = %(today)s),
           max(day.defense_loss) FILTER (WHERE day.ranked_day_start = %(today)s),
           jsonb_agg(day.partial_reasons) FILTER (WHERE day.ranked_day_start = %(today)s) -> 0
    FROM (
        SELECT DISTINCT ON (saved.ranked_day_start)
               saved.ranked_day_start, saved.attack_count, saved.attack_gain,
               saved.defense_count, saved.defense_loss, saved.partial_reasons,
               saved.id || '.' || saved.xmin AS written
        FROM api_player_daily_logs AS saved
        WHERE saved.player_id = player.id
          AND saved.ranked_day_start >= %(first)s
          AND saved.ranked_day_start <= %(today)s
        ORDER BY saved.ranked_day_start, saved.version DESC
    ) AS day
) AS log
WHERE place.crew_id = %(crew)s
"""

_BATTLES_SQL = """
SELECT DISTINCT ON (daily.player_id, daily.ranked_day_start)
       player.normalized_tag, daily.ranked_day_start, daily.battles
FROM players AS player
JOIN api_player_daily_logs AS daily ON daily.player_id = player.id
WHERE player.normalized_tag = ANY(%(tags)s)
  AND daily.ranked_day_start >= %(first)s
  AND daily.ranked_day_start <= %(last)s
ORDER BY daily.player_id, daily.ranked_day_start, daily.version DESC
"""

# The places on the published Reset board for the Reset at ``%(reset)s``, in
# that board's order. A board whose every publication was withdrawn for a
# recalculation is not shown.
_RESET_BOARD_SQL = """
SELECT player.normalized_tag, entry.trophies
FROM leaderboard_snapshots AS board
JOIN leaderboard_snapshot_entries AS entry ON entry.snapshot_id = board.id
JOIN crew_players AS place ON place.player_id = entry.player_id
JOIN players AS player ON player.id = entry.player_id
WHERE board.snapshot_kind = 'frozen'
  AND board.state = 'published'
  AND board.boundary_at = %(reset)s
  AND (NOT EXISTS (SELECT 1 FROM boundary_publication_generations AS generation
                   WHERE generation.snapshot_id = board.id)
       OR EXISTS (SELECT 1 FROM boundary_publication_generations AS generation
                  WHERE generation.snapshot_id = board.id
                    AND generation.snapshot_state <> 'superseded'))
  AND place.crew_id = %(crew)s
ORDER BY entry.position
"""


class _Day:
    def __init__(self, battles: Any) -> None:
        self.offense, self.defense = screen_events(battles)


class KeptMembers:
    """What the boards say of each member over a period: totals, no battles.
    The last ``MEMBERS`` worked out are kept, about 9 MB. Every visit still
    asks which saved days they come from, and one is used only on the Legend
    day it was worked out and while those are the same rows, unwritten since
    (their ``xmin``), so a day saved again shows on the next visit."""

    MEMBERS = 5_000

    def __init__(self) -> None:
        self._members: dict[tuple[str, str], tuple[Any, datetime, dict[str, Any]]] = {}
        self._lock = Lock()

    def known(self, member: tuple[str, str], source: Any, now: datetime) -> dict[str, Any] | None:
        kept = self._members.get(member)
        return kept[2] if kept is not None and kept[0] == source and kept[1] <= now else None

    def keep(
        self, member: tuple[str, str], source: Any, newest: datetime, totals: dict[str, Any]
    ) -> None:
        with self._lock:
            self._members.pop(member, None)
            self._members[member] = (source, newest, totals)
            if len(self._members) > self.MEMBERS:
                del self._members[next(iter(self._members))]


def _events(
    days: list[_Day], side: str, start: datetime, now: datetime
) -> list[dict[str, Any]]:
    """The days' battles on one side from ``start`` to ``now``, each once."""
    events: dict[str, dict[str, Any]] = {}
    for day in days:
        for event in getattr(day, side):
            if start <= datetime.fromisoformat(event["battle_timestamp"]) <= now:
                events[event["battle_id"]] = event
    return list(events.values())


def _average_row(days: list[_Day], side: str, start: datetime, now: datetime) -> dict[str, Any]:
    """The side's totals, averaged over the days with a battle on that side:
    shielded or unplayed days don't pull the average down. Each battle counts
    once, on the first of ``days`` that holds it."""
    events: dict[str, dict[str, Any]] = {}
    played = 0
    for day in days:
        new = {
            event["battle_id"]: event
            for event in _events([day], side, start, now)
            if event["battle_id"] not in events
        }
        events.update(new)
        played += bool(new)
    return {
        "total": sum(abs(event["trophy_change"]) for event in events.values()),
        "days": played,
        "battles": len(events),
    }


def _streak(attacks: list[dict[str, Any]]) -> dict[str, Any]:
    """The longest run of three-star attacks in a row, and whether the latest
    attack still extends a run that long."""
    best = run = 0
    for attack in sorted(
        attacks,
        key=lambda event: (event["battle_timestamp"], battle_id_sort_key(event["battle_id"])),
    ):
        run = run + 1 if attack["stars"] == 3 else 0
        best = max(best, run)
    return {"best": best, "going": best > 0 and run == best, "attacks": len(attacks)}


def _totals(
    days: dict[datetime, _Day], window: list[datetime], streak_window: list[datetime], now: datetime
) -> dict[str, Any]:
    """A member's row on each board their battles put them on."""
    totals = {}
    window_days = [days[start] for start in window if start in days]
    for side in ("offense", "defense"):
        values = _average_row(window_days, side, window[0], now) if window_days else {"battles": 0}
        if values["battles"]:
            totals[side] = values
    streak_days = [days[start] for start in streak_window if start in days]
    attacks = _events(streak_days, "offense", streak_window[0], now) if streak_days else []
    if attacks:
        totals["streak"] = _streak(attacks)
    return totals


def get_crew_boards(
    database: ApiDatabase,
    account_id: int | None,
    crew_id: str,
    *,
    period: str,
    now: datetime,
    kept: KeptMembers | None = None,
) -> dict[str, Any] | None:
    """The crew's six boards for ``period`` (today, week or season), or None
    for a missing crew. Anyone can read them; ``you`` marks the signed-in
    caller's own accounts."""
    kept = kept or KeptMembers()
    now = now.astimezone(UTC)
    day = ranked_day_for(now)
    today = day.start
    finished = [day.season_start + n * RANKED_DAY_DURATION for n in range(day.day_number - 1)]
    window = {"today": [today], "week": finished[-_WEEK_DAYS:], "season": finished}[period]
    streak_window = [*finished, today] if period == "season" else window
    first = streak_window[0] if streak_window else today
    with database.pool.connection() as connection, connection.transaction():
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        found = api_crews._crew_and_role(connection, crew_id, account_id)
        if found is None:
            return None
        crew_row, _role = found
        places = api_crews._players(
            connection,
            f"crew_players AS member {MEMBER_JOINS} WHERE member.crew_id = %s",
            (crew_row,),
            now,
        )
        tags = [player["tag"] for _owner, player in places]
        live = connection.execute(
            f"""
            SELECT normalized_tag, trophies, observed_at
            FROM ({_LIVE_PLAYERS_SQL}) AS live
            WHERE normalized_tag = ANY(%(tags)s)
            ORDER BY {_LIVE_ORDER_SQL}
            """,
            {"tags": tags, **season_params(now)},
        ).fetchall()
        bounds = {"first": first, "last": streak_window[-1] if streak_window else None}
        totals: dict[str, dict[str, Any]] = {}
        changes: dict[str, int | None] = {}
        unread: dict[str, Any] = {}
        for tag, written, *day_so_far, reasons in connection.execute(
            _MEMBERS_SQL, {"crew": crew_row, "today": today, **bounds}
        ):
            tag = text_value(tag)
            changes[tag] = None if reasons is None else net_so_far(*day_so_far, json_array(reasons))
            if written is None:
                continue
            source = (today, text_value(written))
            known = kept.known((tag, period), source, now)
            if known is None:
                unread[tag] = source
            else:
                totals[tag] = known
        saved: dict[str, dict[datetime, _Day]] = {tag: {} for tag in unread}
        for tag, start, battles in connection.execute(
            _BATTLES_SQL, {"tags": list(unread), **bounds}
        ) if unread else ():
            saved[text_value(tag)][start.astimezone(UTC)] = _Day(battles)
        # A Season's first day has no Reset of its own yet.
        reset_board = (
            connection.execute(_RESET_BOARD_SQL, {"crew": crew_row, "reset": today}).fetchall()
            if finished
            else []
        )

    for tag, days in saved.items():
        totals[tag] = _totals(days, window, streak_window, now)
        newest = max(
            (
                datetime.fromisoformat(event["battle_timestamp"])
                for day in days.values()
                for event in (*day.offense, *day.defense)
            ),
            default=now,
        )
        if newest <= now:
            kept.keep((tag, period), unread[tag], newest, totals[tag])
    players = {player["tag"]: player for _owner, player in places}
    mine = {player["tag"] for owner, player in places if owner == account_id}

    def entry(tag: str, **values: Any) -> dict[str, Any]:
        return {"tag": tag, "name": players[tag]["name"], "you": tag in mine, **values}

    def board(rows: list[dict[str, Any]], reason: str) -> dict[str, Any]:
        """The rows, and why each crew account left off them is missing."""
        listed = {row["tag"] for row in rows}
        missing = []
        for tag, player in players.items():
            if tag in listed:
                continue
            if player["status"] != "tracking":
                why = player["status"]
            else:
                why = reason
            missing.append({"tag": tag, "name": player["name"], "reason": why})
        missing.sort(key=lambda item: ((item["name"] or "").casefold(), item["tag"]))
        return {"rows": rows, "missing": missing}

    def name_key(row: dict[str, Any]) -> tuple[str, str]:
        return (row["name"] or "").casefold(), row["tag"]

    live_rows = [
        entry(
            text_value(tag),
            trophies=int(trophies),
            observed_at=observed_at.astimezone(UTC),
            today_change=changes.get(text_value(tag)),
        )
        for tag, trophies, observed_at in live
    ]
    top_rows = [entry(text_value(tag), trophies=int(trophies)) for tag, trophies in reset_board]

    def rows_of(name: str) -> list[dict[str, Any]]:
        return [entry(tag, **totals[tag][name]) for tag in players if name in totals.get(tag, {})]

    attacked, defended, streak_rows = map(rows_of, ("offense", "defense", "streak"))

    def per_day(row: dict[str, Any]) -> float:
        return row["total"] / row["days"]

    attackers = sorted(
        attacked, key=lambda row: (-per_day(row), -row["days"], *name_key(row))
    )
    best = sorted(
        defended, key=lambda row: (per_day(row), -row["days"], *name_key(row))
    )
    worst = sorted(
        defended, key=lambda row: (-per_day(row), -row["days"], *name_key(row))
    )
    streak_rows.sort(key=lambda row: (-row["best"], not row["going"], *name_key(row)))
    return {
        "kind": "crew-boards",
        "crew_id": crew_id,
        "period": period,
        "season_id": day.official_season_id,
        "day_number": day.day_number,
        "window_days": [start.isoformat() for start in window],
        "today_start": today.isoformat(),
        "boards": {
            "live": board(live_rows, "not_on_live_board"),
            "top": board(top_rows, "no_reset_reading"),
            "attackers": board(
                attackers, "no_attacks_today" if period == "today" else "no_attacks_in_period"
            ),
            "best_defenders": board(
                best, "no_defenses_today" if period == "today" else "no_defenses_in_period"
            ),
            "worst_defenders": board(
                worst, "no_defenses_today" if period == "today" else "no_defenses_in_period"
            ),
            "streaks": board(
                streak_rows, "no_attacks_today" if period == "today" else "no_attacks_in_period"
            ),
        },
    }
