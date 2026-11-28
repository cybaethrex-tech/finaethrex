-- 0005: what the proposer logs.
--
-- proposals gets the inputs behind each price the proposer set by rule: the reference
-- price (the last close on or before as_of) and its date, the ATR, and the hash of the
-- proposer config. The limit price is the existing entry_price. The four columns are
-- set together or not at all, only on proposals from an analysis; an entry has all
-- four, an exit (a full sell of a held position, with no prices) only the config hash.
-- An entry backed by an analyst outcome (migration 0004) must carry them: every such
-- entry was priced by the proposer's rules.
--
-- proposer_runs: one row per run with the as_of date, the config that was used
-- (canonical JSON) with its hash, and the result: what was proposed, every skip with
-- its reason, and the held positions that need a human.

ALTER TABLE proposals ADD COLUMN reference_price
    CHECK (reference_price IS NULL OR (
        typeof(reference_price) = 'text'
        AND reference_price GLOB '[0-9]*' AND reference_price GLOB '*[0-9]'
        AND reference_price NOT GLOB '*[^0-9.]*' AND reference_price NOT GLOB '*.*.*'));
ALTER TABLE proposals ADD COLUMN reference_date TEXT
    CHECK (reference_date IS NULL OR (typeof(reference_date) = 'text'
        AND reference_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
        AND date(reference_date) IS reference_date));
ALTER TABLE proposals ADD COLUMN atr
    CHECK (atr IS NULL OR (
        typeof(atr) = 'text'
        AND atr GLOB '[0-9]*' AND atr GLOB '*[0-9]'
        AND atr NOT GLOB '*[^0-9.]*' AND atr NOT GLOB '*.*.*'));
ALTER TABLE proposals ADD COLUMN proposer_config_hash TEXT
    CHECK (proposer_config_hash IS NULL OR (typeof(proposer_config_hash) = 'text'
        AND length(proposer_config_hash) = 64 AND proposer_config_hash NOT GLOB '*[^0-9a-f]*'));

CREATE TRIGGER proposals_proposer_details BEFORE INSERT ON proposals
WHEN NOT (
    CASE
    WHEN NEW.proposer_config_hash IS NULL THEN
        NEW.reference_price IS NULL AND NEW.reference_date IS NULL AND NEW.atr IS NULL
    WHEN NEW.intent = 'entry' THEN
        NEW.source = 'analysis' AND NEW.reference_price IS NOT NULL
        AND NEW.reference_date IS NOT NULL AND NEW.atr IS NOT NULL
    ELSE
        NEW.source = 'analysis' AND NEW.reference_price IS NULL
        AND NEW.reference_date IS NULL AND NEW.atr IS NULL
    END
)
BEGIN SELECT RAISE(ABORT, 'proposals: the proposer details do not fit the proposal'); END;

CREATE TRIGGER proposals_outcome_entry_is_priced BEFORE INSERT ON proposals
WHEN NEW.source = 'analysis' AND NEW.intent = 'entry'
    AND NEW.proposer_config_hash IS NULL
    AND (SELECT kind FROM analyses WHERE id = NEW.analysis_id) = 'outcome'
BEGIN SELECT RAISE(ABORT, 'proposals: an entry from an analyst outcome must be priced by the proposer'); END;

-- proposer_runs ----------------------------------------------------------------------

CREATE TABLE proposer_runs (
    id          INTEGER PRIMARY KEY,
    run_id      INTEGER NOT NULL UNIQUE REFERENCES runs (id),
    as_of       TEXT NOT NULL CHECK (typeof(as_of) = 'text'
                    AND as_of GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
                    AND date(as_of) IS as_of),
    config_hash TEXT NOT NULL CHECK (typeof(config_hash) = 'text' AND length(config_hash) = 64
                    AND config_hash NOT GLOB '*[^0-9a-f]*'),
    config_json TEXT NOT NULL CHECK (typeof(config_json) = 'text'
                    AND json_valid(config_json) AND json_type(config_json) = 'object'),
    result_json TEXT NOT NULL CHECK (typeof(result_json) = 'text'
                    AND json_valid(result_json) AND json_type(result_json) = 'object'),
    created_at  TEXT NOT NULL CHECK (typeof(created_at) = 'text' AND created_at GLOB
                '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9].[0-9][0-9][0-9][0-9][0-9][0-9]+00:00')
);

CREATE TRIGGER proposer_runs_no_update BEFORE UPDATE ON proposer_runs
BEGIN SELECT RAISE(ABORT, 'proposer_runs: append-only, UPDATE is not allowed'); END;
CREATE TRIGGER proposer_runs_no_delete BEFORE DELETE ON proposer_runs
BEGIN SELECT RAISE(ABORT, 'proposer_runs: append-only, DELETE is not allowed'); END;
CREATE TRIGGER proposer_runs_run_open BEFORE INSERT ON proposer_runs
WHEN EXISTS (SELECT 1 FROM runs WHERE id = NEW.run_id AND status <> 'running')
BEGIN SELECT RAISE(ABORT, 'proposer_runs: the run has finished'); END;

CREATE INDEX proposals_created ON proposals (created_at);
