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
import stat
import sys
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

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
VERSION = 1
TRIES = 3
MAX_FILE_BYTES = 1024 * 1024

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Entry:
    user: str
    enabled: bool
    password_hash: str
    totp_secret: str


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
    if not isinstance(body, dict) or body.get("version") != VERSION:
        raise CredentialsError(f"the accounts file {path} is not version {VERSION}")
    rows = body.get("accounts")
    if not isinstance(rows, list):
        raise CredentialsError(f"the accounts file {path} has no account list")
    entries: list[Entry] = []
    for i, row in enumerate(rows, 1):
        entries.append(_entry(row, f"account {i} in {path}"))
    names = [e.user for e in entries]
    if len(set(names)) != len(names):
        raise CredentialsError(f"the accounts file {path} names an account twice")
    return entries


def _entry(row: object, where: str) -> Entry:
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


def write_entries(path: Path, entries: list[Entry]) -> None:
    """Swap the file in whole, mode 600: a reader sees the old file or the new one."""
    body = {
        "version": VERSION,
        "accounts": [
            {
                "user": e.user,
                "enabled": e.enabled,
                "password_hash": e.password_hash,
                "totp_secret": e.totp_secret,
            }
            for e in entries
        ],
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
    another command made meanwhile (say while add waited for a QR scan) is kept. Raises
    _Refused with the reason when the change does not apply."""
    with _locked(path):
        entries = read_entries(path) if Path(path).exists() else []
        new, message = change(entries)
        write_entries(path, new)
    return message


# the dashboard's view of the file --------------------------------------------------------


class AccountBook:
    """The accounts the dashboard signs in, read again whenever the file changes. If the
    file breaks after the start, nobody signs in until it is fixed (logged)."""

    def __init__(self, path: Path, entries: list[Entry], signature: tuple) -> None:
        self.path = Path(path)
        self._accounts: dict[str, Account] = {}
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
            if not e.enabled:
                continue
            old = self._accounts.get(e.user)
            if old is not None and old.same_credentials(e.password_hash, e.totp_secret):
                kept[e.user] = old  # keeps the last used code, so it cannot be used again
            else:
                kept[e.user] = Account(e.user, e.password_hash, e.totp_secret)
        self._accounts = kept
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
            self._accounts, self._signature = {}, None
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
    commands.add_parser("list", help="the accounts and whether each is enabled")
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
            out(f"{e.user:<24} {'enabled' if e.enabled else 'disabled'}")
        return 0

    user = args.user
    found = next((e for e in entries if e.user == user), None)
    if args.command == "add":
        return _add(path, user, found, getpass, read, now, make_secret, out)
    if found is None:
        out(f"There is no account named {user}. Nothing was changed.")
        return 2
    if args.command == "delete":
        if read(f"Type {user} to delete the account: ").strip() != user:
            out("Not confirmed: nothing was written.")
            return 2
    command = args.command

    def change(current: list[Entry]) -> tuple[list[Entry], str]:
        if not any(e.user == user for e in current):
            raise _Refused(f"There is no account named {user}. Nothing was changed.")
        if command == "delete":
            return [e for e in current if e.user != user], (
                f"Deleted {user}. Its sessions end at their next request."
            )
        enabled = command == "enable"
        kept = [replace(e, enabled=enabled) if e.user == user else e for e in current]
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
                saved = f"Saved {user} to {path}. No restart is needed."
                if old is None:
                    return [*current, Entry(user, True, hashed, secret)], saved
                # A new password and key do not change whether the account may sign in.
                entry = Entry(user, old.enabled, hashed, secret)
                if not old.enabled:
                    saved += f" {user} is still disabled: enable it with the enable command."
                return [entry if e is old else e for e in current], saved

            try:
                out(_update(path, change))
            except CredentialsError as exc:
                out(f"{exc}. Nothing was written.")
                return 2
            return 0
        out("That code is not right. Check the QR code or key, and the phone's time.")
    out(f"No right code in {TRIES} tries: nothing was written.")
    return 2


def run() -> None:
    sys.exit(main())


if __name__ == "__main__":
    run()
