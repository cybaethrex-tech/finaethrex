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
  api/        FastAPI app
tests/        offline tests; saved fixtures in tests/fixtures/
```

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env   # then fill in values
```

## Checks

```bash
pytest
ruff check .
```

See `CLAUDE.md` for the project's non-negotiable safety rules.
