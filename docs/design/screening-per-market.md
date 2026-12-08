# Design: screening per market (US PR 4)

Status: **approved by the owner on 2026-12-08**; nothing is built yet. Written
2026-12-08 against main at `f7aa12e`. It changes core types (`ScoredInstrument`,
`Exclusion`, `ScreenResult`, `Candidate`, `Proposal`, `AccountSnapshot`) and two guarded
areas (the store with its triggers, and the proposer).

Section 14 quotes the owner's decisions verbatim and says where each one applies. The
text below already follows them. No decision is open. Building starts with PR 4.1.

## 1. Summary

- Today every US share is excluded by the screener's currency filter
  (`src/finaethrex/screener/filters.py:31`, `currency()`): anything not in
  `base_currency = "GBP"` is out. The audit of 8 December counted 166 of 266 names in
  Research that can never become ideas (audit, gap 3).
- This PR turns them on, following the owner's decisions of 2026-12-07:
  - **Currency rules per market** replace the single base currency. A US share must be
    in USD. A London line must be in GBP; lines Yahoo prices in USD or EUR stay
    excluded, with a clearer reason (decision 1).
  - **Percentiles within each market**, on each market's own figures. No GBP and USD
    amounts are ever compared in one ranking.
  - **A combined top 40 with at least 10 per market** (exact algorithm in section 5).
  - The **market is stored as its own field** on candidates and proposals. It is set
    once by the data layer, and no code works it out from the `.US` suffix.
  - **USD entries are priced in dollars** (limit, stop and target), paid in pounds and
    converted at the fill. The risk gate already values them in pounds, with the rate
    margin and conversion cost (PR 2). **No gate change**: section 8 confirms why.
  - **Each market is read as of its own last completed session.** This is already true
    of the screen (migration 0010). This PR makes the analyst's packs, the marking of
    held positions and the proposer do the same.
  - **The dashboard converts at the run's rate and shows the rate and its date.**
- New, from the 2026-12-08 decisions:
  - **A config switch for which markets may produce entry proposals**:
    `entry_markets` in `config/proposer.toml`, default `["LSE", "US"]`. If tonight's B0
    demo check shows that Trading 212 refuses US buys from a GBP account, a one-line
    change makes the paper phase LSE-only. US shares are then still screened and
    analysed, as research.
  - The later guarded PR, **"rank proposals by the screener's combined score, with the
    AI as a veto"**, is **not** part of this work. This design only makes sure it can
    stay small (section 9.4).
- **Holdings carry their market** (decision 8). A holding's market is stamped once,
  by the data layer, and stored with it in the account snapshot. Every exit takes its
  market, calendar and currency from the holding, never from a blank field. The store
  fills an exit's market from the holding itself, so no caller can leave it blank
  (section 4.2).
- **The analyst's order interleaves the markets** (decision 14). A budget cut then
  falls on the lowest-ranked shares of both markets, in proportion. Home shows any
  budget stop under Action needed, with the shares skipped per market (sections 9.3
  and 10.4).
- **Eight PRs**, each under about 600 lines:
  - three are guarded and stop at green CI for the independent check: the two store
    PRs (4.1 and 4.1b) and the proposer PR (4.3);
  - 4.6, the PR that lets US shares through, stops as well (decision 12).

## 2. What exists today

| Area | Today | File |
| --- | --- | --- |
| Market of a symbol | `Instrument.market` ("LSE" or "US"), set by the data layer from `manifest.json`; `check_listing` checks the suffix and, for US, the currency | `src/finaethrex/markets.py`, `src/finaethrex/data/files.py:357` |
| Market dates | Stored per run in `pipeline_runs.market_dates_json` (0010). The screen reads each instrument on its own calendar and date. | `pipeline/weekly.py` `market_dates()`, `screener/screen.py` `_market_views()` |
| Currency filter | Excludes everything not in `base_currency` (GBP); GBX has its own message | `screener/filters.py:31` |
| Thresholds | `min_price = 0.10` and `min_median_traded_value = 500000`, in pounds, for every instrument | `config/screener.toml` `[eligibility]` |
| Ranking | Percentiles across the whole eligible universe; top `top_n = 40` by combined score, ties broken by symbol | `screener/screen.py` `_score()`, `screener/ranking.py` |
| Candidates | `symbol`, `currency`, `scores_json`, `origin`; **no market** | `0001_initial.sql`, `0004_analyst.sql` |
| Proposals | `Order` fields plus the proposer's details (0005); **no market** | `0001_initial.sql`, `0005_proposer.sql` |
| Holdings | `account_snapshots.positions_json` items: symbol, qty, last price, currency, stale, price date and age; **no market** | `store/store.py` `add_snapshot()` |
| Exits | The proposer's exits and the manual exit take qty and currency from the holding. Nothing gives them a market. `propose_manual_exit` calls `add_exit_proposal` with no market, so today it **would write an exit without the holding's market**. No code builds rule exits yet. | `proposer/proposer.py`, `api/decisions.py:176` |
| Packs | `build_pack` reads bars, fundamentals and evidence at the **run's** (London) as_of for every symbol | `data/packs.py:76` |
| Held positions | `mark_to_market` uses the **London** calendar and as_of for every holding, including `AAPL.US` | `data/packs.py:126`, `pipeline/weekly.py` `packs()` |
| Proposer | One `calendar` (London) and one `as_of` (London) for every entry: bars are cut, checked (`check_read`) and aged on them | `proposer/proposer.py` `propose()`, `price_entry()` |
| Gate | Values an entry in another currency at the snapshot's rate, safe side; blocks it if the rate is stale or missing; caps foreign exposure | `risk/fx.py`, `risk/gate.py:437-500` |
| Proposal card | Prices in the order's currency; loss at the stop is not shown as a share of equity when the currencies differ | `api/templates/_card.html:95`, `api/queries.py:285` |

In the last real run (finaethrex-real.db, run 1, London only), 100 names were screened,
97 were eligible and 40 were analysed. The analyst made 78 calls on 39 symbols and cost
**$2.05**. Three London lines were excluded for their currency: CPG and IHG (USD) and
MTLN (EUR).

### 2.1 Latent bugs this PR must fix before US shares can be candidates

These are harmless today only because no US share is ever a candidate. All three read
US data at the London date or on the London calendar:

1. **Packs.** `build_pack` cuts at the run's as_of. A US share's pack must be cut at
   the US date. Otherwise, if the data was imported during a US session, the pack
   could include a part-day bar that the screen never saw.
2. **Proposer.** `check_read` checks a US share's bars against the London calendar. A
   US bar on a London bank holiday when New York is open (for example 4 May or 31
   August 2026) would be refused as bad data. A US holiday would be counted
   as a gap. The reference age is also counted on the wrong calendar.
3. **Held US positions.** `mark_to_market` ages `AAPL.US` on the London calendar and
   date. A US holiday can then make it look stale, or the price is read past the US
   date.

## 3. Types

### 3.1 Screener (`src/finaethrex/screener/models.py`)

| Type | Change |
| --- | --- |
| `Exclusion` | `market: str` added. `to_dict` gains `"market"`. |
| `ScoredInstrument` | Added: `market: str`; `market_rank: int` (1 is best within its market); `selected_by: str \| None`, one of `"score"` (in the plain top N), `"market_minimum"` (selected only to meet the minimum) or None (not selected); `displaced: bool` (in the plain top N but pushed out by another market's minimum). `rank` keeps its meaning: the position by combined score across every eligible instrument. Note that a selected instrument may now have `rank > top_n`. |
| `ScreenResult` | Added: `min_per_market: int`; `markets: dict[str, MarketSummary]`. |
| `MarketSummary` (new) | `as_of: date` (the market's date), `universe: int`, `eligible: int`, `selected: int`, `by_minimum: int`, `displaced: int`. These feed the funnel and the "Ranked <mr> of <mn> eligible US shares" text. |
| `ExclusionCode.CURRENCY` | Same code, new meaning: "not a currency screened for its market". |

`ScreenResult.to_dict()` gains `min_per_market` and `markets`. `scored` stays in overall
rank order, and `excluded` stays sorted by symbol.

### 3.2 Screener config (`src/finaethrex/screener/config.py`)

- `base_currency` is **removed** from `ScreenerConfig` and from `config/screener.toml`.
  The account's base currency stays in `config/risk_limits.toml`, where the gate reads
  it.
- `Eligibility.min_price` and `Eligibility.min_median_traded_value` **move** to a
  per-market, per-currency table (section 6).
- New: `min_per_market: int` and `markets: dict[str, MarketRules]`.
- New `MarketRules`: `thresholds: dict[str, Thresholds]`, keyed by an ISO currency. A
  currency that is present is screened for that market; a missing one is excluded.
- New `Thresholds`: `min_price: Decimal` and `min_median_traded_value: Decimal`, in that
  currency's main unit.
- Validation (all errors at load, nothing defaults):
  - every market in `MARKETS` has a table, and no other market does;
  - a market with `currency_required` (US) lists exactly its currency (`USD`);
  - no market lists `GBX`;
  - every currency matches `[A-Z]{3}`;
  - thresholds are finite and at least 0;
  - `0 <= min_per_market` and `min_per_market * len(MARKETS) <= top_n`.

The config hash changes. Old runs keep their own canonical config in `screen_runs`, so
the log can still be rebuilt from them.

### 3.3 Data layer (`src/finaethrex/data/provider.py`, `files.py`)

- `DataProvider.market(symbol) -> str` is new, next to `currency(symbol)`. It raises
  `DataError` if the symbol is unknown. `FileDataProvider` returns the manifest's
  `market`. This is the only way code outside the data layer learns a symbol's market.
  The suffix is never parsed.

### 3.4 Analyst (`src/finaethrex/analyst/models.py`)

- `EvidencePack` gains `market: str`. Its `as_of` becomes the **market's** date, so
  for a US share it is the US date. The run's date stays on the run.
- `held_candidate(store, run_id, symbol, currency, created_at)` gains `market`. In
  4.1 the pack builder passes `provider.market(symbol)`. From 4.1b it passes the
  **holding's** market (section 4.2).

### 3.5 Store (`src/finaethrex/store/models.py`)

- `Candidate.market: str | None`. It is None only for rows written before the migration.
- `Proposal.market: str | None`. It is None for rows written before the migration. It
  is also None for an exit of a holding whose own market is unknown: a holding from a
  snapshot written before 4.1b that the data source does not list. Exits are never
  blocked, so such an exit is still written, and Home lists the holding under Action
  needed (section 10.4).
- `Store.add_candidate(..., *, market: str)` takes `market` as a **required** keyword.
- `Store.add_proposal(analysis_id, order, ...)` takes **no** market argument. The
  store copies it from the analysis's candidate, so the proposer cannot pass a wrong
  one.
- `Store.add_exit_proposal(...)` takes **no** market argument either. From 4.1b it
  copies the market from the holding in the latest snapshot (section 4.2). The same
  snapshot is the one `SnapshotAccountProvider` reads.
- From 4.1b, `AccountSnapshot.markets: dict[str, str | None]` maps each held symbol to
  its market. Each `positions_json` item gains `"market"`, and
  `add_snapshot(..., markets=...)` requires an entry for every position (None only
  for an unknown one).
  - `Position` (in `risk/`) does **not** gain a field, so the gate, `account_hash`
    and verdict binding are untouched.
  - Broker PR B4 (`BrokerAccountProvider`) writes snapshots too. It must fill
    `markets` from its symbol map's `market` column; it does not need a field of
    its own.

### 3.6 Risk (`src/finaethrex/risk`): unchanged

`Order` does **not** gain a market. Adding one would change every order hash and
require a gate change. The gate needs no market (section 8). Note for broker PR B6
(stamp duty "on every LSE buy"): the gate sees `Order`, not `Proposal`, so B6 must
either add `market` to `Order` (a hash change in a guarded PR) or apply the duty by
another rule. This PR leaves that choice to B6.

## 4. Tables: two migrations

**Numbering.** Migrations are gap-free and hashed, so a number cannot be reserved ahead.
The broker design (PR #39) plans `0011_broker.sql` and `0012_broker_control.sql`, but
neither is built. **Each migration here takes the next free number at build time**
(decision 9):

- If broker B2 has not merged by then, PR 4.1's is `0011_markets.sql` and PR 4.1b's is
  `0012_holding_markets.sql`.
- The broker design's numbers then shift by two: B2 becomes 0013 and B3 becomes 0014.
- The broker design's sections 8.1, 17 and 18 are updated in the same PR that takes
  the number.

### 4.1 `00NN_markets.sql` (PR 4.1): candidates and proposals

```sql
-- 00NN: the market of each candidate and proposal (src/finaethrex/markets.py).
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
```

- The existing append-only triggers (`*_no_update`, `*_no_delete`) cover the new
  columns as they stand.
- A test checks that the SQL list `('LSE', 'US')` equals `markets.MARKETS`, so adding
  a market fails CI until the migration is updated.
- No order-hash, verdict or approval trigger changes. Expiry (0007) and the
  succeeded-run guard (0006) do not depend on the market.
- `screen_runs.result_json` and `proposer_runs.result_json` are JSON objects. They
  carry the new fields (`markets`, `market` per row) without a schema change.

### 4.2 `00NN+1_holding_markets.sql` (PR 4.1b): holdings carry their market (decision 8)

**The rule.** A holding's market is stamped **once**, by the data layer, and is then
read only from the holding. An exit, whoever builds it, takes three things from the
holding: its **currency** (as today), its **market**, and the **calendar** of that
market. The calendar is used to mark and age the holding (section 7); an exit at
market carries no prices to check against it.

How the market gets onto the holding:

1. **Stamped at marking.** `mark_to_market` (the packs step) returns each holding with
   its market:
   - the market the previous snapshot already stored for it, if there is one;
   - otherwise `provider.market(symbol)`.

   If the provider lists the symbol in a **different** market from the stored one,
   marking raises `DataError` and the run fails. This is the same rule as today's
   currency check (`data/packs.py:152`). A symbol the provider does not list keeps
   the stored market, or None if there is none.
2. **Stored with the holding.** The snapshot step writes it into `positions_json`
   (`"market"`) through `add_snapshot(..., markets=...)`.
3. **Read from the holding.** Every exit path reads the stored market:
   - **The store fills every exit's market itself.** `add_exit_proposal` (rule and
     manual exits) and `add_proposal` with a sell (the proposer's exits) both take it
     from the latest snapshot's holding. There is no argument a caller could leave
     blank.
   - **The proposer's exits** also come from the holding, through their candidate:
     `held_candidate` takes the holding's market, so the review candidate, the analysis
     and the exit proposal all carry the same market.
   - **The manual exit form** (`api/decisions.py` `propose_manual_exit`, guarded):
     today it would write an exit without the holding's market. After 4.1b, the store
     fills the market from the holding, so the form's code **does not change** and its
     result is fixed. The form's currency already comes from the holding.
   - **Rule exits:** no code builds them yet (audit, gap 7). When the daily job adds
     them, they go through `add_exit_proposal` and get the same guarantee.

The triggers make the database enforce this:

```sql
-- 00NN+1: each holding's market, and exits that take theirs from the holding.
--
-- positions_json items written from now on carry "market" (LSE, US, or null when the
-- data source does not list a symbol whose market was never stamped). An exit's market
-- and currency must be its holding's, in the latest snapshot (the one the account
-- provider reads). When no snapshot holds the symbol the gate blocks the exit as not
-- held; the triggers do not add a second refusal.

CREATE TRIGGER account_snapshots_position_markets BEFORE INSERT ON account_snapshots
WHEN EXISTS (SELECT 1 FROM json_each(NEW.positions_json) j
             WHERE json_type(j.value, '$.market') IS NULL
                OR (json_type(j.value, '$.market') <> 'null'
                    AND json_extract(j.value, '$.market') NOT IN ('LSE', 'US')))
BEGIN SELECT RAISE(ABORT, 'account_snapshots: every position needs a market key (LSE, US or null)'); END;

CREATE TRIGGER proposals_exit_takes_the_holdings_market BEFORE INSERT ON proposals
WHEN NEW.intent = 'exit' AND EXISTS (
    SELECT 1 FROM json_each((SELECT positions_json FROM account_snapshots
                             ORDER BY taken_at DESC, id DESC LIMIT 1)) j
    WHERE json_extract(j.value, '$.symbol') = NEW.symbol
      AND (json_extract(j.value, '$.market') IS NOT NEW.market
           OR json_extract(j.value, '$.currency') IS NOT NEW.currency))
BEGIN SELECT RAISE(ABORT, 'proposals: an exit takes its market and currency from the holding'); END;
```

- Snapshots written before 4.1b have no `market` key and read back with markets None.
  The first run after 4.1b stamps each listed holding.
- The `proposals_analysis_market_is_the_candidates` trigger from 4.1 still holds for a
  proposer exit. The candidate's market equals the holding's, because `held_candidate`
  took it from the holding.

## 5. Ranking and selection

### 5.1 Percentiles within each market

`_score()` runs **once per market**, on that market's eligible instruments only:

- **momentum**, **trend** and **volatility**: percentiles of the market's own values;
- **quality**: ROE and debt-to-equity percentiles within the market, then ranked again
  within the market. `MIN_QUALITY_RANKED = 2` applies per market: a market with fewer
  than two instruments that have fundamentals gives every one of them the neutral 0.5;
- **combined**: the weighted average of the four, with the same weights for every
  market (one `[weights]` table).

Every component is already dimensionless: returns, ratios to moving averages,
annualised volatility, ROE and debt-to-equity. The only money amounts the screen reads
are the last close and the median traded value, and those are used only by the price
and liquidity thresholds, in the instrument's own currency (section 6). So **no GBP
and USD amounts are ever compared** in a ranking or in a threshold. Because each
market's combined score is built from percentiles within that market, it has the same
scale in every market. That is what lets section 5.2 compare them.

US fundamentals carry the 90-day and 45-day publication lags from PR 3. Ranking quality
within the market means the US's later-known figures are only compared with other US
figures.

### 5.2 Combined top N with a minimum per market (exact)

`N = top_n` (40) and `k = min_per_market` (10). For every eligible instrument, `c` is its
combined score rounded to `score_precision`. The sort order everywhere is
`order(x) = (-c, symbol)`. Symbols are unique across markets, because the data layer
gives US ones the `.US` suffix, so this order is total and does not depend on input
order.

```text
E          = every eligible instrument, all markets
E_m        = the eligible instruments of market m
rank(x)    = 1-based position of x in sorted(E, order)          # as today
mrank(x)   = 1-based position of x in sorted(E_m, order)        # new: market_rank
T          = the first N of sorted(E, order)                    # the plain top N

R_m        = the first min(k, |E_m|) of sorted(E_m, order)      # each market's minimum
S          = union of R_m over the markets present
rest       = sorted(E minus S, order)
S          = S plus the first (N - |S|) of rest                 # fill by score

selected(x)    = x in S
selected_by(x) = "score" if x in S and x in T
                 "market_minimum" if x in S and x not in T
                 None otherwise
displaced(x)   = x in T and x not in S
```

Properties (each one a test):

- `|S| = min(N, |E|)`. Validation guarantees `k * len(MARKETS) <= N`, so the minimums
  never overflow N.
- **A market with fewer than k eligible** contributes all of its eligible instruments
  to `R_m`. Its unused share of the reserved places goes back to the pool and is
  filled by score; no place is left empty. A market with none eligible, or none in the
  universe (a London-only data folder), reserves nothing. The run is not refused for
  this: the per-market 80% coverage check (PR 3) already refuses a run whose prices
  are missing.
- **When every market has at least k in the plain top N**, `S = T`: the minimum
  changes nothing.
- **Displacement.** Each `market_minimum` pick pushes out the lowest-scoring member of
  `T` from another market, so the number displaced equals the number picked by the
  minimum.
- **Ties** follow the existing rule, combined score then symbol, inside a market (for
  `R_m`) and across markets (for the fill). Two instruments with the same rounded score
  in different markets are ordered by symbol (decision 4).
- **Within a market, the selected instruments are exactly its top-ranked ones**: if
  `x` is selected and `mrank(y) < mrank(x)` in the same market, then `y` is selected.
- Candidates are written in `rank` order, as today. The analyst sees subjects in that
  order.

Expected effect with today's universes (100 LSE, about 166 US): each market's combined
scores are spread about evenly, so the plain top 40 splits roughly in proportion,
about 15 LSE and 25 US. The minimum of 10 then rarely binds. It matters in a week when
one market's names all score high together, or when one market has few eligible names.

## 6. Currency rules per market

The `currency` filter becomes:

```text
rules = config.markets[instrument.market]
if instrument.currency == "GBX": exclude, "GBX (pence) is not screened: prices must be in pounds"
if instrument.currency not in rules.thresholds:
    exclude, "a {market} line priced in {currency}: {market} lines are screened only in
              {', '.join(rules.thresholds)}"
```

`price` and `liquidity` read `rules.thresholds[instrument.currency]`, so a threshold is
always in the instrument's own currency. The filter order is unchanged: bad_data,
currency, history, stale, gap, price, liquidity.

Proposed `config/screener.toml`:

```toml
top_n = 40                   # candidates written to the store, all markets together
min_per_market = 10          # at least this many from each market (fewer if it has fewer eligible)
score_precision = 6
max_bad_data_pct = 5

[eligibility]                # shared: windows and staleness count each market's own trading days
min_history_bars = 252
max_stale_trading_days = 5
max_gap_trading_days = 5
gap_lookback_trading_days = 252
liquidity_window = 60

# Which price currencies each market screens, and its thresholds in that currency.
# A line in a currency not listed here is excluded (reason "currency").
[markets.LSE.GBP]
min_price = 0.10                  # pounds; UK shares are often below a pound without being penny stocks
min_median_traded_value = 500000  # pounds per day

[markets.US.USD]                  # US shares must be in dollars (markets.check_listing)
min_price = 5.00                  # dollars (decision 2)
min_median_traded_value = 1000000 # dollars per day (decision 2)
```

`[scoring]`, `[weights]` and `[calendar]` are unchanged.

**London lines priced in USD or EUR.** In the last real run these were CPG, IHG (USD)
and MTLN (EUR). The recommendation is to **keep them excluded**, now with the reason
"a LSE line priced in USD: LSE lines are screened only in GBP". There are three reasons:

1. The currency comes from Yahoo's quote for the `.L` line. How Trading 212 trades
   that line, and in which currency, is not known.
2. An entry in USD would be gated as a foreign-currency trade. It would count towards
   foreign exposure while being a London listing, and it raises the stamp duty
   question for B6.
3. There are three of them.

If the owner wants them screened, the config already allows it: add `[markets.LSE.USD]`
with dollar thresholds. They are then ranked within London on the same dimensionless
components, with no code change (decision 1).

## 7. Each market at its own date, everywhere after the screen

The run's London date stays the run's `as_of`. For each other market the date stored
in `pipeline_runs.market_dates_json` (0010) is used. Call it `day(m)`.

| Step | Change |
| --- | --- |
| Universe and screen | Unchanged (PR 3). |
| Packs (`data/packs.py`) | `build_subjects` takes `market_dates` and the calendars. Each candidate's pack is built at `day(candidate.market)`: bars, the 52-week range, fundamentals and **evidence** are all cut at that date (decision 10), and `pack.as_of` is that date. |
| Held positions (`mark_to_market`) | Each holding is marked at `day(m)` and aged on the calendar of `m`, where `m` is **the holding's own market** (stamped in 4.1b, section 4.2). A holding whose market is unknown cannot be dated, so it stays unpriced and stale, as today, and is listed under Action needed. |
| FX rates (`mark_rates`) | Unchanged: the GBPUSD rate is marked at the run's London as_of and aged in weekdays by the gate. "Display converts at the run's as_of rate" means this rate. |
| Proposer | Section 8. |

`pipeline/weekly.py` passes `self.market_dates` and
`{m: screener.calendar_for(m) for m in MARKETS}` to packs and to the proposer. Nothing
in the pipeline parses a symbol.

## 8. Proposer and gate

### 8.1 Proposer changes (`src/finaethrex/proposer`, guarded)

- `propose(..., calendar, as_of, ...)` becomes
  `propose(..., calendars: Mapping[str, TradingCalendar], as_of, *, market_dates, now)`.
  `as_of` is still the run's date (London), used for "as_of is not after today" and in
  `proposer_runs`.
- **The one cut becomes one cut per market.** The proposer first reads each analysis's
  candidate to get `market`. `_cut_all` then cuts each symbol at `day(market)`. Nothing
  else sees later bars. This is still the only place bars are cut.
- `price_entry(known, config, calendars[market], day(market))`: `check_read`, the
  holiday-years check and the reference age all use the symbol's own market calendar.
- **Prices in the instrument's currency.** `limit`, `stop`, `target`, `atr` and
  `reference_price` are in USD for a US share, with `price_precision = 2` (cents), the
  same rounding directions as today. Nothing is converted before the gate: `Order`
  carries `currency="USD"` and USD prices, which is what the gate expects.
- **Sizing is unchanged.** `size_position(..., conversion=convs["USD"],
  foreign_exposure=...)` already sizes a USD entry against equity in pounds, with the
  rate margin and conversion cost on both legs. `cash -= conv.paid_max(limit) * qty`
  already debits pounds the way the gate does.
- **Stale or missing rate.** The existing `FX_RATE_MISSING` skip already covers a
  stale or missing GBPUSD rate. That is the 2026-12-07 rule, already in place.
- **New `entry_markets` switch** (`config/proposer.toml`, required key, validated as a
  non-empty subset of `MARKETS`, part of the proposer config hash, so every run logs
  it):

  ```toml
  # Markets whose shares may be proposed as entries. Every market is still screened and
  # analysed; a market left out is research only. Exits are never affected.
  entry_markets = ["LSE", "US"]
  ```

  An agreed buy in a market that is not listed is skipped with the new
  `SkipReason.MARKET_NOT_TRADED`, detail "entries in US shares are switched off
  (entry_markets)". The check runs before slots are counted, so it never uses a slot.
  Agreed sells on held positions in that market still become exits.
- **Exits come from the holding** (decision 8). Today an exit already takes its qty
  and currency from the holding. After 4.1b the store fills its market from the
  holding (section 4.2). 4.3 adds the proposer-side test: a US holding's agreed sell
  becomes an exit with the holding's market and currency, whatever the switch says.
- `_result()` gains `"market"` on each proposal and each skip, so the funnel can count
  them per market without joins.
- `_rank_key` is **unchanged**: confidence, then combined, then symbol (section 9.4).

### 8.2 Gate: no change (confirmed by reading `risk/gate.py` and `risk/fx.py`)

| What the gate does with a USD entry | Where | Needs a market? |
| --- | --- | --- |
| Refuses GBX; checks `currency` is `[A-Z]{3}` | `gate.py:173`, `:517` | No |
| Needs a fresh `GBPUSD` rate in `convs`, else `FX_RATE_MISSING` | `gate.py:478-500` | No |
| Blocks when foreign exposure cannot be measured | `gate.py:492` | No |
| Reward:risk from native prices (a ratio, the same in any currency) | `gate.py:370` | No |
| Loss at the stop in pounds: `risk_per_share(conv, entry, stop) * qty`, with margin and cost | `gate.py:371`, `fx.py` | No |
| Cash: `conv.paid_max(entry) * qty` | `gate.py:411` | No |
| Position cap and foreign exposure: `value_max` | `gate.py:437` | No |
| Binds the rate used to the verdict (`fx_pair`, `fx_rate`, `fx_rate_date`, 0009 triggers) | `gate.py:635`, `0009_fx_rates.sql` | No |
| Slots and weekly cap count all markets together | `gate.py:340-470` | No |

The gate sees `Order`, and `Order` is unchanged, so order hashes, verdict binding and
the approval re-check behave exactly as they do for any GBP order. **No file under
`src/finaethrex/risk/` changes in any PR here.**

## 9. Analyst

### 9.1 What the pack shows

`_pack_data` gains two keys. The existing `currency` key now matters:

```text
symbol: "<SYMBOL>.US"
market: "US"                                   (new)
currency: "USD"
as_of: the US date, e.g. "2026-12-04"          (now the market's date)
screener_scores: {...}                         (percentiles within the US)
screener_rank_within_market: "<r> of <n> eligible US shares"   (new)
price: {last_close, high_52w, ...}             (in USD)
```

`user_message` reads:
`Mode: "new". Symbol: <SYMBOL>.US. Market: US. Prices in USD. As of: 2026-12-04.`

One sentence is added to `SYSTEM_PROMPT`: "Prices and amounts in the pack are in the
currency it names, and the screener's scores are percentiles within the stock's own
market." The model still sets no size, price or stop.

Every prompt changes, LSE ones included, because of the new keys. The stub tests and
the prompt snapshot fixtures are updated in the same PR. Prompts stay deterministic.

### 9.2 Cost

The count of candidates stays 40, plus held positions, so the number of calls stays
about 80 (2 per symbol, plus validation retries).

The last real run (`finaethrex-real.db`) cost $2.053014:

| Part | Tokens | Cost |
| --- | --- | --- |
| Output | 63,502 | $1.27 (62%) |
| Cache writes (one pack per symbol, about 3.9k tokens each) | 150,332 | $0.75 |
| Cache reads | 150,332 | $0.03 |
| Uncached input | 312 | under $0.01 |

Output does not depend on the market. Packs do: US megacaps often have more Yahoo
stories, up to the existing cap of 40 items per symbol (`MAX_EVIDENCE_ITEMS`). If the
roughly 25 US packs were twice the London average, cache writes would rise by about
$0.48. **Confirmed: about the same, $2 to $2.60 a run.** It is bounded by the existing
`max_tokens_per_run = 3000000`; the last run used 364,478. This holds when US entries
are switched off, too. US shares are still analysed (decision 5), so the outcome ledger
builds a US record of the analyst's calls even while US entries are research only.

### 9.3 Analysis order: markets interleaved (decision 14)

The analyst calls subjects in list order. When the token budget
(`max_tokens_per_run`) or the symbol cap (`max_symbols_per_run`) stops a run, every
remaining subject gets a `budget_exhausted` outcome (`analyst/analyst.py`). So the order
decides who is cut. Today's order is screened candidates by overall rank, then held
reviews. With that order a cut would fall mostly on one market: the `market_minimum`
picks sit at the end.

**The rule** (`data/packs.py` `build_subjects`, PR 4.2):

1. **Held reviews come first, by symbol.** They have no rank, and a missed review
   could leave a sell unmade. So a budget cut never falls on them while a screened
   share is still waiting. Today they come last.
2. **Then the screened candidates, ordered by their place within their own market,
   scaled to that market's share of the selection.** For a selected candidate `x` in
   market `m`:
   - `s_m` is the number of candidates selected from `m`;
   - `i(x)` is `x`'s position (1-based) among them, by `market_rank`;
   - the sort key is `(Fraction(2*i(x) - 1, 2*s_m), rank(x), symbol)`.

   For example, with 25 US and 15 LSE selected, the order runs US, LSE, US, US, LSE and
   so on. Each market's own order is kept, and the markets are spread through the
   list in proportion to their size.

What this guarantees, for a cut of the last `c` screened subjects:

- each market loses **its own lowest-ranked** selected shares, never one above another
  that survives;
- the number cut from market `m` is within 1 of `c * s_m / S`, where `S` is the total
  selected. So the cut falls on both markets in proportion, not mostly on one.

Exact fractions are used (no floats), so the order is deterministic. A test checks
both properties for every `c` from 0 to `S` over random selections.

**Where the skips are stored.** No new table or column is needed:

- each skipped subject already gets an `analyses` row (`kind = 'outcome'`,
  `outcome = 'budget_exhausted'`), and its candidate has `market` (4.1);
- `analyst_runs.stopped_by` records which limit stopped the run.

The per-market count is
`SELECT c.market, count(*) FROM analyses a JOIN candidates c ON c.id = a.candidate_id
WHERE a.run_id = ? AND a.kind = 'outcome' AND a.outcome = 'budget_exhausted' GROUP BY
c.market`. Home shows it (section 10.4).

### 9.4 Keeping the later "screener rank, AI veto" PR small

That PR will:

- change `_rank_key` to rank by combined score;
- keep the AI as a veto: an agreed buy at or above `min_confidence`;
- log both rankings.

This design prepares it in three ways and does not build it:

- **`combined` is comparable across markets by construction** (5.1), so ranking LSE and
  US entries by it is sound with no extra rule.
- **The proposer already reads `combined` per candidate** (`proposer.py:270`), and
  after this PR it also has `market`. The later PR needs no new store reads.
- **`_result()` already lists every proposal and skip with its market.** The later PR
  only adds an `"order"` list (screener ranking against confidence ranking) to the same
  JSON object. There is no table change.

Nothing in this PR touches `_rank_key`, `min_confidence` or the order in which entries
are built.

## 10. Dashboard

All of it is read-only and every number comes from the store or the data source.
These files are not guarded.

### 10.1 Research (`api/pages.py`, `api/reasons.py`)

- **Exclusion text.** `EXCLUSION["currency"]` changes from "It is not priced in pounds."
  to "It is priced in a currency its market is not screened in." Each row also shows
  the recorded detail, for example "a LSE line priced in USD: LSE lines are screened
  only in GBP". US shares are no longer excluded for their currency at all.
- **Not selected.**
  - Today the reason says "Ranked <r> of <n> eligible; only the top 40 go to the
    analyst". It becomes "Ranked <mr> of <mn> eligible US shares (<r> of <n> overall).
    The top 40 overall go to the analyst, with at least 10 from each market." The 40
    and the 10 are read from the stored result, not written into the text.
  - A displaced row says: "Ranked <r> of <n> overall, but its place went to a London
    share selected to meet the minimum of 10 per market."
- **Selected by the minimum.** Rank cell note: "selected to meet the minimum of 10 LSE
  shares".
- **Columns.**
  - A **Market** column is added, from `scored[].market` and `excluded[].market` in the
    stored result, and for old runs from Listings.
  - **Rank** shows the market rank as "<mr> US" with the overall rank under it. Sorting by
    rank stays overall.
- **Entries switched off.** An agreed US buy skipped with `market_not_traded` shows
  "Research only: entries in US shares are switched off."

### 10.2 Proposal cards (`api/queries.py` `proposal_view`, `api/templates/_card.html`)

For an order whose currency is not the account's:

- A market label next to the symbol ("US"), from `proposal.market`, or from Listings
  when it is NULL.
- Reference, limit, stop, target and ATR **stay in dollars**, because those are the
  order's prices.
- **Cost** and **loss at the stop** gain a pounds line, worked out in `queries.py` with
  `risk.fx.Conversion.at(rate, limits)`. This is read-only use of the gate's own
  arithmetic. The rate is the verdict's (`fx_pair`, `fx_rate`, `fx_rate_date`): the
  run's snapshot rate, marked at the run's as_of. The line shows both figures
  (decision 11), **the gate's figure first**:
  - first, labelled **"Used for risk"**: "£<b>, as the gate counts it at GBPUSD
    <rate> on <date>, with the 2% rate margin and the 0.25% conversion cost". This is
    the figure the 1% loss limit was checked against, shown with its share of equity;
  - then, labelled "At the run's rate": "about £<a> at GBPUSD <rate> on <date>", the
    plain conversion, for reference.

  The current "not a share of the equity: US dollars are not compared with pounds
  without an exchange rate" note stays only for a verdict that has no rate (a BLOCK
  with `FX_RATE_MISSING`).

### 10.3 The run funnel per market (`api/workspace.py` `run_panel`, `templates/home.html`)

Home's Latest run card gains a small table under the step list, and the Screen and
Proposer summaries name the markets:

| Market | As of | Screened | Eligible | Selected | Analysed: agreed buy | Proposed | Passed gate |
| --- | --- | --- | --- | --- | --- | --- | --- |
| LSE | London date | n | n | n | n: b | n | n |
| US | US date | n | n | n (m by minimum) | n: b | n | n |

The page shows only stored figures. Sources:

- Screened, Eligible and Selected: `screen_runs.result_json.markets`;
- Analysed: outcomes joined to `candidates.market`;
- Proposed: `proposals.market`;
- Passed gate: `queries.latest_verdict`, as in the existing gate count.

A market whose entries are switched off shows "research only" in the Proposed cell.
The step summaries change too, to the form "<n> screened (LSE <a>, US <b>), <s> selected
(LSE <c>, US <d>)". On a phone the table becomes stacked rows, using the holdings
tables' pattern.

### 10.4 Action needed on Home (`api/workspace.py` `actions`)

Two new items, each shown only when it applies:

- **The analyst's budget stopped the run early** (decision 14). Shown when the latest
  run's `analyst_runs.stopped_by` is set and at least one outcome is
  `budget_exhausted`. Text: "The analyst's <token budget | symbol limit> stopped run
  #<id> early: <a> London and <b> US shares were not analysed." The counts come from
  the query in 9.3. The item links to Research filtered to those rows, where their
  status already reads "The analyst's budget for the run ran out before it was
  reached."
- **A holding's market is unknown** (decision 8). Shown for any holding in the latest
  snapshot whose market is None. Text: "<symbol> has no recorded market, so it cannot
  be priced on its market's calendar. It can still be exited." This happens only for a
  holding from an old snapshot that the data source does not list.

## 11. Tests

All offline, on saved fixtures or synthetic universes. `sample_data/` and its generator
are **not** changed. The pipeline tests' expectations change where the one US sample
symbol is now screened and can be selected by the minimum.

| PR | Tests |
| --- | --- |
| 4.1 store | The migration applies on a database at the previous number. Old rows read back with `market` None. `add_candidate` without a market is refused by the trigger as well as by the Python check. `candidates_market_fits` refuses an LSE row with a `.US` symbol, a US row without `.US`, and a US row in GBP. A proposal from an analysis gets its candidate's market, and a forged one is refused. The SQL market list equals `MARKETS`. Append-only still holds for the new columns. `held_candidate` passes the provider's market, and `FileDataProvider.market` raises for an unknown symbol. |
| 4.1b holdings | **The exit rule (decision 8):** (a) a manual exit through `propose_manual_exit`, with the code unchanged, of a held `AAPL.US` gets market `US` and currency `USD` from the holding; (b) a rule exit through `add_exit_proposal` gets the holding's market; (c) a proposer exit's candidate, analysis and proposal all carry the holding's market. In each case the market comes from the holding, not from the data source: the test's provider lists the symbol under the other market and the exit still takes the holding's. A direct insert with a different market or currency than the holding is refused by the trigger. Other tests: an exit of a holding with an unknown market is still written, with NULL. A snapshot position without a `market` key is refused, and `null` is accepted. Marking keeps the stored market and raises when the provider disagrees. An old snapshot reads back with markets None. The account hash and verdicts are unchanged for the same account. |
| 4.2 packs | A US pack is cut at the US date: a bar, fundamentals and a story dated after it are absent even though they are before the London date. `pack.as_of` is the market's date. The 52-week window ends there. A held `AAPL.US` is aged on its holding's market calendar: a London bank holiday is not a missing day for it, and Thanksgiving is not stale. The prompt contains market and currency. Prompts stay byte-identical for the same pack. Prompt snapshots are updated. **Interleaved order (decision 14):** held reviews come first. For every cut length `c` from 0 to `S` over random selections, each market loses only its lowest-ranked, and the cut from each market is within 1 of `c * s_m / S`. Ties are broken by rank, then symbol. The order does not depend on input order. An analyst run with a small token budget records `budget_exhausted` outcomes on both markets in proportion. |
| 4.3 proposer | A US entry whose window holds 4 May and 31 Aug 2026 (London bank holidays, New York open) is not `bad_bars`. Reference age is counted on the US calendar. A US bar after the US date but before the London date is never read. A USD entry's limit, stop and target are in cents, and the gate passes it with an `fx_pair` (end-to-end with the real gate). A US holding's agreed sell becomes an exit with the holding's market and currency, also when `entry_markets = ["LSE"]`. A stale or missing GBPUSD rate gives `fx_rate_missing` and no proposal. With `entry_markets = ["LSE"]`, a US agreed buy is skipped with `market_not_traded` and uses no slot, while a US agreed sell still exits. A config with an unknown or empty market list is refused. The proposer config hash changes with the switch. `_result()` carries market. Same inputs give the same proposals. |
| 4.4 ranking | Percentiles are within each market: adding US instruments changes no LSE component. Each property in 5.2 has its own test: the size of S, under-k markets, S = T when the minimum does not bind, displacement count, ties across markets by symbol, monotone within a market, input order does not matter. A market with no instruments. `k * markets > N` is refused at load. Quality is neutral per market below 2 with fundamentals. `to_dict` has `markets`, `min_per_market`, `market_rank`, `selected_by` and `displaced`. A property test over random universes recomputes S by brute force. |
| 4.5a dashboard: Research and Action needed | Research shows the market column, market rank, the displaced and minimum texts, the new exclusion text and `market_not_traded` text. Action needed: the budget-stop item appears only when the run was stopped, with the per-market counts equal to the `budget_exhausted` rows per `candidates.market`. The unknown-market holding item. Pages are checked in a browser at 1440 and 390 in both themes. |
| 4.5b dashboard: proposal card and funnel | Proposal card: the gate's figure comes first, labelled "Used for risk", and equals `risk_per_share * qty` in pounds. The plain conversion is second. Both show the verdict's rate and its date. A BLOCK without a rate keeps the old note. The funnel table counts match the store, and phone stacked rows. Pages are checked in a browser at 1440 and 390 in both themes. |
| 4.6 currency rules | A US share in USD is screened. An LSE line in USD or EUR is excluded with the new detail, and screened when `[markets.LSE.USD]` is added. GBX is refused at load and excluded. Thresholds are read in the line's own currency: a $4 US share is below `min_price`, and a 50p LSE share passes. Config validation covers missing markets, US not exactly USD, an unknown market and negative thresholds. A pipeline end-to-end on `sample_data` with the stub: the US symbol is screened, selected by the minimum, analysed, and proposed in USD or skipped for its rate. |

## 12. PR plan

One at a time, each merged (or stopped) before the next, each under about 600 lines
including tests. "Stop" means stop at green CI for the independent check, with no merge
and no deploy. The order makes sure **no US share can become a candidate until
everything downstream reads it correctly**. US shares stay excluded by the currency
filter until 4.6.

| PR | Content | Approx. lines | Guarded? | Stop? |
| --- | --- | --- | --- | --- |
| 4.1 | Migration `00NN_markets.sql` (next free number); `Candidate.market`, `Proposal.market`; `add_candidate(market=)`, `add_proposal` copies the candidate's market; `Exclusion.market` and `ScoredInstrument.market` carried through `screen()` and `record_screen`; `DataProvider.market()`; `held_candidate(market=)`; tests. | ~500 | **Yes**: store, triggers | **stop** |
| 4.1b | Holdings carry their market (decision 8): migration `00NN+1_holding_markets.sql`; `positions_json` `"market"`, `add_snapshot(markets=)`, `AccountSnapshot.markets`; `add_exit_proposal` and exits through `add_proposal` take the market from the holding; marking stamps and keeps the market; `held_candidate` from the holding; the exit-rule tests, including the manual exit path. | ~450 | **Yes**: store, triggers; the manual exit path is tested, not changed | **stop** |
| 4.2 | Packs, held marking and the evidence cut at each market's date and calendar; `EvidencePack.market`; prompt and system-prompt line; the interleaved analysis order with held reviews first (decision 14); pipeline passes market dates and calendars to packs; tests and prompt snapshots. | ~550 | No | merge on review |
| 4.3 | Proposer per market: calendars and dates, one cut per market, `entry_markets` switch and `MARKET_NOT_TRADED`, market in `_result()`; `config/proposer.toml`; pipeline passes calendars and dates to the proposer; tests. | ~500 | **Yes**: proposer | **stop** |
| 4.4 | Ranking within each market and the combined top N with `min_per_market`; `ScreenResult.markets`, `market_rank`, `selected_by`, `displaced`; `min_per_market` in config; tests. No behaviour change while US shares are still excluded, except the new fields. | ~550 | No | merge on review |
| 4.5a | Dashboard: market column and market rank in Research, the new not-selected, displaced, minimum and `market_not_traded` texts; Home's Action needed items for a budget stop (shares skipped per market) and for a holding with an unknown market; tests and browser check. | ~450 | No | merge on review |
| 4.5b | Dashboard: proposal card pounds lines (the gate's figure first, labelled "Used for risk", then the plain conversion, both with the verdict's rate and date); the funnel per market on Home; tests and browser check. | ~450 | No | merge on review |
| 4.6 | **Turns US on.** Per-market currency rules and thresholds (`[markets.LSE.GBP]`, `[markets.US.USD]`), `base_currency` removed from the screener config, the new exclusion detail and reason text, pipeline end-to-end on `sample_data`; tests. | ~400 | No | **stop** (decision 12) |

Guarded files per PR:

| PR | Guarded files touched |
| --- | --- |
| 4.1 | `src/finaethrex/store/migrations/00NN_markets.sql` (new, triggers), `src/finaethrex/store/store.py`, `src/finaethrex/store/models.py`, `src/finaethrex/store/__init__.py` if exports change |
| 4.1b | `src/finaethrex/store/migrations/00NN+1_holding_markets.sql` (new, triggers), `src/finaethrex/store/store.py`, `src/finaethrex/store/models.py`. The manual exit's file `src/finaethrex/api/decisions.py` is **not changed**: the store fills the market from the holding. A new test drives it end to end. |
| 4.2 | None |
| 4.3 | `src/finaethrex/proposer/proposer.py`, `src/finaethrex/proposer/config.py`, `src/finaethrex/proposer/models.py` (`SkipReason`), `config/proposer.toml` |
| 4.4 | None |
| 4.5a | None. |
| 4.5b | None. `api/queries.py` only reads verdicts and uses `risk.fx` arithmetic; the approve, reject and manual-exit handlers are not touched. |
| 4.6 | None. It is the PR that changes what can be proposed, which is why it stops anyway. |

No PR touches `src/finaethrex/risk/`, the approve or reject flow, the manual exit
form's code, login, sessions or the PAPER/LIVE mode. The manual exit's **result**
changes in 4.1b, which is why that PR stops for the independent check.

**If B0 says no.** If tonight's B0 check shows Trading 212 refuses US buys from a GBP
account, nothing in the plan changes except one line: 4.3 ships with
`entry_markets = ["LSE"]` instead of both. US shares are then screened, analysed and
shown in Research and the funnel as "research only", and never proposed.

## 13. Risks and what is out of scope

- **Out of scope:**
  - ranking proposals by combined score with the AI as a veto (a separate guarded PR,
    9.4);
  - a per-market minimum for proposals (decision 13);
  - stamp duty (B6);
  - backfilling old rows.
- **Yahoo's currency for `.L` lines** may not match how the broker trades them. This
  is the reason London lines stay GBP only for now (decision 1).
- **The US minimum costs analyst calls even when US entries are off.** That cost is
  about $0.50 a run for 10 symbols. The owner accepted it (decision 5) so that the
  outcome ledger builds a US record.
- **Held reviews now come before screened candidates** in the analyst's order (9.3).
  This changes which subjects a budget cut hits. It is deliberate: a missed review
  could leave a sell unmade.
- **The same weights for both markets.** Momentum's 12-1 window and the 200-day average
  behave alike in both markets. Weights per market would be a later config change if
  the outcome ledger shows a need.

## 14. Decisions taken (2026-12-08)

The owner's answers, verbatim:

> "1. Keep excluding London lines priced in dollars or euros.
> 2. Yes: US minimum price $5, median daily traded value $1,000,000.
> 3. Confirmed. 4. Confirmed.
> 5. Confirmed. Analyse the minimum 10 US shares even if US entries are off, so the outcome ledger builds a US record.
> 6. Yes. 7. Confirmed.
> 8. Confirmed, with one condition: an exit must always get its market, calendar and currency from the holding itself, never from a blank field. Add a test.
> 9. Confirmed. 10. Confirmed.
> 11. Both, with the gate's figure shown first and labelled as the one used for risk.
> 12. Yes, PR 4.6 stops for the independent check.
> 13. Confirmed.
> 14. Interleave the markets. If the token budget runs out, the cut should fall on the lowest-ranked shares across both markets, not mostly on one of them. And whenever the budget stops a run early, Home shows it under Action needed with the number of shares skipped per market.
> Approved. Start with 4.1."

What each decision settles, and where it applies:

| # | Decision | Where |
| --- | --- | --- |
| 1 | London lines priced in USD or EUR (CPG, IHG and MTLN) stay excluded, with the clearer reason. | Section 6; PR 4.6 |
| 2 | US `min_price = 5.00`, `min_median_traded_value = 1000000` (USD). | Section 6; PR 4.6 |
| 3 | A market with fewer than 10 eligible gives all of them; the rest are filled by score. | Section 5.2; PR 4.4 |
| 4 | Ties across markets go by combined score, then symbol. | Section 5.2; PR 4.4 |
| 5 | The minimum of 10 US shares is analysed even with US entries off, for the outcome ledger's US record. | Sections 9.2 and 13; PRs 4.3 and 4.4 |
| 6 | `entry_markets` in `config/proposer.toml`, default `["LSE", "US"]`; `["LSE"]` if B0 refuses. | Section 8.1; PR 4.3 |
| 7 | Old rows keep `market` NULL; the dashboard shows the listing. | Sections 3.5 and 4.1; PRs 4.1 and 4.5a |
| 8 | Every exit takes market, calendar and currency from the holding, never from a blank field, with tests. Holdings carry a stamped market. The store fills every exit's market from the holding, and triggers enforce market and currency. The manual exit form today would write an exit without the holding's market; this is fixed in the guarded **PR 4.1b** without changing the form's code. | Sections 3.5, 4.2, 7 and 8.1; PRs 4.1b (rule, triggers and the manual-exit test), 4.2 (calendar) and 4.3 (proposer exit test) |
| 9 | Each migration takes the next free number at build time; the broker design's numbers shift. | Section 4; PRs 4.1 and 4.1b |
| 10 | A US share's evidence is cut at the US date. | Section 7; PR 4.2 |
| 11 | Both figures on the card: the gate's first, labelled "Used for risk", then the plain conversion. | Section 10.2; PR 4.5b |
| 12 | PR 4.6 stops for the independent check. | Section 12 |
| 13 | No per-market minimum for proposals. | Section 13 |
| 14 | The analysis order interleaves the markets in proportion (exact rule and tests in 9.3), and held reviews come first. Skips are already stored as `budget_exhausted` outcomes, joined to `candidates.market`. Home's Action needed shows a budget stop with the shares skipped per market. | Sections 9.3 and 10.4; PRs 4.2 (order) and 4.5a (Home) |

No decision is open.
