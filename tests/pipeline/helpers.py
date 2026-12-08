"""Run the weekly pipeline on the committed sample data, offline, on a fixed clock."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from finaethrex.analyst.stub import STUB_FILE, StubClient
from finaethrex.data import FileDataProvider
from finaethrex.pipeline import Configs, PipelineAccount, WeeklyResult, run_weekly
from finaethrex.store import Store, connect, migrate

ROOT = Path(__file__).resolve().parent.parent.parent
SAMPLE = ROOT / "sample_data"
CONFIGS = Configs.load(ROOT / "config")
ZONE = ZoneInfo(CONFIGS.proposer.market_timezone)
AS_OF = date(2026, 11, 27)  # the sample data's last day, a Friday
T0 = datetime(2026, 11, 28, 9, 0, tzinfo=UTC)  # Saturday morning
CASH = Decimal("100000")
# What the stub run on the sample data proposes, in the proposer's rank order.
EXPECTED_ENTRIES = ["WNDL", "GLTH", "SNTV", "GRVN", "TRYD"]


class Ticker:
    """A clock that moves one second each time it is read. Never the system clock."""

    def __init__(self, start: datetime = T0) -> None:
        self.now = start

    def __call__(self) -> datetime:
        self.now += timedelta(seconds=1)
        return self.now


def new_store() -> Store:
    conn = connect(":memory:", check_same_thread=False)
    migrate(conn, T0 - timedelta(days=1))
    return Store(conn)


def stub_client(data: Path = SAMPLE) -> StubClient:
    return StubClient.from_file(data / STUB_FILE)


def run(
    store: Store,
    *,
    as_of: date = AS_OF,
    rerun: bool = False,
    starting_cash: Decimal | None = CASH,
    clock: Ticker | None = None,
    data: Path = SAMPLE,
    llm=None,
    analyst: str = "stub",
    provider=None,
) -> WeeklyResult:
    clock = clock or Ticker()
    cash = None if store.latest_snapshot() is not None else starting_cash
    return run_weekly(
        store,
        provider or FileDataProvider(data),
        llm or stub_client(data),
        CONFIGS,
        PipelineAccount(store, ZONE, cash),
        as_of=as_of,
        analyst=analyst,
        data_dir=str(data),
        rerun=rerun,
        clock=clock,
    )


def count(store: Store, table: str) -> int:
    return store.conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
