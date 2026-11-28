-- 0002: screen_runs, the screener's full result for a run.
--
-- The candidates table holds only the instruments the screener selected. This table
-- holds the whole decision: every exclusion with its reason, every eligible instrument
-- with its scores and raw values, the as_of date and the hash of the config used. One
-- screen per run. Append-only, like every other table except runs.
--
-- as_of is a calendar date, text YYYY-MM-DD, checked to be a real date.

CREATE TABLE screen_runs (
    id          INTEGER PRIMARY KEY,
    run_id      INTEGER NOT NULL UNIQUE REFERENCES runs (id),
    as_of       TEXT NOT NULL CHECK (typeof(as_of) = 'text'
                    AND as_of GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
                    AND date(as_of) IS as_of),
    config_hash TEXT NOT NULL CHECK (typeof(config_hash) = 'text' AND length(config_hash) = 64
                    AND config_hash NOT GLOB '*[^0-9a-f]*'),
    result_json TEXT NOT NULL CHECK (typeof(result_json) = 'text'
                    AND json_valid(result_json) AND json_type(result_json) = 'object'),
    created_at  TEXT NOT NULL CHECK (typeof(created_at) = 'text' AND created_at GLOB
                '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9].[0-9][0-9][0-9][0-9][0-9][0-9]+00:00')
);

CREATE TRIGGER screen_runs_no_update BEFORE UPDATE ON screen_runs
BEGIN SELECT RAISE(ABORT, 'screen_runs: append-only, UPDATE is not allowed'); END;
CREATE TRIGGER screen_runs_no_delete BEFORE DELETE ON screen_runs
BEGIN SELECT RAISE(ABORT, 'screen_runs: append-only, DELETE is not allowed'); END;
