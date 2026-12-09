"""Several dashboard accounts in one private file, and ``finaethrex-accounts`` to manage it.

Each account has its own username, password (kept as a scrypt hash) and authenticator
key, and can be enabled, disabled or deleted on its own. The dashboard reads the file
named by ``FINAETHREX_DASHBOARD_ACCOUNTS`` and reads it again whenever it changes, so a
disabled, deleted or re-enrolled account is out at its next request and no restart is
needed. The file must be readable by its owner only (mode 600): the dashboard refuses
it otherwise.

On the server, as the service user (it owns the folder; nothing here needs root)::

    sudo -u finaethrex /opt/finaethrex/app/.venv/bin/finaethrex-accounts \\
        --file /opt/finaethrex/accounts/accounts.json add --user alice

``add`` asks for the password twice, shows a QR code (and the key) to scan into Google
Authenticator, and saves nothing until a code from the app is right. Adding an existing
name replaces its password and key after you type the name again (a lost phone). Also
``disable``, ``enable``, ``delete`` (asks for the name again) and ``list``. Nothing here
prints or logs a password, a hash or a key, except the new key on the enrolling screen.

``invite --user NAME --db DATABASE`` makes a *pending* account instead, for someone who
is not at your screen: it prints a temporary password once (kept only as a scrypt hash;
it works once and expires after ``INVITE_TTL``), and no authenticator key exists yet.
The person signs in with it and chooses their own password and key on the site; the
account then *awaits approval* and signs in only after ``enable``. ``delete`` cancels an
invite. The file is written as version 2 only while an invite is open, version 1 else.
"""

from __future__ import annotations

import argparse
import binascii
import fcntl
import getpass as _getpass
import io
import json
import logging
import os
import secrets
import stat
import sys
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

from finaethrex.api.format import stamp
from finaethrex.api.login_account import (
    ISSUER,
    MIN_PASSWORD,
    MIN_SECRET_BYTES,
    USER_RE,
    Account,
    CredentialsError,
    _parse_hash,
    _secret_bytes,
    hash_password,
    new_secret,
    otpauth_uri,
)

ACCOUNTS_ENV = "FINAETHREX_DASHBOARD_ACCOUNTS"
VERSION = 1  # a file with no open invite: what earlier releases read
VERSION_INVITES = 2  # a file holding a pending or awaiting-approval account
TRIES = 3
MAX_FILE_BYTES = 1024 * 1024

# How long an invite's temporary password works (owner, 9 Dec 2026).
INVITE_TTL = timedelta(hours=48)
# The temporary password: 20 characters in four groups, with no look-alikes (0/o, 1/i/l),
# so about 99 random bits: it can be stolen, never guessed.
TEMP_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"
TEMP_GROUPS, TEMP_GROUP_LEN = 4, 5
# The sign-in record's migration that knows the invite results.
RECORD_MIGRATION = 15

# An account's state in the file. ``ready``: an ordinary account, enabled or disabled.
READY, PENDING, AWAITING = "ready", "pending", "awaiting"

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Entry:
    user: str
    enabled: bool
    password_hash: str  # "" while pending: no password chosen yet
    totp_secret: str  # "" while pending: no key exists yet
    state: str = READY
    # Pending only: the temporary password's scrypt hash, when it stops working, and
    # whether it has been used (it works once).
    invite_hash: str | None = None
    invite_expires_at: datetime | None = None
    invite_used: bool = False
    # Awaiting only: when the person finished setup on the site.
    setup_completed_at: datetime | None = None

    @classmethod
    def pending(cls, user: str, invite_hash: str, expires_at: datetime) -> Entry:
        return cls(user, False, "", "", PENDING, invite_hash, expires_at.astimezone(UTC))

    @classmethod
    def awaiting(
        cls, user: str, password_hash: str, totp_secret: str, completed_at: datetime
    ) -> Entry:
        """Set up by the person (their own password and key); not enabled until the owner
        runs ``enable``."""
        return cls(
            user,
            False,
            password_hash,
            totp_secret,
            AWAITING,
            setup_completed_at=completed_at.astimezone(UTC),
        )

    def invite_used_up(self) -> Entry:
        assert self.state == PENDING
        return replace(self, invite_used=True)


def new_temporary_password() -> str:
    groups = (
        "".join(secrets.choice(TEMP_ALPHABET) for _ in range(TEMP_GROUP_LEN))
        for _ in range(TEMP_GROUPS)
    )
    return "-".join(groups)


def normalize_temporary(text: str) -> str:
    """As typed: dashes and spaces left out, any case. The hash is of this form."""
    return "".join(ch for ch in text.lower() if ch not in "- ")


# the file --------------------------------------------------------------------------------


def read_entries(path: Path) -> list[Entry]:
    """The file's accounts, checked. Raises CredentialsError naming the problem, never a
    value from the file."""
    try:
        info = os.stat(path)
    except FileNotFoundError:
        raise CredentialsError(f"the accounts file {path} does not exist") from None
    except OSError as exc:
        raise CredentialsError(f"the accounts file {path} cannot be read: {exc.strerror}") from None
    if info.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise CredentialsError(f"the accounts file {path} is readable by others: make it mode 600")
    if info.st_size > MAX_FILE_BYTES:
        raise CredentialsError(f"the accounts file {path} is too large")
    try:
        body = json.loads(Path(path).read_text())
    except (OSError, UnicodeDecodeError, ValueError, RecursionError):
        raise CredentialsError(f"the accounts file {path} is not an accounts file") from None
    version = body.get("version") if isinstance(body, dict) else None
    if version not in (VERSION, VERSION_INVITES) or type(version) is not int:
        raise CredentialsError(f"the accounts file {path} is not version {VERSION} or 2")
    rows = body.get("accounts")
    if not isinstance(rows, list):
        raise CredentialsError(f"the accounts file {path} has no account list")
    entries: list[Entry] = []
    for i, row in enumerate(rows, 1):
        entries.append(_entry(row, f"account {i} in {path}", invites=version == VERSION_INVITES))
    names = [e.user for e in entries]
    if len(set(names)) != len(names):
        raise CredentialsError(f"the accounts file {path} names an account twice")
    return entries


_PENDING_KEYS = {"user", "state", "invite_hash", "invite_expires_at", "invite_used"}
_AWAITING_KEYS = {"user", "state", "password_hash", "totp_secret", "setup_completed_at"}


def _entry(row: object, where: str, invites: bool = False) -> Entry:
    if invites and isinstance(row, dict) and "state" in row:
        return _invite_entry(row, where)
    if not isinstance(row, dict) or set(row) != {
        "user",
        "enabled",
        "password_hash",
        "totp_secret",
    }:
        raise CredentialsError(f"{where} is not an account")
    user, enabled, hashed, secret = (
        row["user"],
        row["enabled"],
        row["password_hash"],
        row["totp_secret"],
    )
    if not isinstance(user, str) or not USER_RE.fullmatch(user):
        raise CredentialsError(f"{where}: the username is not valid")
    if type(enabled) is not bool:
        raise CredentialsError(f"{where}: enabled must be true or false")
    if not isinstance(hashed, str) or _parse_hash(hashed) is None:
        raise CredentialsError(f"{where}: the password hash is not a scrypt hash")
    try:
        secret_ok = isinstance(secret, str) and len(_secret_bytes(secret)) >= MIN_SECRET_BYTES
    except (ValueError, binascii.Error):
        secret_ok = False
    if not secret_ok:
        raise CredentialsError(
            f"{where}: the authenticator key must be base32, at least {MIN_SECRET_BYTES * 8} bits"
        )
    return Entry(user, enabled, hashed, secret)


def _invite_entry(row: dict, where: str) -> Entry:
    """A pending or awaiting-approval account (version 2 only)."""
    state, user = row.get("state"), row.get("user")
    if not isinstance(user, str) or not USER_RE.fullmatch(user):
        raise CredentialsError(f"{where}: the username is not valid")
    if state == PENDING and set(row) == _PENDING_KEYS:
        hashed, until, used = row["invite_hash"], row["invite_expires_at"], row["invite_used"]
        if not isinstance(hashed, str) or _parse_hash(hashed) is None:
            raise CredentialsError(f"{where}: the invite's hash is not a scrypt hash")
        if type(used) is not bool:
            raise CredentialsError(f"{where}: invite_used must be true or false")
        expires = _zoned_time(until)
        if expires is None:
            raise CredentialsError(f"{where}: the invite's expiry is not a time with a zone")
        return replace(Entry.pending(user, hashed, expires), invite_used=used)
    if state == AWAITING and set(row) == _AWAITING_KEYS:
        ready = _entry(
            {
                "user": user,
                "enabled": False,
                "password_hash": row["password_hash"],
                "totp_secret": row["totp_secret"],
            },
            where,
        )
        completed = _zoned_time(row["setup_completed_at"])
        if completed is None:
            raise CredentialsError(f"{where}: the setup time is not a time with a zone")
        return Entry.awaiting(user, ready.password_hash, ready.totp_secret, completed)
    raise CredentialsError(f"{where} is not an account or an invite")


def _zoned_time(text: object) -> datetime | None:
    try:
        when = datetime.fromisoformat(text) if isinstance(text, str) else None
    except ValueError:
        return None
    return when if when is not None and when.utcoffset() is not None else None


def _row(e: Entry) -> dict:
    if e.state == PENDING:
        assert e.invite_hash is not None and e.invite_expires_at is not None
        return {
            "user": e.user,
            "state": PENDING,
            "invite_hash": e.invite_hash,
            "invite_expires_at": e.invite_expires_at.isoformat(),
            "invite_used": e.invite_used,
        }
    if e.state == AWAITING:
        assert e.setup_completed_at is not None
        return {
            "user": e.user,
            "state": AWAITING,
            "password_hash": e.password_hash,
            "totp_secret": e.totp_secret,
            "setup_completed_at": e.setup_completed_at.isoformat(),
        }
    return {
        "user": e.user,
        "enabled": e.enabled,
        "password_hash": e.password_hash,
        "totp_secret": e.totp_secret,
    }


def write_entries(path: Path, entries: list[Entry]) -> None:
    """Swap the file in whole, mode 600: a reader sees the old file or the new one."""
    invites = any(e.state != READY for e in entries)
    body = {
        "version": VERSION_INVITES if invites else VERSION,
        "accounts": [_row(e) for e in entries],
    }
    path = Path(path)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".accounts-")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps(body, indent=1) + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


class _Refused(Exception):
    pass


@contextmanager
def _locked(path: Path) -> Iterator[None]:
    """One command at a time changes the file (a lock file beside it)."""
    fd = os.open(Path(path).parent / ".accounts.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _update(path: Path, change: Callable[[list[Entry]], tuple[list[Entry], str]]) -> str:
    """Read the file afresh under the lock, apply one change, write it back: a change
    another command made meanwhile to another account (say while add waited for a QR
    scan) is kept; ``change`` refuses one made to its own account. Raises _Refused with
    the reason when the change does not apply."""
    with _locked(path):
        entries = read_entries(path) if Path(path).exists() else []
        new, message = change(entries)
        write_entries(path, new)
    return message


def _claimable(e: Entry, user: str, invite_hash: str | None) -> bool:
    """The pending entry the setup session was started with: same name, same invite
    (not replaced since), its temporary password used to sign in."""
    return (
        e.user == user
        and e.state == PENDING
        and e.invite_used
        and isinstance(invite_hash, str)
        and e.invite_hash == invite_hash
    )


def use_invite(path: Path, entry: Entry, now: datetime) -> bool:
    """The site's first write: mark this invite used, if the file still holds exactly
    this unused, unexpired invite. False (and the file unchanged) otherwise, or if the
    file cannot be written (logged)."""

    def change(current: list[Entry]) -> tuple[list[Entry], str]:
        old = next((e for e in current if e.user == entry.user), None)
        if (
            old is None
            or old != entry
            or old.state != PENDING
            or old.invite_used
            or old.invite_expires_at is None
            or old.invite_expires_at <= now
        ):
            raise _Refused("the invite is not open")
        return [old.invite_used_up() if e is old else e for e in current], ""

    return _site_update(path, change)


def complete_setup(
    path: Path,
    user: str,
    invite_hash: str | None,
    password_hash: str,
    totp_secret: str,
    at: datetime,
) -> bool:
    """The site's one other write (owner, 9 Dec 2026): the named pending account whose
    invite matches, and whose temporary password was used to sign in, becomes awaiting
    approval with the person's own password hash and key. Nothing else: it never adds,
    enables, deletes or changes any other entry, nor this one in any other state. False
    (the file unchanged) when the entry is not that invite any more."""

    try:  # checked as the file's reader checks it: a bad value would lock everyone out
        _entry(
            {"user": user, "enabled": False, "password_hash": password_hash,
             "totp_secret": totp_secret},
            "the new setup",
        )  # fmt: skip
    except CredentialsError:
        return False

    def change(current: list[Entry]) -> tuple[list[Entry], str]:
        old = next((e for e in current if e.user == user), None)
        if old is None or not _claimable(old, user, invite_hash):
            raise _Refused("the invite is not open")
        done = Entry.awaiting(user, password_hash, totp_secret, at)
        return [done if e is old else e for e in current], ""

    return _site_update(path, change)


def _site_update(path: Path, change: Callable[[list[Entry]], tuple[list[Entry], str]]) -> bool:
    if not Path(path).exists():  # the site never creates the file
        return False
    try:
        _update(path, change)
    except _Refused:
        return False
    except (CredentialsError, OSError) as exc:
        logger.error("accounts file could not be written: %s", type(exc).__name__)
        return False
    return True


# the dashboard's view of the file --------------------------------------------------------


class AccountBook:
    """The accounts the dashboard signs in, read again whenever the file changes. If the
    file breaks after the start, nobody signs in until it is fixed (logged)."""

    def __init__(self, path: Path, entries: list[Entry], signature: tuple) -> None:
        self.path = Path(path)
        self._accounts: dict[str, Account] = {}
        self._invites: dict[str, Entry] = {}
        self._signature: tuple | None = None
        self._take(entries, signature)

    @classmethod
    def load(cls, path: Path) -> AccountBook:
        """Raises CredentialsError when the file is missing, open to others, malformed, or
        lists no account."""
        signature = _signature(path)
        entries = read_entries(path)
        if not entries:
            raise CredentialsError(f"the accounts file {path} lists no account")
        return cls(path, entries, signature)

    def _take(self, entries: list[Entry], signature: tuple | None) -> None:
        kept: dict[str, Account] = {}
        for e in entries:
            if e.state != READY or not e.enabled:  # pending and awaiting never sign in
                continue
            old = self._accounts.get(e.user)
            if old is not None and old.same_credentials(e.password_hash, e.totp_secret):
                kept[e.user] = old  # keeps the last used code, so it cannot be used again
            else:
                kept[e.user] = Account(e.user, e.password_hash, e.totp_secret)
        self._accounts = kept
        self._invites = {e.user: e for e in entries if e.state == PENDING}
        self._signature = signature

    def _refresh(self) -> None:
        try:
            signature = _signature(self.path)
        except CredentialsError:
            signature = None
        if signature is not None and signature == self._signature:
            return
        try:
            entries = read_entries(self.path)
        except CredentialsError as exc:
            if self._signature is not None or self._accounts:
                logger.error("accounts file: %s; nobody can sign in until it is fixed", exc)
            self._accounts, self._invites, self._signature = {}, {}, None
            return
        self._take(entries, signature)

    def find(self, user: object) -> Account | None:
        """The enabled account with this username, or None."""
        self._refresh()
        return self._accounts.get(user) if isinstance(user, str) else None

    def current(self, account: Account) -> bool:
        """Whether this account object is still the enabled one with its credentials: not
        disabled, deleted or re-enrolled since."""
        return self.find(account.user) is account

    # invites (part B): only the setup flow in security.py calls these.

    def invite(self, user: object) -> Entry | None:
        """The pending entry with this username (open, used or expired), or None."""
        self._refresh()
        return self._invites.get(user) if isinstance(user, str) else None

    def use_invite(self, entry: Entry, now: datetime) -> bool:
        return use_invite(self.path, entry, now)

    def claim_current(self, user: str, invite_hash: str) -> bool:
        """Whether a setup session's invite is still the one in the file (not cancelled,
        replaced or already set up)."""
        entry = self.invite(user)
        return entry is not None and _claimable(entry, user, invite_hash)

    def complete_setup(
        self, user: str, invite_hash: str, password_hash: str, totp_secret: str, at: datetime
    ) -> bool:
        return complete_setup(self.path, user, invite_hash, password_hash, totp_secret, at)


def _signature(path: Path) -> tuple:
    try:
        info = os.stat(path)
    except OSError:
        raise CredentialsError(f"the accounts file {path} cannot be read") from None
    return (info.st_ino, info.st_mtime_ns, info.st_size, info.st_mode)


# the command -----------------------------------------------------------------------------


def _qr(uri: str) -> str | None:
    try:
        import segno
    except ImportError:
        return None
    buffer = io.StringIO()
    segno.make(uri, error="m").terminal(out=buffer, compact=True)
    return buffer.getvalue().rstrip("\n")


def main(
    argv: list[str] | None = None,
    *,
    getpass: Callable[[str], str] = _getpass.getpass,
    read: Callable[[str], str] = input,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    make_secret: Callable[[], str] = new_secret,
    out: Callable[[str], None] = print,
    make_temporary: Callable[[], str] = new_temporary_password,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--file", type=Path, required=True, help="e.g. /opt/finaethrex/accounts/accounts.json"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for name, text in (
        ("add", "add an account, or give an existing one a new password and key"),
        ("disable", "stop an account signing in; its sessions end"),
        ("enable", "let a disabled account sign in again"),
        ("delete", "remove an account; its sessions end"),
    ):
        commands.add_parser(name, help=text).add_argument("--user", required=True)
    inviting = commands.add_parser(
        "invite", help="a pending account with a one-time temporary password; no key yet"
    )
    inviting.add_argument("--user", required=True)
    inviting.add_argument(
        "--db", type=Path, required=True, help="the database, for the sign-in record"
    )
    commands.add_parser("list", help="the accounts, their states, and open invites")
    args = parser.parse_args(argv)

    path: Path = args.file
    if path.exists():
        try:
            entries = read_entries(path)
        except CredentialsError as exc:
            out(f"{exc}. Nothing was changed.")
            return 2
    else:
        entries = []
    if args.command == "list":
        if not entries:
            out("No accounts.")
        for e in entries:
            out(f"{e.user:<24} {_state_line(e, now())}")
        return 0

    user = args.user
    found = next((e for e in entries if e.user == user), None)
    if args.command == "add":
        return _add(path, user, found, getpass, read, now, make_secret, out)
    if args.command == "invite":
        return _invite(path, args.db, user, found, read, now, make_temporary, out)
    if found is None:
        out(f"There is no account named {user}. Nothing was changed.")
        return 2
    if args.command == "delete":
        if read(f"Type {user} to delete the account: ").strip() != user:
            out("Not confirmed: nothing was written.")
            return 2
    if args.command == "enable" and found.state == AWAITING:
        assert found.setup_completed_at is not None
        out(f"{user} set up their own password and key on the site at")
        out(f"{stamp(found.setup_completed_at)}. Approving lets them sign in from now on.")
        if read(f"Type {user} to approve: ").strip() != user:
            out("Not confirmed: nothing was written.")
            return 2
    command = args.command

    def change(current: list[Entry]) -> tuple[list[Entry], str]:
        # Decided on the file as it is now, under the lock, not as it was read above.
        old = next((e for e in current if e.user == user), None)
        if old is None:
            raise _Refused(f"There is no account named {user}. Nothing was changed.")
        if command == "enable" and found.state == AWAITING and old != found:
            # The setup the owner saw and typed the name for must be the one approved.
            raise _Refused(
                f"The entry for {user} changed meanwhile (another command, or a new "
                "invite). Nothing was written: run list, then enable again if still wanted."
            )
        if command == "delete":
            if old.state != READY:
                return [e for e in current if e is not old], f"Cancelled the invite for {user}."
            return [e for e in current if e is not old], (
                f"Deleted {user}. Its sessions end at their next request."
            )
        if old.state == PENDING:
            raise _Refused(
                f"{user} has not finished setup: nothing to "
                f"{command}. To cancel the invite, use delete. Nothing was changed."
            )
        if old.state == AWAITING:
            if command == "disable":
                raise _Refused(
                    f"{user} is awaiting approval and cannot sign in yet. To refuse it, "
                    "use delete. Nothing was changed."
                )
            approved = Entry(user, True, old.password_hash, old.totp_secret)
            return [approved if e is old else e for e in current], (
                f"Approved and enabled {user}: it can sign in now."
            )
        enabled = command == "enable"
        kept = [replace(e, enabled=enabled) if e is old else e for e in current]
        if enabled:
            return kept, f"Enabled {user}."
        return kept, f"Disabled {user}. Its sessions end at their next request."

    try:
        out(_update(path, change))
    except (_Refused, CredentialsError) as exc:
        out(str(exc))
        return 2
    return 0


def _add(path, user, found, getpass, read, now, make_secret, out) -> int:
    if not USER_RE.fullmatch(user):
        out("The username must be lowercase letters, digits, '.', '_' or '-', up to 64.")
        return 2
    if found is not None:
        out(f"An account named {user} exists. This gives it a new password and key; the")
        out("old key stops working and its sessions end.")
        if read(f"Type {user} to go on: ").strip() != user:
            out("Not confirmed: nothing was written.")
            return 2
    password = getpass(f"Password for {user} (at least {MIN_PASSWORD} characters): ")
    if len(password) < MIN_PASSWORD:
        out(f"The password must be at least {MIN_PASSWORD} characters. Nothing was written.")
        return 2
    if getpass("The same password again: ") != password:
        out("The passwords do not match. Nothing was written.")
        return 2

    secret = make_secret()
    uri = otpauth_uri(user, secret)
    grouped = " ".join(secret[i : i + 4] for i in range(0, len(secret), 4))
    out("")
    out("Scan this with Google Authenticator (+ > Scan a QR code):")
    qr = _qr(uri)
    out(qr if qr is not None else "  (no QR code: the segno package is not installed)")
    out("Or: + > Enter a setup key")
    out(f"  Account name: {ISSUER} ({user})")
    out(f"  Your key:     {grouped}")
    out("  Type of key:  Time based")
    out("")

    hashed = hash_password(password)
    account = Account(user, hashed, secret)
    for _ in range(TRIES):
        code = read("Enter the 6-digit code the app shows now: ")
        if account.check(user, password, code, now()):

            def change(current: list[Entry]) -> tuple[list[Entry], str]:
                old = next((e for e in current if e.user == user), None)
                if old != found:  # e.g. the person finished setup on the site meanwhile
                    raise _Refused(
                        f"The entry for {user} changed meanwhile (another command, or "
                        "setup finished on the site). Nothing was written: run list, "
                        "then add again if it is still wanted."
                    )
                saved = f"Saved {user} to {path}. No restart is needed."
                if old is None:
                    return [*current, Entry(user, True, hashed, secret)], saved
                if old.state != READY:  # set up at the owner's screen: the invite ends
                    entry = Entry(user, True, hashed, secret)
                    return [entry if e is old else e for e in current], saved
                # A new password and key do not change whether the account may sign in.
                entry = Entry(user, old.enabled, hashed, secret)
                if not old.enabled:
                    saved += f" {user} is still disabled: enable it with the enable command."
                return [entry if e is old else e for e in current], saved

            try:
                out(_update(path, change))
            except _Refused as exc:
                out(str(exc))
                return 2
            except CredentialsError as exc:
                out(f"{exc}. Nothing was written.")
                return 2
            return 0
        out("That code is not right. Check the QR code or key, and the phone's time.")
    out(f"No right code in {TRIES} tries: nothing was written.")
    return 2


def _state_line(e: Entry, now: datetime) -> str:
    if e.state == AWAITING:
        assert e.setup_completed_at is not None
        return (
            f"awaiting approval: set up {stamp(e.setup_completed_at)}; run enable to let it sign in"
        )
    if e.state == PENDING:
        assert e.invite_expires_at is not None
        if e.invite_used:
            return "pending: invite used, setup not finished; invite again or delete"
        if e.invite_expires_at <= now:
            return f"pending: invite expired {stamp(e.invite_expires_at)}; invite again or delete"
        return f"pending: invite expires {stamp(e.invite_expires_at)}"
    return "enabled" if e.enabled else "disabled"


def _record_store(db: Path, out: Callable[[str], None]):
    """The database's store, for the sign-in record; None (said why) if it cannot take
    the invite results. Never creates a database."""
    from finaethrex.store import Store
    from finaethrex.store.db import applied_versions, connect

    if not Path(db).is_file():
        out(f"The database {db} does not exist. Nothing was written.")
        return None
    try:
        conn = connect(db)
        version = max(applied_versions(conn), default=0)
    except Exception as exc:  # noqa: BLE001 - said, never the database's contents
        out(f"The database {db} could not be opened ({type(exc).__name__}). Nothing was written.")
        return None
    if version < RECORD_MIGRATION:
        conn.close()
        out(
            f"The database is at migration {version}; recording invites needs migration "
            f"{RECORD_MIGRATION} (deploy this release first). Nothing was written."
        )
        return None
    return Store(conn)


def _invite(path, db, user, found, read, now, make_temporary, out) -> int:
    if not USER_RE.fullmatch(user):
        out("The username must be lowercase letters, digits, '.', '_' or '-', up to 64.")
        return 2
    if found is not None and found.state == READY:
        out(
            f"An account named {user} already exists. To give it a new password and key, "
            "use add; to start again, delete it first. Nothing was written."
        )
        return 2
    store = _record_store(db, out)
    if store is None:
        return 2
    try:
        if found is not None:
            out(f"{user} has an open invite ({_state_line(found, now())}).")
            out("Inviting again replaces it: the old temporary password, and any setup")
            out("waiting for approval, stop working.")
            if read(f"Type {user} to go on: ").strip() != user:
                out("Not confirmed: nothing was written.")
                return 2
        temporary = make_temporary()
        at = now()
        entry = Entry.pending(user, hash_password(normalize_temporary(temporary)), at + INVITE_TTL)

        def change(current: list[Entry]) -> tuple[list[Entry], str]:
            old = next((e for e in current if e.user == user), None)
            if old != found:  # what the owner confirmed (or not) must be what is replaced
                raise _Refused(
                    f"The entry for {user} changed meanwhile (another command). Nothing "
                    "was written: run list, then invite again if it is still wanted."
                )
            if old is None:
                return [*current, entry], ""
            return [entry if e is old else e for e in current], ""

        try:
            _update(path, change)
        except (_Refused, CredentialsError) as exc:
            out(f"{exc}" if isinstance(exc, _Refused) else f"{exc}. Nothing was written.")
            return 2
        expires = stamp(entry.invite_expires_at)
        out(f"Invited {user}. Their temporary password, shown only now:")
        out("")
        out(f"    {temporary}")
        out("")
        out(f"It works once, until {expires}. Send the person the site's address, their")
        out("username and this temporary password, best by two different channels. They")
        out("sign in with it (leaving the code box empty), choose their own password and")
        out("scan a QR code. The account then awaits your approval: see list, then enable.")
        try:
            store.add_sign_in(at, user, "invited")
        except Exception as exc:  # noqa: BLE001 - the invite stands; say so
            out(f"The invite is saved, but it could not be recorded ({type(exc).__name__}).")
        return 0
    finally:
        store.conn.close()


def run() -> None:
    sys.exit(main())


if __name__ == "__main__":
    run()
