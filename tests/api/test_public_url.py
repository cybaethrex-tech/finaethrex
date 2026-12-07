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


def proxied(store, clock, *, origin=PUBLIC, host="finaethrex.example.com", public=PUBLIC):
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
        app, base_url=f"http://{host}", headers={"Origin": origin}, follow_redirects=False
    )


def cookie(response, name):
    """A cookie's value from Set-Cookie. The test client, talking plain http to the app
    as the proxy does, will not send a Secure cookie back; the browser, on https, does."""
    match = re.search(rf"{name}=([^;]+)", response.headers.get("set-cookie", ""))
    return match.group(1)


def log_in(client):
    page = client.get("/login")
    assert page.status_code == 200, page.status_code
    nonce = cookie(page, LOGIN_COOKIE)
    return client.post(
        "/login",
        data={"login_nonce": nonce, "token": TOKEN},
        headers={"Cookie": f"{LOGIN_COOKIE}={nonce}"},
    )


@pytest.mark.parametrize(
    "url",
    ["https://finaethrex.example.com", "https://finaethrex.example.com:8443"],
)
def test_a_plain_https_origin_is_accepted(url):
    assert check_public_url(url) == url


@pytest.mark.parametrize(
    "url",
    [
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
