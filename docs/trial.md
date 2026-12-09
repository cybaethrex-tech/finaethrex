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
  CTAS.US) would have sized to zero. If over about 30% are skipped, the trial mostly
  measures cheaper shares; fractional shares would then be a separate, guarded change.
- **Fills from real daily prices.** These use the outcome ledger's rules
  (docs/design/outcome-ledger.md, section 2), with no look-ahead:
  - An entry fills only if a later session trades through its limit, within 5
    sessions. A session that opens at or below the stop cancels it instead.
  - Stops fill on a touch of the day's low, and targets only when the day trades
    through them. A gap past either fills at the open. When one day reaches both,
    the stop is taken, and the trade is marked as ambiguous.
  - A trade still open after 63 sessions closes at that day's close.
  - Costs are the ledger's estimates: stamp duty on London buys, half the spread on
    each leg, and the currency conversion charge on US trades.
- **The account the gate sees.** Each run's cash, positions at the last close,
  start-of-day equity, and the entries placed today and this week come from the
  simulation. So the 5-a-week and 10-position limits count the simulated trades.

### Schedule and budget

- **Four daily runs, then stop and ask.** One run each trading morning for the next 4
  trading days: price update (free), research run (screen, analyst, proposer and
  gate), then simulated fills. After those 4 runs the trial **stops and asks** the
  owner before any further paid run. The plan afterwards is weekly.
- **Budget, approved 9 Dec 2026.** At most **$3.00 per run**, enforced through the
  run's token budget, and **$12.00 in total** for the 4 runs. The two real runs so far
  cost $2.05 and $2.33 (Claude Opus 5.5, high effort, 40 candidates).
- **When the timer runs.** It runs at **06:30 London time, Tuesday to Saturday**, for
  the sessions of Monday to Friday. By then:
  - London's session (closes 16:30 London time) and New York's (closes 16:00 New
    York, 21:00 London) are both complete;
  - the free source has had hours to publish them.

  The run's `as_of` is the last trading day before today. A run that misses its slot
  runs when the machine next wakes.
- **Server.** After each run, a summary of percentages, counts, dates and symbols only
  is checked and copied to the demo server, where managers see it behind the login.
  The copy is refused if the file holds anything else, such as a price or an amount.

## 2. Pass criteria (proposed; the owner confirms before the first run)

**Too few trades to judge accuracy until 30 are closed.** Nothing below is judged
before then. With at most 5 new trades a week, 30 closed trades take about 8 to 12 weeks.

All returns are **after estimated costs**, and the trial's results are compared with
the benchmark over the same dates. Once 30 trades are closed, the trial **passes**
only if all of these hold:

| # | Criterion | Proposed threshold | Why |
|---|---|---|---|
| 1 | Simulated account return | At least the index tracker's return over the same dates. US trades are compared with the S&P 500 tracker in dollars, and the account in pounds with the benchmark converted, as the ledger does. | Otherwise an index fund does better with no effort |
| 2 | Simulated trades against the screener-only baseline | The average after-costs R of the trial's closed trades is at least the baseline's over the same runs | Otherwise the AI adds cost and no value |
| 3 | Expectancy | Average after-costs R per closed trade above 0, and the profit factor (gains over losses) at least 1.2 | The system must make money per trade after costs |
| 4 | Worst drawdown | The simulated account never falls more than 10% below its highest value | Losses must stay inside what the limits are meant to allow |
| 5 | Rules held | Zero risk-limit breaches. Zero orders, approvals or fills written to the real database. Every run within its $3 cap | A pass on broken rules is not a pass |

These stop the trial early, whatever the count:
- the account falls 15% below its highest value;
- any rule in row 5 is broken.

Either one stops the trial for a review, not for a fix-and-continue.

The win rate (closed trades with a gain) is shown but is **not** a criterion: with
targets set at 1.5 to 2 times the risk, a profitable system can win less than half the
time.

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
