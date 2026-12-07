"""Set up the dashboard account: ``sudo python -m finaethrex.api.enrol --user admin
--env-file /etc/finaethrex/env``.

Asks for the password twice, shows the key to add to Google Authenticator, then asks
for one code from the app. Only when that code is right does it write the three
settings into the environment file (mode 600), keeping every other line. Run it again
to change the password or move to a new phone; restart the dashboard afterwards.
"""

from __future__ import annotations

import argparse
import getpass as _getpass
import os
import sys
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from finaethrex.api.login_account import (
    ENV_KEYS,
    ISSUER,
    MIN_PASSWORD,
    PASSWORD_ENV,
    TOTP_ENV,
    USER_ENV,
    USER_RE,
    Account,
    hash_password,
    new_secret,
    otpauth_uri,
)

TRIES = 3


def _write(env_file: Path, values: dict[str, str]) -> None:
    """Replace the account's lines, keep the rest, and swap the file in at mode 600."""
    kept = []
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            if line.split("=", 1)[0].strip() not in ENV_KEYS:
                kept.append(line)
    lines = kept + [f"{key}={values[key]}" for key in ENV_KEYS]
    fd, tmp = tempfile.mkstemp(dir=env_file.parent, prefix=".env-")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write("\n".join(lines) + "\n")
        os.replace(tmp, env_file)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def enrol(
    argv: list[str] | None = None,
    *,
    getpass: Callable[[str], str] = _getpass.getpass,
    read: Callable[[str], str] = input,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    make_secret: Callable[[], str] = new_secret,
    out: Callable[[str], None] = print,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--user", required=True, help="the username, e.g. admin")
    parser.add_argument("--env-file", type=Path, required=True, help="e.g. /etc/finaethrex/env")
    args = parser.parse_args(argv)

    if not USER_RE.fullmatch(args.user):
        out("The username must be lowercase letters, digits, '.', '_' or '-', up to 64.")
        return 2
    password = getpass(f"Password for {args.user} (at least {MIN_PASSWORD} characters): ")
    if len(password) < MIN_PASSWORD:
        out(f"The password must be at least {MIN_PASSWORD} characters. Nothing was written.")
        return 2
    if getpass("The same password again: ") != password:
        out("The passwords do not match. Nothing was written.")
        return 2

    secret = make_secret()
    grouped = " ".join(secret[i : i + 4] for i in range(0, len(secret), 4))
    out("")
    out("In Google Authenticator: + > Enter a setup key")
    out(f"  Account name: {ISSUER} ({args.user})")
    out(f"  Your key:     {grouped}")
    out("  Type of key:  Time based")
    out(f"Or open this setup link with the app: {otpauth_uri(args.user, secret)}")
    out("")

    values = {USER_ENV: args.user, PASSWORD_ENV: hash_password(password), TOTP_ENV: secret}
    account = Account(args.user, values[PASSWORD_ENV], secret)
    for _ in range(TRIES):
        code = read("Enter the 6-digit code the app shows now: ")
        if account.check(args.user, password, code, now()):
            _write(args.env_file, values)
            out(f"Saved to {args.env_file}. Restart the dashboard to use it:")
            out("  sudo systemctl restart finaethrex")
            return 0
        out("That code is not right. Check the key was typed exactly, and the phone's time.")
    out(f"No right code in {TRIES} tries: nothing was written.")
    return 2


if __name__ == "__main__":
    sys.exit(enrol())
