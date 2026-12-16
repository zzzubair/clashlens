# Fedora operation

Use [Operating Clash Lens on rogue](operating.md) for daily checks, alert response and recovery.

## Launch order

Use the [go-live runbook](go-live.md) for the import, alert and tracking startup, warm-up and safe stop.

Before ongoing tracking, prove backup and restore, private alert delivery, repeat imports and data accuracy. Measure cost and capacity for the expected active players and weekly checks before raising trial limits or changing how the [Clash API keys](operating.md#clash-api-keys) are split.

Use the [manual import](go-live.md#import) for supplied lists so existing player identities carry over. Tracking can start from these lists while the public website and clan discovery are still in preparation. Before a public launch, check the real domain, sign-in, features and invited-user experience, and complete the handover.

## Existing service lifecycle

Have the host administrator set and verify `TimeoutStopSec=240` on the service account's `user@<uid>.service`. This allows the collector, worker and database to stop in order with 30 seconds to spare when the worker has 60 seconds to finish a claimed job. Increase the host limit by the same amount if `CLASHLENS_WORKER_LEASE_SECONDS` increases. After reloading systemd, check that `systemctl show user@$(id -u).service --property=TimeoutStopUSec` reports the intended time when run as the service account.

To stop everything and keep it stopped after a reboot, run `./ops down`. It prints that Clash Lens is disabled and stopped with its data kept; then `./ops status` shows the services stopped and `systemctl --user is-enabled clashlens.target` prints `disabled`. `./ops up` starts it again. Never stop only `clashlens-collector.service`, which leaves the worker and website running.

For a rollback, revert the application code on `main` and keep every applied migration, a numbered database change file. Check that the older code can still read the changed tables before running `./ops build` and `./ops up`.

### When up restarts the database and collector

Use `./ops up --keep-collector` only if the release changes no code the collector runs. If you need a service to stay up, review the whole service and settings files for changes, including comments.

## Clean Fedora fixture

After rebooting the test machine, run `./ops status` and check that the test website serves a player page at `http://127.0.0.1:15174/players/%232PP`.

## Production configuration

On rogue, copy the private template at `~/.config/clashlens/issue92/app.env.example` to `app.env` in the checkout, fill every `CHANGE_ME` and use `chmod 600 app.env` so only the service account can read and write it.

Set up how the website learns each visitor's address:

1. Route visitors through Cloudflare Tunnel to a local proxy, then to the website. Let only the tunnel reach the proxy and only the proxy reach the website.
2. Have the proxy set `CF-Connecting-IP` to Cloudflare's visitor address, remove `Forwarded`, `X-Forwarded-For`, `X-Real-IP` and `True-Client-IP`, and pass only the `clashlens.net` and `preview.clashlens.net` hosts.
3. Set `CLASHLENS_TRUSTED_PROXY_IP` in `app.env` to the proxy's address as the website container sees it. Leaving the setting out trusts `10.89.14.2`, the pod's own address; setting it to an empty value trusts no proxy, so every visitor shares the proxy's address.
4. Through the deployed tunnel, check the connecting address the website receives and that the visitor header holds the real visitor's address, with no Cloudflare transform rule or Worker rewriting it.
5. Keep the per-visitor limits in [abuse.server.ts](../website/app/server/abuse.server.ts) working: they count requests by that visitor address.

If `./ops up` reports a mismatched private network range, run `./ops down`, remove only the network with `podman network rm clashlens-private`, then run `./ops up` again.

Before adding the PostHog project token, confirm in PostHog that discarding visitors' network addresses is enabled.

### Paris fixed-address relay

The Paris relay sends game requests from the reserved public address `163.172.188.40`. Keep that address allocated across rebuilds. Use `clashlens-egress-paris` at its private Tailscale address `100.122.10.22`. Keep remote shell access restricted, password login off and Tinyproxy's allowed client set to rogue's private address. Limit player token verification and live clan reads to 20 simultaneous relay connections in total.

If the relay fails, verify its SSH host key, which identifies the server, then check Tailscale, Docker, the listening port and the relay's logs. Restart only the relay container if needed. To rebuild, move the reserved public address to the replacement server in the same zone, authorize the replacement in Tailscale, and copy [deploy/egress-proxy](../deploy/egress-proxy) to `/opt/clashlens/egress-proxy`. Deploy with `PROXY_LISTEN_IP` set to the relay's actual private address and `PROXY_CLIENT_IP` set to rogue's. Verify connectivity, blocked destinations and latency before updating the shared proxy address.

#### Production switch-over

1. From rogue, verify a direct Tailscale connection to the relay and confirm that a request without a key through it gets the official game's missing-authorization response with server certificate checks enabled. Remeasure latency and throughput if Tailscale uses its fallback relay.
2. Allow the reserved public address on every regular game key and on the interactive key used for player verification. Replace a key rather than adding one, so the account stays at its ten keys, and put each replacement in the [private key files](operating.md#clash-api-keys).
3. Set `CLASHLENS_OFFICIAL_API_PROXY_URL` in private `app.env` to the verified relay URL, `http://100.122.10.22:3128` for `clashlens-egress-paris`, then build and deploy the reviewed release.
4. From the running stack, confirm direct relay connectivity, successful collection and player token verification with healthy keys. Measure successful profile and battle requests under the expected collection and storage load. Aim for at most 60 ms of extra relay delay and a 200 ms average request time, and check per-player gaps across Reset and alert delivery separately.
5. If checks fail, stop the switch and diagnose it. Returning to direct collection needs keys allowed for the home address and a working route for token verification.

### Production archive: Scaleway Object Storage

Use the private `clashlens-raw-evidence` bucket, a storage container in Scaleway's `nl-ams` region. Use separate credentials for the collector to create new raw responses and read an exact object, the worker to read exact objects, and the cleanup operator to delete them.

Review these permissions in Scaleway's bucket policy. If the policy blocks a bucket configuration change, use the account's own credentials to remove the policy, make the change and reapply the restrictive policy immediately. Rotate each key on its current identity, deploy the replacement and verify health before revoking the old key.

## Blog posts

Publish by merging to `main` in the private `zzzubair/clashlens-blog` repository. Have a repository owner register a read-only deploy key for the production service account. Use it to clone `main` outside the app checkout, and make that copy readable by the website container.

Set up `clashlens-blog-sync.timer` under the service account to pull every five minutes with `git pull --ff-only`, which updates the copy only when its history can advance without a merge.

Set `CLASHLENS_BLOG_DIR` in `app.env` to the copy's absolute path, with no spaces, then run `./ops up`, which mounts it into the website read-only. Leaving it unset keeps the blog empty.

Before enabling draft previews, look up the sign-in provider and its account identifier in the owner's linked sign-ins and set `CLASHLENS_BLOG_OWNER` to them as `<provider>:<subject>`, comma-separated for more than one. Leaving it unset hides drafts from everyone. After enabling publishing, check that `/blog/rss.xml` lists only published posts and that the timer has a next run. If the copy is stale, check `journalctl --user -u clashlens-blog-sync.service`.

## PostgreSQL backups and recovery

Backups are off until these are set in `app.env`:

```ini
CLASHLENS_BACKUP_ENABLED=true
CLASHLENS_BACKUP_ENDPOINT=https://ACCOUNT_ID.eu.r2.cloudflarestorage.com
CLASHLENS_BACKUP_PREFIX=s3://clashlens-pg-backup/CLUSTER_NAME
CLASHLENS_BACKUP_CREDENTIAL_FILE=/srv/clashlens-secrets/clashlens-backup-r2.env
```

`ACCOUNT_ID` is the 32-character Cloudflare account ID, and `CLUSTER_NAME` uses only letters, digits, `_` and `-`. The credential file belongs to the service account with mode `600` and holds only `AWS_ACCESS_KEY_ID=...` and `AWS_SECRET_ACCESS_KEY=...` lines, without quotes. `./ops up` refuses settings that break these rules.

Keep PostgreSQL on Alpine to preserve the database's text ordering. Use a fresh backup prefix, the storage path for a database's backups, for each new database or major PostgreSQL upgrade. Keep scratch databases on separate prefixes and leave automatic age-based deletion off in the bucket. See [encrypted database backups](backup-encryption.md) for encryption.

Keep the read-only recovery credential out of the running services, with a protected copy off rogue. For credential rotation, deploy the replacement, verify backup and restore, then revoke the old key.

Run `./ops backup` once during the initial rollout. Check the [backup timer](../deploy/quadlet/clashlens-backup.timer) for the schedule and use `./ops backup-status` to diagnose failures. If it refuses a checkout that differs from the running release, build and deploy the intended release with the saved fingerprint, its record of the release files, intact. If uploads fail, investigate before retained changes fill the database disk and preserve all unarchived change logs for recovery.

### Restore into a separate database

1. Use the exact PostgreSQL backup image recorded by the release. Make a temporary Podman secret with the backup settings and read-only recovery credentials. Give the restore container a new empty volume, no published port and a unique name outside the production pod. Mount the secret as `/run/secrets/walg.json` with user and group IDs of 70 and mode `0400`, so only the database user can read it. For an encrypted `-pgp` prefix, follow the [encrypted restore steps](backup-encryption.md#restore).
2. Use WAL-G, the backup tool, as the database user. Run `wal-g --config /run/secrets/walg.json backup-list --detail --json` and choose the newest backup that finished before the desired recovery time. A delta backup also fetches the full backup it depends on. Note the selected backup's `start_lsn`, its starting position in the database change log.
3. Time `wal-g --config /run/secrets/walg.json backup-fetch /var/lib/postgresql/data/pgdata BACKUP_NAME` on the new volume and create `recovery.signal` in that data directory. Start PostgreSQL with the same volume and secret. Set `PGDATA` to `/var/lib/postgresql/data/pgdata` and start the server with these arguments, replacing the example time with the chosen recovery time in UTC.

   ```sh
   postgres -c hba_file=/etc/clashlens/pg_hba.conf -c archive_mode=off -c archive_command='' \
     -c 'restore_command=wal-g --config /run/secrets/walg.json wal-fetch %f %p' \
     -c 'recovery_target_time=2026-01-31 12:00:00+00' -c recovery_target_action=pause
   ```

4. Confirm `SHOW hba_file` reports the configured password rules, both `pg_is_in_recovery()` and `pg_is_wal_replay_paused()` are true, and the log confirms replay reached the chosen time. Record the replay time and change-log volume from the backup's starting position to `pg_last_wal_replay_lsn()`. Compare expected accounts, group memberships, player history, battle links and army summaries. Time the checks of each retained raw object in the sample and verify its hash, the fingerprint of its bytes. Treat missing required evidence as a failed restore and keep the restored database isolated.
5. Rehearse a recovery point at the oldest end of the recovery window and verify recovery across a host reboot. If the restore could take over two days while production still runs, pause `clashlens-archive-retention.timer` first. Repeat affected recovery checks after changes to retained data or cleanup.

Point-in-time recovery restores the database to a chosen time inside the recovery window that `./ops backup` keeps; `./ops backup-status` says while that window is still warming up. Wait for a full window of uninterrupted archived changes before relying on it. Target about an hour to restore and at most five minutes of data loss plus upload delay. Measure actual loss and verify the restored raw references before calling recovery ready. Measure real workload costs and investigate failed uploads or pruning before a backlog grows.

## Raw-response cleanup

Before turning cleanup on, save the cleanup operator's key pair as two one-line files, `clashlens-archive-operator-access-key` and `clashlens-archive-operator-secret-key`, in `CLASHLENS_API_KEY_HOST_DIR`, owned by the service account with mode `600`. Set `CLASHLENS_ARCHIVE_RETENTION_DB_PASSWORD` in `app.env` to 32 to 128 letters, digits, `_` or `-`.

1. Set `CLASHLENS_ARCHIVE_RETENTION=preview`, run `./ops up` and then `./ops archive-prune`. Report the counts and bytes to mark and to delete.
2. After the report is checked, set `CLASHLENS_ARCHIVE_RETENTION=apply` and run `./ops up`. Compare one day's completed deletions with new arrivals to check whether cleanup keeps up.

## Private Discord alerts

Use the [alert timer](../deploy/quadlet/clashlens-alert.timer) for the production schedule and [alerts.py](../python/src/clashlens/alerts.py) for alert conditions, delivery and recovery.

Save the private channel's webhook address alone in a file named `clashlens-discord-alert-webhook` in `CLASHLENS_API_KEY_HOST_DIR`, owned by the service account with mode `600`; `CLASHLENS_DISCORD_ALERT_WEBHOOK_FILE` in `app.env` overrides that path. Keep the address out of `app.env`, commands and logs. `./ops up` installs the alert timer; run `./ops alert-check` to run one check at once.

### Outside availability check

Run the website check from the Paris relay against the current public site and its `/healthz` page. Send alerts to the private operator channel through a webhook, the secret Discord address that accepts those alerts.

Install [alerts.py](../python/src/clashlens/alerts.py) at `/opt/clashlens/uptime/alerts.py`. Run `clashlens-uptime.service` as the dedicated `clashlens-uptime` system user. Keep `/etc/clashlens-uptime/discord-webhook` owned by that user with mode 600. Give the service a private state directory and run it every minute through `clashlens-uptime.timer`. Pass `--uptime` followed by the state directory, webhook file, public homepage and public health URL to `alerts.py`.

When switching or rolling back the public origin, update both probe URLs in `/etc/systemd/system/clashlens-uptime.service` at the same time and reload systemd. On the relay, check `systemctl status clashlens-uptime.timer` and `journalctl -u clashlens-uptime.service --since today`. Check the site separately if the relay or Discord is unreachable.

## Failed work

Fix archive configuration or credentials before restarting the collector and retrying failed uploads. Escalate when raw bytes fail their stored fingerprint or contradict the archive's records. Investigate league-history, global and calculated-data failures before deciding whether to accept a failure, which records that the operator has reviewed it.

After re-reading Reset profiles, queue a rebuild with `podman exec clashlens-python-worker python -m clashlens.cli republish-current-season --boards queue --season SEASON_ID` if none of the updated days queued one for the affected board. See the [Daily board repair procedure](operating.md#daily-board-and-army-repair).

## Worker processes

When verified live capacity allows more background work, reduce the share of worker threads dedicated to processing responses before adding database connections.

Before enabling a second worker process, use a development trial to prove the two processes stay under 3 GB with a build running, barely use swap, stay within 38 worker database connections and finish an interrupted 20,000-job backlog with every job done once.

After the trial passes, deploy outside 04:00 to 07:00 UTC with these settings in `app.env`, then run `./ops up`:

```ini
CLASHLENS_WORKER_PROCESSES=2
CLASHLENS_WORKER_CONCURRENCY=16
CLASHLENS_WORKER_RESPONSE_LANES=12
CLASHLENS_WORKER_DATABASE_POOL_SIZE=16
```

At the first Reset, check that board inputs freeze by 05:25 UTC and the board publishes by 05:30 UTC. Check that the host has at least 2 GB of memory available, barely uses swap and has at most 38 worker database connections. To roll back, restore the previous four settings and run `./ops up` again.

## Support recovery

Direct account support to private Discord tickets and keep them separate from public discussion and private operator alerts. Keep the support link available while signed out. Verify ownership through the protected in-game token prompt and keep tokens out of ticket messages.

## Old storage buckets

The old Google Cloud Storage and Backblaze B2 buckets are outside `./ops`; nothing here reads or changes them.
