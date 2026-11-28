-- 0001: initial schema for the decision log.
--
-- Conventions (enforced by CHECK constraints so nothing slips in by another route):
--   * Timestamps are TEXT, UTC, fixed format YYYY-MM-DDTHH:MM:SS.ffffff+00:00, so text
--     order is time order.
--   * Money and other exact decimals are text in plain notation (no exponent), e.g.
--     '-12.50', and are read back as Decimal. Their columns are declared without a type
--     on purpose: a TEXT column's affinity would silently turn a float 1.5 into '1.5'
--     before any CHECK or trigger saw it. With no type, the value is stored exactly as
--     given and the CHECK refuses anything that is not text.
--   * Hashes are 64 lowercase hex characters (SHA-256).
--   * JSON columns must hold valid JSON.
--
-- Every table except runs is append-only: UPDATE and DELETE abort. The connection must
-- set PRAGMA recursive_triggers = ON so that INSERT OR REPLACE, which deletes the old
-- row, fires the DELETE triggers too. Composite foreign keys tie each link of the chain
-- to the same run, symbol and proposal as its parent.

-- runs ------------------------------------------------------------------------------

CREATE TABLE runs (
    id          INTEGER PRIMARY KEY,
    started_at  TEXT NOT NULL CHECK (typeof(started_at) = 'text' AND started_at GLOB
                '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9].[0-9][0-9][0-9][0-9][0-9][0-9]+00:00'),
    finished_at TEXT CHECK (finished_at IS NULL OR (typeof(finished_at) = 'text' AND finished_at GLOB
                '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9].[0-9][0-9][0-9][0-9][0-9][0-9]+00:00')),
    status      TEXT NOT NULL CHECK (status IN ('running', 'succeeded', 'failed')),
    CHECK ((status = 'running') = (finished_at IS NULL)),
    CHECK (finished_at IS NULL OR finished_at >= started_at)
);

CREATE TRIGGER runs_insert_running BEFORE INSERT ON runs
WHEN NEW.status IS NOT 'running'
BEGIN
    SELECT RAISE(ABORT, 'runs: a run must start as running');
END;

CREATE TRIGGER runs_update_finish_only BEFORE UPDATE ON runs
WHEN NOT (
    OLD.status = 'running'
    AND NEW.status IN ('succeeded', 'failed')
    AND NEW.id IS OLD.id
    AND NEW.started_at IS OLD.started_at
    AND NEW.finished_at IS NOT NULL
)
BEGIN
    SELECT RAISE(ABORT, 'runs: the only allowed update is finishing a running run once');
END;

CREATE TRIGGER runs_no_delete BEFORE DELETE ON runs
BEGIN
    SELECT RAISE(ABORT, 'runs: append-only, DELETE is not allowed');
END;

-- candidates ------------------------------------------------------------------------

CREATE TABLE candidates (
    id          INTEGER PRIMARY KEY,
    run_id      INTEGER NOT NULL REFERENCES runs (id),
    symbol      TEXT NOT NULL CHECK (typeof(symbol) = 'text' AND length(symbol) > 0),
    currency    TEXT NOT NULL CHECK (typeof(currency) = 'text' AND currency GLOB '[A-Z][A-Z][A-Z]'),
    scores_json TEXT NOT NULL CHECK (typeof(scores_json) = 'text' AND json_valid(scores_json)),
    created_at  TEXT NOT NULL CHECK (typeof(created_at) = 'text' AND created_at GLOB
                '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9].[0-9][0-9][0-9][0-9][0-9][0-9]+00:00'),
    UNIQUE (run_id, symbol),
    UNIQUE (id, run_id, symbol)
);

-- analyses --------------------------------------------------------------------------

CREATE TABLE analyses (
    id           INTEGER PRIMARY KEY,
    run_id       INTEGER NOT NULL,
    candidate_id INTEGER NOT NULL,
    symbol       TEXT NOT NULL,
    model        TEXT NOT NULL CHECK (typeof(model) = 'text' AND length(model) > 0),
    prompt       TEXT NOT NULL CHECK (typeof(prompt) = 'text'),
    response     TEXT NOT NULL CHECK (typeof(response) = 'text'),
    -- Parsed fields are NULL when the response could not be parsed; the raw prompt and
    -- response are still logged.
    verdict      TEXT CHECK (verdict IS NULL OR typeof(verdict) = 'text'),
    confidence   CHECK (confidence IS NULL OR (
                     typeof(confidence) = 'text'
                     AND confidence GLOB '[0-9]*' AND confidence GLOB '*[0-9]'
                     AND confidence NOT GLOB '*[^0-9.]*' AND confidence NOT GLOB '*.*.*'
                     AND CAST(confidence AS REAL) BETWEEN 0 AND 1)),
    thesis       TEXT CHECK (thesis IS NULL OR typeof(thesis) = 'text'),
    invalidation TEXT CHECK (invalidation IS NULL OR typeof(invalidation) = 'text'),
    created_at   TEXT NOT NULL CHECK (typeof(created_at) = 'text' AND created_at GLOB
                 '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9].[0-9][0-9][0-9][0-9][0-9][0-9]+00:00'),
    FOREIGN KEY (candidate_id, run_id, symbol) REFERENCES candidates (id, run_id, symbol),
    UNIQUE (id, run_id, symbol)
);

-- proposals: a sized order and what caused it ----------------------------------------
--
-- source = 'analysis': caused by an AI analysis in a weekly run; may be an entry or exit.
-- source = 'rule' or 'manual': an exit only (entries must always come from an analysis),
-- with a required reason. run_id is optional, since a manual exit can happen outside a
-- weekly run.

CREATE TABLE proposals (
    id          INTEGER PRIMARY KEY,
    run_id      INTEGER REFERENCES runs (id),
    analysis_id INTEGER,
    source      TEXT NOT NULL CHECK (source IN ('analysis', 'rule', 'manual')),
    reason      TEXT CHECK (reason IS NULL OR typeof(reason) = 'text'),
    symbol      TEXT NOT NULL CHECK (typeof(symbol) = 'text' AND length(symbol) > 0),
    side        TEXT NOT NULL CHECK (side IN ('buy', 'sell')),
    intent      TEXT NOT NULL CHECK (intent IN ('entry', 'exit')),
    qty         INTEGER NOT NULL CHECK (typeof(qty) = 'integer' AND qty > 0),
    instrument  TEXT NOT NULL CHECK (instrument IN ('equity', 'option')),
    currency    TEXT NOT NULL CHECK (typeof(currency) = 'text' AND currency GLOB '[A-Z][A-Z][A-Z]'),
    entry_price CHECK (entry_price IS NULL OR (
                    typeof(entry_price) = 'text'
                    AND entry_price GLOB '[0-9]*' AND entry_price GLOB '*[0-9]'
                    AND entry_price NOT GLOB '*[^0-9.]*' AND entry_price NOT GLOB '*.*.*')),
    stop        CHECK (stop IS NULL OR (
                    typeof(stop) = 'text'
                    AND stop GLOB '[0-9]*' AND stop GLOB '*[0-9]'
                    AND stop NOT GLOB '*[^0-9.]*' AND stop NOT GLOB '*.*.*')),
    target      CHECK (target IS NULL OR (
                    typeof(target) = 'text'
                    AND target GLOB '[0-9]*' AND target GLOB '*[0-9]'
                    AND target NOT GLOB '*[^0-9.]*' AND target NOT GLOB '*.*.*')),
    order_hash  TEXT NOT NULL CHECK (typeof(order_hash) = 'text' AND length(order_hash) = 64
                    AND order_hash NOT GLOB '*[^0-9a-f]*'),
    created_at  TEXT NOT NULL CHECK (typeof(created_at) = 'text' AND created_at GLOB
                '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9].[0-9][0-9][0-9][0-9][0-9][0-9]+00:00'),
    -- An analysis_id exactly when the source is an analysis. The composite foreign key
    -- below is only checked when every column is non-null, hence run_id NOT NULL too.
    CHECK ((source = 'analysis') = (analysis_id IS NOT NULL)),
    CHECK (source <> 'analysis' OR run_id IS NOT NULL),
    CHECK (source = 'analysis' OR (
        intent = 'exit' AND reason IS NOT NULL AND length(trim(reason)) > 0)),
    FOREIGN KEY (analysis_id, run_id, symbol) REFERENCES analyses (id, run_id, symbol)
);

-- risk_verdicts: the gate's verdict on a proposal (many per proposal, as they expire) --

CREATE TABLE risk_verdicts (
    id             INTEGER PRIMARY KEY,
    proposal_id    INTEGER NOT NULL REFERENCES proposals (id),
    decision       TEXT NOT NULL CHECK (decision IN ('PASS', 'BLOCK')),
    reasons_json   TEXT NOT NULL CHECK (typeof(reasons_json) = 'text'
                       AND json_valid(reasons_json) AND json_type(reasons_json) = 'array'),
    derived_intent TEXT CHECK (derived_intent IS NULL OR derived_intent IN ('entry', 'exit')),
    order_hash     TEXT NOT NULL CHECK (typeof(order_hash) = 'text' AND length(order_hash) = 64
                       AND order_hash NOT GLOB '*[^0-9a-f]*'),
    limits_hash    TEXT NOT NULL CHECK (typeof(limits_hash) = 'text' AND length(limits_hash) = 64
                       AND limits_hash NOT GLOB '*[^0-9a-f]*'),
    account_hash   TEXT NOT NULL CHECK (typeof(account_hash) = 'text' AND length(account_hash) = 64
                       AND account_hash NOT GLOB '*[^0-9a-f]*'),
    created_at     TEXT NOT NULL CHECK (typeof(created_at) = 'text' AND created_at GLOB
                   '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9].[0-9][0-9][0-9][0-9][0-9][0-9]+00:00'),
    -- A PASS carries no reasons; a BLOCK carries at least one.
    CHECK ((decision = 'PASS') = (json_array_length(reasons_json) = 0)),
    UNIQUE (id, proposal_id)
);

CREATE TRIGGER risk_verdicts_order_hash_matches BEFORE INSERT ON risk_verdicts
WHEN NEW.order_hash IS NOT (SELECT order_hash FROM proposals WHERE id = NEW.proposal_id)
BEGIN
    SELECT RAISE(ABORT, 'risk_verdicts: order_hash does not match the proposal');
END;

-- approvals: the user's decision, at most one per proposal ---------------------------

CREATE TABLE approvals (
    id              INTEGER PRIMARY KEY,
    proposal_id     INTEGER NOT NULL UNIQUE,
    risk_verdict_id INTEGER NOT NULL,
    decision        TEXT NOT NULL CHECK (decision IN ('approve', 'reject')),
    note            TEXT CHECK (note IS NULL OR typeof(note) = 'text'),
    created_at      TEXT NOT NULL CHECK (typeof(created_at) = 'text' AND created_at GLOB
                    '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9].[0-9][0-9][0-9][0-9][0-9][0-9]+00:00'),
    FOREIGN KEY (risk_verdict_id, proposal_id) REFERENCES risk_verdicts (id, proposal_id),
    UNIQUE (id, proposal_id)
);

CREATE TRIGGER approvals_approve_needs_pass BEFORE INSERT ON approvals
WHEN NEW.decision = 'approve'
    AND (SELECT decision FROM risk_verdicts WHERE id = NEW.risk_verdict_id) IS NOT 'PASS'
BEGIN
    SELECT RAISE(ABORT, 'approvals: only a PASS verdict can be approved');
END;

CREATE TRIGGER approvals_after_verdict BEFORE INSERT ON approvals
WHEN NEW.created_at < (SELECT created_at FROM risk_verdicts WHERE id = NEW.risk_verdict_id)
BEGIN
    SELECT RAISE(ABORT, 'approvals: approval is earlier than the verdict it approves');
END;

-- orders: what was sent to the broker, one per approval ------------------------------
--
-- Write the row before calling the broker: UNIQUE (approval_id) then stops a retry or a
-- restart after a crash from sending the same approved proposal twice.

CREATE TABLE orders (
    id              INTEGER PRIMARY KEY,
    proposal_id     INTEGER NOT NULL,
    approval_id     INTEGER NOT NULL UNIQUE,
    send_verdict_id INTEGER NOT NULL,
    client_order_id TEXT NOT NULL UNIQUE CHECK (typeof(client_order_id) = 'text'
                        AND length(client_order_id) > 0),
    broker          TEXT NOT NULL CHECK (typeof(broker) = 'text' AND length(broker) > 0),
    mode            TEXT NOT NULL CHECK (mode IN ('paper', 'live')),
    payload_json    TEXT NOT NULL CHECK (typeof(payload_json) = 'text' AND json_valid(payload_json)),
    sent_at         TEXT NOT NULL CHECK (typeof(sent_at) = 'text' AND sent_at GLOB
                    '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9].[0-9][0-9][0-9][0-9][0-9][0-9]+00:00'),
    FOREIGN KEY (approval_id, proposal_id) REFERENCES approvals (id, proposal_id),
    FOREIGN KEY (send_verdict_id, proposal_id) REFERENCES risk_verdicts (id, proposal_id)
);

CREATE TRIGGER orders_need_approval BEFORE INSERT ON orders
WHEN (SELECT decision FROM approvals
      WHERE id = NEW.approval_id AND proposal_id = NEW.proposal_id) IS NOT 'approve'
BEGIN
    SELECT RAISE(ABORT, 'orders: the proposal was not approved');
END;

CREATE TRIGGER orders_approved_verdict_passed BEFORE INSERT ON orders
-- Only judged when the approval exists for this proposal; orders_need_approval covers
-- the rest, so each refusal names its own reason.
WHEN EXISTS (SELECT 1 FROM approvals
             WHERE id = NEW.approval_id AND proposal_id = NEW.proposal_id)
    AND (SELECT v.decision FROM approvals a JOIN risk_verdicts v ON v.id = a.risk_verdict_id
         WHERE a.id = NEW.approval_id) IS NOT 'PASS'
BEGIN
    SELECT RAISE(ABORT, 'orders: the approved verdict is not a PASS');
END;

CREATE TRIGGER orders_send_verdict_passed BEFORE INSERT ON orders
WHEN NOT EXISTS (
    SELECT 1 FROM risk_verdicts v JOIN proposals p ON p.id = v.proposal_id
    WHERE v.id = NEW.send_verdict_id
      AND v.proposal_id = NEW.proposal_id
      AND v.decision = 'PASS'
      AND v.order_hash = p.order_hash
)
BEGIN
    SELECT RAISE(ABORT,
        'orders: send verdict must be a PASS for this proposal with a matching order_hash');
END;

CREATE TRIGGER orders_not_before_send_verdict BEFORE INSERT ON orders
WHEN NEW.sent_at < (SELECT created_at FROM risk_verdicts WHERE id = NEW.send_verdict_id)
BEGIN
    SELECT RAISE(ABORT, 'orders: sent_at is earlier than the send verdict');
END;

CREATE TRIGGER orders_not_before_approval BEFORE INSERT ON orders
WHEN NEW.sent_at < (SELECT created_at FROM approvals WHERE id = NEW.approval_id)
BEGIN
    SELECT RAISE(ABORT, 'orders: sent_at is earlier than the approval');
END;

-- order_events: what happened to an order after it was sent --------------------------

CREATE TABLE order_events (
    id          INTEGER PRIMARY KEY,
    order_id    INTEGER NOT NULL REFERENCES orders (id),
    status      TEXT NOT NULL CHECK (status IN
                    ('acknowledged', 'partially_filled', 'filled', 'cancelled', 'rejected')),
    detail_json TEXT NOT NULL CHECK (typeof(detail_json) = 'text' AND json_valid(detail_json)),
    occurred_at TEXT NOT NULL CHECK (typeof(occurred_at) = 'text' AND occurred_at GLOB
                '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9].[0-9][0-9][0-9][0-9][0-9][0-9]+00:00')
);

CREATE TRIGGER order_events_after_send BEFORE INSERT ON order_events
WHEN NEW.occurred_at < (SELECT sent_at FROM orders WHERE id = NEW.order_id)
BEGIN
    SELECT RAISE(ABORT, 'order_events: occurred_at is earlier than the order was sent');
END;

-- fills -----------------------------------------------------------------------------

CREATE TABLE fills (
    id             INTEGER PRIMARY KEY,
    order_id       INTEGER NOT NULL REFERENCES orders (id),
    broker_fill_id TEXT NOT NULL CHECK (typeof(broker_fill_id) = 'text'
                       AND length(broker_fill_id) > 0),
    qty            INTEGER NOT NULL CHECK (typeof(qty) = 'integer' AND qty > 0),
    price          NOT NULL CHECK (
                       typeof(price) = 'text'
                       AND price GLOB '[0-9]*' AND price GLOB '*[0-9]'
                       AND price NOT GLOB '*[^0-9.]*' AND price NOT GLOB '*.*.*'),
    fee            NOT NULL CHECK (
                       typeof(fee) = 'text'
                       AND fee GLOB '[0-9]*' AND fee GLOB '*[0-9]'
                       AND fee NOT GLOB '*[^0-9.]*' AND fee NOT GLOB '*.*.*'),
    currency       TEXT NOT NULL CHECK (typeof(currency) = 'text' AND currency GLOB '[A-Z][A-Z][A-Z]'),
    side           TEXT NOT NULL CHECK (side IN ('buy', 'sell')),
    leg            TEXT NOT NULL CHECK (leg IN ('entry', 'stop', 'target', 'exit')),
    filled_at      TEXT NOT NULL CHECK (typeof(filled_at) = 'text' AND filled_at GLOB
                   '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9].[0-9][0-9][0-9][0-9][0-9][0-9]+00:00'),
    UNIQUE (order_id, broker_fill_id)
);

CREATE TRIGGER fills_no_overfill BEFORE INSERT ON fills
WHEN NEW.qty + (SELECT coalesce(sum(qty), 0) FROM fills
                WHERE order_id = NEW.order_id AND leg = NEW.leg)
     > (SELECT p.qty FROM orders o JOIN proposals p ON p.id = o.proposal_id
        WHERE o.id = NEW.order_id)
BEGIN
    SELECT RAISE(ABORT, 'fills: total filled qty for this order and leg would exceed the proposal qty');
END;

-- Side and leg must fit the proposal:
--   buy entry: the entry leg buys; the stop, target and exit legs sell.
--   exit:      only the exit leg, on the proposal's side.
-- A sell entry (a short) gets no fills at all: shorting has no risk model and the gate
-- blocks it. Judged only for an existing order and valid side and leg values, so the
-- foreign key and CHECK constraints report those problems themselves.
CREATE TRIGGER fills_side_leg_fit_proposal BEFORE INSERT ON fills
WHEN NEW.side IN ('buy', 'sell')
    AND NEW.leg IN ('entry', 'stop', 'target', 'exit')
    AND EXISTS (SELECT 1 FROM orders WHERE id = NEW.order_id)
    AND NOT EXISTS (
        SELECT 1 FROM orders o JOIN proposals p ON p.id = o.proposal_id
        WHERE o.id = NEW.order_id AND (
            (p.intent = 'entry' AND p.side = 'buy' AND (
                (NEW.leg = 'entry' AND NEW.side = 'buy')
                OR (NEW.leg IN ('stop', 'target', 'exit') AND NEW.side = 'sell')))
            OR (p.intent = 'exit' AND NEW.leg = 'exit' AND NEW.side = p.side)
        )
    )
BEGIN
    SELECT RAISE(ABORT, 'fills: side and leg do not fit the proposal');
END;

-- For an entry, the stop, target and exit legs together can never close more than the
-- entry leg has filled: a stop and a target both filling would leave the account short.
CREATE TRIGGER fills_close_within_entry BEFORE INSERT ON fills
WHEN NEW.leg IN ('stop', 'target', 'exit')
    AND (SELECT p.intent FROM orders o JOIN proposals p ON p.id = o.proposal_id
         WHERE o.id = NEW.order_id) = 'entry'
    AND NEW.qty + (SELECT coalesce(sum(qty), 0) FROM fills
                   WHERE order_id = NEW.order_id AND leg IN ('stop', 'target', 'exit'))
        > (SELECT coalesce(sum(qty), 0) FROM fills
           WHERE order_id = NEW.order_id AND leg = 'entry')
BEGIN
    SELECT RAISE(ABORT, 'fills: closing legs would exceed the filled entry quantity');
END;

CREATE TRIGGER fills_after_send BEFORE INSERT ON fills
WHEN NEW.filled_at < (SELECT sent_at FROM orders WHERE id = NEW.order_id)
BEGIN
    SELECT RAISE(ABORT, 'fills: filled_at is earlier than the order was sent');
END;

-- account_snapshots -----------------------------------------------------------------

CREATE TABLE account_snapshots (
    id             INTEGER PRIMARY KEY,
    run_id         INTEGER REFERENCES runs (id),
    taken_at       TEXT NOT NULL CHECK (typeof(taken_at) = 'text' AND taken_at GLOB
                   '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9].[0-9][0-9][0-9][0-9][0-9][0-9]+00:00'),
    currency       TEXT NOT NULL CHECK (typeof(currency) = 'text' AND currency GLOB '[A-Z][A-Z][A-Z]'),
    cash           NOT NULL CHECK (
                       typeof(cash) = 'text'
                       AND (cash GLOB '[0-9]*' OR cash GLOB '-[0-9]*') AND cash GLOB '*[0-9]'
                       AND cash NOT GLOB '?*[^0-9.]*' AND cash NOT GLOB '*.*.*'),
    equity         NOT NULL CHECK (
                       typeof(equity) = 'text'
                       AND (equity GLOB '[0-9]*' OR equity GLOB '-[0-9]*') AND equity GLOB '*[0-9]'
                       AND equity NOT GLOB '?*[^0-9.]*' AND equity NOT GLOB '*.*.*'),
    positions_json TEXT NOT NULL CHECK (typeof(positions_json) = 'text'
                       AND json_valid(positions_json) AND json_type(positions_json) = 'array')
);

-- indexes ---------------------------------------------------------------------------

CREATE INDEX analyses_candidate ON analyses (candidate_id);
CREATE INDEX proposals_analysis ON proposals (analysis_id);
CREATE INDEX risk_verdicts_proposal ON risk_verdicts (proposal_id);
CREATE INDEX order_events_order ON order_events (order_id);
CREATE INDEX fills_order_leg ON fills (order_id, leg);
CREATE INDEX account_snapshots_taken_at ON account_snapshots (taken_at);

-- append-only: no UPDATE or DELETE ---------------------------------------------------

CREATE TRIGGER candidates_no_update BEFORE UPDATE ON candidates
BEGIN SELECT RAISE(ABORT, 'candidates: append-only, UPDATE is not allowed'); END;
CREATE TRIGGER candidates_no_delete BEFORE DELETE ON candidates
BEGIN SELECT RAISE(ABORT, 'candidates: append-only, DELETE is not allowed'); END;

CREATE TRIGGER analyses_no_update BEFORE UPDATE ON analyses
BEGIN SELECT RAISE(ABORT, 'analyses: append-only, UPDATE is not allowed'); END;
CREATE TRIGGER analyses_no_delete BEFORE DELETE ON analyses
BEGIN SELECT RAISE(ABORT, 'analyses: append-only, DELETE is not allowed'); END;

CREATE TRIGGER proposals_no_update BEFORE UPDATE ON proposals
BEGIN SELECT RAISE(ABORT, 'proposals: append-only, UPDATE is not allowed'); END;
CREATE TRIGGER proposals_no_delete BEFORE DELETE ON proposals
BEGIN SELECT RAISE(ABORT, 'proposals: append-only, DELETE is not allowed'); END;

CREATE TRIGGER risk_verdicts_no_update BEFORE UPDATE ON risk_verdicts
BEGIN SELECT RAISE(ABORT, 'risk_verdicts: append-only, UPDATE is not allowed'); END;
CREATE TRIGGER risk_verdicts_no_delete BEFORE DELETE ON risk_verdicts
BEGIN SELECT RAISE(ABORT, 'risk_verdicts: append-only, DELETE is not allowed'); END;

CREATE TRIGGER approvals_no_update BEFORE UPDATE ON approvals
BEGIN SELECT RAISE(ABORT, 'approvals: append-only, UPDATE is not allowed'); END;
CREATE TRIGGER approvals_no_delete BEFORE DELETE ON approvals
BEGIN SELECT RAISE(ABORT, 'approvals: append-only, DELETE is not allowed'); END;

CREATE TRIGGER orders_no_update BEFORE UPDATE ON orders
BEGIN SELECT RAISE(ABORT, 'orders: append-only, UPDATE is not allowed'); END;
CREATE TRIGGER orders_no_delete BEFORE DELETE ON orders
BEGIN SELECT RAISE(ABORT, 'orders: append-only, DELETE is not allowed'); END;

CREATE TRIGGER order_events_no_update BEFORE UPDATE ON order_events
BEGIN SELECT RAISE(ABORT, 'order_events: append-only, UPDATE is not allowed'); END;
CREATE TRIGGER order_events_no_delete BEFORE DELETE ON order_events
BEGIN SELECT RAISE(ABORT, 'order_events: append-only, DELETE is not allowed'); END;

CREATE TRIGGER fills_no_update BEFORE UPDATE ON fills
BEGIN SELECT RAISE(ABORT, 'fills: append-only, UPDATE is not allowed'); END;
CREATE TRIGGER fills_no_delete BEFORE DELETE ON fills
BEGIN SELECT RAISE(ABORT, 'fills: append-only, DELETE is not allowed'); END;

CREATE TRIGGER account_snapshots_no_update BEFORE UPDATE ON account_snapshots
BEGIN SELECT RAISE(ABORT, 'account_snapshots: append-only, UPDATE is not allowed'); END;
CREATE TRIGGER account_snapshots_no_delete BEFORE DELETE ON account_snapshots
BEGIN SELECT RAISE(ABORT, 'account_snapshots: append-only, DELETE is not allowed'); END;
