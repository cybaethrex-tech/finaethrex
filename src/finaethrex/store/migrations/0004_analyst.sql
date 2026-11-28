-- 0004: what the analyst logs.
--
-- candidates.origin: 'screener' for the instruments the screen selected, 'held' for a
-- position already held that the screener did not select, added so it can be reviewed.
-- Existing rows are screener candidates.
--
-- analyses gets one row per call attempt (kind = 'call') and one row per symbol with
-- the result (kind = 'outcome'). Rows written before this migration have kind NULL and
-- every new column NULL. A call row keeps the full prompt and the full response,
-- whether the answer was valid or not. An outcome row says whether the two calls
-- agreed; only an agreed outcome carries a verdict, and only an agreed outcome can back
-- a proposal.
--
-- analyst_runs: one row per run with the token totals and the estimated cost, and the
-- config that was used (canonical JSON) with its hash.

ALTER TABLE candidates ADD COLUMN origin TEXT NOT NULL DEFAULT 'screener'
    CHECK (origin IN ('screener', 'held'));

ALTER TABLE analyses ADD COLUMN mode TEXT
    CHECK (mode IS NULL OR mode IN ('new', 'review'));
ALTER TABLE analyses ADD COLUMN kind TEXT
    CHECK (kind IS NULL OR kind IN ('call', 'outcome'));
ALTER TABLE analyses ADD COLUMN call_index INTEGER
    CHECK (call_index IS NULL OR (typeof(call_index) = 'integer' AND call_index IN (1, 2)));
ALTER TABLE analyses ADD COLUMN attempt INTEGER
    CHECK (attempt IS NULL OR (typeof(attempt) = 'integer' AND attempt >= 1));
ALTER TABLE analyses ADD COLUMN prompt_hash TEXT
    CHECK (prompt_hash IS NULL OR (typeof(prompt_hash) = 'text' AND length(prompt_hash) = 64
           AND prompt_hash NOT GLOB '*[^0-9a-f]*'));
ALTER TABLE analyses ADD COLUMN input_tokens INTEGER
    CHECK (input_tokens IS NULL OR (typeof(input_tokens) = 'integer' AND input_tokens >= 0));
ALTER TABLE analyses ADD COLUMN output_tokens INTEGER
    CHECK (output_tokens IS NULL OR (typeof(output_tokens) = 'integer' AND output_tokens >= 0));
ALTER TABLE analyses ADD COLUMN cache_creation_input_tokens INTEGER
    CHECK (cache_creation_input_tokens IS NULL OR (
           typeof(cache_creation_input_tokens) = 'integer' AND cache_creation_input_tokens >= 0));
ALTER TABLE analyses ADD COLUMN cache_read_input_tokens INTEGER
    CHECK (cache_read_input_tokens IS NULL OR (
           typeof(cache_read_input_tokens) = 'integer' AND cache_read_input_tokens >= 0));
ALTER TABLE analyses ADD COLUMN stop_reason TEXT
    CHECK (stop_reason IS NULL OR typeof(stop_reason) = 'text');
ALTER TABLE analyses ADD COLUMN request_id TEXT
    CHECK (request_id IS NULL OR typeof(request_id) = 'text');
ALTER TABLE analyses ADD COLUMN failure_reason TEXT
    CHECK (failure_reason IS NULL OR failure_reason IN (
        'unparseable', 'trade_field', 'unknown_field', 'missing_field', 'wrong_type',
        'verdict_not_allowed', 'confidence_out_of_range', 'empty_text', 'thesis_too_long',
        'text_too_long', 'too_many_items', 'no_evidence_ids', 'duplicate_evidence_id',
        'unknown_evidence_id', 'refusal', 'truncated', 'empty_response', 'timeout',
        'transport_error', 'api_error', 'disagreement', 'call_failed', 'invalid_pack',
        'max_symbols_per_run', 'max_tokens_per_run'));
ALTER TABLE analyses ADD COLUMN outcome TEXT
    CHECK (outcome IS NULL OR outcome IN (
        'agreed', 'disagreed', 'failed', 'invalid_pack', 'budget_exhausted'));
ALTER TABLE analyses ADD COLUMN key_risks_json TEXT
    CHECK (key_risks_json IS NULL OR (typeof(key_risks_json) = 'text'
           AND json_valid(key_risks_json) AND json_type(key_risks_json) = 'array'));
ALTER TABLE analyses ADD COLUMN evidence_ids_json TEXT
    CHECK (evidence_ids_json IS NULL OR (typeof(evidence_ids_json) = 'text'
           AND json_valid(evidence_ids_json) AND json_type(evidence_ids_json) = 'array'));

-- The shape of each kind of row. Legacy rows (kind NULL) keep every new column NULL.
CREATE TRIGGER analyses_shape BEFORE INSERT ON analyses
WHEN NOT (
    CASE
    WHEN NEW.kind IS NULL THEN
        NEW.mode IS NULL AND NEW.call_index IS NULL AND NEW.attempt IS NULL
        AND NEW.prompt_hash IS NULL AND NEW.input_tokens IS NULL
        AND NEW.output_tokens IS NULL AND NEW.cache_creation_input_tokens IS NULL
        AND NEW.cache_read_input_tokens IS NULL AND NEW.stop_reason IS NULL
        AND NEW.request_id IS NULL AND NEW.failure_reason IS NULL AND NEW.outcome IS NULL
        AND NEW.key_risks_json IS NULL AND NEW.evidence_ids_json IS NULL
    WHEN NEW.kind = 'call' THEN
        NEW.mode IS NOT NULL AND NEW.call_index IS NOT NULL AND NEW.attempt IS NOT NULL
        AND NEW.prompt_hash IS NOT NULL AND NEW.outcome IS NULL
        -- a valid answer has a verdict and no failure reason; a failed one the reverse
        AND (NEW.verdict IS NULL) = (NEW.failure_reason IS NOT NULL)
    ELSE
        NEW.mode IS NOT NULL AND NEW.call_index IS NULL AND NEW.attempt IS NULL
        AND NEW.outcome IS NOT NULL
        AND NEW.input_tokens IS NULL AND NEW.output_tokens IS NULL
        AND NEW.cache_creation_input_tokens IS NULL AND NEW.cache_read_input_tokens IS NULL
        -- only an agreed outcome has a verdict, and only it has no failure reason
        AND (NEW.outcome = 'agreed') = (NEW.verdict IS NOT NULL)
        AND (NEW.outcome = 'agreed') = (NEW.failure_reason IS NULL)
        -- a prompt was built for every symbol that got as far as the LLM
        AND (NEW.prompt_hash IS NOT NULL OR NEW.outcome IN ('invalid_pack', 'budget_exhausted'))
    END
)
BEGIN SELECT RAISE(ABORT, 'analyses: the columns do not fit the kind of row'); END;

CREATE TRIGGER analyses_verdict_fits_mode BEFORE INSERT ON analyses
WHEN NEW.mode IS NOT NULL AND NEW.verdict IS NOT NULL AND NOT (
    (NEW.mode = 'new' AND NEW.verdict IN ('buy', 'avoid'))
    OR (NEW.mode = 'review' AND NEW.verdict IN ('hold', 'sell')))
BEGIN SELECT RAISE(ABORT, 'analyses: the verdict is not allowed in this mode'); END;

-- A held position is only ever reviewed: it was not screened, so it is never a "new" buy.
CREATE TRIGGER analyses_held_is_review BEFORE INSERT ON analyses
WHEN NEW.mode = 'new'
    AND (SELECT origin FROM candidates WHERE id = NEW.candidate_id) = 'held'
BEGIN SELECT RAISE(ABORT, 'analyses: a held position can only be reviewed'); END;

-- A proposal from an analyst outcome needs an agreed verdict that matches its intent:
-- an entry needs "buy", an exit needs "sell". Call rows, disagreements and failures can
-- never back a proposal. Legacy analyses (kind NULL) are left as they were.
CREATE TRIGGER proposals_need_an_agreed_verdict BEFORE INSERT ON proposals
WHEN NEW.source = 'analysis'
    AND (SELECT kind FROM analyses WHERE id = NEW.analysis_id) IS NOT NULL
    AND NOT EXISTS (
        SELECT 1 FROM analyses a
        WHERE a.id = NEW.analysis_id AND a.kind = 'outcome' AND a.outcome = 'agreed'
          AND ((NEW.intent = 'entry' AND a.verdict = 'buy')
               OR (NEW.intent = 'exit' AND a.verdict = 'sell')))
BEGIN SELECT RAISE(ABORT, 'proposals: needs an agreed analyst verdict that fits the intent'); END;

-- analyst_runs -----------------------------------------------------------------------

CREATE TABLE analyst_runs (
    id              INTEGER PRIMARY KEY,
    run_id          INTEGER NOT NULL UNIQUE REFERENCES runs (id),
    model           TEXT NOT NULL CHECK (typeof(model) = 'text' AND length(model) > 0),
    config_hash     TEXT NOT NULL CHECK (typeof(config_hash) = 'text' AND length(config_hash) = 64
                        AND config_hash NOT GLOB '*[^0-9a-f]*'),
    config_json     TEXT NOT NULL CHECK (typeof(config_json) = 'text'
                        AND json_valid(config_json) AND json_type(config_json) = 'object'),
    subjects        INTEGER NOT NULL CHECK (typeof(subjects) = 'integer' AND subjects >= 0),
    symbols_called  INTEGER NOT NULL CHECK (typeof(symbols_called) = 'integer'
                        AND symbols_called >= 0 AND symbols_called <= subjects),
    calls           INTEGER NOT NULL CHECK (typeof(calls) = 'integer' AND calls >= 0),
    input_tokens    INTEGER NOT NULL CHECK (typeof(input_tokens) = 'integer' AND input_tokens >= 0),
    output_tokens   INTEGER NOT NULL CHECK (typeof(output_tokens) = 'integer' AND output_tokens >= 0),
    cache_creation_input_tokens INTEGER NOT NULL CHECK (
                        typeof(cache_creation_input_tokens) = 'integer'
                        AND cache_creation_input_tokens >= 0),
    cache_read_input_tokens INTEGER NOT NULL CHECK (
                        typeof(cache_read_input_tokens) = 'integer' AND cache_read_input_tokens >= 0),
    total_tokens    INTEGER NOT NULL CHECK (typeof(total_tokens) = 'integer'
                        AND total_tokens = input_tokens + output_tokens
                            + cache_creation_input_tokens + cache_read_input_tokens),
    estimated_cost  NOT NULL CHECK (
                        typeof(estimated_cost) = 'text'
                        AND estimated_cost GLOB '[0-9]*' AND estimated_cost GLOB '*[0-9]'
                        AND estimated_cost NOT GLOB '*[^0-9.]*' AND estimated_cost NOT GLOB '*.*.*'),
    cost_currency   TEXT NOT NULL CHECK (typeof(cost_currency) = 'text'
                        AND cost_currency GLOB '[A-Z][A-Z][A-Z]'),
    stopped_by      TEXT CHECK (stopped_by IS NULL
                        OR stopped_by IN ('max_symbols_per_run', 'max_tokens_per_run')),
    created_at      TEXT NOT NULL CHECK (typeof(created_at) = 'text' AND created_at GLOB
                    '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9].[0-9][0-9][0-9][0-9][0-9][0-9]+00:00')
);

CREATE TRIGGER analyst_runs_no_update BEFORE UPDATE ON analyst_runs
BEGIN SELECT RAISE(ABORT, 'analyst_runs: append-only, UPDATE is not allowed'); END;
CREATE TRIGGER analyst_runs_no_delete BEFORE DELETE ON analyst_runs
BEGIN SELECT RAISE(ABORT, 'analyst_runs: append-only, DELETE is not allowed'); END;
CREATE TRIGGER analyst_runs_run_open BEFORE INSERT ON analyst_runs
WHEN EXISTS (SELECT 1 FROM runs WHERE id = NEW.run_id AND status <> 'running')
BEGIN SELECT RAISE(ABORT, 'analyst_runs: the run has finished'); END;

CREATE INDEX analyses_run ON analyses (run_id, id);
