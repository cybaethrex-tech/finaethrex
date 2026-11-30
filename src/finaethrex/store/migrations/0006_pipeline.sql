-- 0006: the weekly pipeline's record of a run, why a run failed, and the approval guard.
--
-- pipeline_runs: one row per run started by the pipeline, written in the same
-- transaction as the run itself: the as_of date, which analyst ran ('live' or 'stub'),
-- the data directory and whether --rerun was passed. A stub run is never real AI output,
-- and the dashboard says so on every page of it.
--
-- run_failures: at most one per run, written in the same transaction that finishes the
-- run as failed: the step that raised (or 'abandoned') and the error text.
--
-- Both are append-only and may only be written while their run is still running.
--
-- approvals: a proposal from an analysis can be approved only once its run has
-- succeeded. A failed run, or one still running, may have been cut short after its
-- proposals were written; nothing from it may go further. Rule and manual exits are
-- left alone on purpose: they must stay approvable whatever any run's state, so a
-- position can always be exited by hand. Rejecting is always allowed.

CREATE TABLE pipeline_runs (
    id          INTEGER PRIMARY KEY,
    run_id      INTEGER NOT NULL UNIQUE REFERENCES runs (id),
    as_of       TEXT NOT NULL CHECK (typeof(as_of) = 'text'
                    AND as_of GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
                    AND date(as_of) IS as_of),
    analyst     TEXT NOT NULL CHECK (analyst IN ('live', 'stub')),
    data_dir    TEXT NOT NULL CHECK (typeof(data_dir) = 'text' AND length(data_dir) > 0),
    rerun       INTEGER NOT NULL CHECK (rerun IN (0, 1)),
    created_at  TEXT NOT NULL CHECK (typeof(created_at) = 'text' AND created_at GLOB
                '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9].[0-9][0-9][0-9][0-9][0-9][0-9]+00:00')
);

CREATE INDEX pipeline_runs_as_of ON pipeline_runs (as_of);

CREATE TRIGGER pipeline_runs_run_open BEFORE INSERT ON pipeline_runs
WHEN EXISTS (SELECT 1 FROM runs WHERE id = NEW.run_id AND status <> 'running')
BEGIN SELECT RAISE(ABORT, 'pipeline_runs: the run has finished'); END;

CREATE TRIGGER pipeline_runs_no_update BEFORE UPDATE ON pipeline_runs
BEGIN SELECT RAISE(ABORT, 'pipeline_runs: append-only, UPDATE is not allowed'); END;

CREATE TRIGGER pipeline_runs_no_delete BEFORE DELETE ON pipeline_runs
BEGIN SELECT RAISE(ABORT, 'pipeline_runs: append-only, DELETE is not allowed'); END;

CREATE TABLE run_failures (
    id          INTEGER PRIMARY KEY,
    run_id      INTEGER NOT NULL UNIQUE REFERENCES runs (id),
    step        TEXT NOT NULL CHECK (typeof(step) = 'text' AND length(step) > 0),
    error       TEXT NOT NULL CHECK (typeof(error) = 'text' AND length(error) > 0),
    created_at  TEXT NOT NULL CHECK (typeof(created_at) = 'text' AND created_at GLOB
                '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9].[0-9][0-9][0-9][0-9][0-9][0-9]+00:00')
);

CREATE TRIGGER run_failures_run_open BEFORE INSERT ON run_failures
WHEN EXISTS (SELECT 1 FROM runs WHERE id = NEW.run_id AND status <> 'running')
BEGIN SELECT RAISE(ABORT, 'run_failures: the run has finished'); END;

CREATE TRIGGER run_failures_no_update BEFORE UPDATE ON run_failures
BEGIN SELECT RAISE(ABORT, 'run_failures: append-only, UPDATE is not allowed'); END;

CREATE TRIGGER run_failures_no_delete BEFORE DELETE ON run_failures
BEGIN SELECT RAISE(ABORT, 'run_failures: append-only, DELETE is not allowed'); END;

-- A run with a recorded failure can only finish as failed.
CREATE TRIGGER runs_failure_means_failed BEFORE UPDATE ON runs
WHEN NEW.status = 'succeeded'
    AND EXISTS (SELECT 1 FROM run_failures WHERE run_id = NEW.id)
BEGIN SELECT RAISE(ABORT, 'runs: a run with a recorded failure cannot succeed'); END;

-- One successful pipeline run per as_of, unless the later one was started with --rerun.
CREATE TRIGGER runs_one_success_per_as_of BEFORE UPDATE ON runs
WHEN NEW.status = 'succeeded'
    AND (SELECT rerun FROM pipeline_runs WHERE run_id = NEW.id) = 0
    AND EXISTS (
        SELECT 1 FROM pipeline_runs other JOIN runs r ON r.id = other.run_id
        WHERE other.as_of = (SELECT as_of FROM pipeline_runs WHERE run_id = NEW.id)
            AND other.run_id <> NEW.id AND r.status = 'succeeded')
BEGIN SELECT RAISE(ABORT, 'runs: a run for this as_of has already succeeded; pass --rerun'); END;

CREATE TRIGGER approvals_analysis_run_succeeded BEFORE INSERT ON approvals
WHEN NEW.decision = 'approve'
    AND EXISTS (
        SELECT 1 FROM proposals p
        WHERE p.id = NEW.proposal_id AND p.source = 'analysis'
            AND (SELECT status FROM runs WHERE id = p.run_id) IS NOT 'succeeded')
BEGIN SELECT RAISE(ABORT, 'approvals: a proposal from an analysis needs its run to have succeeded'); END;
