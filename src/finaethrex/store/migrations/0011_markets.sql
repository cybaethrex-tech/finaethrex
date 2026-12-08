-- 0011: the market of each candidate and proposal (src/finaethrex/markets.py).
--
-- market is set once by the data layer and copied, never worked out from the symbol.
-- Rows written before this migration have NULL: the tables are append-only, so they are
-- not backfilled, and the dashboard shows the data source's listing for them instead.
-- From now on a candidate must have one; a proposal from an analysis carries its
-- candidate's. An exit's market comes from its holding (the next migration).
-- The suffix check repeats markets.check_listing: it checks agreement, it derives nothing.

ALTER TABLE candidates ADD COLUMN market TEXT
    CHECK (market IS NULL OR market IN ('LSE', 'US'));
ALTER TABLE proposals ADD COLUMN market TEXT
    CHECK (market IS NULL OR market IN ('LSE', 'US'));

CREATE TRIGGER candidates_market_required BEFORE INSERT ON candidates
WHEN NEW.market IS NULL
BEGIN SELECT RAISE(ABORT, 'candidates: market is required'); END;

CREATE TRIGGER candidates_market_fits BEFORE INSERT ON candidates
WHEN (NEW.market = 'US') <> (NEW.symbol GLOB '*.US')
  OR (NEW.market = 'US' AND NEW.currency <> 'USD')
BEGIN SELECT RAISE(ABORT, 'candidates: the market does not fit the symbol or its currency'); END;

CREATE TRIGGER proposals_analysis_market_is_the_candidates BEFORE INSERT ON proposals
WHEN NEW.source = 'analysis' AND (NEW.market IS NULL OR NEW.market IS NOT
    (SELECT c.market FROM analyses a JOIN candidates c ON c.id = a.candidate_id
     WHERE a.id = NEW.analysis_id))
BEGIN SELECT RAISE(ABORT, 'proposals: a proposal from an analysis has its candidate''s market'); END;

CREATE TRIGGER proposals_market_fits BEFORE INSERT ON proposals
WHEN NEW.market IS NOT NULL AND (
    (NEW.market = 'US') <> (NEW.symbol GLOB '*.US')
    OR (NEW.market = 'US' AND NEW.currency <> 'USD'))
BEGIN SELECT RAISE(ABORT, 'proposals: the market does not fit the symbol or its currency'); END;

CREATE INDEX candidates_run_market ON candidates (run_id, market);
