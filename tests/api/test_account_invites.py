"""Invites, part A (owner, 9 Dec 2026): ``finaethrex-accounts invite`` makes a pending
account with a temporary password printed once, so nobody has to be sent an
authenticator key. The person sets up their own password and key on the site (part B);
the account then waits for the owner's ``enable``.

Here: the file's pending and awaiting-approval accounts, the command, and the sign-in
record's ``invited`` row. The site ignores every account that is not enabled.
"""

import json
from datetime import timedelta

import pytest

from finaethrex.api.accounts import (
    INVITE_TTL,
    TEMP_ALPHABET,
    AccountBook,
    Entry,
    new_temporary_password,
    read_entries,
    write_entries,
)
from finaethrex.api.accounts import main as accounts_main
from finaethrex.api.format import stamp
from finaethrex.api.login_account import CredentialsError, hash_password
from finaethrex.store import SignInResult, Store
from finaethrex.store.db import connect, migrate
from tests.api.helpers import NOW
from tests.api.test_accounts import PASSWORD, SECRETS, cli, code

TEMP = "k7m2p-9qrst-vwxyz-abcde"  # as printed; stored only as a hash


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "finaethrex.db"
    conn = connect(path)
    migrate(conn, NOW - timedelta(days=1))
    conn.close()
    return path


def invite(path, db, user, *, typed=(), when=NOW, temp=TEMP):
    out: list[str] = []
    answers = iter(typed)
    status = accounts_main(
        ["--file", str(path), "invite", "--user", user, "--db", str(db)],
        getpass=lambda prompt: pytest.fail("invite asks for no password"),
        read=lambda prompt: next(answers),
        now=lambda: when,
        make_secret=lambda: pytest.fail("invite makes no authenticator key"),
        make_temporary=lambda: temp,
        out=out.append,
    )
    return status, "\n".join(out)


def rows(path):
    return {r["user"]: r for r in json.loads(path.read_text())["accounts"]}


def records(db):
    conn = connect(db)
    try:
        return [(s.username, s.result) for s in Store(conn).sign_ins()]
    finally:
        conn.close()


@pytest.fixture
def accounts(tmp_path):
    path = tmp_path / "accounts" / "accounts.json"
    path.parent.mkdir(mode=0o700)
    for user in ("alice", "bob"):
        assert cli(path, "add", "--user", user)[0] == 0
    return path


def awaiting(path, user="dora"):
    """As part B leaves it: set up by the person, waiting for the owner."""
    entries = read_entries(path)
    secret = SECRETS["carol"]
    done = Entry.awaiting(user, hash_password(PASSWORD), secret, NOW)
    write_entries(path, [done if e.user == user else e for e in entries])


# invite ----------------------------------------------------------------------------------


def test_invite_makes_a_pending_account_with_the_temporary_password_shown_once(accounts, db):
    status, out = invite(accounts, db, "dora")
    assert status == 0
    assert out.count(TEMP) == 1
    expires = NOW + INVITE_TTL
    assert stamp(expires) in out
    row = rows(accounts)["dora"]
    assert row["state"] == "pending" and row["invite_used"] is False
    assert row["invite_expires_at"] == expires.isoformat()
    assert "password_hash" not in row and "totp_secret" not in row  # no key exists yet
    text = accounts.read_text()
    assert TEMP not in text and TEMP.replace("-", "") not in text
    assert row["invite_hash"].startswith("scrypt:")
    assert json.loads(text)["version"] == 2
    assert accounts.stat().st_mode & 0o777 == 0o600
    assert set(rows(accounts)) == {"alice", "bob", "dora"}  # the others kept


def test_the_invite_lasts_48_hours():
    assert timedelta(hours=48) == INVITE_TTL


def test_invite_is_recorded_in_the_sign_in_record(accounts, db):
    invite(accounts, db, "dora")
    assert records(db) == [("dora", SignInResult.INVITED)]


def test_invite_needs_the_database_and_writes_nothing_without_it(accounts, tmp_path):
    before = accounts.read_bytes()
    status, out = invite(accounts, tmp_path / "missing.db", "dora")
    assert status == 2 and "Nothing was written" in out and TEMP not in out
    assert accounts.read_bytes() == before
    assert not (tmp_path / "missing.db").exists()


def test_invite_refuses_a_database_without_the_record(accounts, tmp_path):
    from finaethrex.store.db import load_migrations

    old = tmp_path / "old.db"
    conn = connect(old)
    migrate(conn, NOW, tuple(m for m in load_migrations() if m.version <= 14))
    conn.close()
    before = accounts.read_bytes()
    status, out = invite(accounts, old, "dora")
    assert status == 2 and "migration" in out and TEMP not in out
    assert accounts.read_bytes() == before


@pytest.mark.parametrize("state", ["enabled", "disabled"])
def test_invite_refuses_an_account_that_exists(accounts, db, state):
    if state == "disabled":
        cli(accounts, "disable", "--user", "alice")
    before = accounts.read_bytes()
    status, out = invite(accounts, db, "alice")
    assert status == 2 and "already" in out and TEMP not in out
    assert accounts.read_bytes() == before
    assert records(db) == []


def test_a_bad_username_is_refused(accounts, db):
    status, out = invite(accounts, db, "Not Valid")
    assert status == 2 and TEMP not in out
    assert "Not Valid" not in json.dumps(rows(accounts))


@pytest.mark.parametrize("first", ["pending", "awaiting"])
def test_inviting_again_replaces_the_invite_only_after_typing_the_name(accounts, db, first):
    invite(accounts, db, "dora", temp="aaaaa-bbbbb-ccccc-ddddd")
    if first == "awaiting":
        awaiting(accounts)
    before = accounts.read_bytes()
    status, out = invite(accounts, db, "dora", typed=["nope"])
    assert status == 2 and accounts.read_bytes() == before
    status, out = invite(accounts, db, "dora", typed=["dora"], when=NOW + timedelta(hours=1))
    assert status == 0 and TEMP in out
    row = rows(accounts)["dora"]
    assert row["state"] == "pending"
    assert row["invite_expires_at"] == (NOW + timedelta(hours=1) + INVITE_TTL).isoformat()


def test_the_temporary_password_is_long_random_and_easy_to_read():
    a, b = new_temporary_password(), new_temporary_password()
    assert a != b
    groups = a.split("-")
    assert [len(g) for g in groups] == [5, 5, 5, 5]
    assert set("".join(groups)) <= set(TEMP_ALPHABET)
    assert not set("01ilo") & set(TEMP_ALPHABET)  # no look-alikes
    assert len(TEMP_ALPHABET) ** 20 >= 2**96


# list, enable, disable, delete -------------------------------------------------------------


def test_list_shows_pending_with_expiry_and_awaiting_accounts(accounts, db):
    invite(accounts, db, "dora")
    invite(accounts, db, "erin", temp="aaaaa-bbbbb-ccccc-ddddd")
    awaiting(accounts, "erin")
    status, out = cli(accounts, "list")
    assert status == 0
    lines = {line.split()[0]: line for line in out.splitlines()}
    assert "enabled" in lines["alice"]
    assert "pending" in lines["dora"]
    assert stamp(NOW + INVITE_TTL) in lines["dora"]
    assert "awaiting approval" in lines["erin"] and "enable" in lines["erin"]
    assert "scrypt" not in out and TEMP not in out


def test_list_says_when_an_invite_has_expired_or_been_used(accounts, db):
    invite(accounts, db, "dora", when=NOW - INVITE_TTL - timedelta(minutes=1))
    invite(accounts, db, "erin", temp="aaaaa-bbbbb-ccccc-ddddd")
    entries = read_entries(accounts)
    write_entries(accounts, [e.invite_used_up() if e.user == "erin" else e for e in entries])
    out = cli(accounts, "list")[1]
    lines = {line.split()[0]: line for line in out.splitlines()}
    assert "expired" in lines["dora"]
    assert "used" in lines["erin"] and "not finished" in lines["erin"]


def test_enable_approves_an_awaiting_account(accounts, db):
    invite(accounts, db, "dora")
    awaiting(accounts)
    assert AccountBook.load(accounts).find("dora") is None  # not before approval
    status, out = cli(accounts, "enable", "--user", "dora", typed=["dora"])
    assert status == 0 and "dora" in out
    row = rows(accounts)["dora"]
    assert row["enabled"] is True and "state" not in row
    book = AccountBook.load(accounts)
    assert book.find("dora").check("dora", PASSWORD, code("carol"), NOW)
    assert json.loads(accounts.read_text())["version"] == 1  # nothing pending is left


def test_enable_refuses_a_pending_account(accounts, db):
    invite(accounts, db, "dora")
    before = accounts.read_bytes()
    status, out = cli(accounts, "enable", "--user", "dora")
    assert status == 2 and "not finished" in out
    assert accounts.read_bytes() == before


@pytest.mark.parametrize("first", ["pending", "awaiting"])
def test_disable_refuses_an_invite_and_points_to_delete(accounts, db, first):
    invite(accounts, db, "dora")
    if first == "awaiting":
        awaiting(accounts)
    before = accounts.read_bytes()
    status, out = cli(accounts, "disable", "--user", "dora")
    assert status == 2 and "delete" in out
    assert accounts.read_bytes() == before


@pytest.mark.parametrize("first", ["pending", "awaiting"])
def test_delete_cancels_an_invite(accounts, db, first):
    invite(accounts, db, "dora")
    if first == "awaiting":
        awaiting(accounts)
    assert cli(accounts, "delete", "--user", "dora", typed=["x"])[0] == 2
    status, out = cli(accounts, "delete", "--user", "dora", typed=["dora"])
    assert status == 0
    assert set(rows(accounts)) == {"alice", "bob"}
    assert json.loads(accounts.read_text())["version"] == 1


def test_add_over_an_invite_makes_an_enabled_account(accounts, db):
    """For someone at the owner's screen: add still works, invite or not."""
    invite(accounts, db, "dora")
    status, _ = cli(
        accounts,
        "add",
        "--user",
        "dora",
        typed=["dora"],
        codes=[code("carol")],
        secret=SECRETS["carol"],
    )
    assert status == 0
    assert AccountBook.load(accounts).find("dora").check("dora", PASSWORD, code("carol"), NOW)


# the site ---------------------------------------------------------------------------------


def test_the_site_ignores_pending_and_awaiting_accounts(accounts, db):
    invite(accounts, db, "dora")
    invite(accounts, db, "erin", temp="aaaaa-bbbbb-ccccc-ddddd")
    awaiting(accounts, "erin")
    book = AccountBook.load(accounts)
    assert book.find("dora") is None and book.find("erin") is None
    assert book.find("alice") is not None


def test_a_file_with_only_an_invite_loads_but_lets_nobody_in(tmp_path, db):
    path = tmp_path / "accounts" / "accounts.json"
    path.parent.mkdir(mode=0o700)
    invite(path, db, "dora")
    assert AccountBook.load(path).find("dora") is None


# the file ---------------------------------------------------------------------------------


def test_a_version_1_file_is_still_read(accounts):
    assert json.loads(accounts.read_text())["version"] == 1
    assert {e.user for e in read_entries(accounts)} == {"alice", "bob"}


def write_body(path, body):
    path.write_text(json.dumps(body))
    path.chmod(0o600)


def pending_row(**changes):
    row = {
        "user": "dora",
        "state": "pending",
        "invite_hash": hash_password(TEMP),
        "invite_expires_at": (NOW + INVITE_TTL).isoformat(),
        "invite_used": False,
    }
    return row | changes


@pytest.mark.parametrize(
    "row",
    [
        pending_row(state="something"),
        pending_row(invite_hash="plain"),
        pending_row(invite_expires_at="tomorrow"),
        pending_row(invite_expires_at="2026-12-11T09:00:00"),  # no zone
        pending_row(invite_used="no"),
        pending_row(totp_secret=SECRETS["alice"]),  # a key before setup
        {k: v for k, v in pending_row().items() if k != "invite_hash"},
        {"user": "dora", "state": "awaiting", "password_hash": "plain", "totp_secret": "x"},
        {
            "user": "dora",
            "state": "awaiting",
            "enabled": True,
            "password_hash": hash_password(PASSWORD),
            "totp_secret": SECRETS["alice"],
        },
    ],
)
def test_a_malformed_invite_is_refused(tmp_path, row):
    path = tmp_path / "accounts.json"
    write_body(path, {"version": 2, "accounts": [row]})
    with pytest.raises(CredentialsError):
        read_entries(path)


def test_a_version_1_file_cannot_hold_an_invite(tmp_path):
    path = tmp_path / "accounts.json"
    write_body(path, {"version": 1, "accounts": [pending_row()]})
    with pytest.raises(CredentialsError):
        read_entries(path)


@pytest.mark.parametrize("meanwhile", ["invite", "setup"])
def test_an_invite_made_or_changed_meanwhile_is_not_replaced_unasked(accounts, db, meanwhile):
    """What the owner confirmed (nothing, here) must be what is replaced: a change made
    by another command between the first read and the lock refuses this invite."""
    if meanwhile == "setup":
        invite(accounts, db, "dora", temp="aaaaa-bbbbb-ccccc-ddddd")

    def other_change_then_temp():
        if meanwhile == "invite":
            assert invite(accounts, db, "dora", temp="fffff-ggggg-hhhhh-jjjjj")[0] == 0
        else:
            awaiting(accounts)
        after.append(accounts.read_bytes())
        return TEMP

    after: list[bytes] = []
    out: list[str] = []
    status = accounts_main(
        ["--file", str(accounts), "invite", "--user", "dora", "--db", str(db)],
        read=lambda prompt: "dora",
        now=lambda: NOW,
        make_temporary=other_change_then_temp,
        out=out.append,
    )
    assert status == 2 and "meanwhile" in "\n".join(out)
    assert TEMP not in "\n".join(out)
    assert accounts.read_bytes() == after[0]  # the other command's change stands
