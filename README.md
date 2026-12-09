# Finaethrex

Trading research platform built with FastAPI and SQLite. **Paper trading only** by default.

## Layout

```
src/finaethrex/
  data/       DataProvider; FileDataProvider (strict, cut at as_of); evidence packs
  screener/   candidate selection
  analyst/    LLM-assisted analysis (never sizes positions or sets stops/limits)
  risk/       position sizing, stops, limits and the risk gate
  broker/     IBKR connection (paper by default)
  store/      append-only SQLite decision log, numbered migrations, trace()
  api/        review dashboard: approve or reject proposals (never sends orders)
  pipeline/   the weekly run as one command, up to proposals (no broker yet)
  trading_mode.py  paper or live, from config/trading.toml and LIVE_TRADING_ENABLED
tests/        offline tests; saved fixtures in tests/fixtures/
```

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env   # then fill in values
```

## Real market data

```bash
pip install -e ".[yfinance]"
python -m finaethrex.data.importer --universe ftse100 --universe us --out market_data
# about 2 minutes for the FTSE 100, 3 to 5 more for the 167 US companies
python -m finaethrex.pipeline weekly --analyst live --data market_data --db finaethrex.db
```

The importer downloads two years of daily prices, four years of annual statements and
recent news for each symbol in `config/universes/<name>.csv`, and writes the data
directory the pipeline reads. At the end it prints how long the download took and how
many symbols the provider throttled. It is the only part of the platform that fetches market
data; nothing else goes to the network for it, and the tests use saved responses.

- **Provider.** Only `yfinance` (free) exists so far. It is an unofficial Yahoo scraper:
  it can break without notice, its news is a handful of recent headlines, and Yahoo's
  terms restrict automated use. A paid provider is one class in
  `src/finaethrex/data/importer/` plus one line in `SOURCES`; its API key goes in `.env`
  and is chosen with `--provider`.
- **Markets.** Each universe file's rows are `symbol,name,market,<provider tickers>`;
  `market` is `LSE` or `US`. `ftse100` is London; `us` is the S&P 100 and Nasdaq-100
  together (members on the date in the file's header: companies that left before are not
  there). US symbols end in `.US` (`BA` is BAE Systems, `BA.US` Boeing); the market is
  stored as its own field, and the suffix is only checked against it. Each market has
  its own holidays in `config/screener.toml` and its own data date: a run reads London as
  of its `as_of`, and the US as of its last session on or before that day that has also
  finished in New York (kept with the run, and reused by `--rerun`). At least
  `min_as_of_coverage_pct` of each market's shares must have a price on its own date.
  Each market is screened only in the price currencies its `[markets.<MARKET>.<CURRENCY>]`
  table in `config/screener.toml` lists, with its own minimum price and median traded
  value in that currency: London in pounds (10p, £500,000 a day), the US in dollars
  ($5, $1,000,000 a day).
- **Pence.** London prices quoted in pence are converted to pounds. Lines quoted in other
  currencies (on the FTSE 100: Compass and IHG in USD, Metlen in EUR) keep their
  currency, and the screener leaves them out: London is screened only in GBP. Adding a
  `[markets.LSE.USD]` table would screen the dollar lines, with no code change.
- **Two price series.** Each bar has the prices that traded (adjusted for splits only)
  and `adj_close`, the close adjusted for dividends too. Entries, stops, targets, ATR,
  position values, traded value, charts and the screener's trend use the traded prices;
  only the screener's momentum and volatility returns use `adj_close`.
- **No look-ahead.** A London company's figures become known 4 calendar months plus 7
  days after the period ends; a US company's 90 days after (the slowest 10-K deadline,
  taken for every company). Unless the source gives a real publication date (Yahoo
  gives none), and never later than the download day.
- **Negative equity.** Equity at or below zero never gives an ROE, and debt-to-equity is
  kept only as its true negative value, so quality is missing for that company.
- **No debt row.** Yahoo usually omits the debt line for a company with no debt. With
  positive equity, a known sector and no other debt line (long-term, current or lease
  debt) filed either, that counts as debt-to-equity 0, flagged
  `debt_assumed_zero` in the data, the screen's logged values, the analyst's pack and on
  the Research page. Never for banks, insurers or asset managers (Yahoo's "Financial
  Services"), whose balance sheets do not fit the ratio, or when the sector is unknown.
- **Market cap after a split.** Yahoo's closes are rescaled by every later split, so the
  reported share count is scaled by every split after the period end before it is
  multiplied by the close. Without the split history, the market cap is left out. The
  splits come from the same history request as the prices, which fails the symbol
  rather than come back empty when Yahoo throttles it.
- **Price repair and big moves.** yfinance's price repair is on (it fixes Yahoo's known
  100x pence/pound mix-ups and bad dividend adjustments, and needs `scipy`, which the
  `yfinance` extra installs). After repair, a symbol whose close moves more than
  `--max-daily-move-pct` (60%) in one day is skipped whole: a dropped bar would leave a
  quiet gap, a skipped symbol is visible. A split date is no exception: Yahoo's history is
  already split-adjusted, so a jump on a split date means the adjustment is missing.
- **Exchange rates.** A written symbol priced in another currency than the base
  (`base_currency` in `config/risk_limits.toml`) brings that currency's daily rate into
  `fx/<pair>.csv`, e.g. `fx/GBPUSD.csv` for dollars: how many dollars one pound buys, so
  dollars ÷ rate = pounds. A rate is treated like a symbol: one that cannot be fetched,
  or moves more than 10% in a day, skips every symbol priced in that currency with the
  reason, and those count against `--max-failed-pct`. A rate ending more than one weekday
  before the newest price in its currency is a warning in the quality report. A universe
  all in pounds fetches no rate. In `fx/`, a file not named `<pair>.csv` is ignored, and a
  rate file that cannot be read fails only that pair, not the prices.
- **News the analyst would refuse.** Each story is checked with the analyst's own rules
  (id characters, source length, text) at import, and at most the newest 40 are kept, so
  one bad story never stops the analyst for the whole company.
- **One bad item never fails the download.** A symbol that cannot be fetched, or whose
  data would not pass the pipeline's checks, is skipped; an unusable story or bar is left
  out. Every skip and its reason is printed. Nothing is written only if more than
  `--max-failed-pct` (10%) of the universe failed. The output is checked with the
  pipeline's own loader before it replaces anything; `--replace` overwrites an existing
  directory, and puts the old one back if the swap fails.
- **Data quality report.** Every download writes `quality.json` into the data directory
  and prints its summary: symbols downloaded and skipped (with reasons), bars repaired,
  splits applied, market caps left out, debt assumed zero and news items skipped. The
  dashboard shows the summary on Home beside the data date, and the detail at
  `/data-quality`. Data written before this change (no `adj_close` column) is refused:
  download it again with `--replace`.
- `market_data/` is git-ignored: downloaded data is not committed.

## Weekly run

```bash
# on the synthetic sample data, with the stub analyst (no API key, not real AI output)
python -m finaethrex.pipeline weekly --analyst stub --data sample_data \
    --db finaethrex.db --as-of 2026-11-27 --starting-cash 100000
# with Claude: needs ANTHROPIC_API_KEY
python -m finaethrex.pipeline weekly --analyst live --data DIR --db finaethrex.db
# close a run left open by a crash (refuses a run that has finished)
python -m finaethrex.pipeline abandon --run ID --db finaethrex.db
# put a holding's stored market right, with a reason (append-only, see below)
finaethrex-correct-market --db finaethrex.db --symbol SYMBOL --market LSE --reason "..."
```

`--analyst` has no default. `--as-of` defaults to the last trading day strictly
before today on the screener's calendar. Any as_of must be a trading day whose prices
are in the data: at least `min_as_of_coverage_pct` (config/pipeline.toml, 80 by default)
of the universe must have a bar dated that day, or the run is refused before it starts.
`--starting-cash` is needed only until the first account snapshot.
The run marks the exchange rate for every other currency in the universe or the
holdings at its last value on or before as_of, and prints it with its date. A rate more
than `max_rate_age_weekdays` (config/risk_limits.toml, 3 by default) weekdays old is
stale. Weekdays, not trading days: currencies trade on exchange holidays.
The rates go into the run's account snapshot. The risk gate values an entry in another
currency at that rate, conservatively (`fx_rate_margin_pct`, `fx_conversion_cost_pct`),
and caps foreign holdings at `max_foreign_exposure_pct` of equity. At Approve it uses
the same stored rate but ages it to the moment of the click: once it is too old the
entry is blocked until a fresh run or a data refresh. Exits never need a rate.
A second run for an as_of that already succeeded needs `--rerun`. If a step fails, the
run is recorded as failed with the step and error, and nothing from it can be approved.
Each holding carries its market in the account snapshot. A run uses the holding's own
market: its latest correction, else the market stored in the snapshot, else the market
of the proposal it was bought through; only a holding with none of these takes the data
source's listing. Markets, corrections included, are read once, at the start of a run.
One bad holding never fails the run. If the data source lists a holding in another
market, the holding keeps its own (it is screened, reviewed and sold there), and the run
notes the disagreement with the correction command and lists it on Home under Action
needed. A recorded market that does not fit the symbol, or a data-source failure on a
holding with no market of its own, leaves that holding without a market for the run:
noted and listed, not reviewed. Snapshots are append-only, so the way to put a market
right is `finaethrex-correct-market` (also `python -m finaethrex.store.correct_market`):
it records one correction with the old and new market, the reason and who made it
(`--who`, default the current user), and refuses a market that does not fit the symbol
or the holding's currency, or a symbol not held in the account. Correct to the right
market whichever side is wrong: a correction takes precedence over the data source. The
next run uses the correction entered last, stamps the new snapshot with it, and, if the
data source still disagrees, says so in a run note. Corrections are never edited or
deleted. A holding with no recorded market is not reviewed by the analyst, the run notes
it, Home lists it, and it can still be exited by hand. A holding the data source prices
in another currency than it is held in is treated like one the data source has no price
for: it counts as zero in the equity used for risk and is not sent to the analyst; the
run notes it with both currencies, Home lists it under Action needed with the reason,
and it can still be exited by hand, in its own market and currency. Every other holding
is still reviewed.
`sample_data/` is invented (`python scripts/make_sample_data.py` regenerates it).

## Dashboard

```bash
export FINAETHREX_DASHBOARD_TOKEN=...   # at least 16 characters; without it, read-only
finaethrex-dashboard --db finaethrex.db # http://127.0.0.1:8000

# Or one account: username, password and a Google Authenticator code. Writes three
# settings into the environment file the dashboard is started with; the token is then ignored.
python -m finaethrex.api.enrol --user admin --env-file /etc/finaethrex/env
# Or several accounts, each with its own password, key, lockout and sessions, in one
# private file: finaethrex-accounts --file accounts.json add --user alice, then start the
# dashboard with FINAETHREX_DASHBOARD_ACCOUNTS=accounts.json (docs/deploy-demo.md §5).
python scripts/dashboard_demo.py --db /tmp/finaethrex-demo.db   # seeded demo run
```

Behind an HTTPS reverse proxy (e.g. Caddy) on the same machine, keep the dashboard on
127.0.0.1 and give the public address: `--public-url https://finaethrex.example.com`.
That host is then allowed, a form post addressed to it must come from its https origin,
cookies set on it are marked Secure, and the token is required. Failed logins are
counted per visitor, by the address the proxy sets in `X-Real-IP`; many failures across
all visitors slow every login. `--read-only` refuses every change but logging in and
out, and hides the controls: for a demo. Hosting one: [docs/deploy-demo.md](docs/deploy-demo.md).

The outcome ledger's card compares each trade with an index tracker and a cash rate. By
default it shows only SOFR, whose terms allow a public website; the trackers (Yahoo) and
SONIA say they are not shown on the demo. On your own machine add `--private-benchmarks`
to see all four (`--crypto` likewise shows the Crypto section locally).

Live mode needs both `live_trading = true` in `config/trading.toml` and
`LIVE_TRADING_ENABLED=true`; anything else is paper. The dashboard only displays it.

## Checks

```bash
pytest
ruff check .
```

See `CLAUDE.md` for the project's non-negotiable safety rules.
