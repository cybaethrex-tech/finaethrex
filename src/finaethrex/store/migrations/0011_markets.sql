-- 0011: the markets, and the market of each candidate and proposal (src/finaethrex/markets.py).
--
-- markets lists each market once: its code, the suffix its symbols end in ('' for London),
-- the currency its shares must be priced in ('' where a market lists several: London has
-- lines in GBP, USD and EUR) and a name. No trigger names a market. Adding a market is
-- one INSERT in a new migration PLUS the matching entry in markets.MARKETS in the same PR:
-- the screener and the data layer check manifests without the database.
-- tests/store/test_markets.py (test_the_markets_table_equals_the_python_markets) fails
-- until the two agree. A row's code, suffix and currency never change and a row is
-- never deleted, because candidates and proposals point at it; its name may change.
--
-- market on candidates and proposals is set once by the data layer and copied, never
-- worked out from the symbol. Rows written before this migration have NULL: the tables
-- are append-only, so they are not backfilled, and the dashboard shows the data source's
-- listing for them instead. From now on a candidate must have one; a proposal from an
-- analysis carries its candidate's. An exit's market comes from its holding (the next
-- migration).
--
-- The fit rule repeats markets.check_listing from the table: it checks agreement, it
-- derives nothing. A symbol must end in its market's suffix and in no other market's
-- non-empty suffix (so BOE.US is not London's), compared exactly with substr() and
-- length() (GLOB and LIKE treat some characters as wildcards, and LIKE ignores case); a
-- market with a required currency takes only that currency.

CREATE TABLE markets (
    code              TEXT NOT NULL PRIMARY KEY
                      CHECK (typeof(code) = 'text' AND length(code) > 0
                             AND code NOT GLOB '*[^A-Z]*'),
    suffix            TEXT NOT NULL
                      CHECK (typeof(suffix) = 'text' AND (suffix = '' OR (
                             length(suffix) > 1 AND substr(suffix, 1, 1) = '.'
                             AND substr(suffix, 2) NOT GLOB '*[^A-Z]*'))),
    required_currency TEXT NOT NULL
                      CHECK (typeof(required_currency) = 'text'
                             AND (required_currency = ''
                                  OR required_currency GLOB '[A-Z][A-Z][A-Z]')),
    name              TEXT NOT NULL CHECK (typeof(name) = 'text' AND length(name) > 0)
);

CREATE UNIQUE INDEX markets_suffix ON markets (suffix) WHERE suffix <> '';

INSERT INTO markets (code, suffix, required_currency, name) VALUES
    ('LSE', '', '', 'London Stock Exchange'),
    ('US', '.US', 'USD', 'US exchanges (NYSE, Nasdaq)');

CREATE TRIGGER markets_rules_no_update BEFORE UPDATE OF code, suffix, required_currency ON markets
WHEN NEW.code IS NOT OLD.code OR NEW.suffix IS NOT OLD.suffix
  OR NEW.required_currency IS NOT OLD.required_currency
BEGIN SELECT RAISE(ABORT, 'markets: a market''s code, suffix and currency never change'); END;

CREATE TRIGGER markets_no_delete BEFORE DELETE ON markets
BEGIN SELECT RAISE(ABORT, 'markets: append-only, DELETE is not allowed'); END;

ALTER TABLE candidates ADD COLUMN market TEXT;
ALTER TABLE proposals ADD COLUMN market TEXT;

-- candidates

CREATE TRIGGER candidates_market_required BEFORE INSERT ON candidates
WHEN NEW.market IS NULL
BEGIN SELECT RAISE(ABORT, 'candidates: market is required'); END;

CREATE TRIGGER candidates_market_known BEFORE INSERT ON candidates
WHEN NEW.market IS NOT NULL
 AND NOT EXISTS (SELECT 1 FROM markets m WHERE m.code = NEW.market)
BEGIN SELECT RAISE(ABORT, 'candidates: the market is not in the markets table'); END;

CREATE TRIGGER candidates_market_fits BEFORE INSERT ON candidates
WHEN EXISTS (SELECT 1 FROM markets m WHERE m.code = NEW.market AND NOT (
        (m.suffix = '' OR substr(NEW.symbol, -length(m.suffix)) = m.suffix)
        AND (m.required_currency = '' OR NEW.currency = m.required_currency)))
  OR (EXISTS (SELECT 1 FROM markets m WHERE m.code = NEW.market)
      AND EXISTS (SELECT 1 FROM markets o WHERE o.code <> NEW.market AND o.suffix <> ''
                  AND substr(NEW.symbol, -length(o.suffix)) = o.suffix))
BEGIN SELECT RAISE(ABORT, 'candidates: the market does not fit the symbol or its currency'); END;

-- proposals

CREATE TRIGGER proposals_market_known BEFORE INSERT ON proposals
WHEN NEW.market IS NOT NULL
 AND NOT EXISTS (SELECT 1 FROM markets m WHERE m.code = NEW.market)
BEGIN SELECT RAISE(ABORT, 'proposals: the market is not in the markets table'); END;

CREATE TRIGGER proposals_analysis_market_is_the_candidates BEFORE INSERT ON proposals
WHEN NEW.source = 'analysis' AND NEW.analysis_id IS NOT NULL
 AND EXISTS (SELECT 1 FROM analyses WHERE id = NEW.analysis_id)
 AND (NEW.market IS NULL OR NEW.market IS NOT
    (SELECT c.market FROM analyses a JOIN candidates c ON c.id = a.candidate_id
     WHERE a.id = NEW.analysis_id))
BEGIN SELECT RAISE(ABORT, 'proposals: a proposal from an analysis has its candidate''s market'); END;

CREATE TRIGGER proposals_market_fits BEFORE INSERT ON proposals
WHEN EXISTS (SELECT 1 FROM markets m WHERE m.code = NEW.market AND NOT (
        (m.suffix = '' OR substr(NEW.symbol, -length(m.suffix)) = m.suffix)
        AND (m.required_currency = '' OR NEW.currency = m.required_currency)))
  OR (EXISTS (SELECT 1 FROM markets m WHERE m.code = NEW.market)
      AND EXISTS (SELECT 1 FROM markets o WHERE o.code <> NEW.market AND o.suffix <> ''
                  AND substr(NEW.symbol, -length(o.suffix)) = o.suffix))
BEGIN SELECT RAISE(ABORT, 'proposals: the market does not fit the symbol or its currency'); END;

CREATE INDEX candidates_run_market ON candidates (run_id, market);
