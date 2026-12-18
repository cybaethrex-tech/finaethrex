# The paper trial on the server

Owner's decision, 13 Dec 2026: the £10,000 paper trial moves from the owner's machine to
the demo server, so it no longer depends on that machine. This replaces the rule that no
API key goes on the server. The reason: paper money only, with security hardening to
follow (section 9). The trial's rules, budget, history and start date do not change.

Placeholders are those of docs/deploy-demo.md. Nothing here touches a broker or real money.

## 1. What is kept apart

| | Website | Trial |
| --- | --- | --- |
| System user | `finaethrex` | `finaethrex-trial` |
| Code | `/opt/finaethrex/app` | `/opt/finaethrex-trial/app` (owned by root) |
| Data | `/opt/finaethrex/data` | `/var/lib/finaethrex-trial` (mode 700): `trial/` (databases, prices, reports), `backups/`, `key/` |
| Runs | always, `--read-only` | 06:30 London, Tuesday to Saturday |

The one thing they share is `/var/lib/finaethrex-trial-summary/trial-summary.json`. The
trial writes it and the website's group may read it. It holds no share price, no
position's value now and no account value; it does hold each order's shares and what was
paid for them (`trial/summary.py`). **When its version changes, deploy the website first**:
an older website refuses a newer file and shows no trial figures.

## 2. Memory first

The server has 909 MB and no swap, with about 400 MB free beside the website. The price
import alone needs 340 to 420 MB (measured on 13 Dec 2026). So a run needs a swap file, or
a larger server. The service is capped at 600 MB of memory and 1 GB of swap, and is the
first thing stopped if memory runs out, so the website stays up.

```bash
sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile
sudo mkswap /swapfile && sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
echo 'vm.swappiness=10' | sudo tee /etc/sysctl.d/60-finaethrex.conf && sudo sysctl --system
free -m
```

## 3. Users and folders (once)

```bash
sudo useradd --system --home-dir /var/lib/finaethrex-trial --shell /usr/sbin/nologin finaethrex-trial
sudo install -d -o finaethrex-trial -g finaethrex-trial -m 700 /var/lib/finaethrex-trial \
  /var/lib/finaethrex-trial/trial /var/lib/finaethrex-trial/backups /var/lib/finaethrex-trial/key
sudo install -d -o finaethrex-trial -g finaethrex -m 2750 /var/lib/finaethrex-trial-summary
sudo install -d -o root -g root -m 755 /opt/finaethrex-trial /opt/finaethrex-trial/releases
```

The `2` in `2750` gives each new summary the group `finaethrex`, so the website can read it.
Check that the website's user cannot read the trial:
`sudo -u finaethrex ls /var/lib/finaethrex-trial` must say "Permission denied".

## 4. The code

On your machine, from a clean checkout of `main`:

```bash
SHA=$(git rev-parse origin/main)
git archive --format=tar.gz -o /tmp/trial-$SHA.tgz $SHA
scp -i <key>.pem /tmp/trial-$SHA.tgz ubuntu@<server-ip>:
```

On the server, with `SHA=` that commit:

```bash
R=/opt/finaethrex-trial/releases/$SHA
sudo mkdir $R && sudo tar -xzf ~/trial-$SHA.tgz -C $R
sudo python3 -m venv $R/.venv
sudo $R/.venv/bin/pip install --no-cache-dir "$R[yfinance]"
sudo ln -sfn $R /opt/finaethrex-trial/app.new && sudo mv -T /opt/finaethrex-trial/app.new /opt/finaethrex-trial/app
sudo install -m 644 $R/deploy/trial-server/*.service $R/deploy/trial-server/*.timer /etc/systemd/system/
sudo systemctl daemon-reload
```

Going back: point the link at the previous folder in `releases/` in the same way.

## 5. Moving the trial

**Two runners must never run at once.** The order is: local timer off, copy, compare,
server timer on.

1. On your machine, turn the timer off and check that nothing is running. Both must say
   `inactive`:

   ```bash
   systemctl --user disable --now finaethrex-trial.timer
   systemctl --user is-active finaethrex-trial.timer finaethrex-trial.service
   ```

2. Fold the write-ahead log into each database, then list every file's hash:

   ```bash
   umask 077; W=~/finaethrex-trial-move; mkdir -m 700 $W   # private: it holds a copy of the real database
   cd ~/finaethrex-trial
   for d in finaethrex-trial-10000.db finaethrex-trial.db; do
     python3 -c "import sqlite3,sys; c=sqlite3.connect(sys.argv[1]); print(c.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone(), c.execute('PRAGMA integrity_check').fetchone()); c.close()" $d
   done        # each must print (0, 0, 0) ('ok',)
   ls *-wal *-shm 2>/dev/null    # must print nothing
   find . -type f ! -name '*.trial-lock' ! -name '.market_data.import-lock' -print0 | sort -z | xargs -0 sha256sum > $W/trial.sha256
   tar -czf $W/trial-move.tgz --exclude='*.trial-lock' --exclude='.market_data.import-lock' .
   scp -p -i <key>.pem $W/trial-move.tgz $W/trial.sha256 ubuntu@<server-ip>:
   ```

3. On the server, unpack and compare. Every line must end `OK`:

   ```bash
   T=/var/lib/finaethrex-trial/trial
   sudo tar -xzf ~/trial-move.tgz -C $T --no-same-owner
   sudo chown -R finaethrex-trial:finaethrex-trial $T && sudo chmod -R go-rwx $T
   sudo sh -c "cd $T && sha256sum --check --strict /home/ubuntu/trial.sha256" | grep -v ': OK$'; echo "nothing above = identical"
   sudo -u finaethrex-trial sh -c "cd /opt/finaethrex-trial/app && .venv/bin/python -m finaethrex.trial status --db $T/finaethrex-trial-10000.db --data $T/market_data"
   rm ~/trial-move.tgz ~/trial.sha256
   ```

   The status must match your machine's, taken before the move.

   The website's unit must read the summary from
   `/var/lib/finaethrex-trial-summary/trial-summary.json` (`--trial-summary`,
   docs/deploy-demo.md section 6). If it names another file, change it and restart the
   website, or its Trial page stays on the old figures.

4. Only then turn the server's timers on:

   ```bash
   sudo systemctl enable --now finaethrex-trial.timer finaethrex-trial-backup.timer
   systemctl list-timers 'finaethrex-trial*'
   ```

5. On your machine, delete the archive, and rename the old folder so nothing can run on
   it by mistake:

   ```bash
   rm -r ~/finaethrex-trial-move
   mv ~/finaethrex-trial ~/finaethrex-trial.moved-to-server
   ```

If step 3 fails, delete what was copied and turn the local timer back on. Nothing on your
machine has changed.

## 6. The API key

The key is read only for a paid run, and a run is paid only on the dates approved in
`config/trial.toml` (`paid_run_dates`). A free update never opens the file. A paid run
without the key is refused, at no cost: that day gets a free update that says so, and its
paid run is lost, since a missed date is not made up.

Create a separate key for the server, in its own workspace, in the Claude Console. Set that
workspace's spending limit low ($15 for the runs approved on 13 Dec 2026). Then type it in
yourself:

```bash
ssh -t -i <key>.pem ubuntu@<server-ip>
sudo -u finaethrex-trial bash -c 'umask 077; read -rsp "Paste the key, then Enter: " k; printf "%s\n" "$k" > /var/lib/finaethrex-trial/key/anthropic.key; echo'
sudo stat -c '%a %U' /var/lib/finaethrex-trial/key/anthropic.key    # must print: 600 finaethrex-trial
```

What you paste is not shown, and it is not in the shell's history. Afterwards remove the
old key from your machine (`rm ~/.config/finaethrex/anthropic.key`) and delete it in the
Console, since the trial no longer runs there.

## 7. Looking at it, and stopping it

```bash
sudo sh -c 'ls -t /var/lib/finaethrex-trial/trial/reports/*.txt | head -1 | xargs cat'   # the last report
sudo journalctl -u finaethrex-trial.service -n 80 --no-pager                             # the last step's log
systemctl list-timers 'finaethrex-trial*'                                                # the next run
sudo systemctl disable --now finaethrex-trial.timer                                      # stop the daily runs
sudo systemctl stop finaethrex-trial.service                                             # stop a run in progress
```

## 8. Backups

The server makes a checked copy of the trial database every day at 05:30 London time and
keeps 14 (`/var/lib/finaethrex-trial/backups`). Once a week, pull the backups and reports
to your machine:

```bash
mkdir -p -m 700 ~/finaethrex-trial-backups && ( umask 077; ssh -i <key>.pem ubuntu@<server-ip> \
  'sudo tar -C /var/lib/finaethrex-trial -czf - backups trial/reports' \
  > ~/finaethrex-trial-backups/trial-$(date +%F).tgz ) && tar -tzf ~/finaethrex-trial-backups/trial-$(date +%F).tgz | tail -3
```

The archive never includes the key.

Each copy `<name>.db` has a `<name>.db.state.tgz` beside it: the trial's marker, its last
report's date, and any stop file, as they were then.

### Restoring a copy

The same steps whether the live database is damaged, deleted, or was never there (a
rebuilt server):

```bash
sudo systemctl disable --now finaethrex-trial.timer finaethrex-trial-backup.timer
systemctl show -p ActiveState finaethrex-trial.service      # must say inactive or failed
T=/var/lib/finaethrex-trial; sudo ls $T/backups             # choose a copy
trial() { sudo -u finaethrex-trial sh -c 'cd /opt/finaethrex-trial/app && exec .venv/bin/python -m finaethrex.trial "$@"' sh "$@"; }
trial restore --db $T/trial/finaethrex-trial-10000.db --copy $T/backups/<name>.db
```

It checks the copy first, and refuses while a run is in progress or on a closed
trial that is still there (a lost one comes back closed). What
was there is kept in `trial/set-aside-<time>-…`. If it is cut short, run it again.

**The restored trial is left stopped: free updates only.** Paid runs made after the copy
are not in it, so the budget would not count them. Before any paid run:

1. List the paid runs in the restored database, and in the one set aside if it opens:
   `trial status --db <database>`. If it does not open, use the reports in `trial/reports`
   and the Claude Console's usage page.
2. Lower `approved_paid_runs` and `approved_total_cost` in `config/trial.toml` by what the
   copy lacks, as a reviewed change, and install it (section 4).
3. Read the reasons in the stop file:
   `sudo cat $T/trial/finaethrex-trial-10000.db.trial-stopped`. **Remove it only if its one
   reason is "restored from a backup".** Any other reason is the trial's own early stop, or
   a stop file that could not be read: leave the file and decide on that first.

   ```bash
   sudo -u finaethrex-trial rm $T/trial/finaethrex-trial-10000.db.trial-stopped
   ```

Turn both timers back on when you want the free updates again (section 5, step 4); that
may be before step 1.

**On a rebuilt server**, do sections 2 to 4 first. Then unpack the last weekly archive into
`/var/lib/finaethrex-trial`, owned by `finaethrex-trial`. The backups do not hold the prices
(`trial/market_data`) or the first, closed trial (`trial/finaethrex-trial.db` and its side
files). Copy both from the folder kept in section 5, step 5. Then restore, and type the key
in again (section 6).

## 9. Left for later hardening

- The trial and the website share one machine: root on it, or a kernel flaw, reaches both.
- The key is a plain file. Later: an encrypted systemd credential or AWS Secrets Manager.
- The trial may connect anywhere. Later: only the Anthropic API and the price source.
- `ubuntu` has passwordless sudo. Later: a separate deploy user, and SSH through a VPN or
  AWS Session Manager.
- Python packages are installed without pinned hashes.
- Backups are on the same disk until pulled, and are not encrypted.
- Nobody is told when a run fails. Later: an alert from the service.
