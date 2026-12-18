# Hosting the read-only demo

How to put the dashboard on a small server so people can look at the real platform:
the latest runs, proposals, risk verdicts and traces. It runs with `--read-only`, so
nothing can be approved, rejected or exited, and it is paper trading only. Nothing on
the server talks to a broker, and the website never runs the analyst.

**Changed on 13 Dec 2026 (owner):** the paper trial may run on this server too, with its
own API key. This replaces the earlier rule that no key goes on the server. The reason: it
is paper money only, the trial should not depend on the owner's machine, and security
hardening follows. It runs as its own user, in its own folder, apart from the website:
docs/trial-server.md.

```
browser ──https──▶ Caddy (:443, certificate, sets X-Real-IP) ──http──▶ dashboard (127.0.0.1:8000)
```

Placeholders: `<host>` is the demo's hostname (e.g. `demo.example.com`), `<server-ip>`
its static IP, `<your-ip>` the address you administer it from, `<key>.pem` the SSH key.

## 1. Server

- AWS Lightsail instance, Ubuntu 24.04 LTS, 1 GB RAM (the dashboard needs about 100 MB;
  512 MB can run out of memory during `pip install`).
- Attach a static IP.
- Firewall, IPv4 and IPv6 (Lightsail keeps a separate rule list for each):

  | Port | Allow from |
  | --- | --- |
  | 22 (SSH) | `<your-ip>/32` only: **Restrict to IP address** on the SSH rule |
  | 80, 443 | everyone, or the office's ranges if viewers are only there |
  | 8000 | nobody: no rule |

  Limiting 80 and 443 to office ranges stops Caddy getting and renewing its certificate:
  Let's Encrypt checks the domain from the internet. Keep them open to everyone, or set
  Caddy up for a DNS challenge first.
- DNS: an A record from `<host>` to `<server-ip>`. Check: `getent hosts <host>`.

## 2. Base setup

```bash
ssh -i <key>.pem ubuntu@<server-ip>
sudo apt-get update && sudo apt-get -y upgrade
sudo apt-get install -y python3.12-venv unattended-upgrades

# Automatic security updates, with a reboot at 04:00 UTC when one needs it.
sudo dpkg-reconfigure -f noninteractive unattended-upgrades
echo 'Unattended-Upgrade::Automatic-Reboot "true";
Unattended-Upgrade::Automatic-Reboot-Time "04:00";' | sudo tee /etc/apt/apt.conf.d/52finaethrex-reboot
cat /etc/apt/apt.conf.d/20auto-upgrades       # both lines must say "1"
sudo unattended-upgrade --dry-run --debug 2>&1 | tail -3

# Caddy, from its official repository: https://caddyserver.com/docs/install
sudo useradd --system --create-home --home-dir /opt/finaethrex --shell /usr/sbin/nologin finaethrex
sudo install -d -m 700 /etc/finaethrex
sudo install -d -o finaethrex -g finaethrex -m 750 /opt/finaethrex/data
```

## 3. Code

Code is deployed from your machine with `scripts/deploy.py`, from the merged `main`, with
no GitHub credentials on the server. The host and key are given on the command line each
time; nothing about the server is stored in the repository. The tool deploys code only:
it never moves, replaces or restores the database and never deploys market data
(section 4 does those by hand).

```
/opt/finaethrex/
  app -> releases/<sha>          the live release (the service runs from here)
  previous -> releases/<sha>     the release before it, for rollback
  releases/<sha>/                one folder per commit: the code, its .venv, VERSION
  data/finaethrex.db             the database (and market_data/)
  backups/                       dated database backups
```

```bash
python scripts/deploy.py --host <server-ip> --key <key>.pem --dry-run code --commit origin/main
python scripts/deploy.py --host <server-ip> --key <key>.pem code --commit origin/main
```

`--dry-run` prints every command it would run on the server and runs none; read it
first. A real run, in order, stopping at the first failure:

1. `git archive` of the commit into a new folder under `deploy-work/` (gitignored; never
   `/tmp`), uploaded and checked by md5 on the server.
2. Unpacked into `releases/<sha>`, beside the running release, which is not touched, with
   a `VERSION` file holding the commit. The venv is installed there as the `finaethrex`
   user, in its own shell (`/opt/finaethrex` is mode 750: a `cd` there as `ubuntu`
   fails). Only the app: not `[dev]`, not `[yfinance]`.
3. Checked with the release's own interpreter: `python -m finaethrex.api.main --help` must
   offer `--read-only`, the backup module must import, `VERSION` must name the commit,
   and the new code must know the database's migration (a database that cannot be read
   stops the deploy here).
4. The database is backed up with the installed `finaethrex-backup`, which must print
   `backup ok` (it only reads the database and writes a copy into `backups/deploy/`, a
   folder of its own so the scheduled backups' rotation never deletes it; the tool checks
   the file is there). This is the last step before the switch, so the backup is as
   recent as it can be. Its path and migration are written to `releases/<sha>/.deploy.json`.
5. `previous` and then `app` are switched, each by renaming a new link over the old one
   (`ln -s` to a temporary name, `mv -T`), so `app` always points at a whole release. If
   `app` cannot be switched, `previous` is put back as it was in the same command. Then
   `systemctl restart finaethrex` and the check, over SSH on the server, for up to a
   minute (`--health-wait <seconds>` to change it): `systemctl is-active finaethrex` says `active`, `curl` of
   `http://127.0.0.1:8000/login` answers 200, and `app/VERSION` is the new commit.
6. After `DONE`, old releases are removed, keeping `--keep` (default 3), never the live or
   previous one; if that fails it is only a warning. The upload folder in `~ubuntu` is
   removed whatever happens.

If anything fails before step 5, nothing was switched and the old release still runs.

If the check in step 5 fails, the tool first **stops the service** and checks
`systemctl is-active` says it is not running (a failing release may still be migrating).
If it cannot be stopped, the tool does nothing more. Then it reads the database's
migration:

- if the old release knows it (no migration ran, or none the old code lacks), it
  switches `app` back, starts, checks again and says whether the old release is live;
- otherwise (the new code migrated the database, or it cannot be read), it **leaves the
  new release linked, the service stopped, and restores nothing**: the old code would
  refuse a database at a migration it does not know, so switching back could not bring
  the site up either.

Every failure after the switch prints the backup's path and migration and the exact
command that puts it back (one `sudo bash -c` script: it checks the backup, moves
nothing unless the service is stopped, disables it so a reboot cannot start the failing
release on the restored file, sets the database aside with its `-wal`/`-shm`, and leaves
the service stopped), then `rollback`, then `sudo systemctl enable finaethrex`. If the
switch itself failed, the old release is still linked and running: nothing is stopped.
Values the tool reads back from the server (the backup path, the home folder, release
names) are checked against strict patterns before they go into any command, and
quoted as well.

**Once, to start using release folders** (`convert`): the server deployed before this
tool has a plain `/opt/finaethrex/app` folder, at commit `7a94638`. This turns it into the
first release without stopping the site:

```bash
python scripts/deploy.py --host <server-ip> --key <key>.pem --dry-run convert --commit 7a94638
python scripts/deploy.py --host <server-ip> --key <key>.pem convert --commit 7a94638
```

It checks every file of `7a94638` against the live folder by md5 (and stops if one
differs), copies the folder to `releases/<full sha>` with `cp -a`, writes its `VERSION`,
checks it with the copy's own interpreter, backs up the database, then makes `app` a
link to the copy and keeps the folder as `/opt/finaethrex/app.pre-release-<time>`. A
folder cannot be renamed over by a link, so there are two renames a moment apart; the
running service is not affected, as its files are already open. It then restarts and
checks as in step 5; if that, the second rename or the restart fails, it puts the folder
back and restarts. Delete `app.pre-release-<time>` by hand once the next code deploy has
worked. (The copied venv's scripts start `/opt/finaethrex/app/.venv/bin/python`, which
is that release's own while `app` points at it, as it does whenever it is live.)

A new server has no `app` yet: install it once by hand as in this section at commit
7a94638 (`git show 7a94638:docs/deploy-demo.md`), finish sections 4 to 8, then `convert`.

## 4. Data

The database and `market_data` are replaced by hand, never by the deploy tool. Follow
these steps exactly. Two rules come from the 8 Dec 2026 deploys, when an older copy left
in `/tmp` (at migration 10) was uploaded instead of the new one, migration 0011 failed
and the service did not start: build each copy in a new dated folder of your own, never
`/tmp`; and compare checksums at both ends before anything on the server is stopped.

On your machine (`T` is the time, so every run gets a new folder):

```bash
T=$(date -u +%Y%m%dT%H%M%SZ); W=deploy-work/data-$T; mkdir -p "$W"   # gitignored
python - "$W/finaethrex.db" <<'PY'
import sqlite3, sys
src = sqlite3.connect("file:finaethrex-real.db?mode=ro", uri=True)
dst = sqlite3.connect(sys.argv[1])
src.backup(dst)                      # includes changes still in the write-ahead log
dst.execute("pragma journal_mode=delete")
for name, c in (("source", src), ("copy", dst)):
    print(name, c.execute("pragma integrity_check").fetchone()[0],
          "migration", c.execute("select max(version) from schema_migrations").fetchone()[0],
          "runs", c.execute("select count(*) from runs").fetchone()[0])
PY
tar -czf "$W/market_data.tgz" market_data
md5sum "$W/finaethrex.db" "$W/market_data.tgz"
```

Both lines must say `ok`, with the same migration and run count; the migration must be
the newest one in the live release (`sudo -u finaethrex ls /opt/finaethrex/app/src/finaethrex/store/migrations`
on the server, or `scripts/deploy.py ... status`; the replace block checks it again). Your own database is opened read-only
and not touched.

`market_data` must come from an importer that writes each symbol's market (US market
data, PR #24 on): an older folder is refused by the loader with "is missing market".
Import again first: `python -m finaethrex.data.importer --universe ftse100 --universe us
--out market_data --replace`.

Upload to temporary names and compare the checksums on the server with the ones printed
above. **They must match before you go on; if not, stop: nothing has changed yet.**

```bash
scp -i <key>.pem "$W/finaethrex.db" ubuntu@<server-ip>:finaethrex-$T.db
scp -i <key>.pem "$W/market_data.tgz" ubuntu@<server-ip>:market_data-$T.tgz
ssh -i <key>.pem ubuntu@<server-ip> "md5sum finaethrex-$T.db market_data-$T.tgz"
```

Then on the server (`ssh -i <key>.pem ubuntu@<server-ip>`). Each block below is one
script run by root under `set -euo pipefail`: it stops at the first failed step, checks
everything it can **before** the service is stopped, moves nothing unless the stop
worked, and moves a database only together with its own `-wal`/`-shm`. Fill in the
values at the top (from your machine), then paste the whole block.

<!-- server-block: replace -->
```bash
sudo bash <<'EOF'
set -euo pipefail
T=              # the T from your machine
DB_MD5=         # md5 of finaethrex.db, printed on your machine
MD_MD5=         # md5 of market_data.tgz, printed on your machine
MIGRATION=      # the migration printed on your machine
RUNS=           # the run count printed on your machine
D=/opt/finaethrex/data; U=/home/ubuntu
for v in T DB_MD5 MD_MD5 MIGRATION RUNS; do [ -n "${!v}" ] || { echo "set $v: nothing changed"; exit 1; }; done
NEW=$U/finaethrex-$T.db; MD=$U/market_data-$T.tgz
info() { python3 -c 'import sqlite3, sys; c = sqlite3.connect("file:" + sys.argv[1] + "?" + sys.argv[2], uri=True); ok = c.execute("pragma integrity_check").fetchone()[0]; print(ok if ok == "ok" else "damaged", c.execute("select max(version) from schema_migrations").fetchone()[0], c.execute("select count(*) from runs").fetchone()[0]); sys.exit(ok != "ok")' "$@"; }
NEWEST=$(ls /opt/finaethrex/app/src/finaethrex/store/migrations | sed -n 's/^\([0-9]\{4\}\)_.*\.sql$/\1/p' | sort -n | tail -1)
# 1. Check the uploads; nothing has changed yet.
[ "$(md5sum < "$NEW" | cut -d' ' -f1)" = "$DB_MD5" ] || { echo "$NEW: checksum differs: nothing changed"; exit 1; }
[ "$(md5sum < "$MD" | cut -d' ' -f1)" = "$MD_MD5" ] || { echo "$MD: checksum differs: nothing changed"; exit 1; }
[ ! -e "$NEW-wal" ] && [ "$(info "$NEW" immutable=1 || true)" = "ok $MIGRATION $RUNS" ] || { echo "$NEW is not ok at migration $MIGRATION with $RUNS runs: nothing changed"; exit 1; }
[ "$MIGRATION" = "$((10#$NEWEST))" ] || { echo "the live release's newest migration is $NEWEST, not $MIGRATION: nothing changed"; exit 1; }
# 2. Back up with the installed command; it must print "backup ok".
out=$(runuser -u finaethrex -- /opt/finaethrex/app/.venv/bin/finaethrex-backup --db $D/finaethrex.db --dest /opt/finaethrex/backups/manual) || out=
echo "$out"; grep -q '^backup ok:' <<<"$out" || { echo "the backup did not say backup ok: nothing changed"; exit 1; }
# 3. Stop. Nothing below runs unless the service is stopped.
systemctl stop finaethrex && ! systemctl is-active -q finaethrex || { echo "stop failed: nothing moved"; exit 1; }
trap 'echo "FAILED at line $LINENO; the service is stopped. Moved aside so far:"; ls -d $D/*.prev-$T* 2>/dev/null || echo "  nothing"; echo "Put them back with the next block (same T)."' ERR
# 4. Keep the previous database with its -wal/-shm, as a set, and the market data.
for s in '' -wal -shm; do if [ -e $D/finaethrex.db$s ]; then mv -T $D/finaethrex.db$s $D/finaethrex.db.prev-$T$s; fi; done
for s in '' -wal -shm; do if [ -e $D/finaethrex.db$s ]; then echo "$D/finaethrex.db$s is still there: not installing"; exit 1; fi; done
if [ -e $D/market_data ]; then mv -T $D/market_data $D/market_data.prev-$T; fi
# 5. Install, and check the installed copy.
install -o finaethrex -g finaethrex -m 640 "$NEW" $D/finaethrex.db
[ "$(md5sum < $D/finaethrex.db | cut -d' ' -f1)" = "$DB_MD5" ]
install -d -o finaethrex -g finaethrex -m 750 $D/market_data
tar -C $D/market_data --strip-components=1 --no-same-owner -xzf "$MD"
chown -R finaethrex:finaethrex $D/market_data
# 6. Start.
systemctl start finaethrex
rm -- "$NEW" "$MD"
echo "replaced; the previous files are $D/finaethrex.db.prev-$T* and $D/market_data.prev-$T"
EOF
```

Then check as in section 8 (`active`, and 200 from `/login`). If the block stopped with
FAILED, or the check fails, put the previous files back with the next block.

**Putting the previous database back.** Use the same `T` to put back the `.prev-$T`
files of a replace, or set `BACKUP` to a whole backup file instead: one in
`/opt/finaethrex/backups/`, or the one a failed code deploy printed (it also prints
these steps, filled in). The replacement is checked before anything is moved; the live
files are kept as `.failed-<time>`. The service is started only if the database is at
the newest migration the live release knows; otherwise it stays stopped. If the file is
the backup from before the live release was deployed (its `.deploy.json` names that
backup), the
service is also disabled, so a reboot cannot start that release on it: finish with
`scripts/deploy.py ... rollback`, then `sudo systemctl enable finaethrex`. Any other older
file: starting the live release migrates it, which the block tells you how to do.

<!-- server-block: put-back -->
```bash
sudo bash <<'EOF'
set -euo pipefail
T=              # the T of the replace to undo, or leave empty and set BACKUP
BACKUP=         # or a whole backup file, e.g. /opt/finaethrex/backups/deploy/<file>.db
D=/opt/finaethrex/data; F=$(date -u +%Y%m%dT%H%M%SZ)
PY='import sqlite3, sys; c = sqlite3.connect("file:" + sys.argv[1] + "?" + sys.argv[2], uri=True); ok = c.execute("pragma integrity_check").fetchone()[0]; print(ok if ok == "ok" else "damaged", c.execute("select max(version) from schema_migrations").fetchone()[0], c.execute("select count(*) from runs").fetchone()[0]); sys.exit(ok != "ok")'
whole() { python3 -c "$PY" "$1" immutable=1; }                     # a file with no -wal: makes no side files
with_wal() { runuser -u finaethrex -- python3 -c "$PY" "$1" mode=ro; } # reads its own -wal; any -shm is finaethrex's
num() { case "${1:-}" in ''|*[!0-9]*) return 1;; esac; }
N=$(ls /opt/finaethrex/app/src/finaethrex/store/migrations | sed -n 's/^\([0-9]\{4\}\)_.*\.sql$/\1/p' | sort -n | tail -1)
num "$N" || { echo "cannot read the live release's migrations: nothing moved"; exit 1; }
NEWEST=$((10#$N))
# 1. Check the replacement; nothing has changed yet.
if [ -n "$BACKUP" ]; then
  [ -f "$BACKUP" ] && [ ! -L "$BACKUP" ] && [ ! -e "$BACKUP-wal" ] || { echo "$BACKUP is not a whole backup file: nothing moved"; exit 1; }
  out=$(whole "$BACKUP") || { echo "$BACKUP is damaged or unreadable: nothing moved"; exit 1; }
elif [ -n "$T" ] && [ -f $D/finaethrex.db.prev-$T ] && [ ! -L $D/finaethrex.db.prev-$T ]; then
  if [ ! -e $D/finaethrex.db.prev-$T-wal ] && [ -e $D/finaethrex.db-wal ]; then
    echo "$D/finaethrex.db.prev-$T has no -wal of its own but the live database has one: look by hand; nothing moved"; exit 1
  fi
  out=$(with_wal $D/finaethrex.db.prev-$T) || { echo "$D/finaethrex.db.prev-$T is damaged or unreadable: nothing moved"; exit 1; }
else
  echo "no $D/finaethrex.db.prev-$T and no BACKUP: nothing moved"; exit 1
fi
set -- $out
num "${2:-}" || { echo "no migration number in the replacement ($out): nothing moved"; exit 1; }
[ "$2" -le "$NEWEST" ] || { echo "the replacement is at migration $2, newer than the live release's $NEWEST: nothing moved"; exit 1; }
# 2. Stop. Nothing below runs unless the service is stopped.
systemctl stop finaethrex && ! systemctl is-active -q finaethrex || { echo "stop failed: nothing moved"; exit 1; }
# 3. Set the live database aside with its -wal/-shm, as a set.
for s in '' -wal -shm; do if [ -e $D/finaethrex.db$s ]; then mv -T $D/finaethrex.db$s $D/finaethrex.db.failed-$F$s; fi; done
for s in '' -wal -shm; do if [ -e $D/finaethrex.db$s ]; then echo "$D/finaethrex.db$s is still there: not installing"; exit 1; fi; done
# 4. Put the replacement in: a backup is copied; a .prev set moves back whole, with the market data.
if [ -n "$BACKUP" ]; then
  install -o finaethrex -g finaethrex -m 640 "$BACKUP" $D/finaethrex.db
else
  for s in '' -wal -shm; do if [ -e $D/finaethrex.db.prev-$T$s ]; then mv -T $D/finaethrex.db.prev-$T$s $D/finaethrex.db$s; fi; done
  if [ -e $D/market_data.prev-$T ]; then
    if [ -e $D/market_data ]; then mv -T $D/market_data $D/market_data.failed-$F; fi
    mv -T $D/market_data.prev-$T $D/market_data
  fi
fi
# 5. Start only if the database is whole and at the live release's newest migration.
[ -f $D/finaethrex.db ] && out=$(with_wal $D/finaethrex.db) || { echo "$D/finaethrex.db is missing or damaged: not starting"; exit 1; }
set -- $out
num "${2:-}" || { echo "no migration number in $D/finaethrex.db ($out): not starting"; exit 1; }
REC=$(readlink -f /opt/finaethrex/app)/.deploy.json
if [ "$2" = "$NEWEST" ]; then
  systemctl start finaethrex
  echo "put back (migration $2, $3 runs) and started; the replaced files are $D/*.failed-$F*"
elif [ -n "$BACKUP" ] && [ -f "$REC" ] && grep -qF "\"backup\": \"$BACKUP\"" "$REC"; then
  # the backup from before the live release was deployed: its code would migrate it again
  systemctl disable -q finaethrex
  echo "put back (migration $2), the backup from before the live release (which knows $NEWEST) was deployed."
  echo "The service is stopped and disabled: run scripts/deploy.py ... rollback, then (as root) systemctl enable finaethrex"
else
  echo "put back (migration $2); the service is stopped. Starting the live release migrates this database to $NEWEST: (as root) systemctl start finaethrex"
fi
EOF
```

Never put a database file next to a `-wal` or `-shm` that belongs to another file: move
each file with its own side files, and nothing else. Delete the `.prev-`/`.failed-`
files once the new data has run for a while. Restoring from the dated backups is also
in [backup-and-restore.md](backup-and-restore.md).

## 5. Account

One login: a username, a password, and a 6-digit code from Google Authenticator. Set
it up on the server, over SSH, with your phone at hand:

```bash
timedatectl | grep synchronized    # "yes": the codes depend on the server's clock
sudo /opt/finaethrex/app/.venv/bin/python -m finaethrex.api.enrol \
  --user admin --env-file /etc/finaethrex/env
```

It asks for the password twice (at least 12 characters), then shows a key. In Google
Authenticator: **+ > Enter a setup key**, type the key, choose **Time based**. Type the
code the app then shows: only if it is right are the username, the password's scrypt
hash and the key written to `/etc/finaethrex/env` (root-only, mode 600). The password
itself is never stored or shown.

With an account set, only it logs in: a `FINAETHREX_DASHBOARD_TOKEN` in the same file is
ignored. A lost phone, or a new password: run the same command again, then restart the
dashboard (`sudo systemctl restart finaethrex`). Restarting logs everyone out.

### Several accounts

Each person gets their own username, password and authenticator key, their own lockout
count and their own sessions. The accounts live in one file the service user owns,
`/opt/finaethrex/accounts/accounts.json` (mode 600), managed with `finaethrex-accounts`
as that user. The dashboard reads the file again whenever it changes: adding,
disabling, deleting or re-enrolling an account needs no restart and signs nobody else
out.

Once, as root: make the folder, and point the dashboard at the file.

```bash
sudo install -d -o finaethrex -g finaethrex -m 700 /opt/finaethrex/accounts
```

Then enrol the first account (below), and only then edit `/etc/finaethrex/env`: add
`FINAETHREX_DASHBOARD_ACCOUNTS=/opt/finaethrex/accounts/accounts.json` and remove the
three `FINAETHREX_DASHBOARD_USER`, `_PASSWORD_HASH` and `_TOTP_SECRET` lines (the
dashboard refuses to start with both), then `sudo systemctl restart finaethrex`.

Each account, with its person's phone at hand (or let them scan the QR code on your
screen):

```bash
A="sudo -u finaethrex /opt/finaethrex/app/.venv/bin/finaethrex-accounts --file /opt/finaethrex/accounts/accounts.json"
$A add --user alice      # password twice, a QR code to scan, then one code from the app
$A list                  # names and states (enabled, disabled, pending, awaiting approval)
$A disable --user alice  # out at the next request; others untouched
$A enable --user alice
$A delete --user alice   # asks for the name again
```

**Invites: for someone not at your screen.** Follow [invites.md](invites.md), step by
step: invite, what to send, what they do, how to see it waiting, approve, cancel. In
short:
- `$A invite --user dora --db /opt/finaethrex/data/finaethrex.db` makes a *pending*
  account and prints a temporary password once. The password is kept only as a scrypt
  hash, works once and expires after 48 hours.
- The person signs in with it, leaving the code box empty. On the site's setup page they
  choose their own password and authenticator key.
- The account then *awaits approval* until `$A enable --user dora`. `delete` cancels.

While any account is pending (open, expired or used invite) or awaiting approval, the
accounts file is version 2, which releases from before the invites release (9 Dec 2026)
cannot read. See
"Going back" in section 9.

**Before the first invite, once.** For invites, the read-only demo writes the accounts
file, at two moments only:
- signing in with a temporary password marks that invite used;
- finishing setup turns it into an account awaiting approval.

Everything else stays read-only. Without write access, an invited person's temporary
password is refused as if it were wrong. Set it up as follows:

1. The accounts file must be in use (above): `$A list` shows your own account, and
   `/etc/finaethrex/env` has `FINAETHREX_DASHBOARD_ACCOUNTS` and none of the three
   single-account lines.
2. The folder must belong to the service user, mode 700. The file and its lock file
   `.accounts.lock` must be mode 600, all owned by `finaethrex`. Check:

   ```bash
   sudo ls -la /opt/finaethrex/accounts    # drwx------ finaethrex finaethrex, -rw------- for each file
   ```

   If anything is owned by root (a command run without `sudo -u finaethrex`), fix it.
   Name each file: a `*` would be expanded by your own shell, which cannot read the
   folder.

   ```bash
   sudo chown -R finaethrex:finaethrex /opt/finaethrex/accounts
   sudo chmod 700 /opt/finaethrex/accounts
   sudo chmod 600 /opt/finaethrex/accounts/accounts.json /opt/finaethrex/accounts/.accounts.lock
   ```
3. In the unit (section 6), add the folder to `ReadWritePaths`, then
   `sudo systemctl daemon-reload && sudo systemctl restart finaethrex`.
4. Check the journal has no warning about it:
   `journalctl -u finaethrex --since -5min | grep "the service cannot write"` must print
   nothing. Also check `/login` answers 200 (section 8).

The service can then write only that folder and `/opt/finaethrex/data`. The site's code
makes only the two changes above, each to the one named pending invite. It never adds,
enables, deletes or changes any other account.

`add` on an existing name gives it a new password and key after you type the name
again (a lost phone); its old sessions end. Five wrong sign-ins for one username in five
minutes lock that account for 15 minutes; other accounts are unaffected. Every sign-in
and refusal is logged with the username (never a password, code or key; an unknown
username is logged as such): `journalctl -u finaethrex | grep sign-in`. The same goes
into the decision log, the database's append-only `sign_ins` table (time, username when
it names an account, result); the latest 20:

```bash
sudo -u finaethrex /opt/finaethrex/app/.venv/bin/python -c "import sqlite3; c = sqlite3.connect('file:/opt/finaethrex/data/finaethrex.db?mode=ro', uri=True); [print(*r) for r in c.execute('SELECT at, username, result FROM sign_ins ORDER BY id DESC LIMIT 20')]"
```

With `--read-only`, every account can view and none can approve, reject or exit anything.

No `ANTHROPIC_API_KEY` in the website's environment, and no `LIVE_TRADING_ENABLED` anywhere
on this server. The trial's key is in a file the website's user cannot read
(docs/trial-server.md).

## 6. Service

`/etc/systemd/system/finaethrex.service`:

```ini
[Unit]
Description=Finaethrex dashboard (read-only demo, paper trading)
After=network.target

[Service]
User=finaethrex
Group=finaethrex
WorkingDirectory=/opt/finaethrex/app
EnvironmentFile=/etc/finaethrex/env
ExecStart=/opt/finaethrex/app/.venv/bin/finaethrex-dashboard --read-only \
  --db /opt/finaethrex/data/finaethrex.db --data-dir /opt/finaethrex/data/market_data \
  --host 127.0.0.1 --port 8000 --public-url https://<host>
Restart=on-failure
RestartSec=5
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
ReadWritePaths=/opt/finaethrex/data -/opt/finaethrex/accounts

[Install]
WantedBy=multi-user.target
```

`/opt/finaethrex/app` is a link to the live release (section 3), so the unit does not
change from one release to the next. `/opt/finaethrex/accounts` in `ReadWritePaths` is
for invites (section 5). The `-` before it lets the unit start on a server without that
folder (the single-account setup); without the `-`, systemd refuses to start it. Without
the entry, accounts still sign in, but invited people cannot, and the journal says so at
start.

**The Crypto section on the demo: `--crypto-public`.** Add it to the `ExecStart` line to
show the Crypto menu link, `/crypto` with a card for each coin in `config/crypto.toml`,
and `/crypto/trading` with its six steps. A source whose terms do not allow public
display (Coinbase's do not) is never read: each card says "Prices are not shown on the
demo: the current source's terms do not allow public display". Never copy crypto data
files to the server, and never use `--crypto` here: it shows every figure. A source whose
licence allows display (`public_display = True`) shows its prices on the same pages with
no other change. After editing the unit: `sudo systemctl daemon-reload && sudo systemctl
restart finaethrex`.

**The paper trial on the demo: `--trial-summary`.** Add
`--trial-summary /var/lib/finaethrex-trial-summary/trial-summary.json` to the `ExecStart` line to show
the Paper trial link and `/trial`, behind the login: percentages, counts, dates and share
symbols, the shares bought and what was paid for them, the trial's own cash and the
analyst's cost. With it, every page's top bar, Home,
Portfolio and Performance show the trial (owner, 13 Dec 2026). The store's own account is
on one page, `/demo-account`, and its money on no other: a test walks every page. Recommendations
shows what the trial bought or ordered, and no page asks for a decision; the store's old
proposals are on `/demo-account/proposals`. Deploy a release that knows the option first: an older one does not start
with it, so **take it out of the unit before rolling back** to one. The page
reads the file each time, so a new summary needs no restart. Never copy a trial
database or its prices here, and never use `--trial-db`: it shows amounts, and the
dashboard refuses it on the demo.

```bash
sudo systemctl daemon-reload && sudo systemctl enable --now finaethrex
systemctl status finaethrex --no-pager
```

## 7. HTTPS

`/etc/caddy/Caddyfile`:

```
<host> {
	encode gzip
	header Strict-Transport-Security "max-age=31536000"
	reverse_proxy 127.0.0.1:8000 {
		header_up X-Real-IP {remote_host}
	}
}
```

`header_up X-Real-IP {remote_host}` replaces any X-Real-IP a visitor sends with the
address the connection really came from. The dashboard counts failed logins by that
value, and reads it only from requests that come from 127.0.0.1; it never reads
X-Forwarded-For. Without this line every visitor counts as the proxy, and five wrong login
attempts from anyone lock everyone out for five minutes.

```bash
sudo caddy validate --config /etc/caddy/Caddyfile && sudo systemctl reload caddy
```

Caddy gets and renews the certificate itself, once DNS points at the server.

## 8. Check

```bash
curl -sI https://<host>/login | head -1                    # HTTP/2 200
curl -s -o /dev/null -w '%{http_code}\n' http://<server-ip>:8000/   # 000: not reachable
journalctl -u finaethrex -n 20 --no-pager
```

In a browser: log in with the username, password and code. The top bar says **Read-only demo**, and no
proposal shows Approve or Reject.

## 9. Updating

Code: use `scripts/deploy.py` (section 3); don't type the steps by hand. Data: follow
section 4 exactly, as written. In the 8 Dec 2026 deploys the site went down twice: a
hand-typed `cd /opt/finaethrex/app` ran as `ubuntu`, failed, and skipped the install
after the old code had been deleted; and a stale database copy from `/tmp` was uploaded.

1. `--dry-run` first, and read what it will run.
2. Code: `python scripts/deploy.py --host <server-ip> --key <key>.pem code --commit
   origin/main`. It backs up the database itself and must end with `DONE`.
3. Data, if needed: section 4.
4. The checks in section 8.

Going back to the previous release, by hand:

```bash
python scripts/deploy.py --host <server-ip> --key <key>.pem rollback
```

It refuses if the database is at a migration the previous release does not know, or
cannot be read; then put back the backup made just before the current release went live
(its path is in `/opt/finaethrex/releases/<sha>/.deploy.json`, and the deploy printed it)
with the command the deploy printed (or section 4, "Putting the previous database back",
with `BACKUP=` that file), and run `rollback` again. If the
previous release does not come up, the tool stops the service and reads the database's
migration. If it is still the one the release you rolled back from runs on, it switches
back, starts that release and checks it, so the site is up as before. Otherwise (a
backup was put back for this rollback, which that release would migrate again), or if
the switch back fails its check, it leaves the service stopped. If the switch itself
fails, nothing is stopped. `status` shows the links, the
releases, the live release's newest migration and the database's, and changes nothing.

**Going back past the invites release (migration 15, 9 Dec 2026).** Two things stop the
older release, so do them first:

1. **The accounts file.** An older release refuses a version 2 file, and the service
   does not start. Run `$A list`, then:
   - for every `pending` account, run `$A delete --user NAME` (`enable` refuses them);
   - for every `awaiting approval` account, run `$A enable --user NAME` only if you
     would approve it anyway, else `$A delete --user NAME`.

   Repeat until `list` shows only `enabled` and `disabled`. The file is then version 1
   again: check with `sudo -u finaethrex head -c 20 /opt/finaethrex/accounts/accounts.json`.
2. **The database.** `rollback` refuses, because the older release does not know
   migration 15. Put back the backup taken just before the deploy (as above). The
   sign-in record's rows since then are lost with it. To keep them, first print them
   with the command in section 5 and save the output.

Then run `rollback`. Putting the database back leaves the service stopped and turned
off at boot, so afterwards run `sudo systemctl enable finaethrex` and check `/login`
(section 8). The extra `ReadWritePaths` entry can stay: it is harmless to the older
release.

## 10. Teardown

1. In Lightsail: take a snapshot only if the demo will be needed again, then **delete
   the instance**. The database copy and the account settings go with it.
2. **Release the static IP**: an unattached static IP is billed.
3. Delete any snapshots you no longer need.
4. Remove the A record for `<host>` at the DNS provider, so the name does not point at
   an address AWS may give to someone else.
5. On your machine: remove the server from `~/.ssh/known_hosts`
   (`ssh-keygen -R <server-ip>`) and delete the SSH key if it was made for the demo.
