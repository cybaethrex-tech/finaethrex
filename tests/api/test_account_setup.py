"""Invites, part B (owner, 9 Dec 2026): the invited person sets up their own account on
the site.

They sign in with their username and the temporary password, leaving the code box
empty. That gives a setup-only session (15 minutes) that can open /setup and nothing
else. /setup shows an authenticator key made on the server, as a QR code and as text;
the person chooses their own password and types a code from the app. The site then
makes one narrow write to the accounts file: that pending account, with that invite,
becomes *awaiting approval*. The setup session ends there, and the account signs in only
after the owner runs ``enable``.
"""

import re
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from finaethrex.account import SnapshotAccountProvider
from finaethrex.api import FixedClock, create_app
from finaethrex.api.accounts import (
    INVITE_TTL,
    AccountBook,
    complete_setup,
    read_entries,
)
from finaethrex.api.format import stamp
from finaethrex.api.login_account import hash_password, totp, verify_password
from finaethrex.api.security import (
    ACCOUNT_LOCKOUT,
    MAX_FAILURES,
    SESSION_COOKIE,
    SETUP_TTL,
    Sessions,
)
from finaethrex.store import SignInResult
from tests.api.helpers import LIMITS, NOW, PAPER, ZONE, proposal_id
from tests.api.test_account_invites import TEMP, invite, rows
from tests.api.test_account_invites import accounts as accounts  # noqa: F401 - a fixture
from tests.api.test_account_invites import db as db  # noqa: F401 - a fixture
from tests.api.test_accounts import PASSWORD, cli, code

NEW_PASSWORD = "a long one of my own choosing"
HASH = hash_password("another long password")  # for calling the narrow write directly
KEY = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"
KEY_RE = re.compile(r'data-key="([A-Z2-7]+)"')
CSRF_RE = re.compile(r'name="csrf_token" value="([^"]+)"')


def client_for(store, path, *, read_only=False, clock=None, crypto=None):
    app = create_app(
        store,
        limits=LIMITS,
        mode=PAPER,
        account=SnapshotAccountProvider(store, ZONE),
        clock=clock or FixedClock(NOW),
        token=None,
        login_account=AccountBook.load(path),
        read_only=read_only,
        crypto=crypto,
    )
    return TestClient(
        app, base_url="http://127.0.0.1", headers={"Origin": "http://127.0.0.1"},
        follow_redirects=False,
    )  # fmt: skip


def sign_in(client, user, password, code=""):
    page = client.get("/login")
    nonce = re.search(r'name="login_nonce" value="([^"]+)"', page.text).group(1)
    return client.post(
        "/login",
        data={"login_nonce": nonce, "username": user, "password": password, "code": code},
    )


def setup_page(client):
    page = client.get("/setup")
    assert page.status_code == 200
    return page, KEY_RE.search(page.text).group(1), CSRF_RE.search(page.text).group(1)


def finish(client, key, token, *, password=NEW_PASSWORD, again=None, when=NOW, typed=None):
    return client.post(
        "/setup",
        data={
            "csrf_token": token,
            "password": password,
            "password_again": password if again is None else again,
            "code": typed if typed is not None else totp(key, int(when.timestamp()) // 30),
        },
    )


def results(store):
    return [(r.username, r.result) for r in reversed(store.sign_ins())]


@pytest.fixture
def invited(accounts, db):  # noqa: F811
    """alice and bob enabled; dora invited with TEMP."""
    assert invite(accounts, db, "dora")[0] == 0
    return accounts


# signing in with the temporary password -------------------------------------------------


def test_the_temporary_password_with_an_empty_code_starts_setup(store, invited):
    with client_for(store, invited) as c:
        response = sign_in(c, "dora", TEMP)
        assert response.status_code == 303 and response.headers["location"] == "/setup"
        cookie = response.headers["set-cookie"]
        assert f"Max-Age={int(SETUP_TTL.total_seconds())}" in cookie
    assert SETUP_TTL == timedelta(minutes=15)
    assert rows(invited)["dora"]["invite_used"] is True  # used up at the first sign-in
    assert results(store) == [("dora", SignInResult.SETUP_STARTED)]


@pytest.mark.parametrize("typed", [TEMP.upper(), TEMP.replace("-", ""), TEMP.replace("-", " ")])
def test_the_temporary_password_may_be_typed_loosely(store, invited, typed):
    with client_for(store, invited) as c:
        assert sign_in(c, "dora", typed).headers["location"] == "/setup"


def test_the_temporary_password_works_once(store, invited):
    with client_for(store, invited) as c:
        assert sign_in(c, "dora", TEMP).headers["location"] == "/setup"
    with client_for(store, invited) as c:
        response = sign_in(c, "dora", TEMP)
        assert response.headers["location"] == "/login?result=login_failed"


def test_an_expired_or_used_temporary_password_is_refused_like_a_wrong_one(store, invited, db):
    """Same redirect, same message, same record, same count: nothing tells a guesser the
    password was once right."""
    late = FixedClock(NOW + INVITE_TTL + timedelta(seconds=1))
    answers = []
    with client_for(store, invited, clock=late) as c:
        answers.append(sign_in(c, "dora", TEMP).headers["location"])
        answers.append(sign_in(c, "dora", "wrong-wrong-wrong-wrong").headers["location"])
    invite(invited, db, "erin", temp="aaaaa-bbbbb-ccccc-ddddd")
    with client_for(store, invited) as c:
        sign_in(c, "erin", "aaaaa-bbbbb-ccccc-ddddd")
    with client_for(store, invited) as c:
        answers.append(sign_in(c, "erin", "aaaaa-bbbbb-ccccc-ddddd").headers["location"])
    assert set(answers) == {"/login?result=login_failed"}
    refused = [r for r in results(store) if r[1] == SignInResult.REFUSED]
    assert sorted(refused) == [("dora", "refused"), ("dora", "refused"), ("erin", "refused")]


def test_an_expired_invite_is_never_marked_used(store, invited):
    late = FixedClock(NOW + INVITE_TTL)
    with client_for(store, invited, clock=late) as c:
        sign_in(c, "dora", TEMP)
    assert rows(invited)["dora"]["invite_used"] is False


def test_a_wrong_temporary_password_does_not_use_up_the_invite(store, invited):
    with client_for(store, invited) as c:
        sign_in(c, "dora", "wrong-wrong-wrong-wrong")
        assert rows(invited)["dora"]["invite_used"] is False
        assert sign_in(c, "dora", TEMP).headers["location"] == "/setup"


def test_an_empty_code_never_helps_an_enabled_account(store, invited):
    """Owner's addition 3: the right password and an empty code is refused, and counted
    as a failure towards the account's lock."""
    with client_for(store, invited) as c:
        for _ in range(MAX_FAILURES):
            response = sign_in(c, "alice", PASSWORD, "")
            assert response.headers["location"] == "/login?result=login_failed"
    assert results(store) == [("alice", "refused")] * MAX_FAILURES
    sessions = Sessions(None, FixedClock(NOW), AccountBook.load(invited))
    for i in range(MAX_FAILURES):
        sessions.login({"username": "alice", "password": PASSWORD, "code": ""}, f"v{i}")
    right = {"username": "alice", "password": PASSWORD, "code": code("alice")}
    assert sessions.login(right, "elsewhere") is None  # the empty codes locked it
    assert sessions.last_result == "account_locked"


def test_an_empty_code_never_helps_an_awaiting_account(store, invited):
    with client_for(store, invited) as c:
        sign_in(c, "dora", TEMP)
        _, key, token = setup_page(c)
        assert "awaiting" in finish(c, key, token).text
    with client_for(store, invited) as c:
        for password in (NEW_PASSWORD, TEMP):
            response = sign_in(c, "dora", password, "")
            assert response.headers["location"] == "/login?result=login_failed"
        right = sign_in(c, "dora", NEW_PASSWORD, totp(key, int(NOW.timestamp()) // 30))
        assert right.headers["location"] == "/login?result=login_failed"  # not yet enabled


def test_a_pending_account_is_locked_like_any_other(store, invited):
    sessions = Sessions(None, FixedClock(NOW), AccountBook.load(invited))
    for i in range(MAX_FAILURES):
        sessions.login({"username": "dora", "password": "wrong", "code": ""}, f"v{i}")
    assert sessions.login({"username": "dora", "password": TEMP, "code": ""}, "x") is None
    assert sessions.last_result == "account_locked"
    assert rows(invited)["dora"]["invite_used"] is False  # the lock refused it unread
    assert ACCOUNT_LOCKOUT > timedelta(0)


def test_the_temporary_password_never_signs_in_to_the_dashboard(store, invited):
    with client_for(store, invited) as c:
        sign_in(c, "dora", TEMP)
        for path in ("/", "/proposals", "/portfolio", "/activity", "/login"):
            response = c.get(path)
            assert response.status_code == 303 and response.headers["location"] == "/setup"


# the setup-only session -----------------------------------------------------------------


def test_a_setup_session_can_post_nothing_but_setup_and_logout(store, invited):
    with client_for(store, invited) as c:
        sign_in(c, "dora", TEMP)
        _, _, token = setup_page(c)
        pid = proposal_id(store, "ACME")
        for path in (f"/proposals/{pid}/approve", "/attention/exit", "/login"):
            response = c.post(path, data={"csrf_token": token})
            assert response.status_code == 403
        assert store.conn.execute("SELECT count(*) FROM approvals").fetchone()[0] == 0


def test_a_setup_session_cannot_be_turned_into_a_normal_one(store, invited):
    """Owner's addition 4: no route upgrades it, and it ends when its time is up."""
    clock = FixedClock(NOW)
    with client_for(store, invited, clock=clock) as c:
        sign_in(c, "dora", TEMP)
        session_id = c.cookies.get(SESSION_COOKIE)
        # No sign-in is taken while in setup ...
        refused = c.post("/login", data={"username": "alice", "password": PASSWORD})
        assert refused.status_code == 403 and "finish setting up" in refused.text
        assert c.get("/").headers["location"] == "/setup"
        clock.set(NOW + SETUP_TTL)
        # ... and the session itself expires after SETUP_TTL, not SESSION_TTL.
        assert c.get("/setup").headers["location"] == "/login"
    assert session_id


def test_a_setup_post_needs_the_session_s_csrf_token_and_this_origin(store, invited):
    with client_for(store, invited) as c:
        sign_in(c, "dora", TEMP)
        _, key, token = setup_page(c)
        assert finish(c, key, "not-the-token").status_code == 403
        foreign = c.post(
            "/setup",
            data={"csrf_token": token, "password": NEW_PASSWORD, "password_again": NEW_PASSWORD,
                  "code": totp(key, int(NOW.timestamp()) // 30)},
            headers={"Origin": "http://evil.example"},
        )  # fmt: skip
        assert foreign.status_code == 403
    assert rows(invited)["dora"]["state"] == "pending"


# What a setup-only session may reach (owner, 9 Dec 2026): nothing else, ever.
EXEMPT = {"/setup", "/logout", "/favicon.ico"}
METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS")
# A sample value for each path parameter, so every route is requested for real.
PARAMS = {"pid": "1", "symbol": "ACME", "pair": "BTC-GBP"}


def _every_route(app):
    """Every path the app answers, from its own route table: a route added later is
    walked too. Fails on anything the walk does not know how to request."""
    from starlette.routing import Mount, Route

    paths = []
    for route in app.routes:
        if isinstance(route, Mount):
            assert route.path == "/static", f"an unexpected mount: {route.path}"
            continue
        assert isinstance(route, Route), f"a route of an unknown kind: {route!r}"
        names = re.findall(r"{(\w+)(?::\w+)?}", route.path)
        unknown = set(names) - set(PARAMS)
        assert not unknown, f"{route.path}: add a sample value for {unknown} to PARAMS"
        paths.append(re.sub(r"{(\w+)(?::\w+)?}", lambda m: PARAMS[m.group(1)], route.path))
    return paths


def test_every_route_but_setup_is_closed_to_a_setup_session(store, invited, tmp_path):
    """Owner's condition on #88: walk every route the app registers (the crypto pages
    included) with a setup session: GET and HEAD go back to /setup, every other method
    is refused, whatever the route. Only /setup, /logout, /favicon.ico and /static/ are
    exempt."""
    from tests.api.test_crypto_pages import section

    with client_for(store, invited, crypto=section(tmp_path, None)) as c:
        sign_in(c, "dora", TEMP)
        _, _, token = setup_page(c)
        paths = _every_route(c.app)
        assert {"/crypto", "/crypto/trading", "/crypto/BTC-GBP", "/symbols/ACME"} <= set(paths)
        assert "/proposals/1/trace" in paths and "/attention/exit" in paths
        # Not routes, but the guard must close them too.
        paths += ["/no-such-page", "/proposals/1/export.json", "/staticx", "/setupx"]
        walked = 0
        for path in paths:
            if path in EXEMPT:
                continue
            for method in METHODS:
                response = c.request(method, path, data={"csrf_token": token})
                walked += 1
                if method in ("GET", "HEAD"):
                    assert response.status_code == 303, (method, path, response.status_code)
                    assert response.headers["location"] == "/setup", (method, path)
                else:
                    assert response.status_code == 403, (method, path, response.status_code)
                    assert "finish setting up" in response.text, (method, path)  # the guard's
        assert walked >= 20 * len(METHODS)
        # Still the same setup session afterwards: nothing above changed it.
        assert setup_page(c)[2] == token
    assert store.conn.execute("SELECT count(*) FROM approvals").fetchone()[0] == 0
    assert rows(invited)["dora"]["state"] == "pending"


# The methods each exempt path has: a new method on one of them fails here.
EXEMPT_METHODS = {"/setup": {"GET", "POST"}, "/logout": {"POST"}, "/favicon.ico": {"GET"}}
# What answers a request before the routes, outermost first: the host check, the guard,
# then the listings retry. One that answered a path itself (a /healthz, say) would never
# be in the route table.
MIDDLEWARE = ["TrustedHostMiddleware", "guard", "retry_listings"]


def test_the_exempt_paths_are_the_only_ones(store, invited, tmp_path):
    """The guard's own list matches the owner's: widening it fails here, as does a new
    method on an exempt path or a middleware that could answer outside the guard."""
    from starlette.routing import Route

    from finaethrex.api.account_setup import SETUP_PATHS
    from tests.api.test_crypto_pages import section

    assert set(SETUP_PATHS) == EXEMPT
    app = client_for(store, invited, crypto=section(tmp_path, None)).app
    methods: dict[str, set[str]] = {}
    for route in app.routes:
        if isinstance(route, Route) and route.path in EXEMPT:
            methods.setdefault(route.path, set()).update(route.methods or ())
    assert methods == EXEMPT_METHODS
    names = [
        m.kwargs["dispatch"].__name__ if "dispatch" in m.kwargs else m.cls.__name__
        for m in app.user_middleware
    ]
    assert names == MIDDLEWARE
    with client_for(store, invited) as c:
        sign_in(c, "dora", TEMP)
        assert c.get("/static/app.css").status_code == 200
        assert c.get("/favicon.ico").status_code == 204


def test_a_setup_page_shows_no_dashboard_data(store, invited):
    with client_for(store, invited) as c:
        sign_in(c, "dora", TEMP)
        page, _, _ = setup_page(c)
    assert "ACME" not in page.text and 'href="/proposals"' not in page.text


def test_a_normal_session_has_no_setup_page(store, invited):
    with client_for(store, invited) as c:
        sign_in(c, "alice", PASSWORD, code("alice"))
        assert c.get("/setup").headers["location"] == "/"
        token = CSRF_RE.search(c.get("/proposals").text).group(1)
        assert c.post("/setup", data={"csrf_token": token}).status_code == 403
        assert c.post("/setup", data={}).status_code == 403
    assert rows(invited)["dora"]["state"] == "pending"


def test_without_a_session_setup_sends_you_to_sign_in(store, invited):
    with client_for(store, invited) as c:
        assert c.get("/setup").headers["location"] == "/login"
        assert c.post("/setup", data={}).status_code == 403


def test_cancelling_the_invite_ends_the_setup_session(store, invited):
    with client_for(store, invited) as c:
        sign_in(c, "dora", TEMP)
        setup_page(c)
        assert cli(invited, "delete", "--user", "dora", typed=["dora"])[0] == 0
        assert c.get("/setup").headers["location"] == "/login"


# the setup page -------------------------------------------------------------------------


def test_the_setup_page_shows_the_key_as_a_qr_code_and_as_text(store, invited):
    with client_for(store, invited) as c:
        sign_in(c, "dora", TEMP)
        page, key, _ = setup_page(c)
        again, key_again, _ = setup_page(c)
    assert key == key_again  # a reload keeps the key the phone may already have
    grouped = " ".join(key[i : i + 4] for i in range(0, len(key), 4))
    assert grouped in page.text  # the key as text (owner's addition 5)
    assert "<svg" in page.text and 'class="su-qr"' in page.text  # rendered on the server
    assert len(key) >= 32  # 160 bits
    assert key not in invited.read_text()  # not stored before the code is confirmed


def test_the_setup_page_is_never_cached_and_loads_nothing_from_elsewhere(store, invited):
    with client_for(store, invited) as c:
        sign_in(c, "dora", TEMP)
        page, _, _ = setup_page(c)
    assert page.headers["cache-control"] == "no-store"
    csp = page.headers["content-security-policy"]
    assert "script-src 'self'" in csp and "style-src 'self'" in csp
    assert "unsafe-inline" not in csp
    assert "<script>" not in page.text and "style=" not in page.text and "<style" not in page.text
    assert not re.search(r'(src|href)="(https?:)?//', page.text)


def test_the_key_is_never_logged(store, invited, caplog):
    caplog.set_level("DEBUG")
    with client_for(store, invited) as c:
        sign_in(c, "dora", TEMP)
        _, key, token = setup_page(c)
        finish(c, key, token, typed="000000")
        finish(c, key, token)
    text = caplog.text
    assert key not in text and TEMP not in text and NEW_PASSWORD not in text


# finishing setup ------------------------------------------------------------------------


def test_finishing_setup_leaves_the_account_awaiting_approval(store, invited):
    before = {u: r for u, r in rows(invited).items() if u != "dora"}
    with client_for(store, invited) as c:
        sign_in(c, "dora", TEMP)
        _, key, token = setup_page(c)
        done = finish(c, key, token)
        assert done.status_code == 200
        assert "awaiting approval" in done.text.lower()
        # The setup session ended: the cookie is cleared and the session is gone.
        assert c.get("/setup").headers["location"] == "/login"
    row = rows(invited)["dora"]
    assert row["state"] == "awaiting"
    assert row["setup_completed_at"] == NOW.isoformat()
    assert row["totp_secret"] == key
    assert verify_password(NEW_PASSWORD, row["password_hash"])
    assert {u: r for u, r in rows(invited).items() if u != "dora"} == before
    assert results(store)[-1] == ("dora", SignInResult.SETUP_COMPLETED)
    assert AccountBook.load(invited).find("dora") is None  # still waits for the owner


def test_after_enable_the_person_signs_in_with_their_own_details(store, invited):
    with client_for(store, invited) as c:
        sign_in(c, "dora", TEMP)
        _, key, token = setup_page(c)
        finish(c, key, token)
    assert cli(invited, "enable", "--user", "dora", typed=["dora"])[0] == 0
    later = NOW + timedelta(minutes=1)
    with client_for(store, invited, clock=FixedClock(later)) as c:
        response = sign_in(c, "dora", NEW_PASSWORD, totp(key, int(later.timestamp()) // 30))
        assert response.headers["location"] == "/"


@pytest.mark.parametrize(
    ("password", "again", "says"),
    [
        ("short pass", None, "at least 12"),
        (NEW_PASSWORD, NEW_PASSWORD + "x", "do not match"),
        (TEMP, None, "temporary"),
        (TEMP.upper().replace("-", ""), None, "temporary"),
        ("dora" * 3, None, "username"),
    ],
)
def test_a_password_that_breaks_the_rules_saves_nothing(store, invited, password, again, says):
    before = invited.read_bytes()
    with client_for(store, invited) as c:
        sign_in(c, "dora", TEMP)
        _, key, token = setup_page(c)
        response = finish(c, key, token, password=password, again=again)
        assert response.status_code == 400 and says in response.text
        assert setup_page(c)[1] == key  # still in setup, same key
    assert invited.read_bytes() != before  # only invite_used changed at the sign-in
    assert rows(invited)["dora"]["state"] == "pending"


def test_a_wrong_code_saves_nothing_and_is_recorded(store, invited):
    with client_for(store, invited) as c:
        sign_in(c, "dora", TEMP)
        _, key, token = setup_page(c)
        response = finish(c, key, token, typed="000000")
        assert response.status_code == 400 and "code is not right" in response.text
    assert rows(invited)["dora"]["state"] == "pending"
    assert results(store)[-1] == ("dora", SignInResult.SETUP_REFUSED)


def test_wrong_codes_in_setup_count_towards_every_limit(store, invited):
    """Owner's point 5: the visitor, account and global limits apply to setup too."""
    with client_for(store, invited) as c:
        sign_in(c, "dora", TEMP)
        _, key, token = setup_page(c)
        for _ in range(MAX_FAILURES):
            finish(c, key, token, typed="000000")
        response = finish(c, key, token)  # the right code, but locked out now
        assert response.status_code == 429
    assert rows(invited)["dora"]["state"] == "pending"


def test_abandoning_setup_saves_nothing(store, invited):
    with client_for(store, invited) as c:
        sign_in(c, "dora", TEMP)
        _, key, token = setup_page(c)
        c.post("/logout", data={"csrf_token": token})
        assert c.get("/setup").headers["location"] == "/login"
    row = rows(invited)["dora"]
    assert row["state"] == "pending" and row["invite_used"] is True
    assert key not in invited.read_text()


def test_setup_works_on_the_read_only_demo(store, invited):
    with client_for(store, invited, read_only=True) as c:
        sign_in(c, "dora", TEMP)
        _, key, token = setup_page(c)
        assert finish(c, key, token).status_code == 200
    assert rows(invited)["dora"]["state"] == "awaiting"


def test_the_read_only_demo_still_refuses_a_normal_session_s_setup_post(store, invited):
    with client_for(store, invited, read_only=True) as c:
        sign_in(c, "alice", PASSWORD, code("alice"))
        assert c.post("/setup", data={}).status_code == 403


def test_an_invite_cancelled_during_setup_is_not_brought_back(store, invited):
    with client_for(store, invited) as c:
        sign_in(c, "dora", TEMP)
        _, key, token = setup_page(c)
        cli(invited, "delete", "--user", "dora", typed=["dora"])
        finish(c, key, token)
    assert "dora" not in rows(invited)


def test_an_invite_replaced_during_setup_is_not_overwritten(store, invited, db):
    with client_for(store, invited) as c:
        sign_in(c, "dora", TEMP)
        _, key, token = setup_page(c)
        invite(invited, db, "dora", typed=["dora"], temp="aaaaa-bbbbb-ccccc-ddddd")
        finish(c, key, token)
    row = rows(invited)["dora"]
    assert row["state"] == "pending" and row["invite_used"] is False


# the narrow write -----------------------------------------------------------------------


def _complete(path, user, invite_hash, at=NOW):
    return complete_setup(path, user, invite_hash, HASH, KEY, at)


def test_the_site_s_write_only_turns_that_pending_invite_into_awaiting(invited):
    """Owner's addition 2: the one write the site makes can do nothing else. It refuses
    to add, enable, delete or change any other account, and leaves the file as it was."""
    dora = next(e for e in read_entries(invited) if e.user == "dora")
    alice = next(e for e in read_entries(invited) if e.user == "alice")
    before = invited.read_bytes()
    for user, invite_hash in (
        ("alice", dora.invite_hash),  # an enabled account
        ("alice", alice.password_hash),  # with its own hash
        ("zed", dora.invite_hash),  # not in the file: never added
        ("dora", "scrypt:another-invite"),  # another invite's hash
        ("dora", None),
    ):
        assert _complete(invited, user, invite_hash) is False
        assert invited.read_bytes() == before
    assert _complete(invited, "dora", dora.invite_hash) is False  # not yet signed in with
    assert invited.read_bytes() == before


def test_the_narrow_write_touches_only_that_entry(store, invited):
    with client_for(store, invited) as c:
        sign_in(c, "dora", TEMP)
    before = read_entries(invited)
    dora = next(e for e in before if e.user == "dora")
    assert complete_setup(invited, "dora", dora.invite_hash, HASH, KEY, NOW) is True
    after = read_entries(invited)
    assert [e for e in after if e.user != "dora"] == [e for e in before if e.user != "dora"]
    done = next(e for e in after if e.user == "dora")
    assert done.state == "awaiting" and done.enabled is False
    assert (done.password_hash, done.totp_secret, done.setup_completed_at) == (HASH, KEY, NOW)
    # Never twice: the entry is no longer pending.
    assert complete_setup(invited, "dora", dora.invite_hash, HASH, KEY, NOW) is False


@pytest.mark.parametrize(("hashed", "key"), [("scrypt:x", KEY), (HASH, "KEY"), (HASH, "")])
def test_the_narrow_write_never_writes_a_malformed_hash_or_key(store, invited, hashed, key):
    """A bad value would make the file unreadable, locking everyone out."""
    with client_for(store, invited) as c:
        sign_in(c, "dora", TEMP)
    before = invited.read_bytes()
    dora = next(e for e in read_entries(invited) if e.user == "dora")
    assert complete_setup(invited, "dora", dora.invite_hash, hashed, key, NOW) is False
    assert invited.read_bytes() == before


def test_an_awaiting_account_is_not_written_over_by_the_narrow_write(store, invited):
    dora_hash = rows(invited)["dora"]["invite_hash"]
    with client_for(store, invited) as c:
        sign_in(c, "dora", TEMP)
        _, key, token = setup_page(c)
        finish(c, key, token)
    before = invited.read_bytes()
    assert _complete(invited, "dora", dora_hash) is False
    assert invited.read_bytes() == before


# the owner's commands -------------------------------------------------------------------


def _set_up(store, path):
    with client_for(store, path) as c:
        sign_in(c, "dora", TEMP)
        _, key, token = setup_page(c)
        finish(c, key, token)


def test_list_shows_when_setup_was_completed(store, invited):
    _set_up(store, invited)
    out = cli(invited, "list")[1]
    line = next(x for x in out.splitlines() if x.startswith("dora"))
    assert "awaiting approval" in line and stamp(NOW) in line


def test_enable_shows_the_setup_time_and_needs_the_name_typed(store, invited):
    _set_up(store, invited)
    before = invited.read_bytes()
    status, out = cli(invited, "enable", "--user", "dora", typed=["nope"])
    assert status == 2 and stamp(NOW) in out
    assert invited.read_bytes() == before
    status, out = cli(invited, "enable", "--user", "dora", typed=["dora"])
    assert status == 0 and rows(invited)["dora"]["enabled"] is True


def test_enable_of_a_disabled_account_asks_nothing(invited):
    assert cli(invited, "disable", "--user", "bob")[0] == 0
    assert cli(invited, "enable", "--user", "bob")[0] == 0


def test_enable_refuses_an_entry_that_changed_after_it_was_read(store, invited, db, monkeypatch):
    """The name was typed for the setup the owner saw: if the person was invited again
    meanwhile (or set up again), nothing is approved."""
    _set_up(store, invited)
    from finaethrex.api import accounts as module

    real = module._update

    def meanwhile(path, change):
        if not done:
            done.append(True)
            invite(invited, db, "dora", typed=["dora"], temp="aaaaa-bbbbb-ccccc-ddddd")
        return real(path, change)

    done: list[bool] = []

    monkeypatch.setattr(module, "_update", meanwhile)
    status, out = cli(invited, "enable", "--user", "dora", typed=["dora"])
    monkeypatch.undo()
    assert status == 2 and "changed meanwhile" in out
    assert rows(invited)["dora"]["state"] == "pending"


def test_add_never_overwrites_a_setup_finished_while_it_waited(store, invited):
    """Review of #88: ``add`` reads the entry, then waits minutes (confirmation, password,
    QR scan). If the person finishes setup on the site meanwhile, add must refuse rather
    than replace their password and key unasked."""
    with client_for(store, invited) as c:
        sign_in(c, "dora", TEMP)
    dora = next(e for e in read_entries(invited) if e.user == "dora")
    answers = iter(["dora"])

    def read(prompt):
        if "Type dora" in prompt:  # the owner is at the prompt: the person finishes now
            assert complete_setup(invited, "dora", dora.invite_hash, HASH, KEY, NOW)
            return next(answers)
        return code("carol")

    from finaethrex.api.accounts import main as accounts_main
    from tests.api.test_accounts import SECRETS

    out: list[str] = []
    status = accounts_main(
        ["--file", str(invited), "add", "--user", "dora"],
        getpass=lambda prompt: PASSWORD,
        read=read,
        now=lambda: NOW,
        make_secret=lambda: SECRETS["carol"],
        out=out.append,
    )
    assert status == 2 and "changed meanwhile" in "\n".join(out)
    row = rows(invited)["dora"]
    assert row["state"] == "awaiting" and row["totp_secret"] == KEY  # the person's setup kept


@pytest.mark.parametrize("meanwhile", ["created", "disabled"])
def test_add_refuses_an_account_created_or_changed_while_it_waited(invited, meanwhile):
    from finaethrex.api.accounts import main as accounts_main
    from tests.api.test_accounts import SECRETS

    user = "zed" if meanwhile == "created" else "bob"

    def read(prompt):
        if prompt.startswith("Type"):
            return user
        # The owner is scanning the QR code: another command changes the entry now.
        if meanwhile == "created":
            assert cli(invited, "add", "--user", "zed", secret=SECRETS["carol"])[0] == 0
        else:
            assert cli(invited, "disable", "--user", "bob")[0] == 0
        return code("carol")

    before_other = rows(invited).get("alice")
    out: list[str] = []
    status = accounts_main(
        ["--file", str(invited), "add", "--user", user],
        getpass=lambda prompt: PASSWORD,
        read=read,
        now=lambda: NOW,
        make_secret=lambda: SECRETS["carol"],
        out=out.append,
    )
    assert status == 2 and "changed meanwhile" in "\n".join(out)
    assert rows(invited)["alice"] == before_other
    if meanwhile == "disabled":
        assert rows(invited)["bob"]["enabled"] is False  # the disable stands
