"""Seed a new database with the demo run and start the dashboard on it.

    export FINAETHREX_DASHBOARD_TOKEN="$(openssl rand -hex 24)"
    python scripts/dashboard_demo.py --db /tmp/finaethrex-demo.db

Then open http://127.0.0.1:8000 and log in with the token. Without the token the
dashboard starts read-only. The run comes from tests/fixtures/api/run.json and is built
with the real analyst prompt builder, proposer and risk gate under config/. Nothing
touches the network, and nothing can send an order.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

from finaethrex.analyst.config import load_config as load_analyst_config
from finaethrex.api.demo import seed_run
from finaethrex.api.main import main as serve
from finaethrex.proposer import load_config as load_proposer_config
from finaethrex.risk import load_limits
from finaethrex.screener import TradingCalendar
from finaethrex.screener import load_config as load_screener_config
from finaethrex.store import Store, connect, migrate

ROOT = Path(__file__).resolve().parent.parent
SPEC = ROOT / "tests" / "fixtures" / "api" / "run.json"


def seed(db: Path, config_dir: Path) -> None:
    spec = json.loads(SPEC.read_text())
    limits = load_limits(config_dir / "risk_limits.toml")
    conn = connect(db)
    try:
        migrate(conn, datetime.fromisoformat(spec["now"]) - timedelta(days=1))
        run = seed_run(
            Store(conn),
            spec,
            limits=limits,
            proposer_config=load_proposer_config(config_dir / "proposer.toml", limits),
            analyst_config=load_analyst_config(config_dir / "analyst.toml"),
            calendar=TradingCalendar(load_screener_config(config_dir / "screener.toml").holidays),
        )
    finally:
        conn.close()
    print(f"seeded run #{run.id} into {db}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", type=Path, required=True, help="a new database file")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", default="8000")
    parser.add_argument("--config-dir", type=Path, default=ROOT / "config")
    parser.add_argument("--seed-only", action="store_true", help="seed and exit")
    args = parser.parse_args(argv)
    if args.db.exists():
        print(f"{args.db} already exists: pick a new file for the demo", file=sys.stderr)
        return 2
    seed(args.db, args.config_dir)
    if args.seed_only:
        return 0
    return serve(
        [
            "--db",
            str(args.db),
            "--host",
            args.host,
            "--port",
            args.port,
            "--config-dir",
            str(args.config_dir),
        ]
    )


if __name__ == "__main__":
    raise SystemExit(main())
