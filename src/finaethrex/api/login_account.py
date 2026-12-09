"""One dashboard account: a username, a password and an authenticator code.

The code is a time-based one-time password (RFC 6238: SHA-1, 6 digits, 30 seconds),
which is what Google Authenticator shows. The account is set from three environment
variables, written by ``python -m finaethrex.api.enrol``:

* ``FINAETHREX_DASHBOARD_USER``: the username.
* ``FINAETHREX_DASHBOARD_PASSWORD_HASH``: ``scrypt:N:r:p:salt:hash`` (base64url), never
  the password itself.
* ``FINAETHREX_DASHBOARD_TOTP_SECRET``: the authenticator key, base32.

All three or none. With an account set, only it logs in. For several accounts, use an
accounts file instead (:mod:`finaethrex.api.accounts`). A code is accepted from one
step either side of now (clock drift) and never twice. Nothing here logs or echoes a
setting's value.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import re
import secrets
import struct
from collections.abc import Mapping
from datetime import datetime
from urllib.parse import quote

from finaethrex.api.security import DashboardConfigError, same

USER_ENV = "FINAETHREX_DASHBOARD_USER"
PASSWORD_ENV = "FINAETHREX_DASHBOARD_PASSWORD_HASH"
TOTP_ENV = "FINAETHREX_DASHBOARD_TOTP_SECRET"
ENV_KEYS = (USER_ENV, PASSWORD_ENV, TOTP_ENV)

ISSUER = "Tradaethrex"  # the name Google Authenticator shows
STEP_SECONDS = 30
DIGITS = 6
SKEW_STEPS = 1
MIN_SECRET_BYTES = 16  # 128 bits; new secrets are 160
MIN_PASSWORD = 12
USER_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
CODE_RE = re.compile(r"\d{6}")
SCRYPT_N, SCRYPT_R, SCRYPT_P, SCRYPT_LEN = 2**15, 8, 1, 32
SCRYPT_MAXMEM = 64 * 1024 * 1024


class CredentialsError(DashboardConfigError):
    pass


# the code --------------------------------------------------------------------------------


def _secret_bytes(secret: str) -> bytes:
    text = secret.replace(" ", "").upper()
    return base64.b32decode(text + "=" * (-len(text) % 8))


def totp(secret: str, step: int) -> str:
    """The code for one 30-second step (RFC 4226 HOTP on the step counter)."""
    digest = hmac.new(_secret_bytes(secret), struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(value % 10**DIGITS).zfill(DIGITS)


def step_of(when: datetime) -> int:
    return int(when.timestamp()) // STEP_SECONDS


def code_step(secret: str, code: object, now: datetime) -> int | None:
    """The step of the key's code the person typed (one step either side of now), or None.
    Spaces are ignored; anything but 6 digits, an empty box included, is never right."""
    if not isinstance(code, str):
        return None
    code = code.replace(" ", "")
    if not CODE_RE.fullmatch(code):
        return None
    current = step_of(now)
    found = None
    for step in range(current - SKEW_STEPS, current + SKEW_STEPS + 1):
        if hmac.compare_digest(totp(secret, step), code):
            found = step
    return found


def new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode()


def otpauth_uri(user: str, secret: str) -> str:
    """The setup link an authenticator app reads (as a QR code, or pasted)."""
    return (
        f"otpauth://totp/{quote(ISSUER)}:{quote(user)}?secret={secret}&issuer={quote(ISSUER)}"
        f"&algorithm=SHA1&digits={DIGITS}&period={STEP_SECONDS}"
    )


# the password ----------------------------------------------------------------------------


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(
        password.encode("utf-8", "surrogatepass"),
        salt=salt,
        n=n,
        r=r,
        p=p,
        maxmem=SCRYPT_MAXMEM,
        dklen=SCRYPT_LEN,
    )


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = _scrypt(password, salt, SCRYPT_N, SCRYPT_R, SCRYPT_P)
    return f"scrypt:{SCRYPT_N}:{SCRYPT_R}:{SCRYPT_P}:{_b64(salt)}:{_b64(digest)}"


def _parse_hash(encoded: str) -> tuple[int, int, int, bytes, bytes] | None:
    parts = encoded.split(":")
    if len(parts) != 6 or parts[0] != "scrypt":
        return None
    try:
        n, r, p = (int(x) for x in parts[1:4])
        salt, digest = _unb64(parts[4]), _unb64(parts[5])
    except (ValueError, binascii.Error):
        return None
    if n < 2**14 or n & (n - 1) or not 1 <= r <= 32 or not 1 <= p <= 16:
        return None
    if len(salt) < 16 or len(digest) != SCRYPT_LEN:
        return None
    return n, r, p, salt, digest


def verify_password(password: str | None, encoded: str) -> bool:
    parsed = _parse_hash(encoded)
    if parsed is None or not isinstance(password, str):
        return False
    n, r, p, salt, digest = parsed
    return hmac.compare_digest(_scrypt(password, salt, n, r, p), digest)


# the account -----------------------------------------------------------------------------


class Account:
    def __init__(self, user: str, password_hash: str, secret: str) -> None:
        self.user = user
        self._hash = password_hash
        self._secret = secret
        self._last_step: int | None = None  # the step of the last code that logged in

    def same_credentials(self, password_hash: str, secret: str) -> bool:
        return self._hash == password_hash and self._secret == secret

    def _code_step(self, code: str | None, now: datetime) -> int | None:
        return code_step(self._secret, code, now)

    def check(
        self, user: str | None, password: str | None, code: str | None, now: datetime
    ) -> bool:
        """All three right, and the code not used before. Every part is checked every
        time, so the time taken does not say which part was wrong."""
        user_ok = same(user, self.user)
        password_ok = verify_password(password, self._hash)
        step = self._code_step(code, now)
        fresh = step is not None and (self._last_step is None or step > self._last_step)
        if user_ok and password_ok and fresh:
            self._last_step = step
            return True
        return False


def account_from_env(environ: Mapping[str, str]) -> Account | None:
    """The account the environment sets, or None when it sets none. Raises
    CredentialsError for a partial or malformed account, naming the variable only."""
    values = {key: (environ.get(key) or "").strip() for key in ENV_KEYS}
    present = [key for key in ENV_KEYS if values[key]]
    if not present:
        return None
    missing = [key for key in ENV_KEYS if not values[key]]
    if missing:
        raise CredentialsError(
            f"an account needs all of {', '.join(ENV_KEYS)}; missing {', '.join(missing)}"
        )
    if not USER_RE.fullmatch(values[USER_ENV]):
        raise CredentialsError(
            f"{USER_ENV} must be lowercase letters, digits, '.', '_' or '-', up to 64"
        )
    if _parse_hash(values[PASSWORD_ENV]) is None:
        raise CredentialsError(
            f"{PASSWORD_ENV} is not a scrypt hash: set it with python -m finaethrex.api.enrol"
        )
    try:
        secret_ok = len(_secret_bytes(values[TOTP_ENV])) >= MIN_SECRET_BYTES
    except (ValueError, binascii.Error):
        secret_ok = False
    if not secret_ok:
        raise CredentialsError(
            f"{TOTP_ENV} must be a base32 key of at least {MIN_SECRET_BYTES * 8} bits"
        )
    return Account(values[USER_ENV], values[PASSWORD_ENV], values[TOTP_ENV])


class SingleAccount:
    """The one account the environment sets, seen the way the dashboard sees an accounts
    file (:class:`finaethrex.api.accounts.AccountBook`)."""

    def __init__(self, account: Account) -> None:
        self._account = account

    def find(self, user: object) -> Account | None:
        return self._account if isinstance(user, str) and user == self._account.user else None

    def current(self, account: Account) -> bool:
        return account is self._account

    def invite(self, user: object) -> None:
        """No invites: they need an accounts file."""
        return None

    def claim_current(self, user: str, invite_hash: str) -> bool:
        return False
