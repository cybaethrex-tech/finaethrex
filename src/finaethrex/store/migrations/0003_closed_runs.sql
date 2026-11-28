-- 0003: nothing is written to a run after it has finished.
--
-- A row tied to a run records part of that run's decision, so it must be written while
-- the run is still running: once a run has succeeded or failed, its record is closed.
-- This covers candidates, the screen result, analyses, proposals that came from an
-- analysis, and account snapshots taken for a run.
--
-- Rule and manual exits are left alone on purpose: their run is optional so that an
-- exit is never blocked, and a finished run must not block one either. A snapshot with
-- no run is not tied to any run and is always allowed.
--
-- An unknown run is still reported by the foreign key, not by these triggers.

CREATE TRIGGER candidates_run_open BEFORE INSERT ON candidates
WHEN EXISTS (SELECT 1 FROM runs WHERE id = NEW.run_id AND status <> 'running')
BEGIN SELECT RAISE(ABORT, 'candidates: the run has finished'); END;

CREATE TRIGGER screen_runs_run_open BEFORE INSERT ON screen_runs
WHEN EXISTS (SELECT 1 FROM runs WHERE id = NEW.run_id AND status <> 'running')
BEGIN SELECT RAISE(ABORT, 'screen_runs: the run has finished'); END;

CREATE TRIGGER analyses_run_open BEFORE INSERT ON analyses
WHEN EXISTS (SELECT 1 FROM runs WHERE id = NEW.run_id AND status <> 'running')
BEGIN SELECT RAISE(ABORT, 'analyses: the run has finished'); END;

CREATE TRIGGER proposals_run_open BEFORE INSERT ON proposals
WHEN NEW.source = 'analysis'
    AND EXISTS (SELECT 1 FROM runs WHERE id = NEW.run_id AND status <> 'running')
BEGIN SELECT RAISE(ABORT, 'proposals: the run has finished'); END;

CREATE TRIGGER account_snapshots_run_open BEFORE INSERT ON account_snapshots
WHEN NEW.run_id IS NOT NULL
    AND EXISTS (SELECT 1 FROM runs WHERE id = NEW.run_id AND status <> 'running')
BEGIN SELECT RAISE(ABORT, 'account_snapshots: the run has finished'); END;
