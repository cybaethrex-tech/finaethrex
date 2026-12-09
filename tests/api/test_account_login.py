"""One dashboard account: username, password and an authenticator code (TOTP, the
codes Google Authenticator shows). With an account configured, only it logs in; the
shared token is ignored."""

import base64
import re
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from finaethrex.account import SnapshotAccountProvider
from finaethrex.api import create_app
from finaethrex.api.login_account import (
    PASSWORD_ENV,
    TOTP_ENV,
    USER_ENV,
    Account,
    CredentialsError,
    account_from_env,
    hash_password,
    new_secret,
    otpauth_uri,
    totp,
    verify_password,
)
from finaethrex.api.main import main
from tests.api.helpers import LIMITS, NOW, PAPER, TOKEN, ZONE
from tests.api.test_main import CONFIG

# RFC 6238 appendix B, SHA-1: the shared secret "12345678901234567890". The RFC lists
# 8-digit codes; a 6-digit code is the last 6 of them.
RFC_SECRET = base64.b32encode(b"12345678901234567890").decode()
RFC_CODES = [
    (59, "94287082"),
    (1111111109, "07081804"),
    (1111111111, "14050471"),
    (1234567890, "89005924"),
    (2000000000, "69279037"),
    (20000000000, "65353130"),
]

PASSWORD = "correct horse battery staple"
SECRET = new_secret()
HASH = hash_password(PASSWORD)


def code_at(when: datetime, secret: str = SECRET) -> str:
    return totp(secret, int(when.timestamp()) // 30)


def env(**changes) -> dict[str, str]:
    values = {USER_ENV: "admin", PASSWORD_ENV: HASH, TOTP_ENV: SECRET}
    values.update(changes)
    return {k: v for k, v in values.items() if v is not None}


# the code --------------------------------------------------------------------------------


@pytest.mark.parametrize(("unix", "eight"), RFC_CODES)
def test_codes_match_the_rfc_6238_reference_values(unix, eight):
    assert totp(RFC_SECRET, unix // 30) == eight[-6:]


def test_a_new_secret_is_160_bits_of_base32():
    secret = new_secret()
    assert len(base64.b32decode(secret)) == 20 and secret != new_secret()


def test_the_setup_uri_names_the_issuer_and_the_user():
    uri = otpauth_uri("admin", "JBSWY3DPEHPK3PXP")
    assert uri == (
        "otpauth://totp/Tradaethrex:admin?secret=JBSWY3DPEHPK3PXP&issuer=Tradaethrex"
        "&algorithm=SHA1&digits=6&period=30"
    )


# the password ----------------------------------------------------------------------------


def test_a_password_hash_verifies_only_its_password():
    assert HASH.startswith("scrypt:32768:8:1:") and PASSWORD not in HASH
    assert verify_password(PASSWORD, HASH)
    assert not verify_password(PASSWORD + "!", HASH)
    assert hash_password(PASSWORD) != HASH  # a new salt each time


@pytest.mark.parametrize("bad", ["", "scrypt:1:8:1:x:y", "md5:abc", "scrypt:32768:8:1:%%:%%"])
def test_a_malformed_hash_never_verifies(bad):
    assert not verify_password(PASSWORD, bad)


# the settings ----------------------------------------------------------------------------


def test_no_account_settings_means_no_account():
    assert account_from_env({}) is None


@pytest.mark.parametrize("missing", [USER_ENV, PASSWORD_ENV, TOTP_ENV])
def test_a_partial_account_is_refused(missing):
    with pytest.raises(CredentialsError, match=missing):
        account_from_env(env(**{missing: None}))


@pytest.mark.parametrize(
    ("key", "value"),
    [
        (USER_ENV, "Admin User"),
        (PASSWORD_ENV, "plain text password"),
        (TOTP_ENV, "not base32!"),
        (TOTP_ENV, base64.b32encode(b"short").decode()),  # under 128 bits
    ],
)
def test_a_malformed_setting_is_refused_without_echoing_it(key, value):
    with pytest.raises(CredentialsError, match=key) as caught:
        account_from_env(env(**{key: value}))
    assert value not in str(caught.value)


# checking a login ------------------------------------------------------------------------


def account() -> Account:
    return account_from_env(env())


def test_the_right_user_password_and_code_pass():
    assert account().check("admin", PASSWORD, code_at(NOW), NOW)


def test_a_code_with_a_space_as_the_app_shows_it_passes():
    code = code_at(NOW)
    assert account().check("admin", PASSWORD, f"{code[:3]} {code[3:]}", NOW)


@pytest.mark.parametrize(
    ("user", "password", "code_shift"),
    [("root", PASSWORD, 0), ("admin", "wrong password!", 0), ("admin", PASSWORD, 90)],
)
def test_any_wrong_part_fails(user, password, code_shift):
    code = code_at(NOW + timedelta(seconds=code_shift))
    assert not account().check(user, password, code, NOW)


def test_the_code_from_one_step_either_side_passes_and_two_steps_fail():
    acct = account()
    assert acct.check("admin", PASSWORD, code_at(NOW - timedelta(seconds=30)), NOW)
    assert account().check("admin", PASSWORD, code_at(NOW + timedelta(seconds=30)), NOW)
    assert not account().check("admin", PASSWORD, code_at(NOW - timedelta(seconds=60)), NOW)


def test_a_code_cannot_be_used_twice():
    acct = account()
    code = code_at(NOW)
    assert acct.check("admin", PASSWORD, code, NOW)
    assert not acct.check("admin", PASSWORD, code, NOW + timedelta(seconds=5))
    # nor an older one still inside the window
    earlier = code_at(NOW - timedelta(seconds=30))
    assert not acct.check("admin", PASSWORD, earlier, NOW + timedelta(seconds=5))
    later = NOW + timedelta(seconds=30)
    assert acct.check("admin", PASSWORD, code_at(later), later)


def test_a_failed_login_does_not_use_up_the_code():
    acct = account()
    code = code_at(NOW)
    assert not acct.check("admin", "wrong password!", code, NOW)
    assert acct.check("admin", PASSWORD, code, NOW)


@pytest.mark.parametrize("code", [None, "", "12345", "1234567", "abcdef"])
def test_a_missing_or_malformed_code_fails(code):
    assert not account().check("admin", PASSWORD, code, NOW)


# the dashboard ---------------------------------------------------------------------------


def make(store, clock, *, token=None, acct=None):
    app = create_app(
        store,
        limits=LIMITS,
        mode=PAPER,
        account=SnapshotAccountProvider(store, ZONE),
        clock=clock,
        token=token,
        login_account=acct if acct is not None else account(),
    )
    return TestClient(
        app,
        base_url="http://127.0.0.1",
        headers={"Origin": "http://127.0.0.1"},
        follow_redirects=False,
    )


def log_in(client, **fields):
    page = client.get("/login")
    nonce = re.search(r'name="login_nonce" value="([^"]+)"', page.text).group(1)
    data = {"login_nonce": nonce, **fields}
    return client.post("/login", data=data)


def good(clock) -> dict[str, str]:
    return {"username": "admin", "password": PASSWORD, "code": code_at(clock.now())}


def test_the_login_page_asks_for_username_password_and_code(store, clock):
    with make(store, clock) as client:
        page = client.get("/login").text
        for name in ("username", "password", "code"):
            assert f'name="{name}"' in page
        assert 'name="token"' not in page
        assert 'autocomplete="one-time-code"' in page


def test_logging_in_with_the_account(store, clock):
    with make(store, clock) as client:
        response = log_in(client, **good(clock))
        assert response.headers["location"] == "/"
        assert client.get("/proposals").status_code == 200


def test_a_wrong_code_does_not_log_in(store, clock):
    with make(store, clock) as client:
        bad = {**good(clock), "code": code_at(clock.now() + timedelta(minutes=5))}
        assert log_in(client, **bad).headers["location"] == "/login?result=login_failed"
        assert client.get("/proposals").status_code == 303


def test_the_token_does_not_log_in_when_an_account_is_set(store, clock):
    with make(store, clock, token=TOKEN) as client:
        response = log_in(client, token=TOKEN)
        assert response.headers["location"] == "/login?result=login_failed"


def test_failures_count_toward_the_lockout(store, clock):
    with make(store, clock) as client:
        for _ in range(5):
            log_in(client, **{**good(clock), "password": "wrong password!"})
        clock.set(clock.now() + timedelta(seconds=30))  # a fresh code
        assert log_in(client, **good(clock)).headers["location"] == "/login?result=login_failed"
        # The visitor's 5-minute lockout is over, but the account's own lasts 15 minutes.
        clock.set(clock.now() + timedelta(minutes=6))
        assert log_in(client, **good(clock)).headers["location"] == "/login?result=login_failed"
        clock.set(clock.now() + timedelta(minutes=10))
        assert log_in(client, **good(clock)).headers["location"] == "/"


def test_the_failure_message_does_not_say_which_part_was_wrong(store, clock):
    with make(store, clock) as client:
        text = client.get("/login?result=login_failed").text
        assert "username, password or code" in text


# startup ---------------------------------------------------------------------------------


def run_main(monkeypatch, tmp_path, environ, *extra):
    for key in (USER_ENV, PASSWORD_ENV, TOTP_ENV, "FINAETHREX_DASHBOARD_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    for key, value in environ.items():
        monkeypatch.setenv(key, value)
    started = {}
    monkeypatch.setattr("uvicorn.run", lambda app, **k: started.update(k, app=app))
    code = main(["--db", str(tmp_path / "x.db"), "--config-dir", str(CONFIG), *extra])
    return code, started


def test_main_starts_public_with_an_account_and_no_token(monkeypatch, tmp_path):
    code, started = run_main(
        monkeypatch, tmp_path, env(), "--public-url", "https://finaethrex.example.com"
    )
    assert code == 0 and started["host"] == "127.0.0.1"


def test_main_refuses_a_partial_account(monkeypatch, tmp_path, capsys):
    code, started = run_main(monkeypatch, tmp_path, env(**{TOTP_ENV: None}))
    assert code == 2 and not started
    assert TOTP_ENV in capsys.readouterr().err


def test_main_says_the_token_is_ignored(monkeypatch, tmp_path, caplog):
    code, started = run_main(monkeypatch, tmp_path, {**env(), "FINAETHREX_DASHBOARD_TOKEN": TOKEN})
    assert code == 0
    assert "FINAETHREX_DASHBOARD_TOKEN is ignored" in caplog.text
    assert TOKEN not in caplog.text and SECRET not in caplog.text and HASH not in caplog.text


def test_a_non_loopback_address_with_an_account_needs_no_token(monkeypatch, tmp_path):
    code, _ = run_main(monkeypatch, tmp_path, env(), "--host", "192.168.1.20")
    assert code == 0


def test_the_secret_never_reaches_a_page(store, clock):
    with make(store, clock) as client:
        log_in(client, **good(clock))
        for path in ("/", "/proposals", "/login"):
            page = client.get(path).text
            assert SECRET not in page and HASH not in page
