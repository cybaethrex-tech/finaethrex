# Installing the paper trial's daily run

The trial runs on your machine, not the server (docs/trial.md). Do not install the
timer until the simulator (T3) has passed your independent check and is merged: until
then every run is refused ("no simulated account").

Paths below assume the repository is at `~/finaethrex-platform`, as the unit file does.

## 1. The API key file (once)

The key lives in one file only you can read. It is never typed on a command line, put
in the environment, written to the unit files or logged.

```bash
install -d -m 700 ~/.config/finaethrex
( umask 077; cat > ~/.config/finaethrex/anthropic.key )
```

Paste the key, press Enter, then Ctrl-D. Then check it:

```bash
chmod 600 ~/.config/finaethrex/anthropic.key
stat -c '%a %U' ~/.config/finaethrex/anthropic.key    # must print: 600 <your user>
```

The trial refuses a key file that others can read, that is a link, or that holds
anything but the key on one line. Its messages never show the key.

The key goes only to `https://api.anthropic.com`. A live run is refused while
`ANTHROPIC_AUTH_TOKEN`, `ANTHROPIC_BASE_URL`, `ANTHROPIC_CUSTOM_HEADERS` or
`ANTHROPIC_LOG` is set in the
environment, since the SDK would read them. `ANTHROPIC_API_KEY` is ignored.

## 2. The trial database (once per trial)

**Trial 2 (£10,000):** close trial 1 first, so nothing can run on it again, then make
the new database below at `~/finaethrex-trial/finaethrex-trial-10000.db`:

```bash
python -m finaethrex.trial close --db ~/finaethrex-trial/finaethrex-trial.db \
    --reason "whole shares too large for the account" --starting-cash 1000
```


```bash
cd ~/finaethrex-platform && source .venv/bin/activate
python -m finaethrex.trial create --real finaethrex-real.db \
    --db ~/finaethrex-trial/finaethrex-trial-10000.db
```

This copies the real database with SQLite's backup API and marks the copy as a trial
database. The real database is only read. The copy is never overwritten: to start a new
trial, use a new path.

If the real database proposed entries on the day you make the copy, no trial run is
allowed that day: the proposer would skip those shares as "already proposed today".
The first trial run is then the next morning's.

## 3. The timer (06:30 London time, Tuesday to Saturday)

```bash
mkdir -p ~/.config/systemd/user
cp deploy/trial/finaethrex-trial.service deploy/trial/finaethrex-trial.timer \
    ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now finaethrex-trial.timer
loginctl enable-linger "$USER"   # optional: run even when you are not logged in
```

Check it:

```bash
systemctl --user list-timers finaethrex-trial.timer     # the next run time
python -m finaethrex.trial status --db ~/finaethrex-trial/finaethrex-trial-10000.db
journalctl --user -u finaethrex-trial.service -n 50     # the last step's output and report
ls ~/finaethrex-trial/reports/                           # every report, one file a day
```

The simulated account as of the last trial run (cash, waiting orders, open positions,
closed trades, account value), every figure marked simulated:

```bash
python -m finaethrex.trial status --db ~/finaethrex-trial/finaethrex-trial-10000.db \
    --data ~/finaethrex-trial/market_data
```

The machine must be on (or wake) for a run. A missed run happens once when it next
starts; several missed runs become one.

## The Trial page (local dashboard only)

```bash
python -m finaethrex.api --db finaethrex-real.db --data-dir market_data \
    --trial-db ~/finaethrex-trial/finaethrex-trial-10000.db --trial-data ~/finaethrex-trial/market_data \
    --closed-trial-db ~/finaethrex-trial/finaethrex-trial.db
```

`--closed-trial-db` lists an earlier, closed trial separately (trial 1, £1,000), with its
own starting cash, why it closed and what it did. Give it once per closed trial.

Then open http://127.0.0.1:8000/trial. The page opens the trial database read-only, so
a run on the timer can write while you look. It shows prices and amounts, so the
dashboard refuses `--trial-db` together with `--public-url` or `--read-only`; the
server gets only the percentages-only page (next).

## The summary for the demo server

```bash
python -m finaethrex.trial summary --db ~/finaethrex-trial/finaethrex-trial-10000.db \
    --data ~/finaethrex-trial/market_data --closed-db ~/finaethrex-trial/finaethrex-trial.db \
    --out ~/finaethrex-trial/summary.json
```

It only reads the trial, and writes nothing unless the result passes the check in
`trial/summary.py` (no share price, no position's value, no account value).

## 4. Stopping it

- **Stop the daily runs:** `systemctl --user disable --now finaethrex-trial.timer`
- **Stop a run in progress:** `systemctl --user stop finaethrex-trial.service`
- **Remove it completely:**

  ```bash
  systemctl --user disable --now finaethrex-trial.timer
  rm ~/.config/systemd/user/finaethrex-trial.service ~/.config/systemd/user/finaethrex-trial.timer
  systemctl --user daemon-reload
  ```

The runner stops by itself, without the timer being touched, when:

- **4 paid runs have been made or $12 has been spent.** It refuses every further paid
  run until you approve more in `config/trial.toml`, in a reviewed change.
- **The trial stops early** (a 15% fall from the high, or a rule breach). A stop file
  `finaethrex-trial.db.trial-stopped` appears beside the database. Every run is
  refused while it exists; only you remove it, by hand.

Deleting the key file also stops every live run.
