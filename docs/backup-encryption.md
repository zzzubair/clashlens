# Encrypted database backups

Keep the private key that decrypts backups offline with the owner. Use it only during an approved restore.

## Backup storage

Give each database, including a scratch database, its own storage prefix, the folder used for its backups and change logs. Use a fresh prefix when changing the encryption mode or key, and keep the settings that read each older prefix.

A missing or unusable public key must stop an encrypted upload, and a persistent upload failure must raise a backup alert.

## Make the key offline

On the owner's offline computer, generate a dedicated backup key and export its public and private parts separately. The fingerprint identifies the key for the later commands.

```sh
gpg --quick-gen-key 'Clash Lens backups' ed25519 cert never
gpg --list-keys 'Clash Lens backups'
gpg --quick-add-key FINGERPRINT cv25519 encr never
gpg --armor --export FINGERPRINT > clashlens-backup-pgp.asc
gpg --armor --export-secret-keys FINGERPRINT > clashlens-backup-pgp-private.asc
```

Use a strong passphrase and keep it in a separate offline location from the private key. Send only the public key to rogue.

## Turn it on with owner approval

1. Install the public key on rogue in a file owned by the service account with mode `600`, so only that account can read or write it. Deploy the approved key and fresh prefix together.
2. Make the first full backup immediately with `./ops backup`, then run `./ops backup-status`.
3. Prove a recent restore from the new prefix before relying on it, and repeat the drill at the seven-day boundary once the prefix has seven days of history.
4. Retire the old prefix only after the new prefix holds seven days, a restore passes and the owner approves deletion. Before running `wal-g --config /run/secrets/walg.json delete everything FORCE --confirm`, check that the temporary settings point to the old prefix.

## Restore

Use the read-only settings for the prefix that covers the requested time. For a time covered by the old plain prefix, use its settings without key options. Choose a different time if the target falls in the gap between the old prefix's last uploaded change log and the end of the first backup in the new prefix. [Separate database restore](deployment.md#restore-into-a-separate-database)

For an encrypted restore, use the private key on a disposable restore machine or an approved replacement host for the duration of the restore. Keep it off rogue.

1. Mount the key as a temporary Podman secret, a protected file inside the restore container, at `/run/secrets/walg-private.asc` with user and group `70` and owner-read-only mode `0400`.
2. In the temporary settings for WAL-G, the backup program, set `WALG_PGP_KEY_PATH` to that path and `WALG_PGP_KEY_PASSPHRASE` to the passphrase. Keep the passphrase out of output.
3. If WAL-G repeatedly reports a decryption error, stop the restore and verify the prefix, private key and passphrase.
4. Remove both temporary secrets and the working key file when finished.

## Turn it off

Remove `CLASHLENS_BACKUP_PGP_PUBLIC_KEY_FILE` from the private `app.env` file and switch to a fresh plain prefix before deploying the approved configuration, including when rolling back to a release that predates encryption. Take and check the first backup in the new prefix. Keep each old private key until every prefix encrypted with it has been retired.
