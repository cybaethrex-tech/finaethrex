-- 0009: exchange rates (src/finaethrex/risk/fx.py).
--
-- A snapshot keeps the rates the run took (fx_rates_json: [{"pair", "rate", "date"}]),
-- so a later approval re-checks against the same rate. A verdict keeps the rate an entry
-- in another currency was valued at: all three columns or none. Its pair must run from
-- the account's currency (the latest snapshot's) to the proposal's, and a passed entry
-- whose currency is not the account's must have one.

ALTER TABLE account_snapshots ADD COLUMN fx_rates_json TEXT NOT NULL DEFAULT '[]'
    CHECK (typeof(fx_rates_json) = 'text' AND json_valid(fx_rates_json)
           AND json_type(fx_rates_json) = 'array');

ALTER TABLE risk_verdicts ADD COLUMN fx_pair TEXT
    CHECK (fx_pair IS NULL OR (typeof(fx_pair) = 'text'
           AND fx_pair GLOB '[A-Z][A-Z][A-Z][A-Z][A-Z][A-Z]'));
ALTER TABLE risk_verdicts ADD COLUMN fx_rate TEXT
    CHECK (fx_rate IS NULL OR (typeof(fx_rate) = 'text'
           AND fx_rate GLOB '[0-9]*' AND fx_rate GLOB '*[0-9]'
           AND fx_rate NOT GLOB '*[^0-9.]*' AND fx_rate NOT GLOB '*.*.*'
           AND fx_rate GLOB '*[1-9]*'));
ALTER TABLE risk_verdicts ADD COLUMN fx_rate_date TEXT
    CHECK (fx_rate_date IS NULL OR (typeof(fx_rate_date) = 'text'
           AND fx_rate_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'));

CREATE TRIGGER risk_verdicts_fx_all_or_none BEFORE INSERT ON risk_verdicts
WHEN (NEW.fx_pair IS NULL) <> (NEW.fx_rate IS NULL)
  OR (NEW.fx_pair IS NULL) <> (NEW.fx_rate_date IS NULL)
BEGIN SELECT RAISE(ABORT, 'risk_verdicts: fx_pair, fx_rate and fx_rate_date are all set or all empty'); END;

CREATE TRIGGER risk_verdicts_fx_quote_is_the_proposal_currency BEFORE INSERT ON risk_verdicts
WHEN NEW.fx_pair IS NOT NULL
 AND substr(NEW.fx_pair, 4, 3) IS NOT (SELECT currency FROM proposals WHERE id = NEW.proposal_id)
BEGIN SELECT RAISE(ABORT, 'risk_verdicts: the rate is for a currency that is not the proposal''s currency'); END;

CREATE TRIGGER risk_verdicts_fx_base_is_the_account_currency BEFORE INSERT ON risk_verdicts
WHEN NEW.fx_pair IS NOT NULL
 AND EXISTS (SELECT 1 FROM account_snapshots)
 AND substr(NEW.fx_pair, 1, 3) IS NOT
     (SELECT currency FROM account_snapshots ORDER BY taken_at DESC, id DESC LIMIT 1)
BEGIN SELECT RAISE(ABORT, 'risk_verdicts: the rate is from a currency that is not the account''s currency'); END;

CREATE TRIGGER risk_verdicts_foreign_entry_has_a_rate BEFORE INSERT ON risk_verdicts
WHEN NEW.decision = 'PASS' AND NEW.derived_intent = 'entry' AND NEW.fx_pair IS NULL
 AND EXISTS (SELECT 1 FROM account_snapshots)
 AND (SELECT currency FROM proposals WHERE id = NEW.proposal_id) IS NOT
     (SELECT currency FROM account_snapshots ORDER BY taken_at DESC, id DESC LIMIT 1)
BEGIN SELECT RAISE(ABORT, 'risk_verdicts: a passed entry in another currency needs the exchange rate it was valued at'); END;
