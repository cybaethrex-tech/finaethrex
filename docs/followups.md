# Follow-ups

Review findings rated below important, recorded instead of fixed on the branch where
they were found. One line each, with where it came from.

- PR #13: the proposer sizes against `store.latest_snapshot()` (latest by time), not the snapshot its own run just wrote (`pipeline/weekly.py`, proposer step); they differ if a later snapshot exists.
- PR #13: the proposer skips entries when cash < 0 or equity <= 0, but not when start-of-day equity <= 0, which the gate blocks (`proposer/proposer.py`); those entries show as blocked instead of skipped with a reason.
- PR #13: the proposal card's "Equity used for risk" note shows the latest verdict's equity beside the run snapshot's stale list (`api/queries.py` `_stale_in_run`); after a re-check against a newer snapshot they disagree. It also leaves out foreign-currency holdings.
- PR #13: the `run_weekly` docstring lists only PipelineRefused and StepFailed; it can also raise FailureNotRecorded and StoreError (`pipeline/weekly.py`).
- PR #13: `config/screener.toml` lists only 25 and 26 Dec for 2024, so the calendar counts 2024 as covered and the proposer's year check passes for 2024 dates whose other closures (1 Jan, 29 Mar, 1 Apr, 6 May, 27 May, 26 Aug) are missing; list them all or start the list in 2025.
- PR #13: `FailureNotRecorded` always says "the run is still open: abandon it", but recording the failure also fails when the run was already abandoned (`pipeline/weekly.py` execute); re-read the run's status before advising.
- PR #13: `abandon` crashes with a traceback (exit 1) on a database error in `migrate` or Store setup instead of "refused" with exit 2 (`pipeline/__main__.py` abandon_command).
- PR #13: the card's stale value adds stale holdings of different currencies into one figure in the order's currency (`api/queries.py` `stale_value`, `_card.html`).
- PR #13: `PipelineAccount.describe()` prints "starting cash None" when there is no snapshot and no starting cash (`pipeline/account.py`).
- [x] Done in the dashboard redesign: Home's "waiting for your decision" leaves expired proposals out and counts them apart. PR #14: Overview's "Undecided … waiting for you" tile and the History page count expired proposals as undecided (`api/queries.py` `run_summary`); count them apart.
- [x] Done in the dashboard redesign: `latest_run` is the highest run that succeeded (else the highest), `all_runs` is ordered by id. PR #14: `latest_run` and `all_runs` order runs by `started_at`, while expiry takes the most recent successful run by id (`api/queries.py`); with a clock that steps back, the default run shown can be an expired one. Order both by id.
- PR #14: `proposal_view` queries the latest successful run id once per card (`api/queries.py`); fetch it once per page in `run_proposals` and `exits_outside_runs`.
- Dashboard redesign: the proposer's `no_slots` skip detail names the binding limit as counted before the run (e.g. "0 of 5 entries placed this week") even when the run's own entries filled it (`proposer/proposer.py` `capacity`); say how many this run already proposed.
