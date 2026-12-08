# Paid market data provider: comparison

Read on 2026-12-08, for the owner's choice of a paid provider to replace Yahoo (yfinance).
Research only: no sign-ups, no API calls, no money spent. Figures come from each provider's
own pages unless marked otherwise. Some sites block automated reading (Financial Modeling
Prep returned 403; the Finnhub and Interactive Brokers pricing pages did not load), so those
cells say "n/c" (not confirmed). Re-check every figure before signing anything.

## Requirements

The owner's, verbatim: "current quotes whose terms allow use for trading decisions, sector
and country of headquarters, global coverage including the markets above, corporate actions,
and crypto if it offers it." The markets are London and the US now, Germany next, then likely
France, the Netherlands, Japan and Hong Kong.

Two more that the platform needs:

- **Display rights.** The demo site shows prices, charts and company data to logged-in
  viewers. Many plans are personal-use only, forbid business use or forbid showing data to
  anyone outside the company.
- **History and publication dates.** At least 10 years of daily bars, and fundamentals with
  their filing or publication date, which the publication lag (look-ahead protection) needs.

## Comparison

✓ = confirmed on the provider's own page, ✗ = confirmed absent there, partial = part of
the requirement, n/c = not confirmed. A mark followed by † comes only from a search snippet or
a third-party copy, not the provider's own page: treat it as unconfirmed. EODHD's prices are
in pounds on its own page as read from the UK (re-read 2026-12-08; confirm the billing
currency in the quote); Interactive Brokers' figure is in pounds from a snippet; the others
are in dollars as published.

| Provider | Cheapest business price / month | Quotes (LSE / US / Xetra) | For trading decisions | LSE | US | Xetra | Euronext | Tokyo | Hong Kong | Sector + country | Corporate actions | Fundamentals with filing date | 10+ years of bars | Crypto in GBP | Display to viewers | Free trial |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| **EODHD** | £499 internal-only (no display outside the company); £2,499 Enterprise (5 seats, display terms not stated); Custom from £499 | 15–20 min delayed; real-time streaming only on Custom | ✗ (terms: "not appropriate for trading purposes") | ✓ | ✓ | ✓ | ✓ | n/c | partial | ✓ (country is where registered) | ✓ splits and dividends; delisted from 2018; symbol changes US only | ✓ `filing_date`, from 2000 outside the US | ✓ 30+ years | n/c | ✗ on internal tier; n/c on others | Free tier |
| **Twelve Data** | $149 (Venture, "External display") | Real-time US; Europe via a Cboe Europe licence (Cboe fees); Xetra end-of-day only† | n/c | partial (via Cboe UK) | ✓ | partial† (end-of-day) | partial (via Cboe) | n/c | n/c | n/c | ✓ splits and dividends; delistings n/c | ✗ only `fiscal_date` | n/c | n/c | partial (pricing page says external display; help page contradicts it) | No paid trial; free tier n/c |
| **Financial Modeling Prep** | n/c (needs a "Data Display and Licensing Agreement") | n/c | n/c | ✓† | ✓† | n/c | n/c | n/c | n/c | n/c | n/c | n/c | ✓† 30 years | n/c | Enterprise only† | Free tier† |
| **Massive** (Polygon.io, renamed 30 Oct 2025) | $2,499 + $699 for financials | US real-time, no exchange fees | n/c | ✗ | ✓ | ✗ | ✗ | ✗ | ✗ | n/c | ✓ | n/c | ✓ 20+ years | n/c | n/c | No paid trial; free tier n/c |
| **Finnhub** | Enterprise only†, price n/c | LSE 15 min delayed†; others end-of-day† | n/c | ✓† | ✓† | partial† | partial† | n/c | n/c | n/c | n/c | n/c | n/c | n/c | Enterprise only† | Free tier |
| **Marketstack** | $149.99 (Business, "Commercial Use") | Real-time stated, exchanges not named; US intraday from IEX | n/c | n/c | ✓ | n/c | n/c | n/c | n/c | n/c | n/c | n/c (looks SEC-only) | ✓ 15+ years | n/c | n/c | Free tier |
| **Interactive Brokers** (with a broker account) | Professional rates per exchange; LSE Level I+ about £50† | Real-time with a subscription† | ✓† for own trading | ✓† | ✓† | ✓† | ✓† | ✓† | ✓† | n/c | n/c | ✗† | n/c | n/c | n/c (normally not allowed) | n/a |

Ruled out:

- **Tiingo:** "Internal use only" at $50 a month for commercial use; US and Chinese shares.
- **Intrinio:** US only; display rights from $333 to $999 a month.
- **Alpha Vantage:** premium page covers US data only and states no commercial or display terms.
- **Databento:** US equities $4,000 a month†, no fundamentals.
- **LSEG Workspace / Data Platform:** no published price; third-party estimates about
  $12k–$40k per seat a year.
- **FactSet, Morningstar:** quote-only institutional contracts.

## Best fits

**EODHD.** The strongest on research data: statements carry `filing_date`, 30+ years of daily
bars, delisted tickers from 2018, splits and dividends, and Xetra, Paris and Amsterdam. Tokyo
is not confirmed and Hong Kong only partly, though both are planned markets. The
catches: personal plans can't be used by a company; the £499 commercial tier forbids showing
data outside the company; its terms say prices are "not appropriate for trading purposes";
quotes are 15–20 minutes delayed. The demo site needs Enterprise (£2,499) or a Custom quote,
and neither states display rights.

**Twelve Data Venture ($149 a month).** The cheapest plan whose own page says "External
display data access", with 70+ markets, crypto, real-time US prices, splits and dividends.
The catches: fundamentals have no filing date, so the lag would be estimated; Xetra is
end-of-day only; European real-time comes from Cboe Europe (its own fees), not the primary
exchanges; non-US prices need "additional approval for commercial use"; its help page both
allows and forbids commercial display to third parties.

**Interactive Brokers.** From search snippets only (its pages refused automated reading): the
only option with real-time quotes on every market listed, meant for trading. A company pays
professional rates per exchange, there are no fundamentals, and showing the data on a website
is almost certainly not allowed (n/c). It could feed live quotes next to a research provider;
it can't be the main source.

## Recommendation

1. Ask EODHD for a Custom commercial quote first. It is the only one that confirms on its
   own pages the research core: filing dates on fundamentals, 30+ years of daily bars
   (delisted companies only from 2018, so earlier history has survivorship bias), and
   Xetra, Paris and Amsterdam. Tokyo is not confirmed and Hong Kong only partly.
   **It does not meet your first requirement:** its terms say prices are "not appropriate
   for trading purposes", and quotes are 15–20 minutes delayed. That is workable while the
   platform only paper trades, but choosing it means accepting that gap for now; the
   trading-use wording and the display rights must be settled in writing first.
2. Fallback: Twelve Data Venture at $149 a month, if EODHD's quote with display rights is
   above a budget you set (its own published tiers are £499 internal-only, which forbids
   display, and £2,499 Enterprise, whose display terms are not stated). Twelve Data needs an
   estimated publication lag, and its UK and European prices come from Cboe rather than LSE
   and Xetra.
3. For live trading, real-time quotes probably come from the broker, with a research provider
   alongside. No candidate confirms that real-time LSE or Xetra prices may be shown to outside
   viewers; exchange fees will likely decide that.

## Questions for sales teams, in writing

1. May we show prices, charts and fundamentals to a few logged-in viewers who are not
   employees, on a password-protected site? Please give the clause.
2. May a UK company use the quotes for trading decisions, including automated use by software?
   Do exchange non-display fees apply?
3. Which exchange fees apply to real-time LSE and Xetra for a company: per user, per display or
   for redistribution? Is 15-minute delayed data free to display?
4. Does every financial statement, including non-US ones, carry a filing or publication date,
   and from what year?
5. Is the country field the headquarters or the place of registration?
6. Are Tokyo and Hong Kong included, and how far back do their daily bars go?
7. Are symbol changes and delistings covered outside the US?
8. Is crypto priced directly in GBP, such as BTC/GBP, or converted from USD?
9. (Twelve Data) What does "additional approval" for non-US commercial use cost, and does
   Venture cover the demo site?
10. Is there a paid trial, or a monthly contract with no notice period?

## Sources (read 2026-12-08)

- https://eodhd.com/pricing
- https://eodhd.com/commercial-pricing
- https://eodhd.com/financial-apis/commercial-vs-personal-license-use
- https://eodhd.com/financial-apis/terms-conditions
- https://eodhd.com/financial-apis/live-realtime-stocks-api
- https://eodhd.com/financial-apis/stock-etfs-fundamental-data-feeds
- https://eodhd.com/financial-apis/delisted-stock-companies-data-2
- https://eodhd.com/financial-apis/api-splits-dividends
- https://eodhd.com/list-of-stock-markets
- https://eodhd.com/financial-apis/exchanges-api-list-of-tickers-and-trading-hours
- https://twelvedata.com/pricing
- https://twelvedata.com/pricing-business.md
- https://support.twelvedata.com/en/articles/5332349-commercial-and-personal-usage
- https://support.twelvedata.com/en/articles/12656239-european-equities-market-data
- https://support.twelvedata.com/en/articles/5735196-deutsche-borse-xetra-xetr (search snippet only; page returned 404)
- https://twelvedata.com/docs/fundamentals/income-statement
- https://site.financialmodelingprep.com/pricing-plans?planType=commercial (403; display wording from a search snippet)
- https://apis.io/plans/financialmodelingprep/financialmodelingprep-plans-pricing/ (third-party copy, dated 2026-10-28)
- https://massive.com/pricing
- https://massive.com/business
- https://massive.com/blog/polygon-is-now-massive
- https://finnhub.io/pricing and https://www.finnhub.io/lse-delayed-level-1-data (search snippets only)
- https://www.tiingo.com/about/pricing
- https://marketstack.com/pricing
- https://www.alphavantage.co/premium/
- https://intrinio.com/pricing
- https://databento.com/blog/updates-to-subscription-pricing (search snippet)
- https://www.interactivebrokers.com/en/pricing/research-news-marketdata.php (search snippet; page returned 403)
- https://multiples.vc/compare/lseg-api-alternatives (third-party estimates)
