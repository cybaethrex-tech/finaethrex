# Finaethrex

Trading research platform built with FastAPI and SQLite. **Paper trading only** by default.

## Layout

```
src/finaethrex/
  data/       market data ingestion and storage
  screener/   candidate selection
  analyst/    LLM-assisted analysis (never sizes positions or sets stops/limits)
  risk/       position sizing, stops, limits and the risk gate
  broker/     IBKR connection (paper by default)
  store/      append-only SQLite decision log, numbered migrations, trace()
  api/        review dashboard: approve or reject proposals (never sends orders)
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

## Dashboard

```bash
export FINAETHREX_DASHBOARD_TOKEN=...   # at least 16 characters; without it, read-only
finaethrex-dashboard --db finaethrex.db # http://127.0.0.1:8000
python scripts/dashboard_demo.py --db /tmp/finaethrex-demo.db   # seeded demo run
```

Live mode needs both `live_trading = true` in `config/trading.toml` and
`LIVE_TRADING_ENABLED=true`; anything else is paper. The dashboard only displays it.

## Checks

```bash
pytest
ruff check .
```

See `CLAUDE.md` for the project's non-negotiable safety rules.
