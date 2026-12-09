# Paid market data provider: comparison

Read on 2026-12-08, for the owner's choice of a paid provider to replace Yahoo (yfinance).
Research only: no sign-ups, no API calls, no money spent. Figures come from each provider's
own pages unless marked otherwise. Some sites block automated reading (Financial Modeling
Prep returned 403; the Finnhub and Interactive Brokers pricing pages did not load), so those
cells say "n/c" (not confirmed). Re-check every figure before signing anything.

## Shortlist: display on our own website (read 2026-12-09)

Asked for on 9 Dec 2026: three providers whose own terms **explicitly** allow showing their
prices on our own website, with monthly cost, markets and the exact licence wording, so the
owner can choose this week. Research only: no sign-ups, API calls or purchases. Quotes are
copied from the URL beside them. **n/c** = not confirmed. No exchange's own fee schedule
(LSE, Deutsche Börse) was read, so every exchange-fee statement is the provider's claim.

**No provider meets everything on its own published pages.** That would mean display on
our site, LSE + US + Xetra, and filing dates on fundamentals, with nothing contradicting it.
Each of the three below has a stated gap; ask the questions at the end of this section in
writing before signing.

| Provider | Cheapest plan with display on our site | Monthly cost | Markets and delay | History, corporate actions, fundamentals |
|---|---|---|---|---|
| **Twelve Data** | Venture (business) | $149 monthly, or $124 a month billed annually. Plus "additional approval" for non-US prices (cost n/c); US external display looks like an add-on "From $2,400/year" | LSE, Xetra and Euronext end-of-day; Tokyo and Hong Kong listed, delay n/c; US: plan says "Real-time US stocks", exchanges page says "Data add-on" | History depth n/c; splits and dividends yes; statements yes but **no filing date** (only `fiscal_date`) |
| **Eulerpool** | Builder | $99 a month; the pricing page shows annual only, $990 a year | "90+ exchanges", "85,000+ stocks across 130 countries"; no exchange list published, so **LSE, Xetra and US are n/c**; paid plans real-time | "100+ years" of prices (claimed); filings access "No" on Builder (Startup, $4,990 a year, has it); splits, dividends and filing dates n/c |
| **EODData** | Commercial data feed (quote-based) | No list price. Their example: "US$750 per month for AMEX, NASDAQ, NYSE and OTCBB"; LSE and Frankfurt n/c | End-of-day only: LSE, NYSE, Nasdaq, AMEX, Euronext, "Frankfurt Exchange (FRA)" (Xetra not named); no Tokyo or Hong Kong | Up to 30 years, bought separately; splits and symbol changes; fundamentals are snapshot ratios only, **no filing dates** |

### Twelve Data: the licence wording

From https://twelvedata.com/pricing-business.md (the text copy of the business pricing page):

> "This page lists the business plans: Venture, Enterprise and Enterprise+. They are licensed for commercial use, including showing the data to customers, clients, users of your app or website or the public, subject to exchange licensing. Price data for regions outside the United States needs additional approval for commercial use. Redistribution needs a separate agreement with Twelve Data."

The Venture plan card says "External display data access".

**Contradicted by its own help page**
(https://support.twelvedata.com/en/articles/5332349-commercial-and-personal-usage): business
plans "allow the use of data for commercial display and internal usage, subject to exchange
licensing requirements", yet "These plans do not permit: redistribution of data / commercial
display of data to third parties"; and "The Venture plan permits: public display of derived
analytics for non-real-time dashboards". Terms of Use (https://twelvedata.com/terms) 2.2(e):
"Redistribute or provide external display of Data only if and as expressly authorized by a
Redistribution…"; 3.1: access may require "(c) Payment of exchange fees or professional
subscriber rates".

### Eulerpool: the licence wording

From https://eulerpool.com/financial-data-api/licensing:

> "Display to your end users (charts, tables, apps)" (Builder plan)
>
> "Yes, from the Builder plan ($99/month) upward." (FAQ: displaying data in a product)
>
> "Displaying data inside your product UI is NOT redistribution — that is licensed from Builder up."
>
> "Plain-language summary, not legal advice — the Terms of Service and your order form govern."

On exchange fees, from https://eulerpool.com/financial-data-api: "Every paid plan is
real-time, and exchange fees for delayed/EOD display to non-professionals are included."
That covers delayed and end-of-day display to non-professionals only. The Terms of Service
were seen only as a search snippet and say nothing on display. No exchange list or data
origin is published, and real-time on 90+ exchanges at $99 is unusually cheap: get LSE,
Xetra and US coverage and the fee position in writing.

### EODData: the licence wording

From https://eoddata.com/products/datafeed.aspx:

> "EODData can provide you with end of day stock prices and charts for your application or website."
>
> "If you plan to re-publish or re-distribute our data in any form (eg: chart) then a commercial license is required."
>
> "Pricing for a commercial feed is dependent on the exchanges required. For example; The cost would be US$750 per month for AMEX, NASDAQ, NYSE and OTCBB."

From https://eoddata.com/products/default.aspx: "If you are wanting to display the data on a
website … then you will need a commercial license." The licence agreement itself is not
published (the terms page did not render). End-of-day only, which usually avoids exchange
display fees (n/c). Its fundamentals are too thin for the publication lag.

### Clear display rights, but US only

If US coverage alone were acceptable:

- **Intrinio Startup:** "$333/mo to start", "6 mo at $333, 6 mo at $666, $999 thereafter" (billed quarterly); "Commercial Use and Display Rights", "No exchange fees or paperwork" (https://intrinio.com/pricing); "Commercial display is supported under the Startup Plan, subject to the applicable license." (https://help.intrinio.com/licensing-data-usage-requirements).
- **Massive (formerly Polygon) Stocks Business:** $2,499 a month, "No Exchange Fees or Approvals"; covers "A web app, mobile app or dashboard where other people see prices, charts or derived figures" (https://massive.com/knowledge-base/article/which-plan-do-i-need-to-show-massive-data-in-my-app). Financials are $699 a month extra.

### Rejected this round, with the reason

- **EODHD:** the £499 internal tier says "Displaying it or sharing it with people outside your company is not permitted."; Enterprise (£2,499) and Custom (from £499) have no display wording (https://eodhd.com/commercial-pricing). Still the best research data, but display needs a negotiated contract.
- **Financial Modeling Prep:** "Displaying or redistributing data sourced from FMP requires a specific Data Display and Licensing Agreement with FMP." Enterprise only, no published price.
- **Tiingo:** "you may not display or share the data with another person or organization" at $50 a month; a "$250/Month for Start-ups" redistribution add-on covers US and Chinese shares only.
- **Alpha Vantage:** commercial use means "please contact us at: premium@alphavantage.co"; premium page names US data only.
- **Finnhub:** "You hereby agree to not redistribute or share access to data or derived results from the data obtained from Finnhub with anyone or any 3rd party without written approval from Finnhub".
- **Marketstack:** "Commercial Use" only, no display wording found.
- **Finage:** "Redistribution of the information displayed on or provided by Finage is strictly prohibited".
- **Barchart OnDemand:** pages did not load (bot challenge); not assessed.

### Ask in writing before choosing

1. Twelve Data: does Venture cover public display of LSE and Xetra end-of-day prices, given that its help page contradicts its pricing page; and what does the "additional approval" for non-US prices cost?
2. Eulerpool: the exchange list (LSE, Xetra, NYSE, Nasdaq), where the data comes from, splits and dividends, and filing dates.
3. EODData: the licence text, and the price for LSE and Frankfurt.
4. All three: do LSE or Deutsche Börse fees apply to public end-of-day display?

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
