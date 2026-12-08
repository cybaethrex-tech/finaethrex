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
