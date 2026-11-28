from datetime import UTC, datetime, timedelta

import psycopg
from domain_test_support import domain_database
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from snapshot_publication_postgres_support import _process_profile


def test_same_season_profile_saves_its_evidence_while_the_anchor_is_locked(
    database_url, archive_server,
):
    at = datetime(2026, 8, 9, tzinfo=UTC)
    with domain_database(database_url) as info:
        _process_profile(info, archive_server, occurrence_key="first", tag="#2PP",
                         trophies=6100, observed_at=at)
        options = conninfo_to_dict(info)["options"]
        reader = make_conninfo(info, options=f"{options} -c lock_timeout=1s")
        with psycopg.connect(info) as holder:
            assert holder.execute(
                "SELECT id FROM legend_season_anchors WHERE state = 'confirmed' FOR UPDATE"
            ).fetchone() is not None
            observation = _process_profile(
                reader, archive_server, occurrence_key="later", tag="#2PP",
                trophies=6101, observed_at=at + timedelta(hours=1),
            )
            assert holder.execute(
                "SELECT e.outcome FROM season_anchor_evidence e "
                "JOIN player_profile_effects p ON p.profile_version_id = e.profile_version_id "
                "WHERE p.observation_id = %s", (observation,),
            ).fetchall() == [("accepted",)]
