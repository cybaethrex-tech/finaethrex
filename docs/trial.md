# The £1,000 paper trial

Agreed **before any result exists**. The pass criteria in section 2 are proposals until
the owner confirms them; once confirmed, they are changed only with a dated note saying
why, and never after looking at results to make them easier to meet.

## 1. What the trial is

A fully automatic paper account of **£1,000**, simulated on the owner's machine (owner,
9 Dec 2026). It answers one question: run as built, unattended, would the system's own
choices have made money against the index and against the screener's picks alone?

- **Simulated only.** No broker and no order. The trial has its own database, copied
  from the real one and marked as a trial database. The real database, the real
  account and the rule that every real order needs the owner's approval are untouched.
  Inside the simulation, every proposal that passes the risk gate is **treated as
  placed without human approval**; the page counts these.
- **The same rules.** The research run, the analyst, the proposer, sizing and the risk
  gate are the real ones, with the limits in `config/risk_limits.toml` unchanged
  (10% position cap, 1% loss per trade, 10 positions, 5 new trades a week, 20% cash
  buffer, 3% daily loss, reward/risk at least 1.5, 30% foreign exposure). Nothing is
  loosened to make trades fit.
- **Whole shares, at least one.** An entry that sizes to zero shares is skipped with
  its reason (`size_zero`). The page shows how many and what share of the passing
  proposals were skipped like this. At £1,000 the 10% cap is £100 a position, so a
  share above £100 is never bought: on 9 Dec, 2 of the 7 real proposals (MAR.US,
  CTAS.US) would have sized to zero. A share under £100 can also size to zero when its
  stop is far away (more than £10 of loss on one share), and a US share's position stays
  a little under £100 because of the rate margin and conversion cost. With the 20% cash
  buffer, about 8 positions fit at once, not 10. If over about 30% are skipped, the
  trial mostly measures cheaper shares. Fractional shares would then be a separate,
  guarded change.
- **Fills from real daily prices.** These use the outcome ledger's rules
  (docs/design/outcome-ledger.md, section 2), with no look-ahead:
  - An entry fills only if a later session trades through its limit, within 5
    sessions. A session that opens at or below the stop cancels it instead.
  - Stops fill on a touch of the day's low, and targets only when the day trades
    through them. A gap past either fills at the open. When one day reaches both,
    the stop is taken, and the trade is marked as ambiguous.
  - A trade still open after 63 sessions closes at that day's close.
  - Costs are the ledger's estimates (`config/ledger.toml`):
    - 0.5% stamp duty on every London buy;
    - 0.25% currency conversion on each leg of a US trade;
    - half the spread on each leg, but **no spread is set yet**. A spread may be set
      only from a cited source or a placeholder the owner confirms. Until then every
      after-costs figure leaves the spread out and is too generous. Section 2 proposes
      placeholders to confirm before the first run.
- **The account the gate sees.** Each run's cash, positions at the last close,
  start-of-day equity, and the entries placed today and this week come from the
  simulation. So the 5-a-week and 10-position limits count the simulated trades.

### Schedule and budget

- **Four daily runs, then stop and ask.** One run for each of the next 4 trading days,
  on the morning after it: price update (free), research run (screen, analyst,
  proposer and gate), then simulated fills. After those 4 runs the trial **stops and asks** the
  owner before any further paid run. The plan afterwards is weekly.
- **Budget, approved 9 Dec 2026.** At most **$3.00 per run** and **$12.00 in total**
  for the 4 runs. The two real runs so far cost $2.05 and $2.33 (Claude Opus 5.5, high
  effort, 40 candidates).
  - **How $3 is held.** The analyst's token budget counts every token the same, so it
    cannot hold a dollar amount. Instead, before each analyst call, the trial runner
    (T2) adds the run's estimated cost so far to the call's worst case: the request at
    the highest input price, plus `max_tokens` at the output price. If that comes to
    more than $3.00, the call is not made: the remaining candidates are left out,
    each with that reason.
  - **The total.** Before a run starts, it is refused if the trial's runs so far plus
    $3.00 would pass $12.00.
  - **The measure.** Both use `analyst_runs.estimated_cost`, at the list prices in
    `config/analyst.toml`.
- **When the timer runs.** It runs at **06:30 London time, Tuesday to Saturday**, for
  the sessions of Monday to Friday. By then:
  - London's session has closed (16:30 London time);
  - New York's has too (16:00 New York, which is 21:00 London, or 20:00 for about four
    weeks a year when the clocks change on different dates);
  - the free source has normally published both.

  The free source is unofficial and promises no schedule. So the run checks the prices
  for its `as_of` first (`check_as_of_prices`), and refuses before the paid step when
  too few are there.

  The run's `as_of` is London's last trading day before today. The US date is the last
  New York session on or before it, so a New York session on a UK bank holiday is never
  a data date.

  A run that misses its slot runs once when the machine next wakes. Several missed runs
  become one.
- **Server.** After each run, a summary of percentages, counts, dates and symbols only
  is checked and copied to the demo server, where managers see it behind the login.
  The copy is refused if the file holds anything else, such as a price or an amount.

## 2. Pass criteria (proposed; the owner confirms before the first run)

**Too few trades to judge accuracy until 30 are closed.** Nothing below is judged
before then. At most 5 new trades a week, with skips, unfilled orders and trades
running up to 13 weeks, means 30 closed trades take **12 weeks or more**.

**Fixed in advance:**
- **The start date** is the first run's `as_of`.
- **The evaluation date** is the `as_of` of the first run after the 30th trade closes.
- **The measures** are computed by the trial code (T3/T4) from the trial's own daily
  account series. The ledger does not compute account return, profit factor or
  drawdown.
  - The daily account value is cash plus each open position at that day's close,
    converted to pounds at the rate stored for that day.
  - Every figure is **after estimated costs** (section 1, with the spreads below).
- **Open trades count.** A trade still open on the evaluation date counts at its
  mark: that day's close, after the costs of selling. So holding losers open cannot
  improve a result.

| # | Criterion | Proposed threshold | Why |
|---|---|---|---|
| 1 | Simulated account return, in pounds, start to evaluation date | At least the **benchmark's** return over the same dates. The benchmark is a fixed blend, 70% VUKG and 30% IVV.US. IVV.US is converted to pounds at the stored daily rates. The blend is rebalanced daily, with dividends reinvested as the trackers' series include them. | Otherwise an index fund does better with no effort |
| 2 | Simulated trades against the screener-only baseline | Over the same runs and the same evaluation date, using only pairs where both halves were simulated: the trial's average after-costs **R** per trade (closed, or open at its mark) is at least the baseline's | Otherwise the AI adds cost and no value |
| 3 | Expectancy | Average after-costs R per trade above 0, and the **profit factor in R** (sum of gains over sum of losses) at least 1.2 | The system must make money per trade after costs |
| 4 | Worst drawdown | Measured on **daily closes**, the simulated account never falls more than 10% below its highest value | Losses must stay inside what the limits are meant to allow |
| 5 | Rules held | **Zero breaches.** A breach is: an entry treated as placed without a PASS verdict; or a re-run of the unchanged gate, on the simulated account as it stood at that run, that does not pass an entry the trial placed. Also zero orders, approvals or fills written to the real database, and every run within its $3 cap | A pass on broken rules is not a pass |

**Stopping early.** The trial stops early, whatever the count, if the account falls
15% below its highest value (on daily closes) or any rule in row 5 is broken. Either
stops it for a review, not for a fix-and-continue.

**The win rate** (closed trades with a gain) is shown but is **not** a criterion. With
targets at 1.5 to 2 times the risk, a profitable system can win less than half the time.

**Spreads to confirm (placeholders, until a cited source).** Each is the full width, in
percent of the price, and half is charged on each leg:
- London (LSE): 0.10%. Large FTSE 350 shares usually quote tighter; this is a cautious
  round figure.
- New York (US): 0.05%. Large S&P 500 shares usually quote within a few cents.

The owner confirms or changes these. They go into `config/ledger.toml` with the note
"placeholder confirmed by the owner, 9 Dec 2026", so they apply to the ledger's own
figures too.

## 3. What the Trial page shows

Every figure's heading says **"simulated"**. The page carries, word for word:
"Simulated with paper money. Too few trades to judge accuracy until 30 are closed."

- **The account:** starting cash, cash now, total value.
- **Open positions:** each with its entry, stop, target and unrealised result.
- **Closed trades:** each with its result, after and before estimated costs.
- **Proposals:** how many were **treated as placed without human approval**, and how
  many were skipped as too small for £1,000 (count and rate).
- **Benchmarks:** the index tracker's and the screener-only baseline's results over the
  same dates.

**On the server**, the same headings with **percentages, counts, dates and symbols
only**: no price and no amount. The local page has the full figures.

## 4. Safety rules (each has a test)

- The trial code refuses to run against a database that was not created as a trial
  database.
- It never writes an order, an approval or a fill into the real database. It writes
  only to the trial database and its own results.
- It has no path to a broker: it imports nothing from `finaethrex.broker`.
- The simulator decides what the gate believes about the account, so it (PR T3) is
  checked like guarded code: it stops at green CI for the owner's independent check
  before the first run.
- The API key is read from a file only the owner can read (mode 600). It is never put
  on a command line, in the timer's unit text, in a log or in the repository.

## 5. PRs

| PR | Contents | Check |
|---|---|---|
| T1 | This document | merge rule |
| T2 | Making the trial database, the runner (order of steps, cost cap, key file), the timer files | merge rule |
| T3 | The simulator: fills, costs, the account state the gate sees | **independent check** before the first run |
| — | First run, after T1 to T3 and the owner's confirmation of section 2 | |
| T4 | Trial page (local dashboard) | merge rule |
| T5 | The percentages-only summary, its check and copy, and the server's Trial page | merge rule |
