"""A held position whose recorded currency differs from the data source's does not stop
the run (owner, 2026-12-08: "same rule as PR #13").

It is skipped like an unpriced holding: counted as zero in the equity used for risk,
not sent to the analyst, named in a run note with both currencies and what to do,
listed under Action needed on Home with the reason, and still exitable by hand in its
own market and currency. Every other holding is still reviewed and its sell proposed.
"""

from datetime import timedelta
from decimal import Decimal

import pytest

from finaethrex.account import SnapshotAccountProvider
from finaethrex.api import FixedClock, decisions, queries
from finaethrex.api.decisions import Result
from finaethrex.api.equity import uncounted
from finaethrex.api.workspace import actions, shell
from finaethrex.data import DataError, FileDataProvider
from finaethrex.risk import Decision, Position
from finaethrex.store import ProposalSource, RunStatus
from finaethrex.store.codec import encode_json
from tests.pipeline.helpers import CASH, CONFIGS, SAMPLE, T0, ZONE, new_store, run

WNDL = Position("WNDL", 100, Decimal("5.00"), "GBP")  # listed in LSE, in GBP
BLMX = Position("BLMX", 100, Decimal("5.00"), "GBP")  # the screener picks it; stub: sell


class Repriced:
    """The sample data, with some symbols priced in another currency."""

    def __init__(self, currencies: dict[str, str]) -> None:
        self.provider = FileDataProvider(SAMPLE)
        self.currencies = currencies

    def __getattr__(self, name):
        return getattr(self.provider, name)

    def currency(self, symbol: str) -> str:
        return self.currencies.get(symbol) or self.provider.currency(symbol)


@pytest.fixture
def mismatched():
    store = new_store()
    store.add_snapshot(
        taken_at=T0 - timedelta(hours=1),
        currency="GBP",
        cash=CASH,
        equity=CASH,
        positions=(BLMX, WNDL),
        markets={"BLMX": "LSE", "WNDL": "LSE"},
    )
    result = run(store, starting_cash=None, provider=Repriced({"WNDL": "USD"}))
    yield store, result
    store.conn.close()


def test_the_run_succeeds(mismatched):
    store, result = mismatched
    assert result.run.status is RunStatus.SUCCEEDED
    assert store.get_run(1).status is RunStatus.SUCCEEDED


def test_the_holding_is_unpriced_and_counts_as_zero(mismatched):
    store, _ = mismatched
    snap = store.snapshot_for_run(1)
    held = {p.symbol: p for p in snap.positions}
    w = held["WNDL"]
    assert (w.qty, w.currency, w.stale, w.price_date) == (100, "GBP", True, None)
    assert snap.markets["WNDL"] == "LSE"  # kept: an exit takes it from the holding
    b = held["BLMX"]
    assert not b.stale
    assert snap.equity == CASH + b.last_price * b.qty  # WNDL counts as zero
    assert [(u.kind, u.position.symbol) for u in uncounted(snap)] == [("unpriced", "WNDL")]


def test_it_is_not_sent_to_the_analyst(mismatched):
    store, result = mismatched
    assert "WNDL" not in {s.pack.symbol for s in result.subjects}
    assert [a for a in store.get_analyses(1) if a.symbol == "WNDL"] == []


def test_a_run_note_names_it_both_currencies_and_what_to_do(mismatched):
    _, result = mismatched
    (note,) = [n for n in result.notes if n.startswith("WNDL is held")]
    assert "held in GBP" in note and "prices it in USD" in note
    assert "counted as zero" in note and "or reviewed" in note
    assert "exited by hand" in note


def test_it_is_listed_under_action_needed_with_the_reason(mismatched):
    store, _ = mismatched
    issues = store.holding_market_issues(1, kind="currency")
    assert set(issues) == {"WNDL"}
    assert "held in GBP" in issues["WNDL"] and "prices it in USD" in issues["WNDL"]
    assert "WNDL" not in store.holding_market_issues(1)  # not a market issue
    item = {i.symbol: i for i in queries.needs_attention(store, 1)}["WNDL"]
    assert item.outcome == "currency mismatch"
    assert item.held_qty == 100
    assert "prices it in USD" in item.failure_reason
    assert "has no price for it" not in item.failure_reason  # not PR #13's other reason


def test_home_shows_the_reason(mismatched):
    store, _ = mismatched
    found = actions(store, shell(store), store.latest_snapshot(), [], T0.date())
    (action,) = [a for a in found if "currency" in a.title]
    assert "WNDL is held in GBP but the data source prices it in USD" in action.detail
    # Listed once on Home: not again in the generic needs-attention item (the attention
    # page still lists it, with the manual exit form).
    assert [a for a in found if "WNDL" in a.title + a.detail] == [action]


def test_a_screener_pick_of_it_is_not_analysed_as_new_and_says_why(mismatched):
    store, result = mismatched
    assert store.find_candidate(1, "WNDL") is not None  # the screener picked it
    (note,) = [n for n in result.notes if n.startswith("WNDL was picked by the screener")]
    assert "not analysed as a new candidate" in note


def test_another_holdings_sell_is_still_proposed(mismatched):
    store, _ = mismatched
    (sell,) = [p for p in store.get_proposals(1) if p.order.symbol == "BLMX"]
    assert (sell.order.intent, sell.market) == ("exit", "LSE")
    assert [p for p in store.get_proposals(1) if p.order.symbol == "WNDL"] == []


def test_it_can_be_exited_by_hand_in_its_own_currency(mismatched):
    store, _ = mismatched
    out = decisions.propose_manual_exit(
        store,
        "WNDL",
        "Currency does not match the data source.",
        account_provider=SnapshotAccountProvider(store, ZONE),
        limits=CONFIGS.limits,
        clock=FixedClock(store.get_run(1).finished_at + timedelta(minutes=5)),
    )
    assert out.result is Result.EXIT_PROPOSED
    t = store.trace(out.proposal_id)
    p = t.proposal
    assert p.source is ProposalSource.MANUAL
    assert (p.order.intent, p.order.qty, p.order.currency, p.market) == ("exit", 100, "GBP", "LSE")
    assert t.risk_verdicts[-1].decision is Decision.PASS


# a US share recorded in pounds ----------------------------------------------------------

QXDL_GBP = {"symbol": "QXDL.US", "qty": 10, "last_price": Decimal("21.00"), "currency": "GBP"}


def stored_us_in_gbp():
    """QXDL.US held in GBP with stored market US: a row the store itself refuses (US shares
    are priced in USD), written past its checks, beside BLMX in London."""
    store = new_store()
    blmx = {"symbol": "BLMX", "qty": 100, "last_price": Decimal("5.00"), "currency": "GBP"}
    store.conn.execute(
        "INSERT INTO account_snapshots (taken_at, currency, cash, equity, positions_json)"
        " VALUES (?, 'GBP', ?, ?, ?)",
        (
            (T0 - timedelta(hours=1)).isoformat(timespec="microseconds"),
            str(CASH),
            str(CASH),
            encode_json([QXDL_GBP | {"market": "US"}, blmx | {"market": "LSE"}], "positions"),
        ),
    )
    return store


@pytest.fixture
def us_in_gbp():
    store = stored_us_in_gbp()
    result = run(store, starting_cash=None)
    yield store, result
    store.conn.close()


def test_a_us_share_held_in_pounds_does_not_stop_the_run(us_in_gbp):
    store, result = us_in_gbp
    assert result.run.status is RunStatus.SUCCEEDED
    (sell,) = [p for p in store.get_proposals(1) if p.order.symbol == "BLMX"]
    assert sell.order.intent == "exit"


def test_its_currency_issue_is_the_only_issue_raised(us_in_gbp):
    """No market issue and no "no recorded market" item: the currency is the problem."""
    store, result = us_in_gbp
    assert "QXDL.US" not in store.holding_market_issues(1)
    detail = store.holding_market_issues(1, kind="currency")["QXDL.US"]
    assert detail.startswith("QXDL.US is held in GBP but the data source prices it in USD")
    # The store refuses a US market for a holding in GBP, so it is stored without one
    # (an exit is never blocked for that, 0012), and the reason says so.
    assert store.snapshot_for_run(1).markets["QXDL.US"] is None
    assert "Its market (US) cannot be recorded while it is held in GBP" in detail
    found = actions(store, shell(store), store.latest_snapshot(), [], T0.date())
    named = [a for a in found if "QXDL.US" in a.title + a.detail]
    assert len(named) == 1 and "currency" in named[0].title
    assert [n for n in result.notes if "finaethrex-correct-market" in n and "QXDL" in n] == []
    assert [n for n in result.notes if n.startswith("QXDL.US has no recorded market")] == []


def test_a_us_share_held_in_pounds_can_be_exited_by_hand_in_pounds(us_in_gbp):
    store, _ = us_in_gbp
    item = {i.symbol: i for i in queries.needs_attention(store, 1)}["QXDL.US"]
    assert item.outcome == "currency mismatch"  # the attention page offers the exit form
    out = decisions.propose_manual_exit(
        store,
        "QXDL.US",
        "Currency does not match the data source.",
        account_provider=SnapshotAccountProvider(store, ZONE),
        limits=CONFIGS.limits,
        clock=FixedClock(store.get_run(1).finished_at + timedelta(minutes=5)),
    )
    assert out.result is Result.EXIT_PROPOSED
    t = store.trace(out.proposal_id)
    assert (t.proposal.order.qty, t.proposal.order.currency, t.proposal.market) == (
        10,
        "GBP",
        None,
    )
    assert t.risk_verdicts[-1].decision is Decision.PASS


# the currency is looked up once per holding ---------------------------------------------


class FailsFirst:
    """The sample data, whose first currency lookup for WNDL fails and whose later ones
    say USD: one lookup per run means one answer, a failure, with its note."""

    def __init__(self) -> None:
        self.provider = FileDataProvider(SAMPLE)
        self.calls = 0

    def __getattr__(self, name):
        return getattr(self.provider, name)

    def currency(self, symbol: str) -> str:
        if symbol == "WNDL":
            self.calls += 1
            if self.calls == 1:
                raise DataError("injected timeout")
            return "USD"
        return self.provider.currency(symbol)


def test_each_holdings_currency_is_looked_up_once_and_its_answer_used_throughout():
    store = new_store()
    store.add_snapshot(
        taken_at=T0 - timedelta(hours=1),
        currency="GBP",
        cash=CASH,
        equity=CASH,
        positions=(WNDL,),
        markets={"WNDL": "LSE"},
    )
    result = run(store, starting_cash=None, provider=FailsFirst())
    assert result.run.status is RunStatus.SUCCEEDED
    (p,) = store.snapshot_for_run(1).positions
    assert (p.stale, p.price_date) == (True, None)
    (note,) = [n for n in result.notes if n.startswith("WNDL: the data source failed on it")]
    assert "injected timeout" in note
    assert store.holding_market_issues(1, kind="currency") == {}  # not a mismatch
    assert [n for n in result.notes if "prices it in" in n] == []
