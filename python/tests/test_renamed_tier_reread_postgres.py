"""The re-read of Reset readings judged before the renamed Legend tiers
were read, end to end: saved game data in, a corrected Daily board out.

Between 12:21 and 12:31 UTC on Monday 16 November 2026 the game renamed
Legend I "Legend League I". Until the fix deployed on 18 November at 10:03
UTC, every profile under the new name was kept uncertain, so the 17 and 18
November Reset pairs failed: the Day 15 board published 98 players proven of
12,044, Day 16 454 of 12,076. Those readings stay saved, judged by the old
reader. `./ops failed-items --reread-reset` re-reads them with the fixed one.
See docs/testing.md.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta

import psycopg
import pytest
from domain_test_support import as_api_role, domain_database, text
from reset_scenarios_postgres_support import (
    READ_AFTER,
    SEASON,
    Story,
    _even,
    _story,
    day,
)

from clashlens import api_leaderboard, operator_recovery, profile
from clashlens.api_db import ApiDatabase
from clashlens.cli import main

STEADY = "#9PP"


def test_reset_readings_kept_uncertain_before_the_fix_are_re_read(
    database_url: str, archive_server, monkeypatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """STEADY plays an even day each day and stays at 5,100. From Monday
    afternoon every profile names "Legend League I", and the reader before
    the fix keeps each uncertain, so the Tuesday and Wednesday Reset pairs
    fail and both boards leave STEADY unproven. Once the fixed reader
    re-reads those two Reset readings, Monday and Tuesday save Complete and
    both boards rank STEADY proven at 5,100."""
    season = SEASON + timedelta(days=28)
    sunday, monday, tuesday, wednesday = (day(n, season) for n in (14, 15, 16, 17))
    fixed_reader = profile.RENAMED_LEGEND_TIERS
    with domain_database(database_url) as info:
        story = _story(info, archive_server, monkeypatch, STEADY)
        player = story.players[STEADY]
        player.battles = _even(sunday) + _even(monday) + _even(tuesday)
        story.reset(sunday, {STEADY: (5100, season)})
        story.reset(monday, {STEADY: (5100, season)})
        # The game renames the tier at 12:21; the reader then in production
        # keeps every such profile uncertain.
        monkeypatch.setattr(profile, "RENAMED_LEGEND_TIERS", {})
        player.renamed = True
        for start in (monday, tuesday):
            story.reads(start + timedelta(hours=7, minutes=30), {STEADY: 5100}, season)
            story.reads(start + timedelta(hours=23, minutes=50), {STEADY: 5100}, season)
            story.reset(start + timedelta(days=1), {STEADY: (5100, season)})
            story.reads(start + timedelta(days=1, minutes=20), {STEADY: 5100}, season)
        story.wait(timedelta(hours=1))
        before = _shown(story, season, monday, tuesday)

        # The fix deploys, and an operator re-reads the two Resets' readings.
        monkeypatch.setattr(profile, "RENAMED_LEGEND_TIERS", fixed_reader)
        command = [
            "failed-items", "--database-url", info, "--operator", "ops:zubair",
            "--reread-reset", tuesday.isoformat(), "--reread-reset", wednesday.isoformat(),
            "--reason", "re-read Reset profiles kept uncertain before the tier rename fix",
        ]
        capsys.readouterr()
        assert main(command) == 0
        preview = json.loads(capsys.readouterr().out)
        assert main([*command, "--apply"]) == 0
        applied = json.loads(capsys.readouterr().out)
        story.run_worker()
        capsys.readouterr()
        # Run again, it finds nothing left to re-read.
        assert main([*command, "--apply"]) == 0
        again = json.loads(capsys.readouterr().out)
        # Older Resets' boards rebuild 6 hours after their last build.
        story.wait(timedelta(hours=6))
        unfinished = story.unfinished_jobs()
        after = _shown(story, season, monday, tuesday)

    # Each day saved, then its board as the API serves it: (tag, trophies,
    # confidence) for each entry.
    assert before == {
        monday: ("Partial", [(STEADY, 5100, "uncertain")]),
        tuesday: ("Partial", [(STEADY, 5100, "uncertain")]),
    }
    assert [(entry["readings"], entry["would_enqueue"]) for entry in preview["resets"]] == [
        (1, 1), (1, 1)]
    assert (applied["outcome"], applied["replayed_count"]) == ("replay_enqueued", 2)
    assert [entry["readings"] for entry in again["resets"]] == [0, 0]
    assert unfinished == []
    assert after == {
        monday: ("Complete", [(STEADY, 5100, "confirmed")]),
        tuesday: ("Complete", [(STEADY, 5100, "confirmed")]),
    }


def _shown(story: Story, season: datetime, *days: datetime) -> dict[datetime, tuple]:
    """Each Legend day's saved state and its Daily board's entries as the API
    serves them: (tag, trophies, confidence)."""
    api = ApiDatabase(as_api_role(story.connection_info))
    try:
        return {
            start: (story.saved_day(STEADY, start)["state"], [
                (entry["tag"], entry["trophies"], entry["confidence"])
                for entry in api_leaderboard.get_frozen_leaderboard(
                    api, limit=100, offset=0,
                    official_season_id=str(int(season.timestamp())),
                    season_day_number=(start - season).days + 1,
                )["entries"]
            ])
            for start in days
        }
    finally:
        api.close()


# IDLE never plays, so the game names Season 0 at 5,000; NEW plays first on
# Monday.
IDLE, NEW = "#2PP", "#8PP"


def test_board_members_read_only_under_the_new_name_are_re_read(
    database_url: str, archive_server, monkeypatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Every player is swept at each Reset. IDLE never plays; NEW plays his
    first Legend day on Monday, so no profile of his was accepted before
    the rename. Re-reading the Tuesday and Wednesday Resets' readings, as
    on 18 November, saves NEW's Monday and IDLE's days Complete, yet the
    boards leave both off: a board ranks a player by their newest reading
    before its Reset, and theirs were kept uncertain. On 17 to 19 November
    2026 that left off 2,539, 1,973 and 1,008 players. Run again, the
    re-read also takes those readings, and once the boards rebuild both rank
    proven. A preview saves nothing, and STEADY's readings are never
    re-read beyond his Reset ones."""
    season = SEASON + timedelta(days=28)
    sunday, monday, tuesday, wednesday = (day(n, season) for n in (14, 15, 16, 17))
    fixed_reader = profile.RENAMED_LEGEND_TIERS
    with domain_database(database_url) as info:
        story = _story(info, archive_server, monkeypatch, STEADY, IDLE, NEW)
        story.players[STEADY].battles = _even(sunday) + _even(monday) + _even(tuesday)
        story.players[NEW].battles = _even(monday) + _even(tuesday)
        unplayed = {IDLE: (5000, None), NEW: (5000, None)}
        story.reset(sunday, {STEADY: (5100, season), **unplayed})
        story.reset(monday, {STEADY: (5100, season), **unplayed})
        # The game renames the tier at 12:21; the reader then in production
        # keeps every such profile uncertain.
        monkeypatch.setattr(profile, "RENAMED_LEGEND_TIERS", {})
        for player in story.players.values():
            player.renamed = True
        for start in (monday, tuesday):
            for minutes in (7 * 60 + 30, 23 * 60 + 50):
                story.reads(start + timedelta(minutes=minutes),
                            {STEADY: 5100, NEW: 5000}, season)
                story.reads(start + timedelta(minutes=minutes), {IDLE: 5000}, None)
            story.reset(start + timedelta(days=1), {
                STEADY: (5100, season), IDLE: (5000, None), NEW: (5000, season)})
        story.wait(timedelta(hours=1))

        # The fix deploys. On 18 November the re-read took only the Reset
        # pairs' readings.
        monkeypatch.setattr(profile, "RENAMED_LEGEND_TIERS", fixed_reader)
        command = [
            "failed-items", "--database-url", info, "--operator", "ops:zubair",
            "--reread-reset", tuesday.isoformat(), "--reread-reset", wednesday.isoformat(),
            "--reason", "re-read profiles kept uncertain before the tier rename fix",
        ]
        left_off = getattr(operator_recovery, "_LEFT_OFF_READINGS", None)
        monkeypatch.setattr(operator_recovery, "_LEFT_OFF_READINGS",
                            "SELECT %(reset)s::text::bigint WHERE false", raising=False)
        assert main([*command, "--apply"]) == 0
        story.run_worker()
        # Older Resets' boards rebuild 6 hours after their last build.
        story.wait(timedelta(hours=6))
        monkeypatch.setattr(operator_recovery, "_LEFT_OFF_READINGS", left_off, raising=False)
        before = _boards(story, season, tuesday, wednesday)

        capsys.readouterr()
        saved = _saved(info)
        assert main(command) == 0
        preview = json.loads(capsys.readouterr().out)
        after_preview = _saved(info)
        assert main([*command, "--apply"]) == 0
        # The re-reads alone: the days they recalculate, and the board
        # corrections a changed day starts, wait. NEW's first, then IDLE's.
        boards = ["republish-current-season", "--database-url", info,
                  "--season", str(int(season.timestamp())), "--boards"]
        listed = []
        for tag in (NEW, IDLE):
            story.run_jobs(*_replay_jobs(info, tag))
            capsys.readouterr()
            assert main([*boards, "preview"]) == 0
            listed.append([(board["boundary_at"], board["profiles_accepted"]) for board in
                           json.loads(capsys.readouterr().out.splitlines()[-1])["boards"]])
        assert main([*boards, "queue"]) == 0
        story.wait(timedelta(hours=6))
        unfinished = story.unfinished_jobs()
        after = _boards(story, season, tuesday, wednesday)
        re_read = _re_read(info)

    # Each day saved for (IDLE, NEW), then its board's entries.
    assert before == {
        monday: (("Complete", "Complete"), [(STEADY, 5100, "confirmed")]),
        tuesday: (("Complete", "Complete"), [(NEW, 5000, "confirmed"),
                                             (STEADY, 5100, "confirmed")]),
    }
    assert unfinished == []
    assert after == {
        monday: (("Complete", "Complete"), [
            (IDLE, 5000, "confirmed"), (NEW, 5000, "confirmed"), (STEADY, 5100, "confirmed")]),
        tuesday: (("Complete", "Complete"), [
            (IDLE, 5000, "confirmed"), (NEW, 5000, "confirmed"), (STEADY, 5100, "confirmed")]),
    }
    assert [(entry["readings"], entry["left_off_readings"], entry["would_enqueue"])
            for entry in preview["resets"]] == [(0, 2, 2), (0, 1, 1)]
    assert after_preview == saved
    # Tuesday's board now ranks NEW by his re-read Monday reading, then both
    # boards IDLE at 5,000 by his.
    assert listed == [
        [(tuesday.isoformat(), 1)],
        [(tuesday.isoformat(), 1), (wednesday.isoformat(), 0)],
    ]
    # Each player's readings re-read: their Reset readings, and the last
    # before each Reset of those the boards left off.
    resets = [tuesday + READ_AFTER, wednesday + READ_AFTER]
    assert re_read == {
        STEADY: resets,
        IDLE: [tuesday - timedelta(minutes=10), *resets[:1],
               wednesday - timedelta(minutes=10), *resets[1:]],
        NEW: [tuesday - timedelta(minutes=10), *resets],
    }


def _boards(story: Story, season: datetime, *resets: datetime) -> dict[datetime, tuple]:
    """For each Reset, the states saved for IDLE's and NEW's day it ended,
    and its Daily board as the API serves it: (tag, trophies, confidence)
    for each entry, by tag."""
    api = ApiDatabase(as_api_role(story.connection_info))
    try:
        return {
            reset - timedelta(days=1): (
                tuple((story.saved_day(tag, reset - timedelta(days=1)) or {}).get("state")
                      for tag in (IDLE, NEW)),
                sorted(
                    (entry["tag"], entry["trophies"], entry["confidence"])
                    for entry in api_leaderboard.get_frozen_leaderboard(
                        api, limit=100, offset=0,
                        official_season_id=str(int(season.timestamp())),
                        season_day_number=(reset - season).days,
                    )["entries"]
                ))
            for reset in resets
        }
    finally:
        api.close()


def _saved(info: str) -> tuple[int, ...]:
    """How many replay requests, processing jobs and profile sightings are
    saved."""
    with psycopg.connect(info) as connection:
        return connection.execute(
            "SELECT (SELECT count(*) FROM python_replay_requests),"
            " (SELECT count(*) FROM python_processing_jobs),"
            " (SELECT count(*) FROM player_profile_effects)"
        ).fetchone()


def _re_read(info: str) -> dict[str, list[datetime]]:
    """Each player's profile readings asked to be re-read, by read time."""
    with psycopg.connect(info) as connection:
        rows = connection.execute(
            """
            SELECT player.normalized_tag, observation.response_completed_at
            FROM python_replay_requests AS request
            JOIN collector_observations AS observation
              ON observation.id = request.observation_id
            JOIN players AS player ON player.id = observation.player_id
            ORDER BY 1, 2
            """
        ).fetchall()
    re_read: dict[str, list[datetime]] = {}
    for tag, at in rows:
        re_read.setdefault(text(tag), []).append(at)
    return re_read


def _replay_jobs(info: str, tag: str) -> list[int]:
    """The re-read jobs of the player's readings still waiting."""
    with psycopg.connect(info) as connection:
        return [row[0] for row in connection.execute(
            """
            SELECT job.id FROM python_replay_requests AS request
            JOIN python_processing_jobs AS job ON job.id = request.job_id
            JOIN collector_observations AS observation
              ON observation.id = request.observation_id
            JOIN players AS player ON player.id = observation.player_id
            WHERE player.normalized_tag = %s AND job.status = 'pending'
            ORDER BY job.id
            """,
            (tag,),
        ).fetchall()]
