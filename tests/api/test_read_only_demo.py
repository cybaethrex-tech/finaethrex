"""``--read-only``: a demo that shows everything and changes nothing.

Every state-changing request is refused except logging in and out; the Approve, Reject
and exit controls are not shown; the top bar says "Read-only demo"."""

import re

import pytest
from fastapi.routing import APIRoute

from finaethrex.api.main import main
from tests.api.helpers import TOKEN, csrf, login, make_client, proposal_id
from tests.api.test_main import CONFIG

ALLOWED = {"/login", "/logout"}


@pytest.fixture
def demo(store, clock):
    with make_client(store, clock, read_only=True) as client:
        assert login(client).status_code == 303
        yield client


def post_routes(client) -> list[str]:
    return sorted(
        r.path
        for r in client.app.routes
        if isinstance(r, APIRoute) and "POST" in r.methods and r.path not in ALLOWED
    )


def test_the_demo_has_post_routes_to_refuse(demo):
    assert {"/proposals/{pid}/approve", "/proposals/{pid}/reject", "/attention/exit"} <= set(
        post_routes(demo)
    )


def test_every_post_but_login_and_logout_is_refused(demo, store):
    pid = proposal_id(store, "ACME")
    token = csrf(demo)
    before = store.conn.execute("SELECT count(*) FROM approvals").fetchone()
    for path in post_routes(demo):
        url = path.replace("{pid}", str(pid))
        form = {"csrf_token": token, "symbol": "HLDB", "reason": "Out.", "note": "x"}
        response = demo.post(url, data=form)
        assert response.status_code == 403, url
        assert "Read-only demo" in response.text, url
    assert store.conn.execute("SELECT count(*) FROM approvals").fetchone() == before
    assert store.conn.execute(
        "SELECT count(*) FROM proposals WHERE source = 'manual'"
    ).fetchone() == (0,)


def test_logout_still_works(demo):
    response = demo.post("/logout", data={"csrf_token": csrf(demo)})
    assert response.status_code == 303
    assert demo.get("/").status_code == 303  # back to the login page


def test_the_controls_are_hidden_and_the_label_shown(demo, store):
    pid = proposal_id(store, "ACME")
    for page in (demo.get("/proposals").text, demo.get(f"/proposals/{pid}").text):
        assert "Read-only demo" in page
        assert "/approve" not in page and "/reject" not in page
    attention = demo.get("/attention").text
    assert 'action="/attention/exit"' not in attention
    assert re.search(r'class="[^"]*demo[^"]*"[^>]*>Read-only demo<', demo.get("/").text)


def test_the_login_page_still_asks_for_the_token(store, clock):
    with make_client(store, clock, read_only=True) as client:
        page = client.get("/login").text
        assert 'name="token"' in page and "No token is configured" not in page


def test_without_the_flag_the_controls_are_there(client, store):
    pid = proposal_id(store, "ACME")
    page = client.get(f"/proposals/{pid}").text
    assert "Read-only demo" not in page and f"/proposals/{pid}/approve" in page


def test_main_takes_the_flag(monkeypatch, tmp_path):
    monkeypatch.setenv("FINAETHREX_DASHBOARD_TOKEN", TOKEN)
    started = {}
    monkeypatch.setattr("uvicorn.run", lambda app, **k: started.update(app=app))
    assert main(["--db", str(tmp_path / "x.db"), "--config-dir", str(CONFIG), "--read-only"]) == 0
    from fastapi.testclient import TestClient

    origin = {"Origin": "http://127.0.0.1"}
    app = started["app"]
    with TestClient(app, base_url="http://127.0.0.1", headers=origin, follow_redirects=False) as c:
        assert login(c).status_code == 303
        r = c.post("/attention/exit", data={"csrf_token": csrf(c, "/attention")})
        assert r.status_code == 403
