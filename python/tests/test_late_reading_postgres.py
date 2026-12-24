"""End-to-end: a reading long after the Reset can confirm a finished day but
not contradict it.

From 24 to 28 November 2026, 560 finished days whose Reset total was proven
turned Inconsistent for a reading taken over an hour after the Reset. 40
stayed so: a real mismatch of the next day reached back to the finished one,
and 3 of them also dropped their automatic loss, so the next day started too
high (#2YPJG00G8). A settled day is no longer recalculated for a reading
alone (``test_settled_day_postgres.py``), but an opponent's own report of a
next-day battle still recalculates it, and a day whose automatic loss no
reading has confirmed is not settled.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import psycopg
from domain_test_support import domain_database
from reset_scenarios_postgres_support import (
    SEASON,
    Battle,
    Opposed,
    _ranked,
    _story,
    attacks,
    day,
    defenses,
)

from clashlens import reconciliation_db

SETTLED, LOSS_DUE, OPPONENT = "#2QQ", "#8QQ", "#9QQ"


def _at(hour: int, minute: int, second: int = 0) -> datetime:
    return datetime(2026, 10, 7, hour, minute, second, tzinfo=UTC)


def test_the_next_days_mismatch_leaves_a_proven_day_complete(
    database_url: str, archive_server, monkeypatch
) -> None:
    """Both days start at 5,000 after a day of 8 defenses for 10 each, and
    gain 80 over 2 attacks. SETTLED loses 80 over 8 defenses: 5,000.
    LOSS_DUE loses 60 over 6, 5,020, and the game's automatic loss for the
    2 unused slots is 20: the next day starts at 5,000. Their 05:04 Reset
    readings, LOSS_DUE's taken before its loss landed, prove both days.

    - SETTLED attacks for 30 at 07:05. Its 07:33 reading of 5,053 is 23 too
      high, a real mismatch of the new day. Its own log at 07:34 reports the
      attack, which leaves the settled day alone; the opponent's log at
      07:40 reports it too, which recalculates that day.
    - LOSS_DUE reads 5,053 at 07:33 too, which fits nothing, and its log a
      minute later recalculates its day.

    Both finished days stay Complete, LOSS_DUE's next day still starts at
    5,000, and the board does not move. SETTLED's new day, 8 more defenses
    and a Reset reading of 4,973 later, is the one that does not add up.

    Production saves a day minutes after its Reset, but this test runs long
    after its dates, so it dates the two results then."""
    before, start, end = day(1), day(2), day(3)
    calculated: list[tuple[int, datetime]] = []
    calculate = reconciliation_db.recalculate_ranked_day

    def counted(database, connection, **which):
        calculated.append((which["player_id"], which["day_start"]))
        return calculate(database, connection, **which)

    monkeypatch.setattr(reconciliation_db, "recalculate_ranked_day", counted)
    attacked_at, defended_at = _at(7, 5), _at(7, 2, 34)
    tags = (SETTLED, LOSS_DUE)
    with domain_database(database_url) as connection_info:
        story = _story(connection_info, archive_server, monkeypatch, LOSS_DUE)
        story.players[SETTLED] = Opposed(SETTLED, against={attacked_at: OPPONENT})
        story.players[OPPONENT] = Opposed(OPPONENT, [Battle(defended_at, -30, False)],
                                          against={defended_at: SETTLED})
        for tag, used in ((SETTLED, 8), (LOSS_DUE, 6)):
            story.players[tag].battles = [
                *attacks(before, 40, 40), *defenses(before, *[10] * 8),
                *attacks(start, 40, 40), *defenses(start, *[10] * used)]
        story.reset(before, dict.fromkeys(tags, (5000, SEASON)))
        story.reset(start, dict.fromkeys(tags, (5000, SEASON)))
        story.reset(end, {SETTLED: (5000, SEASON), LOSS_DUE: (5020, SEASON)})
        proven = ({tag: story.saved_day(tag, start) for tag in tags},
                  _entries(story.served_board(end)))
        with psycopg.connect(connection_info) as connection:
            connection.execute("UPDATE ranked_day_versions SET created_at = %s"
                               " WHERE ranked_day_start = %s", (_at(5, 10), start))
            ids = dict(connection.execute("SELECT normalized_tag, id FROM players").fetchall())

        story.players[SETTLED].battles.append(Battle(attacked_at, 30, True))
        del calculated[:]
        story.reads(_at(7, 33), {SETTLED: 5053})
        story.run_worker()
        own_report = calculated.count((ids[SETTLED], start))
        story.read(OPPONENT, _at(7, 40))
        story.reads(_at(7, 33), {LOSS_DUE: 5053})
        story.wait(timedelta(hours=1))
        recalculated = {tag: (ids[tag], start) in calculated for tag in tags}
        late = ({tag: story.saved_day(tag, start) for tag in tags},
                _entries(story.served_board(end)))

        story.players[SETTLED].battles += defenses(end + timedelta(hours=4), *[10] * 8)
        story.reset(day(4), {SETTLED: (4973, SEASON)})
        next_day, finished = (story.saved_day(SETTLED, which) for which in (end, start))
        unfinished = story.unfinished_jobs()

    assert unfinished == []
    states = {tag: (saved["state"], saved["end"], saved["next_start"], saved["automatic_loss"])
              for tag, saved in proven[0].items()}
    assert states == {SETTLED: ("Complete", 5000, 5000, None),
                      LOSS_DUE: ("Complete", 5020, 5000, 20)}
    assert proven[1] == {SETTLED: (5000, "confirmed"), LOSS_DUE: (5020, "confirmed")}
    assert (own_report, recalculated) == (0, dict.fromkeys(tags, True))
    assert late == proven
    assert (next_day["state"], next_day["residual"]) == ("Inconsistent", 23)
    assert finished == proven[0][SETTLED]


def _entries(board: dict[str, object] | None) -> dict[str, tuple[int, str]]:
    _ranked(board)
    return {entry["tag"]: (entry["trophies"], entry["confidence"]) for entry in board["entries"]}
