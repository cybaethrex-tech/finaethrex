# Finaethrex Platform

Python trading research platform: FastAPI, SQLite, pytest, ruff.
Source lives in `src/finaethrex/` (modules: `data`, `screener`, `analyst`, `risk`, `broker`, `api`); tests in `tests/`.

## Non-negotiable rules

- Paper trading only. Live trading requires a config flag that defaults to false.
- The LLM never sets position size, stops or limits. Only the risk module does.
- Every order must pass the risk gate and be approved by the user before it is sent.
- Every decision is logged with its inputs, reasoning and outcome.
- API keys come from environment variables, never from code, logs or commits.
- Every module has tests that run offline on saved fixtures.

## Commands

```bash
source .venv/bin/activate
pip install -e ".[dev]"
pytest
ruff check .
ruff format --check .
```

Saved test fixtures go in `tests/fixtures/`. Tests must not make network calls.
