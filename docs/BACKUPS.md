# UNbound database backups

Export and verify a backup before enrolling fellows. Back up daily during the beta and before each database migration. Keep at least the last 14 daily backups and a separate pre-migration copy until the release is verified. These exports work on Supabase Free.

## Set up the backup

1. On the backup computer, make `pg_dump` and `age` available on `PATH`. On the restore computer, also make `initdb`, `pg_ctl`, `createdb`, `pg_restore`, and `psql` available. Use PostgreSQL tools from the same major version as Supabase or a newer supported version. [Postgres.app command-line tools](https://postgresapp.com/documentation/cli-tools.html) · [age downloads](https://github.com/FiloSottile/age/releases)
2. Set aside a private, organization-controlled storage folder outside Supabase and Render. Keep the decryption keys in a separate place the recovery owners can access, such as your organization’s password manager.
3. In **Supabase → Connect → Session pooler**, note the host, port, database, and username. Download the database CA certificate from **Database Settings → SSL Configuration**. Use the existing database password for the first export. [Supabase connection settings](https://supabase.com/docs/guides/database/connecting-to-postgres#shared-pooler-session-mode) · [SSL configuration](https://supabase.com/docs/guides/platform/ssl-enforcement)

From the repository, make a private configuration directory:

```sh
mkdir -p "$HOME/.config/unbound"
chmod 700 "$HOME/.config/unbound"
```

Save the connection details below as `~/.config/unbound/pg_service.conf`, replacing the placeholders. Keep the password out of this file and out of the command line.

```ini
[unbound]
host=POOLER_HOST_FROM_SUPABASE
port=5432
dbname=postgres
user=POOLER_USER_FROM_SUPABASE
sslmode=verify-full
sslrootcert=/absolute/path/to/the/downloaded-ca.crt
```

Generate a key on the recovery owner’s device and put its public recipient in the backup configuration. A second recovery owner can generate a separate key and append their public recipient as another line in `recipients.txt`. Each recipient can decrypt the archive independently.

```sh
age-keygen -o "$HOME/.config/unbound/backup-key.txt"
age-keygen -y "$HOME/.config/unbound/backup-key.txt" > "$HOME/.config/unbound/recipients.txt"
```

## Create the first backup

Replace the example destination with your private backup folder. Run this from Terminal so PostgreSQL can prompt for the database password. The script streams a compressed export of the Django `public` schema directly into encryption and writes a timestamped `.dump.age` file.

```sh
PGSERVICE=unbound PGSERVICEFILE="$HOME/.config/unbound/pg_service.conf" \
  bash scripts/backup-db.sh "/path/to/private/UNbound Backups" "$HOME/.config/unbound/recipients.txt"
```

Keep a copy outside the backup computer. Verify that the file finished syncing if the folder uses a sync client. For unattended backups, configure [PostgreSQL’s password file](https://www.postgresql.org/docs/current/libpq-pgpass.html) with mode `0600` and set `PGPASSFILE` in a daily job on a computer that is usually online. Check that a new archive appeared every day and repeat the export manually before migrations.

## Verify a restore

Use a device with encrypted storage. Run this against the copy you will rely on for recovery. The script restores through a private local socket, prints record counts, and removes the temporary PostgreSQL database when finished.

```sh
bash scripts/verify-db-backup.sh "/path/to/unbound-archive.dump.age" "$HOME/.config/unbound/backup-key.txt"
```

Compare counts for cohorts, fellows, linked Google accounts, invites, tasks, poll responses, awards, and resources against the expected snapshot. Record the archive timestamp, restore date, and result in your private operations notes. Repeat monthly and after changing keys or the backup setup.

The archive contains UNbound’s PostgreSQL data, including badge artwork stored in the database. Recovery also needs the release code, Render and Google OAuth settings from your private configuration, and access to linked material in Drive.
