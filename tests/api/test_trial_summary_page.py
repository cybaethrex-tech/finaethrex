"""T5: the demo server's Trial page, from the summary the trial writes."""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import timedelta
from decimal import Decimal
from html import unescape
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qsl, urlencode, urlsplit

import pytest

from finaethrex.api import FixedClock
from finaethrex.api.data_source import DashboardDataSource
from finaethrex.api.main import build
from finaethrex.api.security import DashboardConfigError
from finaethrex.api.trial_summary import HIDDEN, demo_account_line, without_account_figures
from finaethrex.risk import Order, Position
from finaethrex.trial.summary import make_summary
from finaethrex.trial.view import NOTICE
from tests.api.helpers import login, make_client
from tests.api.test_exit_on_its_way import LATER, manual_exit
from tests.api.test_skipped_sells import (
    next_run,
    scenario,  # noqa: F401
    skip_a_mismatched_sell,
    snapshot,
)
from tests.pipeline.helpers import SAMPLE
from tests.proposer.helpers import NOW as EXIT_NOW
from tests.proposer.helpers import account
from tests.trial.test_trial_summary import a_view, version_1, version_2
from tests.trial.test_trial_t2 import NOW
from tests.trial.test_trial_t3 import WED

CONFIG = Path(__file__).resolve().parents[2] / "config"


def a_summary(folder: Path) -> Path:
    path = folder / "trial-summary.json"
    path.write_bytes(
        make_summary(a_view(), made_on=WED, earlier=((a_view(open=(), closed=()), WED),))
    )
    return path


@pytest.fixture
def file(tmp_path):
    return a_summary(tmp_path)


def client_for(store, path, now=NOW):
    client = make_client(store, FixedClock(now), read_only=True, trial_summary_file=path)
    assert login(client).status_code == 303
    return client


def main_part(html: str) -> str:
    return re.search(r"<main.*?</main>", html, flags=re.S).group(0)


def test_the_page_shows_no_money_but_the_trial_s_own(store, file):
    with client_for(store, file) as c:
        res = c.get("/trial")
    assert res.status_code == 200 and 'href="/trial"' in res.text
    text = main_part(res.text)
    assert NOTICE in res.text
    assert "+1.25%" in text and "+10.34%" in text and "WIN" in text
    assert "(placeholder spreads)" in text
    assert "Simulated trades closed" in text and "1 of 30" in text
    assert set(re.findall(r"[£$€][0-9,.]+[0-9]", text)) == {
        "£1,000.00",  # starting cash
        "£750.00",  # settled cash
        "£99.59",  # paid for HLD, and for WIN
        "£100.00",  # the most WAIT could cost
        "$2.26",
        "$12.00",
    }
    for h in re.findall(r"<h2[^>]*>(.*?)</h2>", text):
        assert h.startswith("Simulated"), h


def test_the_page_is_behind_the_login(store, file):
    client = make_client(store, FixedClock(NOW), read_only=True, trial_summary_file=file)
    with client as c:
        res = c.get("/trial")
    assert res.status_code in (302, 303, 401) and "WIN" not in res.text


def test_a_new_summary_shows_without_a_restart_and_a_bad_one_never_does(store, file):
    with client_for(store, file) as c:
        assert "WIN" in c.get("/trial").text
        s = json.loads(file.read_bytes())
        s["closed"][0]["after_costs"] = "109.89"
        file.write_text(json.dumps(s))
        res = c.get("/trial")
        assert res.status_code == 200 and "did not pass its check" in res.text
        assert "109.89" not in res.text and "WIN" not in res.text
        file.unlink()
        assert "No summary has been written" in c.get("/trial").text


def test_old_figures_are_said_to_be_old(store, file):
    from datetime import UTC, datetime, time

    made = datetime.combine(WED, time(12), UTC)
    with client_for(store, file, made + timedelta(days=5)) as c:
        assert "These figures are old." not in c.get("/trial").text
    with client_for(store, file, made + timedelta(days=6)) as c:
        assert "These figures are old." in c.get("/trial").text


def _build(tmp_path, **kw):
    return build(
        db=str(tmp_path / "x.db"),
        host="127.0.0.1",
        config_dir=CONFIG,
        environ={"FINAETHREX_DASHBOARD_TOKEN": "t" * 40},
        clock=FixedClock(NOW),
        **kw,
    )


def test_the_demo_may_show_it_but_not_together_with_the_local_page(tmp_path, file):
    app = _build(tmp_path, trial_summary=file, read_only=True, public_url="https://example.org")
    assert "/trial" in {getattr(r, "path", None) for r in app.routes}
    with pytest.raises(DashboardConfigError, match="cannot be used together"):
        _build(tmp_path, trial_summary=file, trial_db=tmp_path / "t.db")


# the demo account, on a page of its own (owner, 13 Dec 2026) ----------------------------------

DEMO = "/demo-account"
ORDER = {
    "symbol": "V.US",
    "market": "US",
    "placed": "2026-12-01",
    "shares": 2,
    "at_most": "USD 863.10",
    "note": None,
}
BAR = (
    "Simulated paper trial: cash £750.00, started with £1,000.00, "
    "+1.25% (placeholder spreads), prices to 2 Dec 2026"
)
# The £100,000 account's equity or cash, as a page or a stored sentence writes it, and
# what is worked out from it: its 3% daily loss budget and 30% foreign limit.
FIGURES = re.compile(
    r"100,000|(?:equity|cash|cash left|snapshot)\W{1,3}100000\b|£3,000\.00|£30,000"
)


def a_demo_store():
    """A run of the pipeline on the sample: a £100,000 account, proposals, no trade."""
    from tests.pipeline.helpers import new_store, run

    store = new_store()
    run(store)
    return store


@pytest.fixture
def demo_store():
    store = a_demo_store()
    yield store
    store.conn.close()


def demo_client(store, path, **kw):
    """As the server runs it: read-only, with the price files and the crypto flag's page."""
    client = make_client(
        store,
        FixedClock(NOW),
        read_only=True,
        trial_summary_file=path,
        data=DashboardDataSource(SAMPLE),
        **kw,
    )
    assert login(client).status_code == 303
    return client


def every_page(client, store) -> dict[str, str]:
    """Each page a signed-in user can open: every GET route, with each proposal and symbol
    for its parameter, and every link found on the way. Sort orders are the same page."""
    ids = [r[0] for r in store.conn.execute("SELECT id FROM proposals")]
    symbols = [r[0] for r in store.conn.execute("SELECT DISTINCT symbol FROM candidates")]
    values = {"{pid}": [*ids, 999], "{symbol}": [*symbols, "NONE"]}
    todo = ["/no-such-page"]
    for route in client.app.routes:
        if "GET" not in (getattr(route, "methods", None) or ()):
            continue
        for name, options in values.items():
            if name in route.path:
                todo += [route.path.replace(name, str(v)) for v in options]
                break
        else:
            assert "{" not in route.path, f"give the walk a value for {route.path}"
            todo.append(route.path)
    seen: dict[str, str] = {}
    while todo:
        parts = urlsplit(todo.pop())
        query = [(k, v) for k, v in parse_qsl(parts.query) if k not in ("sort", "dir")]
        url = parts.path + ("?" + urlencode(sorted(query)) if query else "")
        if url in seen:
            continue
        res = client.get(url)
        assert res.status_code in (200, 204, 303, 404), (url, res.status_code)
        seen[url] = res.text
        links = [res.headers["location"]] if res.status_code == 303 else []
        links += re.findall(r'href="([^"#]+)', res.text)
        for link in map(unescape, links):
            link = parts.path + link if link.startswith("?") else link
            if link.startswith("/") and not link.startswith("/static/"):
                todo.append(link)
    return seen


@pytest.fixture(scope="module")
def walked(tmp_path_factory) -> dict[str, str]:
    """Every page of the demo as it stands, walked once for the tests that only read them."""
    store = a_demo_store()
    with demo_client(store, a_summary(tmp_path_factory.mktemp("walked"))) as c:
        pages = every_page(c, store)
    store.conn.close()
    return pages


def test_the_demo_account_s_money_is_on_its_own_page_and_nowhere_else(walked):
    pages = walked
    assert {"/", "/trial", "/proposals", "/research", "/portfolio", "/performance"} < set(pages)
    assert {"/activity", "/attention", "/data-quality", DEMO} < set(pages)
    assert any(p.startswith("/symbols/") for p in pages)
    assert any(p.endswith("/trace") for p in pages)
    assert "100,000" in pages[DEMO]  # so the walk below can fail
    wrong = {
        p: m.group(0) for p, text in pages.items() if p != DEMO and (m := FIGURES.search(text))
    }
    assert wrong == {}


def bar_text(html: str) -> str:
    bar = re.search(r'<a class="fact trial-fact".*?</a>', html, flags=re.S)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", bar.group(0))).strip()


def test_every_page_s_top_bar_shows_the_trial(walked):
    for path, text in walked.items():
        if path == "/login" or "<header" not in text:  # or a redirect, or the icon
            continue
        assert 'class="fact trial-fact"' in text, path
        assert bar_text(text) == BAR, path


def test_no_page_before_the_login_shows_the_trial(demo_store, file):
    client = make_client(demo_store, FixedClock(NOW), read_only=True, trial_summary_file=file)
    with client as c:
        for path in ("/login", "/", DEMO, "/no-such-page"):
            text = c.get(path).text
            assert "trial-fact" not in text and "£" not in text, path


def test_main_views_show_the_trial_in_the_account_s_place(demo_store, file):
    with demo_client(demo_store, file) as c:
        for path in ("/", "/portfolio", "/performance"):
            text = main_part(c.get(path).text)
            headings = re.findall(r"<h2[^>]*>(.*?)</h2>", text)
            assert headings[0] == "Simulated paper trial", path
            assert NOTICE in text and "+1.25%" in text and "£750.00" in text, path
            for gone in ("Equity", "Risk in use", "Holdings by country"):
                assert not any(gone in h for h in headings), (path, gone)
        assert "WIN" in main_part(c.get("/portfolio").text)


def test_the_demo_account_s_page_is_linked_and_says_nothing_was_traded(demo_store, file):
    with demo_client(demo_store, file) as c:
        text = c.get(DEMO).text
        assert "<h1>Demo account (not the trial)</h1>" in text
        assert "No trades were ever placed from this account." in text
        assert f'<a href="{DEMO}"' in c.get("/").text
        for heading in ("Risk in use", "Positions", "Allocation", "Equity"):
            assert f">{heading}</h2>" in text, heading
        assert c.get(f"{DEMO}?sort=value&dir=desc").status_code == 200


def test_never_traded_is_checked_not_assumed():
    conn = sqlite3.connect(":memory:")
    conn.executescript("CREATE TABLE orders (id); CREATE TABLE fills (id);")
    store = SimpleNamespace(conn=conn)
    assert demo_account_line(store) == "No trades were ever placed from this account."
    conn.execute("INSERT INTO orders VALUES (1)")
    assert "No trades" not in demo_account_line(store)


def test_a_missing_summary_never_brings_the_demo_account_back(demo_store, tmp_path):
    with demo_client(demo_store, tmp_path / "none.json") as c:
        for path, text in every_page(c, demo_store).items():
            assert path == DEMO or not FIGURES.search(text), path
        assert "No summary has been written yet." in c.get("/").text
        assert "figures not available" in c.get("/attention").text


@pytest.mark.parametrize(
    ("stored", "shown"),
    [
        (
            "the order came to zero shares. size_position gave 0 shares at limit 677.93, "
            "stop 649.93, equity 100000, cash left 70292.7332",
            "the order came to zero shares. size_position gave 0 shares at limit 677.93, "
            "stop 649.93",
        ),
        ("0 held, cash £100,000.00", "0 held"),
        ("cost 120000 exceeds cash 100000", HIDDEN),
        ("cash after 15000 below buffer 20000", HIDDEN),
        ("position value 12000 exceeds 10000.00", HIDDEN),
        ("reward:risk 1.2000 below 1.5", "reward:risk 1.2000 below 1.5"),
        ("4 proposed (LSE 1, US 3), 19 skipped", "4 proposed (LSE 1, US 3), 19 skipped"),
        (None, None),
    ],
)
def test_stored_sentences_lose_the_account_s_figures(stored, shown):
    assert without_account_figures(stored) == shown


def test_a_symbol_s_page_shows_the_trial_s_position(demo_store, file):
    symbol = demo_store.conn.execute("SELECT symbol FROM candidates LIMIT 1").fetchone()[0]
    with demo_client(demo_store, file) as c:
        assert "Not held in the trial." in c.get(f"/symbols/{symbol}").text
        s = json.loads(file.read_bytes())
        s["open"][0]["symbol"] = symbol
        file.write_text(json.dumps(s))
        text = main_part(c.get(f"/symbols/{symbol}").text)
        assert "Held in the trial since" in text


def test_without_a_trial_the_dashboard_is_as_it_was(demo_store):
    client = make_client(
        demo_store, FixedClock(NOW), read_only=True, data=DashboardDataSource(SAMPLE)
    )
    assert login(client).status_code == 303
    with client as c:
        assert c.get(DEMO).status_code == 404
        for path in ("/", "/portfolio", "/performance", "/proposals", "/proposals/1"):
            text = c.get(path).text
            assert "£100,000.00" in text, path
            assert "demo account" not in text.lower() and "paper trial" not in text.lower(), path


def test_the_trial_page_shows_none_of_the_store_s_run_facts(demo_store, file):
    """The store's run date, number and stub-analyst banner are not the trial's."""
    with client_for(demo_store, file) as c:
        trial, home = c.get("/trial").text, c.get("/").text
    for text in ("STUB ANALYST", "Research data as of", 'href="/research?run=', "sample data"):
        assert text in home and text not in trial, text


def test_a_failed_top_bar_never_stops_a_page(demo_store, file, monkeypatch):
    def broken(store):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr("finaethrex.api.app.workspace.shell", broken)
    with demo_client(demo_store, file) as c:
        # Pages whose own content does not need that same read (Home and Performance do).
        for path in ("/portfolio", "/attention", "/data-quality"):
            res = c.get(path)
            assert res.status_code in (200, 404) and "cash <strong" in res.text, path


def test_research_results_are_said_not_to_be_the_trial_s(demo_store, file):
    symbol = demo_store.conn.execute("SELECT symbol FROM proposals LIMIT 1").fetchone()[0]
    with demo_client(demo_store, file) as c:
        for path, card in (("/performance", "buys"), (f"/symbols/{symbol}", "proposals")):
            text = c.get(path).text
            section = text[text.index(f'id="{card}"') :].split("</header>")[0]
            assert "research runs, not the trial" in section, path


def test_the_summary_page_is_for_the_read_only_demo(demo_store, file):
    with pytest.raises(DashboardConfigError, match="read-only"):
        make_client(demo_store, FixedClock(NOW), trial_summary_file=file)


def change(file, **kw):
    s = json.loads(file.read_bytes())
    s.update(kw)
    file.write_text(json.dumps(s))


def test_the_top_bar_says_when_the_trial_is_old_or_stopped(demo_store, file):
    from datetime import UTC, datetime, time

    late = datetime.combine(WED, time(12), UTC) + timedelta(days=9)
    change(file, stopped_early=True)
    client = make_client(demo_store, FixedClock(late), read_only=True, trial_summary_file=file)
    assert login(client).status_code == 303
    with client as c:
        assert bar_text(c.get("/activity").text) == f"{BAR} old figures stopped early"


def test_pages_of_the_store_s_own_records_say_they_are_not_the_trial_s(demo_store, file):
    with demo_client(demo_store, file) as c:
        for path in ("/attention", "/activity", "/demo-account/proposals", "/proposals/1"):
            assert "not the paper trial" in main_part(c.get(path).text), path


def test_a_symbol_s_trial_position_keeps_its_caveats(demo_store, file):
    symbol = demo_store.conn.execute("SELECT symbol FROM candidates LIMIT 1").fetchone()[0]
    s = json.loads(file.read_bytes())
    s["open"][0].update(symbol=symbol, unchecked=True)
    change(file, open=s["open"])
    with demo_client(demo_store, file) as c:
        text = main_part(c.get(f"/symbols/{symbol}").text)
    assert "limits not yet checked" in text and "(placeholder spreads)" in text


def test_the_trial_s_portfolio_has_no_run_facts_of_the_store_s(demo_store, file):
    with demo_client(demo_store, file) as c:
        text = c.get("/portfolio").text
        home = c.get("/").text
    for fact in ("STUB ANALYST", "Research data as of", "sample data"):
        assert fact in home and fact not in text, fact
    assert "any the demo account holds" in home  # the movers' text says what is in the list


def test_a_symbol_s_page_reads_the_summary_once(demo_store, file, monkeypatch):
    """Two reads could straddle a new summary: the position of one, the figures of another."""
    from finaethrex.api import trial_summary

    reads, real = [], trial_summary.summary_page
    monkeypatch.setattr(trial_summary, "summary_page", lambda *a: reads.append(1) or real(*a))
    symbol = demo_store.conn.execute("SELECT symbol FROM candidates LIMIT 1").fetchone()[0]
    with demo_client(demo_store, file) as c:
        reads.clear()
        assert c.get(f"/symbols/{symbol}").status_code == 200
    assert reads == [1]


def test_a_failed_run_s_error_does_not_bring_the_account_s_money_back(demo_store, file):
    run = demo_store.start_run(NOW)
    demo_store.fail_run(run.id, step="proposer", error="cost 1 exceeds cash 98765", at=NOW)
    with demo_client(demo_store, file) as c:
        pages = every_page(c, demo_store)
    assert "failed" in pages["/activity"]
    assert [p for p, text in pages.items() if "98765" in text] == []


# the trial asks for no decision (owner, 13 Dec 2026) -------------------------------------------

ASKS = re.compile(
    r"waiting for (?:your|a) decision|awaiting (?:your )?decision|your approval|Your decision"
    r"|needs? your|Action needed|[Rr]e-?check|reject it|be rejected|is also waiting|\bby hand",
    re.I | re.S,
)


def test_no_page_says_a_decision_is_waiting(demo_store, walked):
    from finaethrex.api.workspace import awaiting

    assert awaiting(demo_store)[0]  # the demo's old run left some undecided
    wrong = {p: m.group(0) for p, text in walked.items() if (m := ASKS.search(text))}
    assert wrong == {}


def test_recommendations_shows_the_trial_s_and_the_old_ones_are_the_demo_account_s(
    demo_store, file
):
    from finaethrex.api.workspace import awaiting

    pid = awaiting(demo_store)[0][0].proposal.id
    with demo_client(demo_store, file) as c:
        text = main_part(c.get("/proposals").text)
        assert "nothing here waits for you" in c.get("/proposals").text
        assert "WIN" in text and "/proposals/" not in text
        res = c.get("/proposals?tab=awaiting&run=1")
        assert res.status_code == 303
        assert res.headers["location"] == "/demo-account/proposals?tab=awaiting&run=1"
        old = c.get(res.headers["location"]).text
        assert f"/proposals/{pid}" in old and "Not decided" in old
        assert 'href="/demo-account/proposals"' in c.get(DEMO).text
        assert "/demo-account/proposals?tab=" in c.get(f"/proposals/{pid}").text
        file.unlink()
        assert "No summary has been written" in c.get("/proposals").text


def words(html: str) -> str:
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", "", html)))


@pytest.mark.parametrize("path", ["/", "/portfolio", "/proposals"])
def test_where_the_money_is_is_said_in_words(demo_store, file, path):
    s = json.loads(file.read_bytes())
    with demo_client(demo_store, file) as c:
        shown = words(c.get(path).text)
        for row in s["open"]:
            assert row["symbol"] in shown
        assert (
            "£99.59 is invested in HLD (1 share, £99.59), now +0.31% after costs "
            "(placeholder spreads). The rest is cash: £750.00." in shown
        )
        change(file, open=[], closed=[], waiting=[ORDER])
        shown = words(c.get(path).text)
        assert "Nothing has been bought yet: it is all in cash, £750.00." in shown
        assert "Ordered, not yet filled: V.US (2 shares, at most $863.10 before costs)." in shown


def test_without_a_trial_recommendations_still_asks(demo_store):
    client = make_client(demo_store, FixedClock(NOW))
    assert login(client).status_code == 303
    with client as c:
        assert "Awaiting decision" in c.get("/proposals").text
        assert "waiting for your decision" in c.get("/").text
        assert c.get("/demo-account/proposals").status_code == 404


def test_home_s_latest_run_is_said_to_be_the_demo_s(demo_store, file):
    with demo_client(demo_store, file) as c:
        assert "the demo's, not the trial's" in unescape(main_part(c.get("/").text))


def a_blocked_sell(scenario) -> None:  # noqa: F811
    pence = Position("OLDCO", 300, Decimal("150"), "GBX")
    snapshot(scenario, pence, markets={"OLDCO": "LSE"})
    scenario.review("OLDCO", currency="GBX", market="LSE")
    scenario.account = account(positions=(pence,))
    scenario.propose()
    scenario.store.finish_run(scenario.run.id, "succeeded", EXIT_NOW)


@pytest.mark.parametrize(
    "exit_", ["none", "undecided", "two", "blocked", "failed run", "running run"]
)
def test_a_sell_of_the_demo_account_s_asks_for_nothing(scenario, file, exit_):  # noqa: F811
    """A held share the analyst said to sell: with no exit, one nobody decided, or one
    the gate blocked."""
    if exit_ == "blocked":
        a_blocked_sell(scenario)
    else:
        skip_a_mismatched_sell(scenario)
        if exit_ in ("undecided", "two"):
            manual_exit(scenario.store, "OLDCO")
        if exit_ == "two":
            order = Order("OLDCO", "sell", "exit", 25, "equity", "GBP")
            scenario.store.add_exit_proposal(order, LATER, source="manual", reason="Out.")
        if exit_ == "failed":
            next_run(scenario, status="failed", propose=False)
        if exit_ == "running":
            scenario.store.start_run(LATER)
    for demo in (False, True):
        kw = dict(read_only=True, trial_summary_file=file) if demo else {}
        with make_client(scenario.store, FixedClock(LATER), **kw) as c:
            login(c)
            paths = ["/", "/attention"]
            if demo:
                ids = [r[0] for r in scenario.store.conn.execute("SELECT id FROM proposals")]
                paths += [f"/proposals/{i}" for i in ids] + ["/demo-account/proposals?tab=expired"]
            for path in paths:
                text = c.get(path).text
                found = ASKS.search(text)
                assert bool(found) is not demo, (path, found)
                assert "OLDCO" in text or (demo and path != "/attention"), path


def test_a_trade_not_yet_checked_was_still_bought(demo_store, file):
    s = json.loads(file.read_bytes())
    change(file, open=[], closed=[{**s["closed"][0], "unchecked": True}])
    with demo_client(demo_store, file) as c:
        shown = words(c.get("/portfolio").text)
    assert "Nothing is held now: it is all in cash" in shown
    assert "Nothing has been bought" not in shown


def test_an_order_waiting_is_not_said_to_fill_for_certain(demo_store, file):
    import tomllib

    days = tomllib.loads((CONFIG / "ledger.toml").read_text())["entry_window_sessions"]
    change(file, waiting=[ORDER])
    with demo_client(demo_store, file) as c:
        shown = words(c.get("/").text)
    assert f"only if the price falls below its limit within {days} trading days" in shown


def test_each_holding_order_and_sale_shows_its_shares_and_amount(demo_store, file):
    s = json.loads(file.read_bytes())
    two = [{**s["open"][0], "shares": 7, "invested": "GBP 1204.50"}, s["open"][0]]
    change(file, open=two, waiting=[ORDER])
    with demo_client(demo_store, file) as c:
        for path in ("/trial", "/portfolio", "/proposals"):
            shown = words(c.get(path).text)
            assert "7£1,204.50" in shown and "Amount invested" in shown, path
            assert "V.US (US): buy 2 shares, at most $863.10 before costs" in shown, path
        assert (
            "£1,304.09 is invested in HLD (7 shares, £1,204.50), now +0.31% after costs"
            in words(c.get("/").text)
        )


def test_a_symbol_s_page_shows_its_shares_and_amount(demo_store, file):
    symbol = demo_store.conn.execute("SELECT symbol FROM candidates LIMIT 1").fetchone()[0]
    s = json.loads(file.read_bytes())
    with demo_client(demo_store, file) as c:
        change(file, open=[{**s["open"][0], "symbol": symbol}])
        assert "(1 share, £99.59 invested)" in words(c.get(f"/symbols/{symbol}").text)
        change(file, open=[], waiting=[{**ORDER, "symbol": symbol}])
        shown = words(c.get(f"/symbols/{symbol}").text)
        assert (
            "order for 2 shares, at most $863.10 before costs, placed 1 Dec 2026 is waiting"
            in shown
        )


def test_every_page_works_with_a_summary_from_before_the_amounts(demo_store, file):
    file.write_text(json.dumps(version_1(json.loads(file.read_bytes()))))
    with demo_client(demo_store, file) as c:
        for path in ("/trial", "/portfolio", "/proposals", "/performance", "/symbols/WIN"):
            res = c.get(path)
            assert res.status_code in (200, 404) and "None" not in main_part(res.text), path
        shown = words(c.get("/").text)
    said = (
        "Invested in HLD, now +0.31% after costs (placeholder spreads). The rest is cash: £750.00."
    )
    assert said in shown


# the mark (docs/trial.md, section 6), and no index figure ---------------------------------


def _page(store, path) -> str:
    with client_for(store, path) as c:
        res = c.get("/trial")
    assert res.status_code == 200
    return unescape(main_part(res.text))


def test_marked_orders_say_their_prices_were_later_corrected(store, file):
    said = "placed on prices later corrected"
    assert said not in _page(store, file)
    s = json.loads(file.read_bytes())
    for n, kind in enumerate(("open", "closed", "waiting", "cancelled_at_fill"), start=1):
        s[kind][0]["note"] = said
        file.write_text(json.dumps(s))
        assert _page(store, file).count(said) == n


def test_the_website_has_no_index_comparison_and_reads_the_version_live_now(store, file):
    for version in (lambda s: s, version_2):
        file.write_text(json.dumps(version(json.loads(file.read_bytes()))))
        text = _page(store, file)
        assert "HLD" in text and "index mix" not in text and "an index" not in text
