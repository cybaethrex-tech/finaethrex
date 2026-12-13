"""A seeded store and a TestClient for the dashboard. Offline; the clock is fixed."""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from finaethrex.account import SnapshotAccountProvider
from finaethrex.analyst.config import load_config as load_analyst_config
from finaethrex.api import FixedClock, create_app
from finaethrex.api.demo import seed_run
from finaethrex.proposer import load_config as load_proposer_config
from finaethrex.risk import Order, Position, evaluate, load_limits
from finaethrex.screener import TradingCalendar
from finaethrex.screener import load_config as load_screener_config
from finaethrex.store import Store, connect, migrate
from finaethrex.trading_mode import TradingMode
from tests.markets.helpers import markets_for

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
SPEC = json.loads((FIXTURES / "api" / "run.json").read_text())
LIMITS = load_limits(FIXTURES / "risk" / "limits_default.toml")
PROPOSER = load_proposer_config(FIXTURES / "proposer" / "proposer.toml", LIMITS)
ANALYST = load_analyst_config(FIXTURES / "analyst" / "analyst.toml")
CALENDAR = TradingCalendar(
    load_screener_config(FIXTURES / "screener" / "screener.toml").lse_holidays
)
ZONE = ZoneInfo(PROPOSER.market_timezone)

RUN_AT = datetime.fromisoformat(SPEC["now"])  # the run finished at 17:00 on Friday
NOW = RUN_AT + timedelta(minutes=30)  # the user reviews half an hour later
TOKEN = "test-dashboard-token-0123456789"
BASE = "http://127.0.0.1"
PAPER = TradingMode(file_live=False, env_live=False)

CSRF_RE = re.compile(r'name="csrf_token" value="([^"]+)"')
NONCE_RE = re.compile(r'name="login_nonce" value="([^"]+)"')


def seeded_store() -> Store:
    conn = connect(":memory:", check_same_thread=False)
    migrate(conn, RUN_AT - timedelta(days=1))
    store = Store(conn)
    seed_run(
        store,
        SPEC,
        limits=LIMITS,
        proposer_config=PROPOSER,
        analyst_config=ANALYST,
        calendar=CALENDAR,
    )
    return store


def make_client(
    store: Store,
    clock: FixedClock,
    *,
    token: str | None = TOKEN,
    mode: TradingMode = PAPER,
    data=None,
    read_only: bool = False,
    market_calendars=None,
    crypto=None,
    ledger=None,
    trial=None,
    trial_summary_file=None,
) -> TestClient:
    app = create_app(
        store,
        limits=LIMITS,
        mode=mode,
        account=SnapshotAccountProvider(store, ZONE),
        clock=clock,
        token=token,
        data=data,
        read_only=read_only,
        market_calendars=market_calendars,
        crypto=crypto,
        ledger=ledger,
        trial=trial,
        trial_summary_file=trial_summary_file,
    )
    return TestClient(app, base_url=BASE, headers={"Origin": BASE}, follow_redirects=False)


def login(client: TestClient, token: str = TOKEN):
    page = client.get("/login")
    nonce = NONCE_RE.search(page.text).group(1)
    return client.post("/login", data={"login_nonce": nonce, "token": token})


def csrf(client: TestClient, path: str = "/proposals") -> str:
    return CSRF_RE.search(client.get(path).text).group(1)


def post(client: TestClient, url: str, data: dict | None = None, *, follow: bool = True):
    form = {"csrf_token": csrf(client)}
    form.update(data or {})
    return client.post(url, data=form, follow_redirects=follow)


def proposal_id(store: Store, symbol: str) -> int:
    row = store.conn.execute(
        "SELECT id FROM proposals WHERE symbol = ? ORDER BY id DESC LIMIT 1", (symbol,)
    ).fetchone()
    return row[0]


def add_snapshot(
    store: Store, cash: str, positions: tuple[Position, ...], taken_at: datetime, *, us=()
):
    equity = Decimal(cash) + sum((p.last_price * p.qty for p in positions), Decimal(0))
    return store.add_snapshot(
        taken_at=taken_at,
        currency="GBP",
        cash=Decimal(cash),
        equity=equity,
        positions=positions,
        markets=markets_for(positions, us),
    )


def add_entry(
    store: Store,
    symbol: str,
    now: datetime,
    *,
    currency: str = "GBP",
    market: str = "LSE",
    fx_rates=(),
) -> int:
    """A second priced entry like ACME's (995 at 10.05, stop 9.05, target 12.05), in a run
    of its own, with a PASS verdict from the real gate on a flat 100000 account."""
    from finaethrex.risk import AccountState

    run = store.start_run(now - timedelta(minutes=5))
    c = store.add_candidate(
        run.id, symbol, currency, {"combined": 0.6}, now - timedelta(minutes=4), market=market
    )
    a = store.add_analysis(
        c.id,
        model="claude-opus-5-5",
        prompt="{}",
        response="{}",
        verdict="buy",
        confidence=Decimal("0.8"),
        thesis="A second entry.",
        invalidation="It falls.",
        created_at=now - timedelta(minutes=3),
        mode="new",
        kind="outcome",
        prompt_hash="ab" * 32,
        outcome="agreed",
        key_risks=["Market"],
        evidence_ids=["n1"],
    )
    order = Order(
        symbol=symbol,
        side="buy",
        intent="entry",
        qty=995,
        instrument="equity",
        currency=currency,
        entry_price=Decimal("10.05"),
        stop=Decimal("9.05"),
        target=Decimal("12.05"),
    )
    p = store.add_proposal(
        a.id,
        order,
        now - timedelta(minutes=2),
        reference_price=Decimal("10.00"),
        reference_date=now.date(),
        atr=Decimal("0.50"),
        proposer_config_hash="cd" * 32,
    )
    flat = AccountState(Decimal(100000), (), Decimal(100000), Decimal(0), fx_rates=fx_rates)
    (verdict,) = evaluate([order], flat, LIMITS, now=now - timedelta(minutes=1))
    store.add_risk_verdict(p.id, verdict)
    store.finish_run(run.id, "succeeded", now - timedelta(seconds=30))
    return p.id
