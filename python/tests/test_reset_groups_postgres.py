"""The Reset speedup must save several players at once without changing their board."""

from datetime import timedelta

import psycopg
from domain_test_support import domain_database
from reset_scenarios_postgres_support import SEASON, _ranked, _story, _tag, attacks, day, defenses

from clashlens import boundary_publication, db
from clashlens.archive import SpoolFirstReader
from clashlens.job_contracts import POPULATION_BUILD_WORK_TYPES, RESPONSE_WORK_TYPES
from clashlens.worker import DERIVED_WITHOUT_BUILDS


def _save_reset(story, tmp_path, batch):
    starts = {tag: 5400 - index for index, tag in enumerate(story.players)}
    story.reset(day(3), {tag: (start, SEASON) for tag, start in starts.items()})
    for index, player in enumerate(story.players.values()):
        start = day(3) + timedelta(minutes=index)
        player.battles = attacks(start, 40) + defenses(start, 30)
    expected = {tag: start + 10 for tag, start in starts.items()}
    story.reset(day(4), {tag: (end, SEASON) for tag, end in expected.items()}, run=False)
    database, processor = story._worker()
    processor.archive = SpoolFirstReader(
        processor.archive, spool_root=str(tmp_path), validate_database=False)
    for key, body in story.archive_server[3].objects.items():
        processor.archive.spool.publish(body, key.rsplit("/", 1)[1])
    processor.claim_batch = batch
    processor.batch_lanes.update({RESPONSE_WORK_TYPES: batch, DERIVED_WITHOUT_BUILDS: batch})
    with psycopg.connect(story.connection_info) as connection:
        connection.execute(
            """
            UPDATE python_processing_jobs SET priority = %s,
                   due_at = now() - CASE WHEN endpoint = 'profile' THEN interval '2 minutes'
                                         ELSE interval '1 minute' END
            WHERE status = 'pending' AND endpoint IN ('profile', 'battle_log')
            """, (db.PYTHON_RESET_PRIORITY,))
    for _ in range(20):
        boundary_publication.reevaluate_boundary_publications(database)
        for kinds in (RESPONSE_WORK_TYPES, DERIVED_WITHOUT_BUILDS, POPULATION_BUILD_WORK_TYPES):
            while processor.process_once(owner="reset", work_types=kinds, others=[]) is not None:
                pass
        board = story.served_board(day(4))
        if board is not None:
            break
    assert _ranked(board) == expected
    assert all(row["confidence"] == "confirmed" for row in board["entries"])
    story.run_worker()
    assert not story.unfinished_jobs()
    return [story.saved_day(tag, day(3)) for tag in starts]


def test_eight_ended_days_share_one_commit_and_publish_the_same_results(
    database_url, archive_server, monkeypatch, tmp_path,
):
    """The first board, and the evidence behind it, must match the one-job worker."""
    tags = ["#" + _tag(3000 + index) for index in range(8)]
    results = []
    commits = []
    for batch in (1, 8):
        with domain_database(database_url) as info, monkeypatch.context() as patch:
            story = _story(info, archive_server, patch, *tags)
            results.append(_save_reset(story, tmp_path, batch))
            with psycopg.connect(info) as connection:
                commits.append(connection.execute(
                    "SELECT count(*), count(DISTINCT xmin) FROM ranked_day_versions"
                    " WHERE ranked_day_start = %s", (day(3),)).fetchone())

    assert results[0] == results[1]
    assert commits == [(8, 8), (8, 1)]
