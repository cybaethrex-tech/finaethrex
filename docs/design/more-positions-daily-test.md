# More positions, and daily decisions, on past prices: design and pass mark

Written and committed on 18 Dec 2026, **before any of it was run**. The result goes in
`docs/reports/more-positions-daily-test.md`. Research only: no change to the running
trial, no broker, no real money, no paid AI run.

## These are the fifth and sixth variants on the same history

The original scoring was the first design tested on these prices, and A, B and C
(`docs/reports/trend-momentum-test.md`) were the second to fourth. **D and E are the fifth
and sixth.** Each extra try is another chance to pass by luck. If a worthless design had a
1 in 20 chance of passing, six separate ones would have about a 1 in 4 chance
(1 − 0.95⁶ = 26%) that at least one did. The true figure is unknown, since the designs
resemble each other. So a pass here would be weak evidence: a reason for a new paper
trial, not a finding. A failure is not weakened by this.

**After this test, no further variants are run on this data** (owner, 18 Dec 2026).

Also already known before this design: on these prices the original scoring chose shares no
better than the average listed share, and its stop and target rule did worse than simply
holding the same shares. Nothing here has been compared with the index, or run as an
account with the platform's limits, before.

## Pass mark (owner, 18 Dec 2026; the same as before)

After costs, a variant must do **all four**: return more a year than the index held with no
trading, in the first half and in the second half; and have a worst fall no deeper than the
index's, in the first half and in the second half. The worst fall is the largest drop from
a high, on daily closes, within the half.

The answer for each variant, by rule and not by judgement:

- **Passes:** meets the mark on the full list, and without each market's 10 biggest
  winners, and returns more than owning every share on the list in both halves.
- **Cannot tell with this data:** meets the mark on the full list, but not the rest.
- **Fails:** does not meet the mark on the full list.

## The two variants

Both run **one account in pounds across both markets**, as the trial does.

**D. More positions.** Today's rules, filled to 10 places: 7 London, 3 New York, 8% of the
account each. Ten at today's 10% would break the 20% cash limit, and more than 3 in New
York would break or press the 30% foreign limit. Decided once a week, on the week's first
session, with every empty place offered to the best-scored shares not already held.

*Compared with* **few positions**: the same rules with 4 places (3 London, 1 New York) at
today's 10% each. This is a comparison, not a variant: it has no pass mark, and is reported
whatever it shows.

**E. Daily decisions.** As D (10 places, 7 and 3, 8% each), with two changes:

- Decided at every session's close. Each order lives for the next session only.
- **Exit rule:** the same stop and target, or the close of the **fifth session after the
  entry session**, whichever comes first. There is no other exit. A share that has been
  sold may be bought again at the next decision if it still ranks high enough, and pays
  the full costs again.

E cannot keep the limit of 5 new trades a week, so that one limit is lifted **for E only**.
All its other limits stay.

## Rules common to both

- **Score:** the screener's own weights and percentiles within each market: momentum 0.35,
  trend 0.25, low volatility 0.20. Quality (0.20) is the same for every share, as there are
  no old company accounts to score.
- **The AI is not in this test.** It cannot be tested on the past, because it may know what
  happened. Today it turns down most candidates; here the best-scored are simply bought. So
  this tests the rules around the AI, not the AI.
- **Entry:** a limit order 0.5% above the last close, filled when a later session trades
  below it, at the lower of the open and the limit. It lives 5 sessions (E: 1). A session
  opening at or below the stop cancels it.
- **Exit:** stop 2 ATR (14 sessions) below the limit, on a touch; target twice that distance
  above, when traded through; a gap past either fills at the open. If one day reaches both,
  the stop is taken. On the entry day the target counts only if the order filled at the
  open. Otherwise out at the close of the 63rd session after the entry session (E: the
  fifth).
- **Limits, as the risk gate has them:** at most 1% of the account lost at the stop; 20%
  cash left after an entry, counting orders still waiting; at most 30% in New York,
  counting orders still waiting; 10 places; 5 new trades a week (not E); no new order after
  a day that lost 3%. An order is made smaller to fit these limits, as the sizing does, and
  dropped if under 1% of the account. Places are offered by rank within the market, the two
  markets in turn, London first. Parts of shares are allowed, so size does not decide the result.
- **Costs on every trade:** London 0.60% to buy (0.5% stamp duty, half the 0.20% spread) and
  0.10% to sell; New York 0.275% each way (0.25% currency conversion, half the 0.05%
  spread). The spreads are the platform's placeholders.
- **Currency:** New York holdings are valued in pounds at each day's Yahoo GBPUSD rate.
- **Dividends** are added at the exit. **Cash earns nothing. Taxes** are left out.
- **Shares, dates, minimum price and traded value:** as in the trend and momentum test.
- **Halves:** January 2005 to December 2015; January 2016 to 17 December 2026. Each starts
  from cash.
- **Bad bars:** some older London bars hold impossible figures (an open outside the day's
  range in 0.7% of bars to 2008, under 0.1% after). Where the open or close lies outside
  the day's range, or the low is under 60% of both or the high over 167% of both, only that
  day's close is used.

## The plain alternative, in every table

**The index mix held with no trading:** 70% London, 30% New York, in pounds, bought once at
the start of each half, after one buying cost, and never touched again. The funds and the
estimate before 2010 are those of the trend and momentum test. The mix is fully invested
while the variants keep at least a fifth in cash; the owner's mark makes no allowance for
that, and neither does this test. Each index alone, in pounds, is shown as information.

**Owning the whole list:** every eligible share, equal weight within each market, 70/30,
reset monthly, with costs. This shows how much comes from a list of companies that still
exist today.

## What is reported, for D, few positions and E

Yearly return after costs, worst fall, trades a year (a buy and its sale count as one),
trading costs a year as a percentage of the account, shares held on average, and the share
of days with at least 8 held. Also the yearly lead over the index mix with a 95% range, as
information.

## Changed after the first commit, still before any run

Made while writing the script, when no result existed: the entry-day target rule now matches
the platform's own ledger, which the first version misdescribed; and how orders are shrunk to
fit the limits, and the order in which places are offered, are now stated.
