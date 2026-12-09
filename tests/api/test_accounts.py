"""Several dashboard accounts (owner, 9 Dec 2026): each with its own username, password
and authenticator key, its own lockout count and its own sessions, and a way to disable
or delete one without touching the others.

The accounts live in one private file (``finaethrex-accounts``, which writes it, and
``FINAETHREX_DASHBOARD_ACCOUNTS``, which points the dashboard at it). The dashboard reads
the file again when it changes, so a disabled account is out at its next request.
"""

import json
import logging
import os
import re
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from finaethrex.account import SnapshotAccountProvider
from finaethrex.api import FixedClock, create_app
from finaethrex.api.accounts import ACCOUNTS_ENV, AccountBook
from finaethrex.api.accounts import main as accounts_main
from finaethrex.api.login_account import (
    PASSWORD_ENV,
    TOTP_ENV,
    USER_ENV,
    CredentialsError,
    totp,
)
from finaethrex.api.main import main
from finaethrex.api.security import ACCOUNT_LOCKOUT, Sessions
from tests.api.helpers import LIMITS, NOW, PAPER, ZONE, csrf, proposal_id
from tests.api.test_main import CONFIG

PASSWORD = "correct horse battery staple"
SECRETS = {
    "alice": "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP",
    "bob": "KRSXG5CTMVRXEZLUKRSXG5CTMVRXEZLU",
    "carol": "MFRGGZDFMZTWQ2LKMFRGGZDFMZTWQ2LK",
}


def code(user: str, when=NOW, secret: str | None = None) -> str:
    return totp(secret or SECRETS[user], int(when.timestamp()) // 30)


def cli(path, *args, passwords=(PASSWORD, PASSWORD), codes=None, typed=(), secret=None):
    """Run finaethrex-accounts with scripted answers. ``typed``: answers to the plain
    prompts (confirmations) before the codes."""
    asked = iter(passwords)
    user = args[args.index("--user") + 1] if "--user" in args else None
    secret = secret or SECRETS.get(user, SECRETS["alice"])
    if codes is None:
        codes = [code(user, secret=secret)] if args[0] == "add" else []
    answers = iter([*typed, *codes])
    out: list[str] = []
    status = accounts_main(
        ["--file", str(path), *args],
        getpass=lambda prompt: next(asked),
        read=lambda prompt: next(answers),
        now=lambda: NOW,
        make_secret=lambda: secret,
        out=out.append,
    )
    return status, "\n".join(out)


@pytest.fixture
def accounts(tmp_path):
    """A file with alice, bob and carol, all enabled."""
    path = tmp_path / "accounts" / "accounts.json"
    path.parent.mkdir(mode=0o700)
    for user in SECRETS:
        assert cli(path, "add", "--user", user)[0] == 0
    return path


# the command -----------------------------------------------------------------------------


def test_add_saves_the_account_only_after_a_right_code(tmp_path):
    path = tmp_path / "accounts.json"
    status, out = cli(path, "add", "--user", "alice")
    assert status == 0
    assert path.stat().st_mode & 0o777 == 0o600
    assert "alice" in out and "JBSW Y3DP" in out  # the key, grouped as the app shows it
    assert "▀" in out or "█" in out  # a QR code to scan
    assert PASSWORD not in out
    body = json.loads(path.read_text())
    assert [a["user"] for a in body["accounts"]] == ["alice"]
    assert PASSWORD not in path.read_text()


def test_wrong_codes_write_nothing(tmp_path):
    path = tmp_path / "accounts.json"
    status, out = cli(path, "add", "--user", "alice", codes=["000000"] * 3)
    assert status == 2 and not path.exists()
    assert "nothing was written" in out


def test_mismatched_or_short_passwords_write_nothing(tmp_path):
    path = tmp_path / "accounts.json"
    assert cli(path, "add", "--user", "alice", passwords=(PASSWORD, "other"))[0] == 2
    assert cli(path, "add", "--user", "alice", passwords=("short", "short"))[0] == 2
    assert not path.exists()


def test_a_bad_username_is_refused(tmp_path):
    path = tmp_path / "accounts.json"
    assert cli(path, "add", "--user", "Alice Smith")[0] == 2
    assert not path.exists()


def test_adding_accounts_keeps_the_others(accounts):
    users = [a["user"] for a in json.loads(accounts.read_text())["accounts"]]
    assert users == ["alice", "bob", "carol"]


def test_re_enrolling_replaces_the_key_only_after_typing_the_name(accounts):
    new = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
    status, out = cli(accounts, "add", "--user", "alice", typed=["no"], secret=new)
    assert status == 2 and "nothing was written" in out
    book = AccountBook.load(accounts)
    assert book.find("alice").check("alice", PASSWORD, code("alice"), NOW)

    status, _ = cli(accounts, "add", "--user", "alice", typed=["alice"], secret=new)
    assert status == 0
    book = AccountBook.load(accounts)
    later = NOW + timedelta(seconds=30)
    assert book.find("alice").check("alice", PASSWORD, code("alice", later, new), later)
    assert book.find("bob") is not None


def test_disable_enable_and_delete_touch_only_that_account(accounts):
    assert cli(accounts, "disable", "--user", "bob")[0] == 0
    book = AccountBook.load(accounts)
    assert book.find("bob") is None and book.find("alice") and book.find("carol")
    assert cli(accounts, "enable", "--user", "bob")[0] == 0
    assert AccountBook.load(accounts).find("bob") is not None

    assert cli(accounts, "delete", "--user", "bob", typed=["nope"])[0] == 2
    assert AccountBook.load(accounts).find("bob") is not None
    assert cli(accounts, "delete", "--user", "bob", typed=["bob"])[0] == 0
    book = AccountBook.load(accounts)
    assert book.find("bob") is None and book.find("alice") and book.find("carol")
    users = [a["user"] for a in json.loads(accounts.read_text())["accounts"]]
    assert users == ["alice", "carol"]


def test_a_command_on_an_unknown_account_changes_nothing(accounts):
    before = accounts.read_text()
    status, out = cli(accounts, "disable", "--user", "dave")
    assert status == 2 and "no account named dave" in out
    assert accounts.read_text() == before


def test_list_shows_names_and_states_only(accounts):
    cli(accounts, "disable", "--user", "carol")
    status, out = cli(accounts, "list")
    assert status == 0
    assert re.search(r"alice\s+enabled", out) and re.search(r"carol\s+disabled", out)
    assert "scrypt" not in out and not any(s in out for s in SECRETS.values())


# the file --------------------------------------------------------------------------------


def test_a_file_others_can_read_is_refused(accounts):
    accounts.chmod(0o644)
    with pytest.raises(CredentialsError, match="readable"):
        AccountBook.load(accounts)


def test_a_missing_or_malformed_file_is_refused_without_echoing_it(tmp_path):
    with pytest.raises(CredentialsError):
        AccountBook.load(tmp_path / "absent.json")
    bad = tmp_path / "bad.json"
    bad.write_text('{"version": 1, "accounts": [{"user": "alice", "password_hash": "x"}]}')
    bad.chmod(0o600)
    with pytest.raises(CredentialsError) as exc:
        AccountBook.load(bad)
    assert '"x"' not in str(exc.value)


def test_an_empty_file_is_refused(tmp_path):
    path = tmp_path / "accounts.json"
    path.write_text('{"version": 1, "accounts": []}')
    path.chmod(0o600)
    with pytest.raises(CredentialsError, match="no account"):
        AccountBook.load(path)


def test_the_book_reads_the_file_again_when_it_changes(accounts):
    book = AccountBook.load(accounts)
    assert book.find("bob") is not None
    cli(accounts, "disable", "--user", "bob")
    assert book.find("bob") is None and book.find("alice") is not None


def test_a_file_broken_after_start_lets_nobody_in(accounts, caplog):
    book = AccountBook.load(accounts)
    accounts.write_text("not json")
    with caplog.at_level(logging.ERROR):
        assert book.find("alice") is None
    assert "accounts file" in caplog.text


def test_a_used_code_stays_used_when_the_file_is_read_again(accounts):
    book = AccountBook.load(accounts)
    assert book.find("alice").check("alice", PASSWORD, code("alice"), NOW)
    cli(accounts, "disable", "--user", "bob")
    assert not book.find("alice").check("alice", PASSWORD, code("alice"), NOW)


# signing in ------------------------------------------------------------------------------


def form(user, when=NOW, password=PASSWORD):
    return {"username": user, "password": password, "code": code(user, when)}


def test_each_account_signs_in_with_its_own_details_only(accounts):
    sessions = Sessions(None, FixedClock(NOW), AccountBook.load(accounts))
    assert sessions.login(form("alice"), "v1").user == "alice"
    assert sessions.login(form("bob"), "v1").user == "bob"
    mixed = {"username": "carol", "password": PASSWORD, "code": code("alice")}
    assert sessions.login(mixed, "v1") is None


def test_the_lockout_counts_per_account(accounts):
    clock = FixedClock(NOW)
    sessions = Sessions(None, clock, AccountBook.load(accounts))
    for i in range(5):  # five visitors, so no visitor is locked: only the account
        assert sessions.login(form("alice", password="wrong password!"), f"v{i}") is None
    clock.set(NOW + timedelta(seconds=30))
    assert sessions.login(form("alice", clock.now()), "fresh") is None  # alice is locked
    assert sessions.login(form("bob", clock.now()), "fresh").user == "bob"  # bob is not
    clock.set(NOW + ACCOUNT_LOCKOUT + timedelta(seconds=30))
    assert sessions.login(form("alice", clock.now()), "fresh").user == "alice"


def test_unknown_usernames_lock_no_account(accounts):
    clock = FixedClock(NOW)
    sessions = Sessions(None, clock, AccountBook.load(accounts))
    for i in range(20):
        assert sessions.login(form("alice") | {"username": f"guess{i}"}, f"v{i}") is None
    assert sessions.login(form("alice"), "fresh").user == "alice"


def test_disabling_an_account_ends_only_its_sessions(accounts):
    sessions = Sessions(None, FixedClock(NOW), AccountBook.load(accounts))
    alice = sessions.login(form("alice"), "v1")
    bob = sessions.login(form("bob"), "v1")
    cli(accounts, "disable", "--user", "bob")
    assert sessions.get(bob.id) is None
    assert sessions.get(alice.id) is alice


def test_deleting_an_account_ends_only_its_sessions(accounts):
    sessions = Sessions(None, FixedClock(NOW), AccountBook.load(accounts))
    alice = sessions.login(form("alice"), "v1")
    carol = sessions.login(form("carol"), "v1")
    cli(accounts, "delete", "--user", "carol", typed=["carol"])
    assert sessions.get(carol.id) is None
    assert sessions.get(alice.id) is alice


def test_re_enrolling_ends_that_account_s_sessions(accounts):
    """A new password or key (a lost phone) also ends the sessions started with the old."""
    sessions = Sessions(None, FixedClock(NOW), AccountBook.load(accounts))
    alice = sessions.login(form("alice"), "v1")
    bob = sessions.login(form("bob"), "v1")
    cli(
        accounts,
        "add",
        "--user",
        "alice",
        typed=["alice"],
        secret="GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ",
    )
    assert sessions.get(alice.id) is None
    assert sessions.get(bob.id) is bob


def test_sign_ins_are_logged_by_username_and_nothing_secret(accounts, caplog):
    sessions = Sessions(None, FixedClock(NOW), AccountBook.load(accounts))
    with caplog.at_level(logging.INFO, logger="finaethrex.api.security"):
        sessions.login(form("alice"), "v1")
        sessions.login(form("bob", password="wrong password!"), "v1")
        sessions.login(form("bob") | {"username": "mallory-typed-a-password"}, "v1")
    text = caplog.text
    assert "signed in: alice" in text
    assert "refused: bob" in text
    assert "refused: an unknown username" in text and "mallory" not in text
    assert PASSWORD not in text and "wrong password" not in text
    assert code("alice") not in text and not any(s in text for s in SECRETS.values())


# the app ---------------------------------------------------------------------------------


def client_for(store, book, *, read_only=False):
    app = create_app(
        store,
        limits=LIMITS,
        mode=PAPER,
        account=SnapshotAccountProvider(store, ZONE),
        clock=FixedClock(NOW),
        token=None,
        login_account=book,
        read_only=read_only,
    )
    return TestClient(
        app, base_url="http://127.0.0.1", headers={"Origin": "http://127.0.0.1"},
        follow_redirects=False,
    )  # fmt: skip


def sign_in(client, user):
    page = client.get("/login")
    nonce = re.search(r'name="login_nonce" value="([^"]+)"', page.text).group(1)
    return client.post("/login", data={"login_nonce": nonce, **form(user)})


def test_an_account_signs_in_to_the_dashboard(store, accounts):
    with client_for(store, AccountBook.load(accounts)) as c:
        assert sign_in(c, "bob").headers["location"] == "/"
        assert c.get("/proposals").status_code == 200


def test_in_the_read_only_demo_an_account_can_view_but_not_approve(store, accounts):
    with client_for(store, AccountBook.load(accounts), read_only=True) as c:
        assert sign_in(c, "carol").headers["location"] == "/"
        assert c.get("/proposals").status_code == 200
        pid = proposal_id(store, "ACME")
        token = csrf(c, f"/proposals/{pid}")
        response = c.post(f"/proposals/{pid}/approve", data={"csrf_token": token})
        assert response.status_code == 403
        assert "nothing can be approved" in response.text


# startup ---------------------------------------------------------------------------------


def run_main(monkeypatch, tmp_path, environ):
    for key in (USER_ENV, PASSWORD_ENV, TOTP_ENV, ACCOUNTS_ENV, "FINAETHREX_DASHBOARD_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    for key, value in environ.items():
        monkeypatch.setenv(key, value)
    started = {}
    monkeypatch.setattr("uvicorn.run", lambda app, **k: started.update(k, app=app))
    status = main(["--db", str(tmp_path / "x.db"), "--config-dir", str(CONFIG)])
    return status, started


def test_main_uses_the_accounts_file(monkeypatch, tmp_path, accounts):
    status, started = run_main(monkeypatch, tmp_path, {ACCOUNTS_ENV: str(accounts)})
    assert status == 0 and started


def test_main_refuses_an_accounts_file_and_an_environment_account_together(
    monkeypatch, tmp_path, accounts, capsys
):
    from tests.api.test_account_login import env

    status, started = run_main(monkeypatch, tmp_path, {**env(), ACCOUNTS_ENV: str(accounts)})
    assert status == 2 and not started
    assert ACCOUNTS_ENV in capsys.readouterr().err


def test_main_refuses_a_missing_accounts_file(monkeypatch, tmp_path, capsys):
    status, started = run_main(monkeypatch, tmp_path, {ACCOUNTS_ENV: str(tmp_path / "none")})
    assert status == 2 and not started


# review fixes ----------------------------------------------------------------------------


def test_a_slow_add_does_not_undo_a_change_made_meanwhile(accounts):
    """add waits minutes for the QR scan; a disable written meanwhile must survive."""
    new = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"

    def scan_then_type_code(prompt):
        if "6-digit" in prompt:
            assert cli(accounts, "disable", "--user", "bob")[0] == 0  # another admin
            return code("dave", secret=new)
        raise AssertionError(prompt)

    status = accounts_main(
        ["--file", str(accounts), "add", "--user", "dave"],
        getpass=lambda prompt: PASSWORD,
        read=scan_then_type_code,
        now=lambda: NOW,
        make_secret=lambda: new,
        out=lambda line: None,
    )
    assert status == 0
    states = {a["user"]: a["enabled"] for a in json.loads(accounts.read_text())["accounts"]}
    assert states == {"alice": True, "bob": False, "carol": True, "dave": True}


def test_re_enrolling_a_disabled_account_keeps_it_disabled(accounts):
    cli(accounts, "disable", "--user", "alice")
    new = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
    status, out = cli(accounts, "add", "--user", "alice", typed=["alice"], secret=new)
    assert status == 0 and "still disabled" in out
    assert AccountBook.load(accounts).find("alice") is None


def test_attempts_during_a_lockout_do_not_extend_it(accounts):
    clock = FixedClock(NOW)
    sessions = Sessions(None, clock, AccountBook.load(accounts))
    for i in range(5):
        sessions.login(form("alice", password="wrong password!"), f"v{i}")
    for minute in (11, 12, 13, 14):  # right details, while locked: refused, not counted
        clock.set(NOW + timedelta(minutes=minute))
        assert sessions.login(form("alice", clock.now()), f"w{minute}") is None
    clock.set(NOW + ACCOUNT_LOCKOUT + timedelta(seconds=30))
    assert sessions.login(form("alice", clock.now(), "one typo here"), "x1") is None
    clock.set(clock.now() + timedelta(seconds=30))
    assert sessions.login(form("alice", clock.now()), "x2").user == "alice"


def test_a_single_environment_account_cannot_be_locked_by_others(accounts):
    """With one account set in the environment there is no other way in, so guesses from
    other addresses must not lock it: only the per-visitor lock applies, as before."""
    from finaethrex.api.login_account import Account, hash_password

    admin = Account("alice", hash_password(PASSWORD), SECRETS["alice"])
    clock = FixedClock(NOW)
    sessions = Sessions(None, clock, admin)
    for i in range(10):
        assert sessions.login(form("alice", password="wrong password!"), f"v{i}") is None
    assert sessions.login(form("alice"), "owner").user == "alice"


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write whatever the modes say")
def test_main_warns_when_the_service_cannot_write_the_accounts_folder(
    monkeypatch, tmp_path, accounts, caplog
):
    """Part C: invited people set up on the site, which writes the accounts file. If the
    service cannot write its folder (the unit's ReadWritePaths, or its owner), the
    dashboard still starts, but says so at once rather than at the first invite."""
    accounts.parent.chmod(0o500)
    try:
        with caplog.at_level(logging.WARNING):
            status, started = run_main(monkeypatch, tmp_path, {ACCOUNTS_ENV: str(accounts)})
    finally:
        accounts.parent.chmod(0o700)
    assert status == 0 and started
    assert "cannot write" in caplog.text and "ReadWritePaths" in caplog.text
    assert str(accounts.parent) in caplog.text


def test_main_says_nothing_when_the_accounts_folder_is_writable(
    monkeypatch, tmp_path, accounts, caplog
):
    with caplog.at_level(logging.WARNING):
        run_main(monkeypatch, tmp_path, {ACCOUNTS_ENV: str(accounts)})
    assert "cannot write" not in caplog.text


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write whatever the modes say")
def test_main_warns_when_the_service_cannot_write_the_lock_file(
    monkeypatch, tmp_path, accounts, caplog
):
    """A lock file left owned by someone else (a command run without sudo -u) blocks
    every write as surely as the folder: warn about it too."""
    lock = accounts.parent / ".accounts.lock"
    lock.chmod(0o400)
    try:
        with caplog.at_level(logging.WARNING):
            run_main(monkeypatch, tmp_path, {ACCOUNTS_ENV: str(accounts)})
    finally:
        lock.chmod(0o600)
    assert "cannot write" in caplog.text and ".accounts.lock" in caplog.text
