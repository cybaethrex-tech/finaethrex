"""Start the dashboard: ``finaethrex-dashboard --db finaethrex.db`` or ``python -m finaethrex.api``.

Binds to 127.0.0.1 by default. Refuses a non-loopback address unless
FINAETHREX_DASHBOARD_TOKEN is set. The paper/live mode comes from config/trading.toml
and LIVE_TRADING_ENABLED; the dashboard only displays it.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from collections.abc import Mapping
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import FastAPI

from finaethrex.account import SnapshotAccountProvider
from finaethrex.api.accounts import ACCOUNTS_ENV, AccountBook
from finaethrex.api.app import create_app
from finaethrex.api.clock import Clock, SystemClock
from finaethrex.api.crypto import CryptoSection
from finaethrex.api.data_source import DashboardDataSource
from finaethrex.api.login_account import (
    PASSWORD_ENV,
    TOTP_ENV,
    USER_ENV,
    CredentialsError,
    account_from_env,
)
from finaethrex.api.security import (
    TOKEN_ENV,
    DashboardConfigError,
    allowed_hosts,
    check_bind,
    check_public_url,
    is_loopback,
    token_from_env,
)
from finaethrex.api.trial_page import trial_section
from finaethrex.data.benchmarks import BENCHMARKS_DIR, PUBLISHER_ENV
from finaethrex.data.crypto_importer import SOURCES as CRYPTO_SOURCES
from finaethrex.ledger import LedgerConfigError, load_rules
from finaethrex.ledger.build import LedgerSetup
from finaethrex.ledger.costs import load_costs
from finaethrex.proposer import load_config as load_proposer_config
from finaethrex.risk import RiskLimits, load_limits
from finaethrex.screener import ScreenerConfigError
from finaethrex.screener import load_config as load_screener_config
from finaethrex.screener.calendar import TradingCalendar
from finaethrex.store import Store, connect, migrate
from finaethrex.trading_mode import TradingModeError, load_trading_mode

logger = logging.getLogger(__name__)


def build(
    *,
    db: str,
    host: str,
    config_dir: Path,
    environ: Mapping[str, str],
    clock: Clock,
    data_dir: Path | None = None,
    public_url: str | None = None,
    read_only: bool = False,
    crypto: bool = False,
    private_benchmarks: bool = False,
    crypto_public: bool = False,
    trial_db: Path | None = None,
    trial_data: Path | None = None,
    closed_trial_dbs: tuple[Path, ...] = (),
    trial_summary: Path | None = None,
) -> FastAPI:
    """Check the settings, open the store and build the app. Raises on a bad setting."""
    login_account = account_from_env(environ)
    accounts_file = (environ.get(ACCOUNTS_ENV) or "").strip()
    if accounts_file:
        if login_account is not None:
            raise CredentialsError(
                f"{ACCOUNTS_ENV} and {USER_ENV} are both set: use one way to set accounts "
                f"(remove the {USER_ENV}, {PASSWORD_ENV} and {TOTP_ENV} lines)"
            )
        login_account = AccountBook.load(Path(accounts_file))
        folder = Path(accounts_file).parent
        lock = folder / ".accounts.lock"
        blocked = (
            folder
            if not os.access(folder, os.W_OK | os.X_OK)
            else lock
            if lock.exists() and not os.access(lock, os.R_OK | os.W_OK)
            else None
        )
        if blocked is not None:
            # Accounts sign in as before; an invited person cannot even start setup (the
            # temporary password's sign-in marks the invite used, a write).
            logger.warning(
                "the service cannot write %s: invited people cannot sign in with their "
                "temporary password or set up their account. Give it write access (the "
                "unit's ReadWritePaths; the folder and its files owned by the service user, "
                "mode 700 and 600).",
                blocked,
            )
    token = token_from_env(environ)
    if login_account is not None and token is not None:
        logger.warning("%s is ignored: an account is configured", TOKEN_ENV)
        token = None
    check_bind(host, token, has_account=login_account is not None)
    if public_url is not None:
        check_public_url(public_url)
        if not is_loopback(host):
            raise DashboardConfigError(
                f"--public-url needs the dashboard on 127.0.0.1, behind the proxy, not on "
                f"{host}: otherwise it is reachable over plain http, skipping the proxy"
            )
        if token is None and login_account is None:
            raise DashboardConfigError(
                f"--public-url needs an account (python -m finaethrex.api.enrol) or {TOKEN_ENV} "
                "set: the portal must not be readable by anyone who finds the address"
            )
    local_only = public_url is not None or read_only or not is_loopback(host)
    if (trial_db is not None or closed_trial_dbs) and local_only:
        raise DashboardConfigError(
            "--trial-db is for the local dashboard only (on 127.0.0.1, not public, not a "
            "demo): the Trial page shows prices and amounts, and the server shows only the "
            "percentages-only summary"
        )
    if trial_summary is not None and (trial_db is not None or closed_trial_dbs):
        raise DashboardConfigError(
            "--trial-summary (the server's percentages-only page) and --trial-db (the local "
            "page) cannot be used together"
        )
    mode = load_trading_mode(config_dir / "trading.toml", environ)
    limits = load_limits(config_dir / "risk_limits.toml")
    proposer = load_proposer_config(config_dir / "proposer.toml", limits)
    market_calendars = _market_calendars(config_dir / "screener.toml")
    conn = connect(db, check_same_thread=False)
    migrate(conn, clock.now())
    store = Store(conn, allow_live=mode.live)
    return create_app(
        store,
        limits=limits,
        mode=mode,
        account=SnapshotAccountProvider(store, ZoneInfo(proposer.market_timezone)),
        clock=clock,
        token=token,
        allowed_hosts=allowed_hosts(host),
        data=None if data_dir is None else DashboardDataSource(data_dir),
        db_path=db,
        public_url=public_url,
        read_only=read_only,
        login_account=login_account,
        market_calendars=market_calendars,
        ledger=ledger_setup(
            config_dir,
            limits,
            market_calendars,
            data_dir,
            environ,
            private_benchmarks=private_benchmarks,
        ),
        crypto=crypto_section(config_dir, data_dir, crypto=crypto, public=crypto_public),
        trial=_trial_section(config_dir, trial_db, trial_data, closed_trial_dbs),
        trial_summary_file=trial_summary,
    )


def _trial_section(config_dir: Path, db: Path | None, data: Path | None, closed=()):
    try:
        return trial_section(config_dir, db, data, tuple(closed))
    except (ValueError, OSError) as exc:  # a config error, or a config file not there
        raise DashboardConfigError(f"the Trial page cannot be set up: {exc}") from None


def crypto_section(
    config_dir: Path, data_dir: Path | None, *, crypto: bool, public: bool
) -> CryptoSection | None:
    """Off unless asked for. ``crypto``: the owner's own dashboard, every figure shown.
    ``public`` (wins over ``crypto``): the public demo, which shows a source's figures
    only if its licence allows public display (Coinbase's terms do not)."""
    if not (crypto or public):
        return None
    folder = None if data_dir is None else data_dir / "crypto"
    return CryptoSection.load(config_dir / "crypto.toml", folder, CRYPTO_SOURCES, public=public)


def ledger_setup(
    config_dir: Path,
    limits: RiskLimits,
    calendars: Mapping[str, TradingCalendar] | None,
    data_dir: Path | None,
    environ: Mapping[str, str],
    *,
    private_benchmarks: bool = False,
) -> LedgerSetup | None:
    """What the outcome ledger's cards need; None (the cards say it is not set up) when
    there is no data directory, no calendars, or config/ledger.toml cannot be used.
    Display only, so none of these stops the dashboard."""
    if data_dir is None or calendars is None:
        return None
    path = config_dir / "ledger.toml"
    try:
        rules, costs = load_rules(path), load_costs(path)
    except LedgerConfigError as exc:
        logger.warning("outcome ledger is off: %s", exc)
        return None
    return LedgerSetup(
        rules=rules,
        costs=costs,
        calendars=calendars,
        base_currency=limits.base_currency,
        fx_conversion_cost_pct=limits.fx_conversion_cost_pct,
        max_rate_age_weekdays=limits.max_rate_age_weekdays,
        benchmarks_dir=data_dir / BENCHMARKS_DIR,
        publisher=(environ.get(PUBLISHER_ENV) or "").strip() or None,
        private_benchmarks=private_benchmarks,
    )


def _market_calendars(path: Path) -> dict[str, TradingCalendar] | None:
    """The LSE and US holiday lists, for the sign-in page's world-markets strip only.
    Display-only, so a bad or missing file does not stop the dashboard: the strip then
    makes no open or closed claim."""
    try:
        screener = load_screener_config(path)
    except ScreenerConfigError as exc:
        logger.warning("world markets strip shows hours only: %s", exc)
        return None
    return {market: screener.calendar_for(market) for market in ("LSE", "US")}


def parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Tradaethrex review dashboard")
    parser.add_argument("--db", default="finaethrex.db", help="SQLite database file")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--config-dir", type=Path, default=Path("config"))
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=None,
        help="the data source, for company names and price charts (e.g. sample_data)",
    )
    parser.add_argument(
        "--public-url",
        default=None,
        help="https://host an HTTPS reverse proxy serves the dashboard at; needs the token",
    )
    parser.add_argument(
        "--read-only",
        action="store_true",
        help="a demo: refuse every change but logging in and out, and hide the controls",
    )
    parser.add_argument(
        "--crypto",
        action="store_true",
        help="show the read-only Crypto section (local dashboard only: Coinbase's market "
        "data terms forbid showing its data to anyone outside your organisation)",
    )
    parser.add_argument(
        "--crypto-public",
        action="store_true",
        help="show the Crypto section on a public site: the coins and the trading overview, "
        "but no figure from a source whose terms do not allow public display (Coinbase's "
        "do not), which is then not even read; wins over --crypto",
    )
    parser.add_argument(
        "--private-benchmarks",
        action="store_true",
        help="also show the index trackers and SONIA beside the ledger's trades (local "
        "dashboard only: their sources' terms do not clearly allow a public website)",
    )
    parser.add_argument(
        "--trial-db",
        type=Path,
        default=None,
        help="show the Trial page for this paper trial database, read only (local "
        "dashboard only: refused with --public-url or --read-only)",
    )
    parser.add_argument(
        "--trial-data", type=Path, default=None, help="the trial's own prices folder"
    )
    parser.add_argument(
        "--closed-trial-db",
        type=Path,
        action="append",
        default=[],
        help="an earlier, closed trial's database, listed separately on the Trial page "
        "(may be given more than once)",
    )
    parser.add_argument(
        "--trial-summary",
        type=Path,
        default=None,
        help="show the Trial page from this percentages-only summary file (the demo server; "
        "docs/deploy-demo.md section 6). Read and checked for each page",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    try:
        app = build(
            db=args.db,
            host=args.host,
            config_dir=args.config_dir,
            environ=os.environ,
            clock=SystemClock(),
            data_dir=args.data_dir,
            public_url=args.public_url,
            read_only=args.read_only,
            crypto=args.crypto,
            private_benchmarks=args.private_benchmarks,
            crypto_public=args.crypto_public,
            trial_db=args.trial_db,
            trial_data=args.trial_data,
            closed_trial_dbs=tuple(args.closed_trial_db),
            trial_summary=args.trial_summary,
        )
    except (DashboardConfigError, TradingModeError) as exc:
        print(f"dashboard not started: {exc}", file=sys.stderr)
        return 2

    import uvicorn

    uvicorn.run(app, host=args.host, port=args.port, server_header=False, proxy_headers=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
