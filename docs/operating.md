# Operating Clash Lens on rogue

Use the approved production checkout as `zubair`, the service account.

## Reading timing measurements

Compare two readings from the same running process. Calculate the share of time spent on the processor only if elapsed time increased.

## Daily health check

Use the ports and spool directory recorded for the running release. The spool holds raw game responses awaiting upload.

During active tracking, check that successful fetch times advance and that spool and disk use stay below their alert thresholds. If the queue grows, check again after a minute and look for work that finished in between.

## Freshness measurements

When checking a deployment, read the sample timestamp. Measure board freshness through the private data service, which already has permission to read the board. Keep the collector's database permissions as they are.

## Clash API keys

Create game access keys for the Paris relay's address, which is where Clash Lens sends its game requests from. Reserve `interactive-1` for interactive requests and split the rest of the developer account's ten keys between regular collection and player discovery.

To add a regular key, create it in the developer portal, save it as `clashlens-<name>` in the configured key directory, add `<name>` to `CLASHLENS_REGULAR_API_KEY_NAMES`, then deploy the approved configuration.

To measure requests per regular check, read the regular profile and battle-log request counters a few minutes apart outside Reset. Count all outcomes. Divide the increase in battle-log requests by the increase in profile requests and add one. For collection requests per second by key, read `key_requests_started_total` 60 seconds apart and divide each key's increase by 60.

## Respond to alerts

Keep incident times in UTC, the time standard used for Reset. Share errors with secrets and player lists removed. Get Zubair's approval before a production restart, deployment, deletion or spending change. Diagnose a recurring failure before restarting again. [Stop and restart procedures](deployment.md#existing-service-lifecycle)

Confirm the affected measurement recovers and the private Discord channel receives its recovery message. Alert conditions and delivery

### Tracker stopped

Read collector logs first, then check service status, last successful fetch time and the work queue. Look for connection or sign-in failures and a full spool. Check database and worker logs if processing failures are blocking collection. Escalate a fetch gap that continues after the 05:00 UTC Reset.

### Disk or spool over 80%

If database disk use is rising, check `./ops backup-status` for change logs waiting to upload. Fix blocked uploads or processing with approval. If space is still running out, ask for a collection pause or more space before the disk fills. Preserve saved game responses, spool files and unuploaded change logs.

Confirm disk and spool use fall below their limits and hold steady or fall.

### Service restart loop

Read the affected service's logs for the error before it restarted. Fix the cause before an approved restart and keep the logs.

### Backup failed or stale

Check `./ops backup-status`, then compare alert, backup and PostgreSQL database logs for the same time window. Fix the timer, storage, network or credential problem with approval before deciding whether to run a manual backup.

Restore the scheduled backup service even if a manual backup succeeds. If the backup refuses because the running release differs from the checkout, repair it through the approved release procedure. Check backup status and Discord recovery. Test a restore separately to prove the backup can be used. [Backup operations](deployment.md#postgresql-backups-and-recovery)

### Data reads failing

Repeat the private stored-data check and compare the data service and PostgreSQL logs for the failure. Investigate database access, how requests are signed and whether the running releases work together. Keep the check inside the private container and escalate persistent failures.

### Collection or processing behind

Check collection, processing and Live Leaderboard freshness separately. A growing wait for game checks with many timeouts points to the official game service. If checks are arriving but processing waits keep growing, look at worker and database errors. Escalate a wait that keeps growing.

### Uploads waiting

Read upload measurements a few minutes apart and compare them with uploader health and restart logs. Long `database_wait` or `claim` times point to PostgreSQL. Long `archive_write` times point to archive storage or the network. If game requests also pile up, check whether uploads and game requests are competing for the same connection.

Fix the cause with approval and preserve the saved responses and upload records. Confirm the oldest waiting upload is under two minutes and the recovery message arrives.

### Analytics page empty

Use these read-only queries to check the evidence collected at Reset, the state of saved days and which days have finished their army analysis.

```sql
SELECT boundary_at, state, count(*) FROM reset_baseline_evidence
GROUP BY 1, 2 ORDER BY 1, 2;
SELECT ranked_day_start, state, count(*) FROM ranked_day_versions
GROUP BY 1, 2 ORDER BY 1, 2;
SELECT ranked_day_start FROM army_analytics_completed_days ORDER BY 1;
```

For bounded current-Season backfill, use `republish-current-season` from the worker container outside 04:45 to 05:15 UTC. Repeat until `evaluated_count` and `enqueued_count` are both zero, let queued jobs finish, then run it again and check `failed_blockers` for failed repairs. Investigate a failed repair for a battle moved to another day before changing its job record or retrying. Check the day is listed in `army_analytics_completed_days`, then check the affected day and group of players on the Analytics page.

Before activating a repair campaign, use `--campaign preview` to check its current scope and cost.

#### Season repair after a rule change

Raise `DAY_RULES_REVISION` in `python/src/clashlens/domain_repair.py` for any release that changes a saved day or Daily board result, then run a Season repair once after deployment. Repair only the current or previous Season and run it outside 04:00 to 07:00 UTC.

In the worker container, run `republish-current-season --repair preview --season ID`, then repeat with `queue` until `phase` is `done`. Investigate and retry failed calculations before continuing. Use `receipt` to review the before-and-after counts and keep the receipt for that Season and rule revision.

After the league step repairs the saved public days, validate the database rules `api_player_daily_logs_legend_i_week` and `api_player_daily_logs_names_week` on `api_player_daily_logs`.

#### Daily board and army repair

Use `republish-current-season --boards` when the saved days are right and only the Daily boards need rebuilding. After queueing, use `preview` again to see if anything remains to queue. Confirm the newest version for every affected Reset has published both the board and its army results before calling the repair complete. [Reset publication checks](#reset-publication-missing)

For an army-only correction, read the number of affected Resets and battle sides in the `--armies` preview before queueing.

### Raw-response cleanup failed

Fix the reported storage, network, credential or database problem with approval. Leave deletion and marking to the cleanup command.

### Finished-job cleanup failed

Wait for the next batch after a single timeout. If failures repeat, investigate the database error and refresh the cleanup account's credentials through an approved deployment if needed. Leave job deletion to the cleanup service. Use `./ops history-prune` for an approved single batch.

### Work failed permanently

Get owner approval before accepting a job whose saved response cannot be processed. Record why and preserve the job, attempts and saved response.

To retry a weekly league decision the worker set aside, fix its cause first, then clear `failed_at` in `league_week_dirty` for that player.

### Reset publication missing

Check the Reset work queue and worker logs first. Read website logs if the public board check failed. Escalate a missing publication for an approved repair.

Confirm the latest Daily board is readable on the website. Check that the newest version for every Reset since the first shows `snapshot_state` and `army_state` both `published` in `boundary_publication_generations`. Accept an original failed army build only after its replacement publishes, with approval and a reason that records the replacement.

### Deploy failed

Fix the reported cause and retry with approval. If permissions caused the failure, isolate the container setting involved before deciding whether to revert it. When rolling back code, keep applied database changes. [Rollback procedure](deployment.md#existing-service-lifecycle)

### Untracked Legend I battlers

Read worker logs, queue status and failed items to see why profiles for newly discovered players are still waiting.

### Battles may be in the wrong day

Read worker logs and inspect the days and battle reports counted by the alert. Escalate and measure when attacks can start and end before changing the battle-day rule or the profile checks around Reset.

### Nightly re-check line

Nightly re-check. Run the read-only query below to see open findings. Read the worker error for a failed recalculation first. Escalate a mismatch that survives recalculation, a day whose start disagrees with the previous day's saved next start (`chain`), or a day whose battle counts or trophies fail the check (`ledger`).

```sh
podman exec --user postgres clashlens-postgres psql -X -d clashlens -c \
  "SELECT check_name, player_id, ranked_day_start, subject_id, expected, saved,
          found_at, fix_queued_at, fix_done_at, escalated_at
   FROM reconcile_findings WHERE resolved_at IS NULL
   ORDER BY found_at DESC LIMIT 50"
```

### Season final ranks missing

If the automatic league-history refresh missed the official results, schedule another with `refresh-league-history` in the collector container.

### When alerts themselves fail

Check the alert timer, logs and network. Check who owns the Discord secret file and who can read it, keeping its contents private. Preserve alert state. After an outage, confirm services, timers, measurements and any pending recovery messages. [Private alert settings](deployment.md#private-discord-alerts)

## Restore

Use the read-only recovery key and an isolated empty storage volume for a restore drill. Verify that recovery reached the requested time and check the saved records and raw game responses they reference. Keep the restored copy isolated. Get a separate decision from Zubair before production recovery, including how it handles applied database changes. [Separate database restore](deployment.md#restore-into-a-separate-database)
