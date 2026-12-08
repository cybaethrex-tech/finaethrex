# Backing up and restoring the database

The platform keeps everything (runs, proposals, approvals, orders, fills, account
snapshots) in one SQLite file, e.g. `finaethrex-real.db`. `finaethrex-backup` makes dated,
verified copies of it.

## Making a backup

```bash
source .venv/bin/activate
finaethrex-backup --db /path/to/finaethrex-real.db --dest ~/finaethrex-backups/
# or: python -m finaethrex.store.backup --db ... --dest ... [--keep 14]
```

What it does:

- Opens the database **read-only** and copies it with SQLite's online backup API. The copy
  is one consistent snapshot even while the dashboard or the pipeline is running. The
  database file itself is never written. (Like any reader of a WAL database, it uses
  SQLite's `-wal`/`-shm` files beside it, which the dashboard keeps there anyway.)
- Writes the copy to a hidden temporary file in the destination, then checks it:
  `PRAGMA integrity_check` is `ok`, `PRAGMA foreign_key_check` finds nothing, and its
  highest migration equals the source's. Only then is it synced to disk and renamed to
  `<stem>-<source id>-<UTC yyyy-mm-ddTHHMMSSZ>.db`, e.g.
  `finaethrex-real-f1e7cb32-2026-12-08T135647Z.db`. The source id is the first 8 hex
  digits of the SHA-256 of the database's full path, so two databases with the same file
  name can share a destination without touching each other's copies.
- Writes a sidecar `<copy>.json` with the copy's size, migration version and the row counts
  of the main tables, and prints one line, e.g.

  ```
  backup ok: /home/you/finaethrex-backups/finaethrex-real-f1e7cb32-2026-12-08T135647Z.db size=2084864 migration=8 runs=1 proposals=3 approvals=0 orders=0 fills=0 account_snapshots=1 kept_deleted=0
  ```

- Keeps the newest `--keep` copies of that database (default 14) and deletes older ones
  with their sidecars, only after the new copy has passed its checks. The copy just made
  is always kept: if the system clock is behind the newest existing copy, the result line
  ends with `WARNING: the clock is behind the newest backup ...`; fix the clock. Files
  that don't match the naming pattern (including copies of other databases) are never
  touched; leftover temporary files from a killed run of the same database are cleared.
- If anything fails (a check, or writing the copy or its sidecar) it removes what it
  wrote, leaves every older copy alone, prints `backup FAILED: <reason>` and exits with
  status 1: a failed run adds nothing.

The destination folder is created with mode 700 and every copy is mode 600. The command
refuses a destination inside a git work tree (also when a symlink leads there), so a copy can never be committed by
mistake: use a folder outside the repository such as `~/finaethrex-backups/`. Better still,
also copy that folder to another disk or machine from time to time; copies on the same
disk do not survive the disk.

## Running it daily (systemd user timer)

Example only; nothing installs it. Adjust the paths, then save the two files in
`~/.config/systemd/user/`:

`finaethrex-backup.service`

```ini
[Unit]
Description=Back up the Finaethrex database

[Service]
Type=oneshot
ExecStart=/home/you/finaethrex-platform/.venv/bin/finaethrex-backup --db /home/you/finaethrex-platform/finaethrex-real.db --dest /home/you/finaethrex-backups --keep 14
```

`finaethrex-backup.timer`

```ini
[Unit]
Description=Back up the Finaethrex database daily

[Timer]
OnCalendar=*-*-* 03:30:00
Persistent=true

[Install]
WantedBy=timers.target
```

Then:

```bash
systemctl --user daemon-reload
systemctl --user enable --now finaethrex-backup.timer
systemctl --user list-timers finaethrex-backup.timer   # next run
journalctl --user -u finaethrex-backup.service         # the "backup ok"/"FAILED" lines
```

(`loginctl enable-linger $USER` lets user timers run while you are logged out.) On the
server, where the dashboard runs as the `finaethrex` system service under its own user,
run the timer as that user (or as a system timer with `User=` set to it).

## Restoring

1. **Stop everything that uses the database**: the dashboard and any pipeline run or timer
   (on the server `sudo systemctl stop finaethrex`, see docs/deploy-demo.md; locally,
   stop the process by its PID).
   Check nothing still has it open: `fuser finaethrex-real.db*` prints nothing.
2. **Keep the current database aside. Never delete it.** Move it and its `-wal`/`-shm`
   files together into a dated folder:

   ```bash
   mkdir -p ~/finaethrex-replaced/$(date -u +%Y-%m-%dT%H%M%SZ)
   mv finaethrex-real.db finaethrex-real.db-wal finaethrex-real.db-shm ~/finaethrex-replaced/<that folder>/
   ```

   (Missing `-wal`/`-shm` files are fine; move whichever exist.)
3. **Choose a copy.** `cat ~/finaethrex-backups/*.json` shows each copy's row counts and
   migration version. Copy the chosen one into place under the live name:

   ```bash
   cp ~/finaethrex-backups/finaethrex-real-f1e7cb32-2026-12-08T135647Z.db finaethrex-real.db
   chmod 600 finaethrex-real.db
   ```

   On the server the database belongs to the service user, so also give it back:
   `sudo chown finaethrex:finaethrex finaethrex-real.db`.

4. **Check it**:

   ```bash
   python -c "import sqlite3; c = sqlite3.connect('finaethrex-real.db'); print(c.execute('PRAGMA integrity_check').fetchone()[0])"
   ```

   It must print `ok`. If it doesn't, try the next newest copy.
5. **Start** the dashboard (`sudo systemctl start finaethrex` on the server) and any
   pipeline timer you stopped.
6. **Confirm**: sign in and check the latest run shown is the one you expect from the
   copy's date, and the proposal, order and fill counts match its sidecar.

Anything recorded after the copy was taken is not in it; it is still in the database you
kept aside in step 2.

## Testing a restore without touching the live database

Do this now and then, so a restore is known to work before you need one:

```bash
mkdir -p /tmp/restore-test
cp ~/finaethrex-backups/finaethrex-real-<source id>-<newest>.db /tmp/restore-test/finaethrex-real.db
python -c "import sqlite3; c = sqlite3.connect('/tmp/restore-test/finaethrex-real.db'); print(c.execute('PRAGMA integrity_check').fetchone()[0]); print(c.execute('SELECT max(id), max(started_at) FROM runs').fetchone())"
python -m finaethrex.api.main --db /tmp/restore-test/finaethrex-real.db --port 9177 --read-only
```

Open http://127.0.0.1:9177 (its own port, read-only), check the latest run, then stop it and delete
`/tmp/restore-test`. The live database and the live dashboard are never involved.
