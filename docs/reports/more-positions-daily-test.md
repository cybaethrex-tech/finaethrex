# More positions, and daily decisions, on past prices: the result

**Answer: both fail.** Aiming to hold 8 to 10 shares (D) and deciding every day (E) each returned
far less than the index held with no trading, in both halves, and each fell further (D only just, since 2016: −30.9% against
−30.7%). The design and pass mark were committed first (`docs/design/more-positions-daily-test.md`,
commits `936ca10` and, with a correction made before any run, `37524ff`, 18 Dec 2026). The
test ran once, with no change afterwards.

One account in pounds across both markets, after costs, under the platform's limits
except as noted under "Limits".

| 2005–2015 | A year | Worst fall | £100 became | Trades a year | Trading cost a year |
|---|---|---|---|---|---|
| **Index mix, held with no trading** | **+7.1%** | **−42%** | **£213** | 0 | 0 |
| **D. More positions** (8.2 held on average) | +0.4% | −45% | £104 | 127 | 6.5% |
| *Compared with: few positions (3.3 held)* | +1.0% | −24% | £112 | 52 | 3.4% |
| **E. Daily decisions** (8.0 held) | −16.5% | −87% | £14 | 481 | 24.9% |
| Every share on the list | +10.4% | −45% | £297 | – | – |

| 2016–2026 | A year | Worst fall | £100 became | Trades a year | Trading cost a year |
|---|---|---|---|---|---|
| **Index mix, held with no trading** | **+11.5%** | **−31%** | **£330** | 0 | 0 |
| **D. More positions** (8.1 held) | +0.6% | −31% | £107 | 129 | 6.6% |
| *Compared with: few positions (3.3 held)* | −1.5% | −23% | £85 | 54 | 3.5% |
| **E. Daily decisions** (8.0 held) | −18.6% | −90% | £11 | 486 | 25.2% |
| Every share on the list | +13.2% | −33% | £389 | – | – |

The index mix is 70% London and 30% New York, in pounds. Alone, London returned +5.9% then
+9.2%, and New York +9.5% then +15.6%. A trade is a buy and its sale. Trading cost is a
percentage of the account.

## In plain words

- **More positions did not help.** D did slightly worse than few positions in the first half
  and slightly better in the second. It paid twice the costs and fell much further, but it
  also had about twice the money in shares (about 65% of the account on average, against
  34%). So the deeper falls may come from being more invested, not from the number of shares.
- **The target was often missed.** D held at least 8 shares on 73% of days, then 70%; E on
  69%, then 67%.
- **Daily decisions were ruinous.** About 480 trades a year, each paying stamp duty or
  currency conversion and the spread, cost a quarter of the account every year. No ordinary
  share-picking result can pay for that.
- **Cost is not the whole story.** Adding D's costs back gives only about 7% a year in both
  halves: level with the index in the first, well behind it in the second.
- **Bad luck is an unlikely explanation.** The 95% range of every yearly lead is below zero:
  D −10.8% to −2.3%, then −17.6% to −4.0%; E −27.9% to −19.4%, then −35.8% to −24.0%.

**Without each market's 10 biggest winners** both still fail: D +0.5% then −1.3% a year, few
positions +1.7% then −1.8%, E −17.0% then −18.6%, against the same index.

## How far this can be trusted

**D and E are the fifth and sixth variants tested on the same history**, after the original
scoring and A, B and C. Each try is another chance to pass by luck: six worthless designs,
each with a 1 in 20 chance, would give about a 1 in 4 chance of at least one pass. So a pass
here would have been weak evidence. These are failures, which that does not weaken. The list
also holds only companies that still exist, which flatters both, and they failed anyway.

**No further variants will be tested on this data** (owner, 18 Dec 2026).

**Limits.** The AI is not in this test: it cannot be tested on the past, and today it turns
down most candidates. Cash earned nothing, and averaged about 35%
of the account for D and E and 66% for few positions.
Old company accounts are not available, so the quality part of the score is neutral. The
spreads are the platform's placeholders. E could not keep the limit of 5 new trades a week,
so that limit was lifted for E only. **One gate rule was not modelled, found in review after
the run:** the 3% daily loss limit also counts the possible loss on all orders placed that
day. It would have blocked about 2% of D's orders and 4% to 5% of E's, far too few to
explain the gaps. Two London prices in Yahoo's history are wrong or incomplete: a false jump
in BGEO, before it could be bought, puts it among London's 10 biggest winners by mistake,
and a 2006 Severn Trent payout looks to be missing. The test was not run again.

**Checks.** All 1,328 simulated trades (100 of them few positions') opened and closed since
January 2025 matched the platform's own ledger in entry, exit and date. A separate review
rebuilt the cash, costs, dividends and currency from the trades, and they agreed. Changing later prices changed no earlier value. To repeat:
`scripts/research/more_positions_daily_test.py` (Yahoo may revise its history slightly).
