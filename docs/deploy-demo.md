# Hosting the read-only demo

How to put the dashboard on a small server so people can look at the real platform:
the latest runs, proposals, risk verdicts and traces. It runs with `--read-only`, so
nothing can be approved, rejected or exited, and it is paper trading only. Nothing on
the server runs the analyst or talks to a broker.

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
time; nothing about the server is stored in the repository.

```
/opt/finaethrex/
  app -> releases/<sha>          the live release (the service runs from here)
  previous -> releases/<sha>     the release before it, for rollback
  releases/<sha>/                one folder per commit: the code and its own .venv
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
2. Unpacked into `releases/<sha>`, beside the running release, which is not touched. The
   venv is installed there as the `finaethrex` user, in its own shell (`/opt/finaethrex`
   is mode 750: a `cd` there as `ubuntu` fails). Only the app: not `[dev]`, not
   `[yfinance]`.
3. Checked with the release's own interpreter: `python -m finaethrex.api.main --help`
   must offer `--read-only`, the backup module must import, and the new code must know
   the database's migration (a database that cannot be read stops the deploy here).
4. The database is backed up with the installed `finaethrex-backup`, which must print
   `backup ok`. This is the last step before the switch, so the backup is as recent as
   it can be. The backup's path and migration are written to
   `releases/<sha>/.deploy.json`.
5. `previous` and then `app` are switched, each by renaming a new link over the old one
   (`ln -s` to a temporary name, `mv -T`), so `app` always points at a whole release. If
   `app` cannot be switched, `previous` is put back as it was in the same command.
   Then `systemctl restart finaethrex`, and `/healthz` must answer `ok` with the new
   commit as its version (within a minute).
6. Old releases are removed, keeping `--keep` (default 3), never the live or previous one.

If anything fails before step 5, nothing was switched and the old release still runs.
If step 5 fails, the tool switches `app` back, and restarts the old release. If the
database's migration is a number other than the one the backup was made at, the new code
migrated it (the old code would refuse it), so the tool restores the backup: it first
copies the backup (and its `-wal`, if it has one) in beside the live file, checkpoints
the copy so it is whole on its own, and checks its migration (nothing is stopped yet),
then stops the service, sets the migrated file aside (`finaethrex.db.replaced-<time>`,
with its `-wal`/`-shm`), moves the copy in and starts again. If any step fails, the
tool works out from the files on the server how far it got: the database that was live
goes back with its own `-wal`/`-shm` (never another file's), anything it had moved in
goes to `.failed-restore-<time>`, and the service is started. If
the database cannot be read at all (locked, say), that is not proof of a migration: the
tool restores nothing, restarts the old release and names the backup for you to decide.
It ends by saying which release is live and whether the database was restored.

`/healthz` answers `{"status": "ok", "version": "<commit>"}` without a login and shows
nothing else; it answers 503 if the database does not open at the migration the code
expects. The commit comes from `git archive` (`export-subst` on
`src/finaethrex/api/health.py`). Releases from before it (7a94638) answer with a
redirect to `/login`; for them the tool checks that `/login` answers instead.

**Once, to start using release folders** (`convert`): the server deployed before this
tool has a plain `/opt/finaethrex/app` folder, at commit `7a94638`. This turns it into the
first release without stopping the site:

```bash
python scripts/deploy.py --host <server-ip> --key <key>.pem --dry-run convert --commit 7a94638
python scripts/deploy.py --host <server-ip> --key <key>.pem convert --commit 7a94638
```

It checks every file of `7a94638` against the live folder by md5 (and stops if one
differs), copies the folder to `releases/<full sha>` with `cp -a`, checks it with the
copy's own interpreter, backs up
the database, then makes `app` a link to the copy and keeps the folder as
`/opt/finaethrex/app.pre-release-<time>`. A folder cannot be renamed over by a link, so
there are two renames a moment apart; the running service is not affected, as its files
are already open. It then restarts and checks `/login`; if that fails it puts the folder
back (also if the second rename or the restart fails), and starts the service. Delete
`app.pre-release-<time>` by hand once the next code deploy has worked. (The
copied venv's scripts start `/opt/finaethrex/app/.venv/bin/python`, which is that
release's own while `app` points at it, as it does whenever it is live.)

A new server has no `app` yet: install it once by hand as in this section at commit
7a94638 (`git show 7a94638:docs/deploy-demo.md`), finish sections 4 to 8, then `convert`.

## 4. Data

```bash
python scripts/deploy.py --host <server-ip> --key <key>.pem data \
  --db finaethrex-real.db --market-data market_data
```

Either option can be given alone. On your machine the database is copied with SQLite's
backup (it includes changes still in the write-ahead log; a plain `cp` of a database in
use can miss them), opened read-only, into a new folder under `deploy-work/` (or
`--work`, never under `/tmp`: on 8 Dec 2026 an older copy left in `/tmp`, at migration
10, was uploaded instead of the new one, migration 0011 failed and the service did not
start). The copy must pass `integrity_check` and match the source's migration and run
count, and its migration must equal the newest migration of the live release (otherwise
nothing is uploaded; `--expect-migration` overrides). Your own database is not touched.

On the server, in order: the upload's md5 must equal the local one (checked again after
it is copied beside the live database, and its migration and run count read there), all
before the service is stopped. Then: stop; back up the live database
(`finaethrex-backup`); checkpoint it and leave WAL mode, then remove its `-wal`/`-shm`;
keep it as `finaethrex.db.prev-<time>`; rename the new one into place and read its
migration and run count again; the same for `market_data` (the old folder is kept as
`market_data.prev-<time>`); start; check. If the check fails, the new files are set aside
as `.failed-<time>`, the previous ones are put back and the service started again; what
to move is read from the files on the server (so a step that failed half-way, or a lost
connection, is handled), each step is tried even if one before it fails, and the tool
lists any that did. The
newest `--keep` `.prev-` files are kept.

`market_data` must come from an importer that writes each symbol's market (US market
data, PR #24 on): an older folder is refused by the loader with "is missing market".
Import again first: `python -m finaethrex.data.importer --universe ftse100 --universe us
--out market_data --replace`.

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

No `ANTHROPIC_API_KEY`, and no `LIVE_TRADING_ENABLED`, on this server.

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
ReadWritePaths=/opt/finaethrex/data

[Install]
WantedBy=multi-user.target
```

`/opt/finaethrex/app` is a link to the live release (section 3), so the unit does not
change from one release to the next.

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

Use `scripts/deploy.py` (section 3); don't type the steps by hand. In the 8 Dec 2026
deploys the site went down twice: a hand-typed `cd /opt/finaethrex/app` ran as `ubuntu`,
failed, and skipped the install after the old code had been deleted; and a stale
database copy was uploaded. The tool installs beside the live release, checks the upload
by md5, and switches back on a failed check.

1. `--dry-run` first, and read what it will run.
2. Code: `python scripts/deploy.py --host <server-ip> --key <key>.pem code --commit
   origin/main`. It backs up the database itself and must end with `DONE`.
3. Data: `... data --db finaethrex-real.db --market-data market_data`.
4. The checks in section 8.

Going back to the previous release, by hand:

```bash
python scripts/deploy.py --host <server-ip> --key <key>.pem rollback
```

It refuses if the database is at a migration the previous release does not know (or
cannot be read); then give the backup made just before the current release went live
(its path is in `/opt/finaethrex/releases/<sha>/.deploy.json`, and the deploy printed
it): `rollback --restore-db /opt/finaethrex/backups/<file>.db`. Only a `.db` file in
`backups/` or a kept `data/finaethrex.db.prev-<time>` / `.replaced-<time>` is accepted,
never the live database, nor a link (checked on the server). Everything is checked
before the switch (the file exists, it is copied in beside the live one with its `-wal`
and checkpointed, and its migration is one the previous release knows); the live
database is not read, since it may be why you restore. If anything fails after the
switch, including the health check, the tool puts the database that was live back and
switches back. `status` shows the links, the
releases and the database's migration, and changes nothing. Restoring by hand is in
[backup-and-restore.md](backup-and-restore.md).

## 10. Teardown

1. In Lightsail: take a snapshot only if the demo will be needed again, then **delete
   the instance**. The database copy and the account settings go with it.
2. **Release the static IP**: an unattached static IP is billed.
3. Delete any snapshots you no longer need.
4. Remove the A record for `<host>` at the DNS provider, so the name does not point at
   an address AWS may give to someone else.
5. On your machine: remove the server from `~/.ssh/known_hosts`
   (`ssh-keygen -R <server-ip>`) and delete the SSH key if it was made for the demo.
