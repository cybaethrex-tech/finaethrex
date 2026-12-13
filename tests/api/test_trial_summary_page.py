"""T5: the demo server's Trial page, from the summary the trial writes."""

from __future__ import annotations

import json
import re
from datetime import timedelta
from pathlib import Path

import pytest

from finaethrex.api import FixedClock
from finaethrex.api.main import build
from finaethrex.api.security import DashboardConfigError
from finaethrex.trial.summary import make_summary
from finaethrex.trial.view import NOTICE
from tests.api.helpers import login, make_client
from tests.trial.test_trial_summary import a_view
from tests.trial.test_trial_t2 import NOW
from tests.trial.test_trial_t3 import WED

CONFIG = Path(__file__).resolve().parents[2] / "config"


@pytest.fixture
def file(tmp_path):
    path = tmp_path / "trial-summary.json"
    path.write_bytes(
        make_summary(a_view(), made_on=WED, earlier=((a_view(open=(), closed=()), WED),))
    )
    return path


def client_for(store, path, now=NOW):
    client = make_client(store, FixedClock(now), read_only=True, trial_summary_file=path)
    assert login(client).status_code == 303
    return client


def main_part(html: str) -> str:
    return re.search(r"<main.*?</main>", html, flags=re.S).group(0)


def test_the_page_shows_no_money_but_the_trial_s_own_cash_and_cost(store, file):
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


# the demo account, labelled beside the trial ------------------------------------------------

LABEL = "Demo account (not the trial; no trades placed)"


@pytest.fixture
def demo_store():
    """A run of the pipeline on the sample: a £100,000 account, proposals, no trade."""
    from tests.pipeline.helpers import new_store, run

    store = new_store()
    run(store)
    yield store
    store.conn.close()


ACCOUNT_PAGES = ("/", "/portfolio", "/performance", "/proposals", "/proposals/1")


def test_every_page_with_the_demo_account_s_figures_says_whose_they_are(demo_store, file):
    with client_for(demo_store, file) as c:
        for path in ACCOUNT_PAGES:
            res = c.get(path)
            assert res.status_code == 200 and LABEL in res.text, path
            assert "£100,000" not in res.text.split(LABEL)[0], path  # never before its label


def test_home_and_performance_start_with_the_trial(demo_store, file):
    with client_for(demo_store, file) as c:
        for path in ("/", "/performance"):
            text = main_part(c.get(path).text)
            assert text.index("Simulated paper trial") < text.index(LABEL), path
            assert NOTICE in text and "+1.25%" in text and 'href="/trial"' in text
            headings = re.findall(r"<h2[^>]*>(.*?)</h2>", text)
            assert headings[0] == "Simulated paper trial", path


def test_the_trial_card_says_when_there_is_no_summary(demo_store, tmp_path):
    with client_for(demo_store, tmp_path / "none.json") as c:
        assert "No summary has been written yet." in c.get("/").text


def test_without_a_trial_nothing_is_relabelled(demo_store):
    client = make_client(demo_store, FixedClock(NOW), read_only=True)
    assert login(client).status_code == 303
    with client as c:
        for path in ACCOUNT_PAGES:
            assert "Demo account" not in c.get(path).text, path


def test_no_trades_placed_is_checked_not_assumed():
    import sqlite3
    from types import SimpleNamespace

    from finaethrex.api.trial_summary import demo_account_label

    conn = sqlite3.connect(":memory:")
    conn.executescript("CREATE TABLE orders (id); CREATE TABLE fills (id);")
    store = SimpleNamespace(conn=conn)
    assert demo_account_label(store) == LABEL
    conn.execute("INSERT INTO orders VALUES (1)")
    assert demo_account_label(store) == "Demo account (not the trial)"


def test_the_trial_page_shows_none_of_the_demo_store_s_run_facts(demo_store, file):
    """The demo store's run date, number and stub-analyst banner are not the trial's."""
    with client_for(demo_store, file) as c:
        trial, home = c.get("/trial").text, c.get("/").text
    for text in ("STUB ANALYST", "Data as of", 'href="/research?run=', "sample data"):
        assert text in home and text not in trial, text
    assert "Demo data as of" in home  # elsewhere the top bar says whose date it is
