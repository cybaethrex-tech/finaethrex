# Trend and momentum on past prices: design and pass mark

Written and committed on 18 Dec 2026, **before any of it was run**. The result goes in
`docs/reports/trend-momentum-test.md`. Research only: no change to the running trial, no
broker, no real money, no paid AI run.

## Pass mark (owner, 18 Dec 2026)

After costs, a variant must do **all four** in a market:

1. return more a year than buying and holding that market's index, in the first half;
2. the same in the second half;
3. have a worst fall no deeper than the index's, in the first half;
4. the same in the second half.

Making a profit is not enough. The worst fall is the largest drop from a high, on daily
closes, within the half.

**The answer** is one of three, worked out by this rule and not by judgement:

- **Passes:** one variant meets the mark in *both* markets, and still meets it in both
  without each market's 10 biggest winners, and returns more than simply owning every
  share on the list, in both halves of both markets.
- **Cannot tell with this data:** no variant passes, but at least one meets the mark in at
  least one market on the full list.
- **Fails:** no variant meets the mark in any market on the full list. The list flatters
  the result (below), so a failure on it is a real failure.

## The three variants

All three are reported. Nothing is changed after seeing a result, and no fourth is added.

- **A. Trend and momentum.** Rank by the average of two of the screener's own percentiles:
  momentum (the return from 12 months ago to 1 month ago) and trend (price against its
  200-session average, and the 50- against the 200-session average). Hold 10 shares at
  equal weight. Sell a share only when it leaves the top 20.
- **B. A, with a market switch.** The same, but hold only cash while the market's index is
  below its own 200-session average at the monthly decision.
- **C. B, without the most volatile shares.** The same as B, after removing the quarter of
  eligible shares with the highest 60-session volatility. Low volatility limits risk here;
  it earns no score.

There is no stop and no profit target: shares are sold by the monthly ranking, or by the
switch. 10, 20, 200 sessions, 12 months less 1, and a quarter are round or existing
settings, not values that were searched for.

## Rules common to all three

- **Markets:** London and New York are tested separately, each fully invested on its own.
- **Shares:** today's lists (`config/universes/`), adjusted daily closes from Yahoo,
  January 2004 to 17 December 2026. Polar Capital (PCT) is left out: its history holds
  three impossible tenfold jumps. A share is eligible with at least 247 closes in the last
  252 sessions and the screener's own minimum price and traded value.
- **Timing:** decide at the close of each month's last session; trade at the **next**
  session's close. Weights go back to equal at each month's trade.
- **Halves:** January 2005 to December 2015, and January 2016 to 17 December 2026. Each
  starts afresh from cash.
- **Costs per leg, as the platform estimates them:** London 0.60% to buy (stamp duty and
  half the placeholder spread) and 0.10% to sell; New York 0.275% each way (currency
  conversion and half the spread). Paid on every amount traded, the monthly reset included.
- **Cash earns nothing.** This counts against B and C.
- **Taxes** are left out for both the variants and the index.
- A share with no price on a day is carried at its last one.

## The plain alternative, in every table

The index, bought once at the start of the half and held, after one buying cost (London
0.10%: funds pay no stamp duty; New York 0.275%).

- **New York:** the iShares S&P 500 fund (IVV), adjusted for dividends.
- **London:** the iShares FTSE 100 fund that reinvests dividends (CUKX) from 16 September
  2010. Before that, the FTSE 100 plus 3.6% a year for dividends: an estimate, from what
  three funds that include dividends imply (3.59% to 3.74%). Yahoo's history for the larger
  ISF fund leaves most dividends out, which would have set too low a bar.

The market switch reads the price indices (FTSE 100, S&P 500).

## How much could come from the list

Today's lists hold only companies that exist and are large **now**. Two checks, for every
variant:

1. **Owning the whole list.** Every eligible share at equal weight, reset monthly, with the
   same costs. Its lead over the index is mostly the list's hindsight, and the smaller-company
   tilt of equal weights. Only the rest of a variant's lead comes from choosing shares.
2. **Without the biggest winners.** The test is repeated without the 10 shares in each
   market with the largest total return over the whole period. The index is left whole, so
   this errs towards being strict.

Neither puts the failed companies back. That needs a price history that includes them.

## What was already known

This is not a first look at the data. On 18 Dec 2026, before this design, the same prices
showed that picking by trend and by momentum beat the average listed share, before costs,
in both halves, and that low volatility lagged. The idea was chosen because of that. Not
seen before: any comparison with the index, any variant with the switch, the combined
score, costs at this turnover, or worst falls. So even a pass would need confirming on
paper, on days nobody has seen.

A range for each variant's yearly lead over the index (95%, from resampling 12-month
blocks) is reported as information. It is not part of the pass mark.
