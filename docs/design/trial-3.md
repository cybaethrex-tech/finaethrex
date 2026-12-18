# Trial 3: more positions, beside the current trial (a plan, not started)

> **Decided by the owner, 18 Dec 2026: Trial 3 does not start.** Both designs failed on past
> prices, so there is nothing new to prove on paper yet. This plan is kept for reference
> only: nothing is installed and no budget is set.

Prepared 18 Dec 2026 at the owner's request. **Nothing here is built, started or paid for.**
Simulated money only. It needs the owner's decisions at the end first.

## What the past prices say first

Holding 8 to 10 shares by the platform's scoring and exit rules **failed** on past prices
(`docs/reports/more-positions-daily-test.md`): about +0.5% a year, against 7% to 11% for the
index. It fell further than holding 3 or 4, at least partly because more of the account was
invested. It held 8 or more on only about 7 days in 10. That test could not include the AI. So Trial 3
would ask one question: does the AI's choice rescue a design that fails without it?

## What has to change to hold 8 to 10

From the current trial's three paid runs (3 to 5, December 2026), counting each share the AI
called a buy:

| Run | Buys at 0.60 or more | Buys at 0.55 or more | Of those, London |
|---|---|---|---|
| 3 | 4 | 16 | 4 |
| 4 | 2 | 12 | 4 |
| 5 | 4 | 14 | 2 |

| Rule | Today | Needed | Why, and what it costs us |
|---|---|---|---|
| Confidence minimum | 0.60 | **0.55** | The main blocker. But 0.55 is the AI's usual score for a weak buy, so this accepts most of what it likes. It largely removes the AI's own filter |
| Size of a position | up to 10% | **up to 8%** | Ten at 10% cannot fit beside the 20% cash limit. This is tighter, not looser |
| New York (foreign) limit | 30% | **30% holds only 3**; 50% would hold 6 | At 0.55 only five different London shares came up in three runs. With 3 from New York, expect about **5 to 7** held, not 8 to 10 |
| New trades a week | 5 | keep | It takes two weeks or more to fill 8 to 10 |

**So "8 to 10 held" and "the same risk limits" cannot both be had.** Either keep the 30%
limit and accept about 5 to 7, or raise it to 50% for Trial 3 alone and expect about 8. That
doubles as a bet on the dollar: 50% of the account would move with it. These are estimates
from three runs, not promises.

## What it costs, over 4 weeks

The last three paid runs cost $2.26, $2.27 and $2.31. The cap stays $3.00 a run.

| | Runs | Expected | Most it could be |
|---|---|---|---|
| **Weekly** | 4 | **about $9** | $12 |
| **Daily** (Tuesday to Saturday) | 20 | **about $46** | $60 |

This is on top of the current trial's approved budget, and needs its own approval. Market
data stays free.

**Daily runs would mostly be wasted.** The limit of 5 new trades a week is used up by one or
two runs; the other three would mainly repeat the same views on the same shares. Deciding
daily without that limit lost a quarter of the account a year to trading costs on past prices.

## What four weeks can show

That it runs, fills and keeps its limits. **Not whether it makes money:** that needs at least
30 closed trades and 12 weeks, as for the current trial. Twelve weekly runs would cost about
$28, at most $36.

## How it stays apart from the current trial

Each trial has its own folder, database, config, risk limits, start date, budget, dates and
summary file, and its own page on the portal. Today the code reads one `config/trial.toml`
and one risk file, so these must become per trial. The current trial's files would not be
edited, and a test would show that its rules, figures and budget are unchanged.

- **Separate runs:** Trial 3's would start an hour after the current trial's, so neither can
  delay or stop the other.
- **Guarded parts:** the separate risk limits, the confidence minimum, the portal pages and
  the timers on the server. All wait for the independent check.

## Decisions for the owner

1. Go ahead at all, given the past-price result?
2. The New York limit: 30% (about 5 to 7 held) or 50% for Trial 3 only (about 8)?
3. Weekly (about $9, at most $12) or daily (about $46, at most $60)?

**Recommendation:** not daily. Wait for the current trial's result in the week of 12 January
before starting. If the owner wants it sooner: weekly, 0.55, 8% positions, and 30%, so the
risk limits really are the same.
