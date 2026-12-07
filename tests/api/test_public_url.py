"""Serving behind an HTTPS reverse proxy at a public address (``--public-url``).

The app still listens on 127.0.0.1; the proxy (Caddy) terminates HTTPS and passes the
browser's Host through. The app trusts exactly that one public origin: its host is
allowed, and a form post must come from ``https://<that host>`` and be addressed to it.
The session cookie is then marked Secure. A public URL needs the login token, so the
portal is never readable by anyone who finds the address.
"""

import re

import pytest
from fastapi.testclient import TestClient

from finaethrex.account import SnapshotAccountProvider
from finaethrex.api import create_app
from finaethrex.api.main import main
from finaethrex.api.security import (
    LOGIN_COOKIE,
    SESSION_COOKIE,
    DashboardConfigError,
    check_public_url,
)
from tests.api.helpers import LIMITS, PAPER, TOKEN, ZONE
from tests.api.test_main import CONFIG

PUBLIC = "https://finaethrex.example.com"


def proxied(
    store, clock, *, origin=PUBLIC, host="finaethrex.example.com", public=PUBLIC, peer="127.0.0.1"
):
    """A client as the app sees it behind the proxy: plain http to it, the browser's
    Host and Origin passed through."""
    app = create_app(
        store,
        limits=LIMITS,
        mode=PAPER,
        account=SnapshotAccountProvider(store, ZONE),
        clock=clock,
        token=TOKEN,
        public_url=public,
    )
    return TestClient(
        app,
        base_url=f"http://{host}",
        headers={"Origin": origin},
        follow_redirects=False,
        client=(peer, 50000),
    )


def cookie(response, name):
    """A cookie's value from Set-Cookie. The test client, talking plain http to the app
    as the proxy does, will not send a Secure cookie back; the browser, on https, does."""
    match = re.search(rf"{name}=([^;]+)", response.headers.get("set-cookie", ""))
    return match.group(1)


def log_in(client, token=TOKEN, visitor=None, sent=None):
    """Log in as the browser would. ``visitor`` is the address the proxy sets in
    X-Real-IP (Caddy: ``header_up X-Real-IP {remote_host}``); ``sent`` is any header the
    visitor wrote itself."""
    headers = dict(sent or {})
    if visitor is not None:
        headers["X-Real-IP"] = visitor
    page = client.get("/login", headers=headers)
    assert page.status_code == 200, page.status_code
    nonce = cookie(page, LOGIN_COOKIE)
    return client.post(
        "/login",
        data={"login_nonce": nonce, "token": token},
        headers={"Cookie": f"{LOGIN_COOKIE}={nonce}", **headers},
    )


def failed(response) -> bool:
    return response.headers["location"] == "/login?result=login_failed"


@pytest.mark.parametrize(
    "url",
    ["https://finaethrex.example.com", "https://finaethrex.example.com:8443"],
)
def test_a_plain_https_origin_is_accepted(url):
    assert check_public_url(url) == url


@pytest.mark.parametrize(
    "url",
    [
        "https://finaethrex.example.com:443",  # the browser sends no port: never matches
        "https://finaethrex.example.com:",
        "https://Finaethrex.Example.com",  # the browser sends lowercase: never matches
        "http://finaethrex.example.com",
        "https://finaethrex.example.com/",
        "https://finaethrex.example.com/app",
        "https://finaethrex.example.com?x=1",
        "https://user@finaethrex.example.com",
        "https://",
        "finaethrex.example.com",
        "https://*.example.com",
    ],
)
def test_anything_but_a_bare_https_origin_is_refused(url):
    with pytest.raises(DashboardConfigError, match="--public-url"):
        check_public_url(url)


def test_a_public_url_needs_the_token(monkeypatch, tmp_path, capsys):
    monkeypatch.delenv("FINAETHREX_DASHBOARD_TOKEN", raising=False)
    monkeypatch.setattr("uvicorn.run", lambda *a, **k: pytest.fail("started"))
    argv = ["--db", str(tmp_path / "x.db"), "--config-dir", str(CONFIG), "--public-url", PUBLIC]
    assert main(argv) == 2
    assert "FINAETHREX_DASHBOARD_TOKEN" in capsys.readouterr().err


def test_main_passes_the_public_url_and_still_listens_on_loopback(monkeypatch, tmp_path):
    monkeypatch.setenv("FINAETHREX_DASHBOARD_TOKEN", TOKEN)
    started = {}
    monkeypatch.setattr("uvicorn.run", lambda app, **k: started.update(k, app=app))
    argv = ["--db", str(tmp_path / "x.db"), "--config-dir", str(CONFIG), "--public-url", PUBLIC]
    assert main(argv) == 0
    assert started["host"] == "127.0.0.1"
    with TestClient(started["app"], base_url="http://finaethrex.example.com") as c:
        assert c.get("/login").status_code == 200


def test_login_works_through_the_proxy(store, clock):
    with proxied(store, clock) as client:
        response = log_in(client)
        assert response.status_code == 303
        assert "Secure" in response.headers["set-cookie"]
        assert "HttpOnly" in response.headers["set-cookie"]
        session = cookie(response, SESSION_COOKIE)
        page = client.get("/proposals", headers={"Cookie": f"{SESSION_COOKIE}={session}"})
        assert page.status_code == 200 and "Recommendations" in page.text


def test_the_login_page_cookie_is_secure_too(store, clock):
    with proxied(store, clock) as client:
        assert "Secure" in client.get("/login").headers["set-cookie"]


def test_without_a_public_url_the_public_host_is_refused(store, clock):
    with proxied(store, clock, public=None) as client:
        assert client.get("/login").status_code == 400


def test_a_post_from_another_site_is_refused(store, clock):
    with proxied(store, clock, origin="https://evil.example.net") as client:
        assert log_in(client).status_code == 403


def test_a_post_from_the_public_origin_over_http_is_refused(store, clock):
    with proxied(store, clock, origin="http://finaethrex.example.com") as client:
        assert log_in(client).status_code == 403


def test_another_host_is_refused(store, clock):
    with proxied(store, clock, host="other.example.com") as client:
        assert client.get("/login").status_code == 400


def test_on_loopback_the_cookie_is_not_marked_secure(client):
    from tests.api.helpers import login

    assert "Secure" not in login(client).headers["set-cookie"]


def test_a_public_url_needs_the_app_on_loopback(monkeypatch, tmp_path, capsys):
    """Otherwise the app is reachable directly over plain http, skipping the proxy."""
    monkeypatch.setenv("FINAETHREX_DASHBOARD_TOKEN", TOKEN)
    monkeypatch.setattr("uvicorn.run", lambda *a, **k: pytest.fail("started"))
    db = tmp_path / "x.db"
    argv = ["--db", str(db), "--config-dir", str(CONFIG), "--public-url", PUBLIC]
    assert main([*argv, "--host", "0.0.0.0"]) == 2
    assert "127.0.0.1" in capsys.readouterr().err


def test_create_app_checks_the_public_url_itself(store, clock):
    with pytest.raises(DashboardConfigError, match="--public-url"):
        proxied(store, clock, public="https://")


def test_one_visitor_failing_does_not_lock_out_another(store, clock):
    """Behind the proxy, failures are counted per visitor (the address Caddy forwards)."""
    with proxied(store, clock) as client:
        for _ in range(6):
            assert failed(log_in(client, "wrong-token-wrong-token", visitor="203.0.113.9"))
        assert failed(log_in(client, visitor="203.0.113.9"))  # locked, even with the token
        assert log_in(client, visitor="198.51.100.7").headers["location"] == "/"


def test_the_locked_visitor_gets_in_again_after_the_lockout(store, clock):
    from datetime import timedelta

    with proxied(store, clock) as client:
        for _ in range(5):
            log_in(client, "wrong-token-wrong-token", visitor="203.0.113.9")
        assert failed(log_in(client, visitor="203.0.113.9"))
        clock.set(clock.now() + timedelta(minutes=6))
        assert log_in(client, visitor="203.0.113.9").headers["location"] == "/"


WRONG = "wrong-token-wrong-token"


def test_a_header_the_visitor_sends_cannot_dodge_the_count(store, clock):
    """Through the proxy the count follows X-Real-IP, which Caddy sets; a visitor's own
    X-Forwarded-For, however it changes, is never read."""
    with proxied(store, clock) as client:
        for i in range(5):
            spoof = {"X-Forwarded-For": f"10.0.0.{i}"}
            log_in(client, WRONG, visitor="203.0.113.9", sent=spoof)
        assert failed(log_in(client, visitor="203.0.113.9", sent={"X-Forwarded-For": "10.9.9.9"}))


def test_a_header_the_visitor_sends_cannot_reset_the_count(store, clock):
    with proxied(store, clock) as client:
        for _ in range(4):
            log_in(client, WRONG, visitor="203.0.113.9")
        log_in(client, WRONG, visitor="203.0.113.9", sent={"X-Forwarded-For": "198.51.100.7"})
        assert failed(log_in(client, visitor="203.0.113.9"))


def test_a_request_reaching_the_app_directly_is_counted_by_its_connection(store, clock):
    """Not from the proxy on 127.0.0.1: any client address it claims is ignored."""
    with proxied(store, clock, peer="192.0.2.50") as client:
        for i in range(5):
            log_in(client, WRONG, visitor=f"203.0.113.{i}")
        assert failed(log_in(client, visitor="198.51.100.7"))
    with proxied(store, clock, peer="192.0.2.51") as other:
        assert other_ok(log_in(other))


def other_ok(response) -> bool:
    return response.headers["location"] == "/"


def test_from_the_proxy_without_an_address_counts_as_the_proxy_itself(store, clock):
    with proxied(store, clock) as client:
        for _ in range(5):
            log_in(client, WRONG)
        assert failed(log_in(client))
        assert other_ok(log_in(client, visitor="198.51.100.7"))


def test_two_client_addresses_from_the_proxy_are_not_trusted(store, clock):
    """Caddy sets exactly one; two means the header did not come from it alone."""
    with proxied(store, clock) as client:
        for i in range(5):
            headers = [("X-Real-IP", f"203.0.113.{i}"), ("X-Real-IP", "198.51.100.1")]
            page = client.get("/login")
            nonce = cookie(page, LOGIN_COOKIE)
            client.post(
                "/login",
                data={"login_nonce": nonce, "token": WRONG},
                headers=[("Cookie", f"{LOGIN_COOKIE}={nonce}"), *headers],
            )
        assert failed(log_in(client))  # all five were counted as the proxy itself


def test_many_addresses_failing_slow_every_login(store, clock):
    """Past 50 failures in 10 minutes across all visitors, one attempt is let through
    every 10 seconds, whoever makes it; the right token then still gets in."""
    from datetime import timedelta

    with proxied(store, clock) as client:
        for i in range(50):
            assert failed(log_in(client, WRONG, visitor=f"203.0.{i // 4}.{i % 4}"))
        first = log_in(client, visitor="198.51.100.7")
        assert first.headers["location"] == "/login?result=login_slowed"
        clock.set(clock.now() + timedelta(seconds=11))
        assert other_ok(log_in(client, visitor="198.51.100.7"))
        assert log_in(client, WRONG, visitor="198.51.100.8").headers["location"] == (
            "/login?result=login_slowed"
        )


def test_below_the_ceiling_logins_are_not_slowed(store, clock):
    with proxied(store, clock) as client:
        for i in range(49):
            log_in(client, WRONG, visitor=f"203.0.{i // 4}.{i % 4}")
        assert other_ok(log_in(client, visitor="198.51.100.7"))


def test_the_ceiling_forgets_failures_after_10_minutes(store, clock):
    from datetime import timedelta

    with proxied(store, clock) as client:
        for i in range(50):
            log_in(client, WRONG, visitor=f"203.0.{i // 4}.{i % 4}")
        clock.set(clock.now() + timedelta(minutes=11))
        assert other_ok(log_in(client, visitor="198.51.100.7"))


def test_the_slowed_message_is_shown(store, clock):
    with proxied(store, clock) as client:
        for i in range(50):
            log_in(client, WRONG, visitor=f"203.0.{i // 4}.{i % 4}")
        page = client.get("/login?result=login_slowed")
        assert "Too many failed logins" in page.text


def test_a_public_url_needs_a_token_in_create_app_too(store, clock):
    from finaethrex.account import SnapshotAccountProvider

    with pytest.raises(DashboardConfigError, match="DASHBOARD_TOKEN"):
        create_app(
            store,
            limits=LIMITS,
            mode=PAPER,
            account=SnapshotAccountProvider(store, ZONE),
            clock=clock,
            token=None,
            public_url=PUBLIC,
        )


def test_on_loopback_with_a_public_url_the_cookie_is_not_secure(store, clock):
    """Reached through an SSH tunnel at http://127.0.0.1, the login must still work."""
    with proxied(store, clock, host="127.0.0.1", origin="http://127.0.0.1") as client:
        response = log_in(client)
        assert other_ok(response)
        assert "Secure" not in response.headers["set-cookie"]


def test_logout_clears_the_secure_cookie_with_matching_attributes(store, clock):
    with proxied(store, clock) as client:
        session = cookie(log_in(client), SESSION_COOKIE)
        headers = {"Cookie": f"{SESSION_COOKIE}={session}"}
        page = client.get("/proposals", headers=headers)
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
        out = client.post("/logout", data={"csrf_token": csrf}, headers=headers)
        cleared = out.headers["set-cookie"]
        assert SESSION_COOKIE in cleared and "Secure" in cleared and "HttpOnly" in cleared
