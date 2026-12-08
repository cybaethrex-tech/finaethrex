-- 0012: each holding's market, and exits that take theirs from the holding (decision 8).
--
-- positions_json items written from now on carry "market": a code in the markets table,
-- or null for a holding whose market was never stamped and that the data source does not
-- list. Snapshots written before this migration have no "market" key and read back with
-- no market; they are not rewritten (append-only).
--
-- An exit's market and currency must be its holding's, in the latest snapshot (the one
-- the account provider reads: newest taken_at, then newest id). The store fills the
-- market itself, so no caller can leave it blank. When no snapshot holds the symbol the
-- gate blocks the exit as not held; these triggers do not add a second refusal. A holding
-- with no market gives an exit with NULL: exits are never blocked.
--
-- As in 0011, no trigger names a market: the codes come from the markets table.

CREATE TRIGGER account_snapshots_position_markets BEFORE INSERT ON account_snapshots
WHEN EXISTS (SELECT 1 FROM json_each(NEW.positions_json) j
             WHERE json_type(j.value, '$.market') IS NULL
                OR (json_type(j.value, '$.market') <> 'null'
                    AND (json_type(j.value, '$.market') <> 'text'
                         OR NOT EXISTS (SELECT 1 FROM markets m
                                        WHERE m.code = json_extract(j.value, '$.market')))))
BEGIN SELECT RAISE(ABORT, 'account_snapshots: every position needs a market key (a code in the markets table, or null)'); END;

CREATE TRIGGER proposals_exit_takes_the_holdings_market BEFORE INSERT ON proposals
WHEN NEW.intent = 'exit' AND EXISTS (
    SELECT 1 FROM json_each((SELECT positions_json FROM account_snapshots
                             ORDER BY taken_at DESC, id DESC LIMIT 1)) j
    WHERE json_extract(j.value, '$.symbol') = NEW.symbol
      AND (json_extract(j.value, '$.market') IS NOT NEW.market
           OR json_extract(j.value, '$.currency') IS NOT NEW.currency))
BEGIN SELECT RAISE(ABORT, 'proposals: an exit takes its market and currency from the holding'); END;

-- Corrections. A stored holding market is kept from run to run, even when the data
-- source lists the holding in another market (noted, and listed under Action needed;
-- see holding_market_issues below). Snapshots are append-only, so the
-- way to put a wrong stored market right is a correction: one row per change, with the
-- old and new market, the reason and who made it (finaethrex-correct-market). The next
-- run uses the latest correction for a symbol (the last entered, by id, whatever its
-- timestamp) even over a data source that disagrees, and stamps the new snapshot with
-- it. The new market must be in the markets table and fit the symbol and the holding's
-- currency, by the same rule as 0011.

CREATE TABLE holding_market_corrections (
    id            INTEGER PRIMARY KEY,
    symbol        TEXT NOT NULL CHECK (typeof(symbol) = 'text' AND length(symbol) > 0),
    currency      TEXT NOT NULL CHECK (typeof(currency) = 'text' AND currency GLOB '[A-Z][A-Z][A-Z]'),
    old_market    TEXT CHECK (old_market IS NULL OR typeof(old_market) = 'text'),
    new_market    TEXT NOT NULL CHECK (typeof(new_market) = 'text'),
    reason        TEXT NOT NULL CHECK (typeof(reason) = 'text' AND length(trim(reason)) > 0),
    who           TEXT NOT NULL CHECK (typeof(who) = 'text' AND length(trim(who)) > 0),
    corrected_at  TEXT NOT NULL CHECK (typeof(corrected_at) = 'text' AND corrected_at GLOB
                  '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9].[0-9][0-9][0-9][0-9][0-9][0-9]+00:00'),
    snapshot_id   INTEGER REFERENCES account_snapshots (id)  -- the latest when entered
);

CREATE INDEX holding_market_corrections_symbol ON holding_market_corrections (symbol, id);

CREATE TRIGGER holding_market_corrections_market_known BEFORE INSERT ON holding_market_corrections
WHEN NEW.new_market IS NOT NULL
 AND NOT EXISTS (SELECT 1 FROM markets m WHERE m.code = NEW.new_market)
BEGIN SELECT RAISE(ABORT, 'holding_market_corrections: the market is not in the markets table'); END;

CREATE TRIGGER holding_market_corrections_market_fits BEFORE INSERT ON holding_market_corrections
WHEN EXISTS (SELECT 1 FROM markets m WHERE m.code = NEW.new_market AND NOT (
        (m.suffix = '' OR substr(NEW.symbol, -length(m.suffix)) = m.suffix)
        AND (m.required_currency = '' OR NEW.currency = m.required_currency)))
  OR (EXISTS (SELECT 1 FROM markets m WHERE m.code = NEW.new_market)
      AND EXISTS (SELECT 1 FROM markets o WHERE o.code <> NEW.new_market AND o.suffix <> ''
                  AND substr(NEW.symbol, -length(o.suffix)) = o.suffix))
BEGIN SELECT RAISE(ABORT, 'holding_market_corrections: the market does not fit the symbol or its currency'); END;

CREATE TRIGGER holding_market_corrections_no_update BEFORE UPDATE ON holding_market_corrections
BEGIN SELECT RAISE(ABORT, 'holding_market_corrections: append-only, UPDATE is not allowed'); END;

CREATE TRIGGER holding_market_corrections_no_delete BEFORE DELETE ON holding_market_corrections
BEGIN SELECT RAISE(ABORT, 'holding_market_corrections: append-only, DELETE is not allowed'); END;

-- Holding market issues. One bad holding never fails a run (owner): a holding whose own
-- market the data source disputes, whose recorded market does not fit it, or whose
-- review had to be skipped is noted here by the run, one row per holding, and Home lists
-- those of the run that wrote the latest snapshot under Action needed.

CREATE TABLE holding_market_issues (
    id        INTEGER PRIMARY KEY,
    run_id    INTEGER NOT NULL REFERENCES runs (id),
    symbol    TEXT NOT NULL CHECK (typeof(symbol) = 'text' AND length(symbol) > 0),
    detail    TEXT NOT NULL CHECK (typeof(detail) = 'text' AND length(trim(detail)) > 0),
    noted_at  TEXT NOT NULL CHECK (typeof(noted_at) = 'text' AND noted_at GLOB
              '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9].[0-9][0-9][0-9][0-9][0-9][0-9]+00:00')
);

CREATE INDEX holding_market_issues_run ON holding_market_issues (run_id, id);

CREATE TRIGGER holding_market_issues_no_update BEFORE UPDATE ON holding_market_issues
BEGIN SELECT RAISE(ABORT, 'holding_market_issues: append-only, UPDATE is not allowed'); END;

CREATE TRIGGER holding_market_issues_no_delete BEFORE DELETE ON holding_market_issues
BEGIN SELECT RAISE(ABORT, 'holding_market_issues: append-only, DELETE is not allowed'); END;
