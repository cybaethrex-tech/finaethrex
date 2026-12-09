"""The sign-in record (owner, 9 Dec 2026): every sign-in and refusal goes into the
decision log (the store's append-only ``sign_ins`` table, migration 0014) with its time,
the account's username, and the result. Never a password, a code, a key, or a username
that is not an account (it may be a password typed into the wrong box)."""

import logging
import re
import sqlite3
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from finaethrex.account import SnapshotAccountProvider
from finaethrex.api import FixedClock, create_app
from finaethrex.api.accounts import AccountBook
from finaethrex.store import SignInResult, StoreError
from tests.api.helpers import LIMITS, NOW, PAPER, TOKEN, ZONE, csrf
from tests.api.test_accounts import PASSWORD, accounts, code  # noqa: F401 - a fixture

# --- the store ---------------------------------------------------------------------------


def test_a_sign_in_is_kept_with_its_time_user_and_result(store):
    store.add_sign_in(NOW, "alice", SignInResult.SIGNED_IN)
    store.add_sign_in(NOW + timedelta(seconds=1), None, SignInResult.REFUSED)
    rows = store.sign_ins()
    assert [(r.username, r.result) for r in rows] == [
        (None, SignInResult.REFUSED),
        ("alice", SignInResult.SIGNED_IN),
    ]  # newest first
    assert rows[1].at == NOW


def test_the_record_cannot_be_changed_or_deleted(store):
    store.add_sign_in(NOW, "alice", SignInResult.SIGNED_IN)
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        store.conn.execute("UPDATE sign_ins SET username = 'mallory'")
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        store.conn.execute("DELETE FROM sign_ins")


@pytest.mark.parametrize("user", ["Alice", "", "a b", "x" * 65, 7])
def test_only_a_valid_username_is_kept(store, user):
    with pytest.raises(StoreError):
        store.add_sign_in(NOW, user, SignInResult.SIGNED_IN)


def test_an_unknown_result_is_refused(store):
    with pytest.raises((StoreError, ValueError)):
        store.add_sign_in(NOW, "alice", "maybe")


# --- the dashboard records them ----------------------------------------------------------


def client_for(store, login_account=None, token=None, read_only=False):
    app = create_app(
        store,
        limits=LIMITS,
        mode=PAPER,
        account=SnapshotAccountProvider(store, ZONE),
        clock=FixedClock(NOW),
        token=token,
        login_account=login_account,
        read_only=read_only,
    )
    return TestClient(
        app, base_url="http://127.0.0.1", headers={"Origin": "http://127.0.0.1"},
        follow_redirects=False,
    )  # fmt: skip


def sign_in(client, **fields):
    page = client.get("/login")
    nonce = re.search(r'name="login_nonce" value="([^"]+)"', page.text).group(1)
    return client.post("/login", data={"login_nonce": nonce, **fields})


def results(store):
    return [(r.username, r.result) for r in reversed(store.sign_ins())]


def test_signing_in_and_refusals_are_recorded_by_username(store, accounts):  # noqa: F811
    with client_for(store, AccountBook.load(accounts)) as c:
        sign_in(c, username="bob", password="wrong password!", code=code("bob"))
        sign_in(c, username="typed-a-password-here", password=PASSWORD, code=code("bob"))
        sign_in(c, username="bob", password=PASSWORD, code=code("bob"))
    assert results(store) == [
        ("bob", SignInResult.REFUSED),
        (None, SignInResult.REFUSED),  # not an account: the name is not kept
        ("bob", SignInResult.SIGNED_IN),
    ]
    rows = store.conn.execute("SELECT * FROM sign_ins").fetchall()
    text = repr([tuple(r) for r in rows])
    assert "typed-a-password-here" not in text and PASSWORD not in text
    assert code("bob") not in text


def test_attempts_refused_before_any_check_are_not_recorded(store, accounts):  # noqa: F811
    """A locked address or the global slowdown refuses without checking anything, at no
    cost to the sender; recording those would let anyone grow the append-only table
    without limit. Only checked attempts are kept (bounded by those same limits)."""
    with client_for(store, AccountBook.load(accounts)) as c:
        for _ in range(40):
            sign_in(c, username="carol", password="wrong password!", code=code("carol"))
    assert results(store) == [("carol", SignInResult.REFUSED)] * 5


def test_an_attempt_on_a_locked_account_is_recorded_as_such(accounts, store):  # noqa: F811
    from finaethrex.api.security import Sessions

    sessions = Sessions(None, FixedClock(NOW), AccountBook.load(accounts))
    for i in range(6):
        form = {"username": "carol", "password": "wrong password!", "code": code("carol")}
        sessions.login(form, f"v{i}")
        last = (sessions.last_user, sessions.last_result, sessions.last_checked)
    assert last == ("carol", "account_locked", True)


def test_the_read_only_demo_still_records_sign_ins(store, accounts):  # noqa: F811
    with client_for(store, AccountBook.load(accounts), read_only=True) as c:
        assert sign_in(c, username="alice", password=PASSWORD, code=code("alice")).status_code
    assert results(store) == [("alice", SignInResult.SIGNED_IN)]


def test_the_shared_token_is_recorded_without_a_username(store):
    with client_for(store, token=TOKEN) as c:
        sign_in(c, token=TOKEN)
    assert results(store) == [(None, SignInResult.SIGNED_IN)]


def test_a_record_that_cannot_be_written_does_not_stop_the_sign_in(
    store,
    accounts,  # noqa: F811
    monkeypatch,
    caplog,
):
    def broken(*args, **kwargs):
        raise StoreError("sign_ins: disk I/O error")

    monkeypatch.setattr(store, "add_sign_in", broken)
    with caplog.at_level(logging.ERROR), client_for(store, AccountBook.load(accounts)) as c:
        response = sign_in(c, username="alice", password=PASSWORD, code=code("alice"))
        assert response.headers["location"] == "/"
        assert c.get("/proposals").status_code == 200
        csrf(c, "/proposals")
    assert "sign-in could not be recorded" in caplog.text


# --- the record never decides a sign-in ------------------------------------------------------


def file_store(tmp_path):
    from finaethrex.store import Store
    from finaethrex.store.db import connect, migrate

    path = tmp_path / "finaethrex.db"
    conn = connect(path, check_same_thread=False)
    migrate(conn, NOW - timedelta(days=1))
    return Store(conn), path


@pytest.mark.parametrize(
    ("password", "where"), [(PASSWORD, "/"), ("wrong password!", "/login?result=login_failed")]
)
def test_a_busy_database_neither_holds_up_nor_decides_a_sign_in(
    tmp_path,
    accounts,  # noqa: F811
    caplog,
    password,
    where,
):
    import time

    store, path = file_store(tmp_path)
    other = sqlite3.connect(path, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")  # the pipeline holding a write lock
    try:
        with caplog.at_level(logging.ERROR), client_for(store, AccountBook.load(accounts)) as c:
            start = time.monotonic()
            response = sign_in(c, username="alice", password=password, code=code("alice"))
            took = time.monotonic() - start
    finally:
        other.execute("ROLLBACK")
        other.close()
    assert response.headers["location"] == where  # the result is the check's, not the log's
    assert took < 2  # not the 5-second busy timeout
    assert "sign-in could not be recorded" in caplog.text
    assert store.conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000  # restored
    assert store.sign_ins() == ()


def test_the_record_is_written_inside_the_store_lock(store, accounts, monkeypatch):  # noqa: F811
    import threading

    held = []
    client = client_for(store, AccountBook.load(accounts))
    lock = client.app.state.store_lock
    real = store.add_sign_in

    def check(*args, **kwargs):
        free = []
        t = threading.Thread(target=lambda: free.append(lock.acquire(timeout=0)))
        t.start()
        t.join()
        if free[0]:
            lock.release()
        held.append(not free[0])
        return real(*args, **kwargs)

    monkeypatch.setattr(store, "add_sign_in", check)
    with client as c:
        sign_in(c, username="alice", password=PASSWORD, code=code("alice"))
    assert held == [True]
