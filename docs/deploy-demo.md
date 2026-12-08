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

From your machine, the merged `main`, with no GitHub credentials on the server:

```bash
git archive --format=tar.gz --prefix=app/ origin/main > /tmp/finaethrex-app.tgz
scp -i <key>.pem /tmp/finaethrex-app.tgz ubuntu@<server-ip>:/tmp/
ssh -i <key>.pem ubuntu@<server-ip> '
  sudo rm -rf /opt/finaethrex/app && sudo tar -C /opt/finaethrex -xzf /tmp/finaethrex-app.tgz
  sudo chown -R finaethrex:finaethrex /opt/finaethrex/app && rm /tmp/finaethrex-app.tgz
  sudo -u finaethrex bash -c "cd /opt/finaethrex/app && python3.12 -m venv .venv && .venv/bin/pip install -q ."
  sudo -u finaethrex /opt/finaethrex/app/.venv/bin/finaethrex-dashboard --help | grep -- --read-only'
```

The install runs as the service user, inside its own shell: `/opt/finaethrex` is that
user's home, mode 750, so `ubuntu` cannot `cd` into it, and a `cd` that fails would leave
the commands after it running in the wrong folder. The last line checks the install:
it prints the `--read-only` option.

Only the app is installed: not `[dev]`, not `[yfinance]` (the importer is not run here).

## 4. Data

The database is copied with SQLite's backup, which includes changes still in its
write-ahead log; a plain `cp` of a database in use can miss them.

```bash
python -c 'import sqlite3; s = sqlite3.connect("file:finaethrex-real.db?mode=ro", uri=True); d = sqlite3.connect("/tmp/finaethrex.db"); s.backup(d); d.execute("pragma journal_mode=delete"); print(d.execute("pragma integrity_check").fetchone())'
tar -czf /tmp/market_data.tgz market_data
scp -i <key>.pem /tmp/finaethrex.db /tmp/market_data.tgz ubuntu@<server-ip>:/tmp/
ssh -i <key>.pem ubuntu@<server-ip> '
  sudo install -o finaethrex -g finaethrex -m 640 /tmp/finaethrex.db /opt/finaethrex/data/
  sudo tar -C /opt/finaethrex/data -xzf /tmp/market_data.tgz
  sudo chown -R finaethrex:finaethrex /opt/finaethrex/data && rm /tmp/finaethrex.db /tmp/market_data.tgz'
```

The dashboard migrates the copy to the current schema when it starts. Your own
database is not touched.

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

Follow these steps exactly, as written; don't retype them from memory. In the 8 Dec 2026
deploy, a hand-typed `cd /opt/finaethrex/app` ran as `ubuntu`, failed (the folder is mode
750), and skipped the install after the old code had already been deleted, so the site was
down for about a minute.

1. **Back up the database first**, with the new code's backup command, before anything is
   replaced. It uses only the standard library, so it runs from the unpacked archive
   before the install:

   ```bash
   scp -i <key>.pem /tmp/finaethrex-app.tgz ubuntu@<server-ip>:/tmp/
   ssh -i <key>.pem ubuntu@<server-ip> '
     set -e
     rm -rf /tmp/finaethrex-new && mkdir /tmp/finaethrex-new
     tar -C /tmp/finaethrex-new -xzf /tmp/finaethrex-app.tgz && chmod -R a+rX /tmp/finaethrex-new
     sudo -u finaethrex python3.12 -I /tmp/finaethrex-new/app/src/finaethrex/store/backup.py \
       --db /opt/finaethrex/data/finaethrex.db --dest /opt/finaethrex/backups
     rm -rf /tmp/finaethrex-new'
   ```

   It must print `backup ok: ...`. If it prints `backup FAILED`, stop: don't install.
   Restoring is in [backup-and-restore.md](backup-and-restore.md).
2. **Code:** repeat step 3 exactly (it runs the install as the service user, inside its
   own shell, with `set -e` semantics through `&&`). Its last line must print the
   `--read-only` option; if it doesn't, the install failed and the old code is already
   gone, so fix the install before restarting.
3. `sudo systemctl restart finaethrex`, then the checks in step 8.

Step 3 deletes the running code before installing the new code, so a failed install
leaves the service with nothing to run. Release folders with a switch and rollback are a
follow-up (High priority in [followups.md](followups.md)).

Data: repeat step 4 with the service stopped (`sudo systemctl stop finaethrex` first,
`start` after), after a backup as in 1.

## 10. Teardown

1. In Lightsail: take a snapshot only if the demo will be needed again, then **delete
   the instance**. The database copy and the account settings go with it.
2. **Release the static IP**: an unattached static IP is billed.
3. Delete any snapshots you no longer need.
4. Remove the A record for `<host>` at the DNS provider, so the name does not point at
   an address AWS may give to someone else.
5. On your machine: remove the server from `~/.ssh/known_hosts`
   (`ssh-keygen -R <server-ip>`) and delete the SSH key if it was made for the demo.
