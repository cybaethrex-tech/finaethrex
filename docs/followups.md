# Follow-ups

Review findings rated below important, recorded instead of fixed on the branch where
they were found. One line each, with where it came from.

- PR #13: the proposer sizes against `store.latest_snapshot()` (latest by time), not the snapshot its own run just wrote (`pipeline/weekly.py`, proposer step); they differ if a later snapshot exists.
- PR #13: the proposer skips entries when cash < 0 or equity <= 0, but not when start-of-day equity <= 0, which the gate blocks (`proposer/proposer.py`); those entries show as blocked instead of skipped with a reason.
- PR #13: the proposal card's "Equity used for risk" note shows the latest verdict's equity beside the run snapshot's stale list (`api/queries.py` `_stale_in_run`); after a re-check against a newer snapshot they disagree. It also leaves out foreign-currency holdings.
- PR #13: the `run_weekly` docstring lists only PipelineRefused and StepFailed; it can also raise FailureNotRecorded and StoreError (`pipeline/weekly.py`).
