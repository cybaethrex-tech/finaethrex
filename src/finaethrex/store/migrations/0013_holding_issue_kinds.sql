-- 0013: the kind of a holding issue (0012's holding_market_issues).
--
-- 'market' is every issue 0012 noted: a market the data source disputes, a recorded
-- market that does not fit, or a review that had to be skipped. 'currency' is a holding
-- the data source prices in another currency than it is held in: the run leaves it
-- unpriced (counted as zero, not reviewed) instead of failing (owner, 2026-12-08, the
-- rule of PR #13), and Home lists it under Action needed with the reason. Rows written
-- before this migration are market issues. The table stays append-only (0012's triggers).

ALTER TABLE holding_market_issues ADD COLUMN kind TEXT NOT NULL DEFAULT 'market'
    CHECK (kind IN ('market', 'currency'));
