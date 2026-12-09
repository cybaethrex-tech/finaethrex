"""The token, sessions, CSRF, origin and host checks, and the response headers."""

from datetime import timedelta

import pytest

from finaethrex.api.security import CSP, SESSION_COOKIE
from tests.api.helpers import BASE, NONCE_RE, TOKEN, csrf, login, make_client, proposal_id

POST_ROUTES = {
    "/login",
    "/logout",
    "/proposals/{pid}/approve",
    "/proposals/{pid}/reject",
    "/attention/exit",
    "/setup",  # an invited person's own account setup (setup-only sessions)
}


def concrete(path, store):
    return path.replace("{pid}", str(proposal_id(store, "ACME")))


def routes(app):
    return [(r.path, m) for r in app.routes for m in getattr(r, "methods", None) or ()]


def test_the_only_state_changing_routes_are_the_known_ones(client):
    methods = routes(client.app)
    assert {p for p, m in methods if m not in ("GET", "HEAD")} == POST_ROUTES
    assert {m for _, m in methods} <= {"GET", "HEAD", "POST"}
    # Nothing can change the trading mode: no route, form field or button mentions it.
    assert not any("mode" in p or "live" in p for p, _ in methods)


def test_pages_need_a_login_when_a_token_is_set(anon, store):
    for page in ["/", "/proposals", "/attention", "/research", "/activity", "/proposals/1/trace"]:
        response = anon.get(page)
        assert response.status_code == 303 and response.headers["location"] == "/login"
    assert anon.get("/login").status_code == 200
    assert anon.get("/static/app.css").status_code == 200


def test_a_post_without_a_session_is_refused(anon, store):
    before = store.conn.total_changes
    pid = proposal_id(store, "ACME")
    for path in [f"/proposals/{pid}/approve", f"/proposals/{pid}/reject", "/attention/exit"]:
        response = anon.post(path, data={"csrf_token": "x", "symbol": "HLDB", "reason": "r"})
        assert response.status_code == 403
    assert store.conn.total_changes == before


# /setup: refused outright to a normal session; its CSRF check is in test_account_setup.
@pytest.mark.parametrize("path", sorted(POST_ROUTES - {"/login", "/setup"}))
def test_every_post_needs_the_csrf_token(client, store, path):
    url = concrete(path, store)
    before = store.conn.total_changes
    form = {"symbol": "HLDB", "reason": "Out.", "note": "n"}
    missing = client.post(url, data=form)
    wrong = client.post(url, data=dict(form, csrf_token="not-the-token"))
    assert missing.status_code == 403 and wrong.status_code == 403
    assert "security token" in missing.text
    assert store.conn.total_changes == before
    assert client.get("/").status_code == 200  # still logged in


def test_a_post_from_another_origin_is_refused(client, store):
    pid = proposal_id(store, "ACME")
    token = csrf(client)
    for headers in [{"Origin": "http://evil.example"}, {"Origin": "null"}]:
        response = client.post(
            f"/proposals/{pid}/approve", data={"csrf_token": token}, headers=headers
        )
        assert response.status_code == 403
    assert store.trace(pid).approval is None


def test_a_post_with_no_origin_falls_back_to_the_referer(client, store):
    pid = proposal_id(store, "ACME")
    token = csrf(client)
    del client.headers["Origin"]
    refused = client.post(f"/proposals/{pid}/reject", data={"csrf_token": token})
    assert refused.status_code == 403
    ok = client.post(
        f"/proposals/{pid}/reject",
        data={"csrf_token": token},
        headers={"Referer": f"{BASE}/proposals"},
    )
    assert ok.status_code == 303
    assert store.trace(pid).approval is not None


def test_read_only_without_a_token(readonly, store):
    for page in ["/", "/proposals", "/attention", "/activity", "/proposals/1/trace"]:
        response = readonly.get(page)
        assert response.status_code == 200
        assert "Read-only" in response.text
        assert "formaction" not in response.text and 'action="/attention/exit"' not in response.text
    before = store.conn.total_changes
    pid = proposal_id(store, "ACME")
    for path in [f"/proposals/{pid}/approve", "/attention/exit", "/login"]:
        assert readonly.post(path, data={"token": "", "symbol": "HLDB"}).status_code == 403
    assert store.conn.total_changes == before


def test_the_login_form_needs_its_nonce(anon):
    anon.get("/login")
    response = anon.post("/login", data={"login_nonce": "guess", "token": TOKEN})
    assert response.status_code == 403
    assert SESSION_COOKIE not in anon.cookies


def test_background_requests_do_not_make_the_open_login_form_stale(anon):
    # A browser loads /favicon.ico after the page; it once redirected to /login and
    # replaced the nonce, so the form on screen was refused.
    page = anon.get("/login")
    nonce = NONCE_RE.search(page.text).group(1)
    assert anon.get("/favicon.ico").status_code == 204
    again = anon.get("/login")  # e.g. a second tab
    assert NONCE_RE.search(again.text).group(1) == nonce
    response = anon.post("/login", data={"login_nonce": nonce, "token": TOKEN})
    assert response.status_code == 303 and response.headers["location"] == "/"


def test_a_malformed_nonce_cookie_is_replaced(anon):
    anon.cookies.set("fx_login", "short", path="/login")
    nonce = NONCE_RE.search(anon.get("/login").text).group(1)
    assert nonce != "short" and len(nonce) == 32


def test_a_wrong_token_does_not_log_in(anon):
    response = login(anon, "wrong-token-wrong-token")
    assert response.headers["location"] == "/login?result=login_failed"
    assert anon.get("/").status_code == 303


def test_repeated_failures_lock_the_login_for_a_while(anon, clock):
    for _ in range(5):
        login(anon, "wrong-token-wrong-token")
    assert login(anon).headers["location"] == "/login?result=login_failed"  # locked
    clock.set(clock.now() + timedelta(minutes=6))
    assert login(anon).headers["location"] == "/"


def test_the_session_cookie_is_httponly_and_strict(anon):
    cookie = login(anon).headers["set-cookie"]
    session_part = next(c for c in cookie.split(", fx_") if c.startswith(SESSION_COOKIE))
    assert "HttpOnly" in session_part and "SameSite=strict" in session_part
    assert TOKEN not in cookie


def test_sessions_expire(client, clock):
    clock.set(clock.now() + timedelta(hours=13))
    assert client.get("/").status_code == 303


def test_logout_ends_the_session(client):
    response = client.post("/logout", data={"csrf_token": csrf(client)})
    assert response.status_code == 303
    assert client.get("/").status_code == 303


def test_an_old_session_id_is_refused_after_logout(client, store):
    sid = client.cookies.get(SESSION_COOKIE)
    token = csrf(client)
    client.post("/logout", data={"csrf_token": token})
    client.cookies.set(SESSION_COOKIE, sid)
    pid = proposal_id(store, "ACME")
    assert client.post(f"/proposals/{pid}/approve", data={"csrf_token": token}).status_code == 403
    assert store.trace(pid).approval is None


def test_a_foreign_host_header_is_refused(store, clock):
    with make_client(store, clock) as client:
        assert client.get("/login", headers={"Host": "evil.example"}).status_code == 400


def test_every_response_carries_the_security_headers(client, anon, store):
    responses = [
        client.get("/"),
        client.get("/proposals/999"),
        client.get("/static/app.js"),
        anon.get("/"),
        anon.post("/proposals/1/approve"),
        client.post(f"/proposals/{proposal_id(store, 'ACME')}/approve", data={}),
    ]
    for response in responses:
        assert response.headers["content-security-policy"] == CSP
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["x-frame-options"] == "DENY"
        assert response.headers["cache-control"] == "no-store"
        # "no-referrer" would make browsers send "Origin: null" on every form POST.
        assert response.headers["referrer-policy"] == "same-origin"
    assert "'unsafe-inline'" not in CSP and "script-src 'self'" in CSP


def test_the_token_never_appears_in_a_page(client, store):
    pages = ["/", "/proposals", "/attention", "/research", "/activity", "/login", "/nope"]
    for page in pages:
        assert TOKEN not in client.get(page).text


def test_a_server_error_shows_nothing_of_the_cause(client, store, monkeypatch, caplog):
    def boom(*_, **__):
        raise RuntimeError(f"secret detail {TOKEN}")

    monkeypatch.setattr("finaethrex.api.workspace.home", boom)
    response = client.get("/")
    assert response.status_code == 500
    assert "secret detail" not in response.text and TOKEN not in response.text
    assert "RuntimeError" in caplog.text
    assert "secret detail" not in caplog.text and TOKEN not in caplog.text


def test_a_visitor_who_has_not_logged_in_sees_nothing_from_the_store(anon, store):
    """The login page and refusals must not show the run, its date or its status."""
    for page in ("/login", "/no-such-page"):
        text = anon.get(page).text
        assert "Data as of" not in text, page
        assert "Run #" not in text and "/research?run=" not in text, page
        assert "stub analyst" not in text, page
