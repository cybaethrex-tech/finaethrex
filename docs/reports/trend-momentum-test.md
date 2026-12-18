# Trend and momentum on past prices: the result

**Answer: fails.** None of the three variants met the pass mark in either market. The design
and pass mark were committed first (`docs/design/trend-momentum-test.md`, commit `a69efaf`,
18 Dec 2026, 17:35 UTC); the test then ran once, with no change to them.

A variant had to beat holding the index, after costs, in both halves, and never fall
further than the index did. Each cell: return a year, then worst fall.

| London | 2005–15 | 2016–26 | Mark |
|---|---|---|---|
| **Index, held with no trading** | **+5.9%, −45%** | **+9.2%, −35%** | |
| Every share on the list | +8.1%, −52% | +9.0%, −37% | |
| A. Trend and momentum | +13.2%, −52% | +13.1%, −43% | Not met: fell further, both halves |
| B. A + market switch | +14.2%, −22% | +8.5%, −27% | Not met: behind the index since 2016 |
| C. B without the most volatile | +9.0%, −20% | +5.3%, −17% | Not met: behind the index since 2016 |

| New York | 2005–15 | 2016–26 | Mark |
|---|---|---|---|
| **Index, held with no trading** | **+7.1%, −55%** | **+14.1%, −34%** | |
| Every share on the list | +13.0%, −51% | +21.6%, −33% | |
| A. Trend and momentum | +13.4%, −52% | +43.0%, −53% | Not met: fell further since 2016 |
| B. A + market switch | +18.0%, −29% | +26.2%, −53% | Not met: fell further since 2016 |
| C. B without the most volatile | +10.5%, −19% | +9.7%, −30% | Not met: behind the index since 2016 |

**In plain words.** Choosing strong shares earned more, but with falls of about half the
money. Moving to cash in falling markets made the falls smaller in three of the four cases,
but gave up the lead in London since 2016. Leaving out the most volatile shares made it
safer, and then it trailed the index in both markets since 2016. No version was both.

## How much comes from the list

**In New York, a lot. The +43% is not a return anyone should expect.** The list holds only companies that are large
today. Simply owning all of it, with no choosing, beat the New York index by 6.0% a year in
the first half and 7.4% in the second. That alone is over half of B's lead (10.9% and
12.1%) and about a quarter of A's since 2016 (28.9%). In London it was 2.2%, then nothing.

**Without each market's 10 biggest winners** (index left whole):

| | London 2005–15 | London 2016–26 | New York 2005–15 | New York 2016–26 |
|---|---|---|---|---|
| **Index, held** | **+5.9%, −45%** | **+9.2%, −35%** | **+7.1%, −55%** | **+14.1%, −34%** |
| Every share left | +7.2%, −53% | +7.8%, −38% | +12.3%, −51% | +20.9%, −33% |
| A | +12.3%, −51% | +9.7%, −43% | +8.9%, −56% | +36.5%, −54% |
| B | +12.8%, −24% | +7.2%, −22% | +12.8%, −30% | +21.9%, −53% |
| C | +8.9%, −18% | +4.9%, −19% | +9.9%, −19% | +7.3%, −36% |

A's London lead since 2016 shrinks from 4.0% a year to 0.6%. These companies still exist
today, so this does not put the failed ones back. The list flatters every variant and they
still failed, which makes the failure more certain.

**Luck.** Of the 12 leads over the index on the full list, only two have a 95% range wholly above zero
(B in London to 2015, A in New York since 2016). The idea was also picked after an earlier
look at the same prices.

**Limits.** Cash earned nothing, which counts against B and C. London's index before
September 2010 uses an estimated 3.6% dividend. Spreads are the platform's placeholders.
London lines not priced in pounds are left out, as the screener does.

## What data with the failed companies would cost

Read on the providers' own pages, 18 Dec 2026.

| Provider | Covers | Price | Catch |
|---|---|---|---|
| **EODHD**, Internal use | Delisted companies; daily prices only for those that left before 2018 | **£499 a month, or £4,990 a year** (company licence) | Delisted **London** shares are not confirmed on its pages; nor is past FTSE 100 membership. S&P 500 membership only since 2022 (£29.99 a month extra). No display outside the company |
| EODHD, personal | The pages do not say which plans hold delisted companies | £19.99 to £99.99 a month | Our earlier comparison found personal plans can't be used by a company |
| **Sharadar** | US only; "active and delisted" back to "the 90s" | $39 a month or $299 a year for full history | Personal use; a company must ask for a price |
| **Norgate**, Platinum | US delisted shares and past index members, from 1990 | Not shown as text on the page | No London. Licensed to individuals only, "no alternative business/commercial licensing" |

**No provider here is confirmed to cover failed London companies for a business.** Before
paying, ask EODHD in writing for delisted London shares and past FTSE 100 members back to
2005. Since all three variants failed on flattering data, better data is not worth buying
to rescue them. It is worth buying only to test a new design.

To repeat: `scripts/research/trend_momentum_test.py` (Yahoo may revise its history, so
figures can move slightly).
