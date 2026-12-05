"""A stub run is unmistakable on every page about it; a failed run cannot be approved."""

from dataclasses import replace
from datetime import timedelta

import pytest

from finaethrex.api import FixedClock
from finaethrex.pipeline import StepFailed, WeeklyRun
from tests.api.helpers import login, make_client, post, seeded_store
from tests.pipeline.helpers import Ticker, new_store, run, stub_client

BANNER = "STUB ANALYST: not real AI output"


class FakeLive:
    """A non-stub client for a 'live' run without the network: the stub's answers under
    a real model name."""

    def __init__(self):
        self.stub = stub_client()

    def complete(self, request):
        return replace(self.stub.complete(request), model="claude-opus-5-5")


def client_for(store, at):
    client = make_client(store, FixedClock(at + timedelta(minutes=5)))
    assert login(client).status_code == 303
    return client


def run_pages(store, run_id: int) -> list[str]:
    pid = store.get_proposals(run_id)[0].id
    return [
        "/",
        f"/proposals?run={run_id}",
        f"/proposals/{pid}",
        f"/proposals/{pid}/trace",
        "/attention",
        f"/research?run={run_id}&q=QVRN",
        "/symbols/QVRN",
        "/portfolio",
        "/performance",
        "/activity",
    ]


@pytest.fixture
def stub_store():
    store = new_store()
    run(store)
    yield store
    store.conn.close()


def test_every_page_of_a_stub_run_shows_the_banner(stub_store):
    with client_for(stub_store, stub_store.get_run(1).finished_at) as client:
        for path in run_pages(stub_store, 1):
            page = client.get(path)
            assert page.status_code == 200, path
            assert BANNER in page.text, path
            assert 'id="stub-banner"' in page.text, path
        activity = client.get("/activity").text
        assert "with the stub analyst" in activity


def test_a_live_pipeline_run_has_no_banner():
    store = new_store()
    run(store, analyst="live", llm=FakeLive())
    assert store.get_pipeline_run(1).analyst == "live"
    with client_for(store, store.get_run(1).finished_at) as client:
        for path in [*run_pages(store, 1), "/activity"]:
            page = client.get(path)
            assert page.status_code == 200, path
            assert BANNER not in page.text, path
            assert "with the stub analyst" not in page.text, path


def test_the_seeded_demo_run_has_no_banner():
    store = seeded_store()
    with client_for(store, store.get_run(1).finished_at) as client:
        for path in ("/", "/proposals", "/attention", "/activity"):
            assert BANNER not in client.get(path).text, path


def test_banner_follows_the_run_not_the_latest_run(stub_store):
    """A later live run does not hide that run 1 was a stub, and vice versa."""
    clock = Ticker(stub_store.get_run(1).finished_at)
    run(stub_store, rerun=True, analyst="live", llm=FakeLive(), clock=clock)
    with client_for(stub_store, stub_store.get_run(2).finished_at) as client:
        assert BANNER in client.get("/proposals?run=1").text
        assert BANNER not in client.get("/proposals?run=2").text
        assert BANNER not in client.get("/").text  # the overview shows the latest: live


def test_a_proposal_from_a_failed_run_is_refused_with_a_message(monkeypatch):
    store = new_store()

    def boom(self):
        raise RuntimeError("disk full")

    monkeypatch.setattr(WeeklyRun, "finish", boom)
    with pytest.raises(StepFailed):
        run(store)
    pid = store.get_proposals(1)[0].id
    with client_for(store, store.get_run(1).finished_at) as client:
        page = client.get(f"/proposals/{pid}").text
        assert "failed at step <strong>finish</strong>" in page
        assert "nothing from it can be approved" in page.lower()
        assert f'formaction="/proposals/{pid}/approve"' not in page  # no approve button
        response = post(client, f"/proposals/{pid}/approve")
        assert response.status_code == 200
        assert "comes from a run that did not succeed" in response.text
    assert store.trace(pid).approval is None


def test_the_dashboard_uses_the_stub_modules_model_name():
    """One definition: if the stub's model name changes, the banner still follows it."""
    import inspect

    from finaethrex.analyst import stub
    from finaethrex.api import queries

    assert queries.STUB_MODEL is stub.STUB_MODEL
    assert "STUB_MODEL =" not in inspect.getsource(queries)
