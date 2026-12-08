# Outcome ledger, benchmarks and the outcomes view

Status: **approved** by the owner on 8 December 2026 (decisions A to L, section 11), with
changes to B, F and G and two additions, K and L, all folded in below.
Source: audit of 8 December 2026, Top 10 items 1 to 3, and its sections on track record
and benchmarks.

The platform cannot yet say whether its ideas are any good: nothing fills, and there is
no benchmark. This design adds three read-only measurements:

1. **Outcome ledger**: what each proposal would have done had it been placed, and the
   same for every candidate the screener selected (the screener-only baseline, K).
2. **Benchmarks**: a FTSE 100 tracker, an S&P 500 tracker and a cash rate, never screened.
3. **Outcomes view**: what happened after every analyst call, against the universe and
   the index, with a check of the analyst's confidence.

None of it places, sizes, approves or blocks anything. The ledger engine is also
autopilot's future shadow mode, so it is pure and deterministic: the same inputs always
give the same result, with no clock, no I/O and no randomness.

## 1. Which proposals

Every entry proposal from an analysis (`source = 'analysis'`, `intent = 'entry'`),
whatever happened to it: **approved**, **rejected**, **expired** (a newer run succeeded
first, as `api/queries.py` already works out) and **undecided**. Exits (rule, manual or
analysis) are not simulated: they close something, they don't open a trade.

Each proposal already carries all the terms, set by the proposer's rules, never the LLM:
limit (`entry_price`), stop, target, quantity, currency, market, the reference date
(`reference_date`, the last close the levels were set from) and the run's as_of. A
proposal written before migration 0011 has no market: the data source's `market()` is
used, and "unknown" stops the simulation with that reason. The market is never worked
out from the symbol.

**The screener-only baseline (K).** Every candidate the screener selected
(`candidates.origin = 'screener'`) is followed through the same simulation, whatever the
AI said: agreed buy, agreed avoid, disagreement or failure. So the outcomes view can
answer "do the AI's buys do better than the screener's picks as a whole, and better than
the ones it said to avoid?".

Most candidates have no proposal, so they need a **hypothetical entry**. It is defined
the same way for all four groups, including agreed buys that were proposed:

- the proposer's own pricing rule, `proposer.price_entry`, is applied to the candidate's
  bars cut at its data date (the run's as_of for London, the run's recorded market date
  otherwise). That gives the limit (last close + 0.5%), the stop (limit − 2 × ATR) and
  the target (2R);
- the proposer config is the current one, and its hash is recorded with the results;
- a candidate the rule can't price (too few bars, a stale price, ATR 0) is "not
  simulated" with the proposer's own skip reason.

A proposed buy is therefore in the ledger twice:

- **as the proposal**, with its stored terms (item 1);
- **in the baseline**, with the recomputed terms.

The two agree unless the proposer config changed in between, and the baseline never
mixes stored and recomputed terms. Only the baseline has no quantity: it reports
returns and R, not money.

## 2. Simulation rules (one proposal or baseline entry)

All prices are the data source's **traded** daily OHLC in the proposal's currency, the
same prices the limit, stop and target were set in. Never dividend-adjusted prices (L). Days are the proposal's **market's
own trading calendar** (the screener's `lse_holidays` or `us_holidays`).

**Start.** The data date D is the proposal's `reference_date`. The first day that can
fill is the next trading day after D in the market's calendar. This holds for approved,
rejected and expired alike, so they are compared on the same terms (decision A).

**Entry window.** The limit order lives for `entry_window_sessions` trading days
(5, about one weekly cycle; decision B). The result records **which day of the window
it filled on** (1 to 5). The broker design sends day orders, so the outcomes view can
show "filled on day 1 only" beside "filled within 5 days". On each day in the window,
in order:

| Day's bar | Result |
| --- | --- |
| open ≤ stop | **Cancelled: gapped through the stop.** Never filled; the thesis broke before entry. |
| stop < open ≤ limit | Filled **at the open** (a gap down fills better than the limit). |
| open > limit and low < limit | Filled **at the limit**. A touch (low = limit) does not fill: trade-through only, so the ledger never flatters itself (decision C). |
| low ≥ limit | Not filled that day; try the next. |

No fill by the end of the window: **not filled**. That is a real outcome and is shown,
because the limit is part of the idea.

**After entry**, each later day, in order:

1. open ≤ stop: exit **at the open** (a gap through the stop fills worse than the stop).
2. open ≥ target: exit **at the open** (a gap through the target fills better).
3. low ≤ stop and high ≥ target on the same bar: **ambiguous**. Daily bars can't say
   which came first, so the **stop** is taken, and the trade is flagged ambiguous and
   counted on the page. Pessimistic by design.
4. low ≤ stop: exit **at the stop**. A touch triggers a stop (a stop is a trigger, not a
   resting limit).
5. high > target: exit **at the target**. Trade-through, as for the entry.

**The fill day itself.** A fill at the open is followed by steps 3 to 5 on that bar. A
fill at the limit happened at some point during the day, so on that bar only the stop
is checked (step 4, then the stop is assumed to come after the fill). The target is
not checked on that bar. Pessimistic again.

**Time limit.** Still open at the close of the `max_holding_sessions`-th trading day
after entry: exit **at that close** (default 63, about 13 weeks; decision D).

**Not yet resolved.** If the data ends first, the trade is **open**, marked at the last
close, and it is recomputed when new bars arrive. It is never counted as a win or a loss.

**Data problems stop the simulation, they never guess.** It stops with a stated reason
for any of these:

- a missing bar on a trading day of the calendar;
- a bar that fails the data checks;
- a likely split in the window: the ratio of `adj_close` to `close` moves by more than
  `corporate_action_ratio_pct` (default 20%) from one day to the next. A dividend moves
  it by a few percent; a split by a factor. The data directory keeps no split dates, so
  this is the honest test. The adjusted close is used **only to detect** this, never as
  a price anything trades at (L).

The result is "not simulated: <reason>".

**Results per trade**, all in the trade's currency:

- entry and exit dates and prices, and how it ended: target, stop, gap through the
  stop, time limit, open, cancelled, not filled or not simulated;
- the fill day (1 to 5) in the entry window;
- the return and the **R multiple** ((exit − entry) / (limit − stop), on the planned
  risk), each **after estimated costs and before costs**. After costs comes first
  everywhere (decision F, section 3);
- the profit or loss, return × entry × quantity. The quantity is the one the risk module
  set; the ledger never sizes;
- the trade's dividends are **not** included (traded prices). The benchmark over the
  same days is total return. This understates the trade, never flatters it (decision E).
  Every page that compares the two says so in words: "The benchmarks include reinvested
  dividends and the trades don't yet, so the comparison is tilted against the platform
  until dividends are added." (G)

**Benchmark over the same days.** For each filled trade, the return of the market's
index tracker (FTSE 100 for LSE, S&P 500 for US) from the entry day's open to the exit
day's close (or the open, matching the trade), on adjusted prices, and the cash rate
over the same days. Excess return = trade − tracker. **Like with like on currency**
(G): a trade is compared with its tracker in the trade's own currency, so a US trade in
dollars against the S&P 500 tracker in dollars. The engine takes the benchmark as a
plain, already-cut series of (date, total-return level) pairs, so L2's reader plugs in
without the engine knowing where it came from.

**Pounds.** Portfolio-level results (totals across trades) are in pounds, and the
benchmark is converted at **the same GBPUSD series and dates** as the trades. A US trade is figured in dollars. Its pound figure converts the entry
amount at the stored GBPUSD rate on or before the entry date, and the exit amount at
the rate on or before the exit date, so the currency's move is in the result. Rates
come from the data source's own series (`fx/GBPUSD.csv`), the one the gate and holdings
card read. The rate and its date are shown beside the converted figure, as the holdings
card does.

There is no rate margin: that is a risk buffer, not a cost. The conversion charge is a
cost (section 3). A rate older than the gate's `max_rate_age_weekdays` on either date
gives "—" with that reason, never a guessed figure.

## 3. Costs

Audit item 5: stamp duty, commission and spread belong **in the risk gate** (loss at
stop, reward), and that is a separate, **guarded** PR. The ledger does not wait for it,
and it does not invent a cost model the gate disagrees with. Meanwhile:

- every return, R and profit figure is shown **twice, side by side: after estimated
  costs first, then before costs**. A before-costs figure alone flatters every result
  (decision F);
- the estimate is a percentage per leg, worked out by the build layer and passed to
  the engine as plain numbers:
  - buy leg: UK stamp duty of 0.5% on London buys, half the spread, and for a trade in
    another currency the risk config's `fx_conversion_cost_pct` (read only);
  - sell leg: half the spread, plus the same conversion charge.
  The spread per market comes from a `[costs]` block in `config/ledger.toml` that cites
  a source for each number. The after-costs figures are labelled "after estimated
  costs";
- the after-costs return is (exit × (1 − sell%) − entry × (1 + buy%)) /
  (entry × (1 + buy%)), and the after-costs R is the same gain over (limit − stop);
- when item 5 lands, the ledger reads the gate's cost settings and the `[costs]` block
  is deleted, so the two can never disagree for long. Decision F.

## 4. Benchmarks: the reference set

A separate universe file, `config/universes/benchmarks.csv`, with the same columns as
the others plus `role` (`index` or `cash`). The importer writes it to its own
directory, `market_data/benchmarks/` (manifest, bars). It is read by a new, small reader
that reuses `data/files.py`'s strict checks.

The screener's `DataProvider.universe()` never sees it, so it can't be screened, analysed
or proposed. The `DataProvider` protocol and `Instrument` are not changed (hard limit).
Fetching uses the existing `Source` and `SOURCES` pattern: yfinance today, and the paid
provider (around 19 December) adds a class, not a new path.

| Role | Recommended | Why | Notes |
| --- | --- | --- | --- |
| FTSE 100 tracker | Vanguard FTSE 100 UCITS ETF, **accumulating** (LSE, GBP) | Accumulating, so its price is already total return; doesn't depend on Yahoo's dividend adjustment | Tickers are checked at import against the fund's own page; pence handled as the importer already does |
| S&P 500 tracker | iShares Core S&P 500 ETF (IVV, US, USD), adjusted close | Same currency and calendar as the US trades it's compared with | Adjusted close assumes gross dividends: it flatters the benchmark slightly (a UK holder pays 15% withholding), the safe way round |
| Cash (GBP) | SONIA, daily, from the Bank of England's database (series IUDSOIA) | The real overnight rate, daily; free | A second source class (not yfinance). The BoE's terms allow reuse with attribution, to be confirmed before merge. Alternative: a committed table of Bank Rate changes, from the BoE's published history |

Decision G covers these choices. **Terms:** yfinance is an unofficial wrapper for Yahoo's
personal-use data, already the platform's source; nothing new is agreed to. The paid
provider's licence (broker decision 16) should cover total-return series and a cash
rate, and its contract is the place to check that.

Fixtures: small hand-written CSVs under `tests/fixtures/benchmarks/` and synthetic bars
in tests. No network in tests.

## 5. Outcomes view (analyst calls)

Every analyst call row with a parsed verdict (`kind = 'call'`), and every outcome row,
grouped as: **buy**, **avoid** (both calls agreed), **disagreed**, and for held
positions **hold** and **sell**. Failed calls are counted, not measured.

**Base price:** the **open of the next trading day after the call's data date** in its
market. A call is made after the close, so the close itself could not have been traded.

**Horizons:** 1, 4, 13 and 26 weeks = 5, 20, 65 and 130 trading days in the market's
calendar, to that day's close, on traded prices like the ledger (L). A horizon not yet
reached is "pending", never a partial figure.

**Compared with:**

- **The universe**: the equal-weighted mean return over the same days of every share
  screened in that run in the same market. Today's members only, so survivorship bias
  is stated on the page.
- **The index**: the market's tracker over the same days.

**The baseline question (K):** the ledger's screener-only baseline, grouped by what
the AI said (agreed buy, agreed avoid, disagreed, failed, and all candidates together).
Each group shows after-cost return, R and hit rate, for "filled on day 1 only" and
"filled within 5 days" (B).

**Grouped by** verdict; confidence band (0.50–0.59, 0.60–0.69, 0.70–0.79, 0.80 and up);
and, for proposals, approved vs rejected vs expired. Your overrides are measured too.

**Calibration:** for agreed buys, per band, the mean confidence against the share of
calls that beat the index at 13 weeks, with the count. A band with fewer than 20
resolved calls says "too few to judge" instead of a rate. The audit notes all real
proposals so far sit in 0.55–0.62, so this will say "too few" for months, and that is
the honest answer.

A "buy" is good if it beats the index. An "avoid" is good if the share trails it, and
it is shown as the share's excess return with the sign explained in words.

## 6. Look-ahead

- The levels were set from bars on or before D (the proposer's as_of cut). The ledger
  reads only **traded** prices dated **after D** for fills (L), and the outcomes view starts at the open after
  D. A test checks that changing any bar on or before D changes nothing: the levels are
  taken from the proposal as stored.
- The engine takes an evaluation date E and reads only bars on or before E. **Prefix
  test:** the result at E equals the result of a full history truncated at E, for every
  E. So a shadow-mode decision made at E could not have used anything later.
- **Stability test (L):** once a trade is resolved on day X, appending future bars
  after X changes nothing.
- Nothing reads the wall clock. E is passed in: the data source's last date per market.
- The AI is never replayed into the past (audit, section 1, point 4). The ledger
  measures only calls that were really made, forward.

## 7. Where results are stored

**First (decision H): nowhere new.** The ledger and the outcomes view are computed from
two places: the store (read only) and the data directory. The cache is in memory,
keyed by the data directory's fingerprint, the store's latest row ids and the ledger
config's hash, so a page doesn't recompute per request. **No migration, no store
change: not guarded.** Being deterministic, the same inputs give the same figures
anywhere.

**Later, for autopilot's shadow mode: its own tables.** These are `ledger_runs` (as of,
config hash, engine version, data fingerprint) and `ledger_outcomes` (one row per
proposal per ledger run), append-only with the store's usual triggers. That needs
**migration 0014**, which touches the store, so **that PR is guarded**. It stops at
green CI for the independent check. It does not alter any existing table or trigger.

Why persist at all: Yahoo revises history. A recorded result with its data fingerprint
shows what the ledger said at the time. Decision H.

## 8. Engine shape

The engine lives in `src/finaethrex/ledger/`:

- `models.py`: frozen dataclasses (`Terms`, `Rules`, `Costs`, `TradeResult`,
  `BenchmarkPoint`, `CallReturns`);
- `sim.py`: `simulate(terms, bars, calendar, rules, costs, evaluate_to) -> TradeResult`,
  and `benchmark_return(series, start, end)` over a plain series of `BenchmarkPoint`;
- `forward.py`: `call_returns(base_day, bars, calendar, horizons)`;
- `config.py`: loads `config/ledger.toml` (unknown keys refused, hashed like the other
  configs).

It imports nothing from `risk`, `proposer`, `broker`, `api` or `store`; a boundary test
enforces that. The build layer (L3) applies `proposer.price_entry` for the baseline (K)
and passes plain terms in. Decimal throughout, no floats. A separate `ledger/build.py`
reads the store and the data source and calls the engine; the API calls only `build`.

## 9. Where it's shown

Every figure comes from the store or the data source, or is "—" with a reason.

- **Proposal page:** an "If it had been placed" card. It shows the outcome, the entry
  and exit with their dates, the fill day, return and R after estimated costs and before
costs, the tracker over the same
  days, and the pound figure with its rate. Display only: the approve and reject forms
  and their handlers are not touched.
- **Symbol page:** a list of this symbol's past proposals and calls, with outcomes.
- **Performance:**
  - the ledger table: approved, rejected, expired and undecided, with counts, the share
    that hit the target, mean R, profit factor, mean excess over the tracker, and the
    ambiguous and not-simulated counts;
  - the outcomes view;
  - the equity chart's "No benchmark" note is replaced by the trackers rebased to 100.

## 10. PR plan

Each PR is under about 600 lines of source; tests come on top.

| PR | Content | Guarded |
| --- | --- | --- |
| L1 | Pure engine (`ledger/models.py`, `sim.py`, `config.py`, `config/ledger.toml`) and its rule tests: every row of section 2, fill day, both cost figures, benchmark window, prefix and future-bars tests, boundary test | No |
| L2 | Benchmarks: `benchmarks.csv`, importer support, the `market_data/benchmarks/` reader, a SONIA source class (if decision G), fixtures | No |
| L3 | `ledger/build.py` (read-only store + data source, in-memory cache, baseline terms via `price_entry`), proposal-page card, symbol-page list | No (display only; the approve flow is not touched) |
| L4 | Performance: ledger table, cost-estimate line, trackers on the equity chart | No |
| L5 | Outcomes view: `ledger/forward.py`, the baseline by AI group, universe and index comparison, groups, calibration | No |
| L6 | Optional: migration 0014 with `ledger_runs` and `ledger_outcomes`, and a `ledger record` command | **Yes** (store) |
| — | Audit item 5: costs in the gate; the ledger then reads them | **Yes** (separate, not part of this plan) |

L1 and L2 are independent and can run in parallel. L3 needs L1. L4 needs L1 to L3. L5
needs L1 and L2. No PR deploys anything.

## 11. Decisions (approved 8 December 2026)

| | Decision | Approved |
| --- | --- | --- |
| A | When does a simulated order start: after the data date (all proposals alike), or after your approval (approved ones only)? | **After the data date, for all.** Approved, rejected and expired are then compared on equal terms. Approval timing is measured later, from real fills. |
| B | Entry window for the limit order | **5 trading days**, and the fill day is recorded, so results can be shown for "filled on day 1 only" (the broker's day orders) as well as "within 5 days". |
| C | Does a touch of the limit or target fill? | **No, trade-through only.** A stop triggers on a touch. |
| D | Time limit for an open trade | **63 trading days (about 13 weeks)**, a config value. |
| E | Dividends in the trade's return | **Leave them out for now**, and say so: it understates the trade. Add them with the paid provider's dividend events. |
| F | Costs before item 5 | **Both figures side by side, after estimated costs first, then before costs**, from a cited `[costs]` block. The block is deleted when the gate's costs land. |
| G | Benchmark choices | **Vanguard FTSE 100 Acc, IVV adjusted, and SONIA from the BoE** (as a second source class). Tickers and the BoE's terms are confirmed before L2 merges. Compare like with like on currency: a trade against its tracker in its own currency, and portfolio totals in pounds with the benchmark converted at the same rate series. The pages say the benchmarks include reinvested dividends and the trades don't yet. |
| H | Store ledger results now or later? | **Compute on demand first (L1–L5, unguarded); add the guarded L6 tables before autopilot's shadow mode.** |
| I | Same-bar stop-and-target | **Stop first, flagged ambiguous and counted on the page.** |
| J | Calibration threshold | **20 resolved calls per band** before a hit rate is shown. |
| K | Screener-only baseline | **Every screener candidate is simulated, whatever the AI said**, on a hypothetical entry from the proposer's pricing rule at its data date (section 1). |
| L | No look-ahead | **Only traded prices dated after the data date**, never adjusted prices (the adjusted close only detects splits), and a test appends future bars to show a resolved outcome doesn't change. |
