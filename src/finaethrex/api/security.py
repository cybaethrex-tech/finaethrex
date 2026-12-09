"""Sessions, CSRF, the bind check, request checks and response headers.

* The session token comes from FINAETHREX_DASHBOARD_TOKEN. Logging in with it starts a
  server-side session: a random id in an HttpOnly, SameSite=Strict cookie. The token
  itself is never stored in a cookie, a page or a log.
* Each session has its own CSRF token, sent as a hidden form field and checked on
  every POST. The login form has its own one-off CSRF value (double submit).
* Every POST must also come from the same origin (Origin, or Referer if absent).
* With no token set, the dashboard is read-only: every POST is refused. It may then
  only bind to a loopback address.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import logging
import re
import secrets
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING
from urllib.parse import parse_qsl, urlsplit

from finaethrex.api.clock import Clock

if TYPE_CHECKING:
    from finaethrex.api.accounts import AccountBook, Entry
    from finaethrex.api.login_account import Account, SingleAccount

logger = logging.getLogger(__name__)

TOKEN_ENV = "FINAETHREX_DASHBOARD_TOKEN"
MIN_TOKEN_LENGTH = 16
SESSION_COOKIE = "fx_session"
LOGIN_COOKIE = "fx_login"
SESSION_TTL = timedelta(hours=12)
# A setup-only session (an invite's temporary password, owner 9 Dec 2026): it opens
# /setup and nothing else, and ends when setup is finished or after this long.
SETUP_TTL = timedelta(minutes=15)
MAX_FAILURES = 5
FAILURE_WINDOW = timedelta(minutes=5)
LOCKOUT = timedelta(minutes=5)
# Per account (owner, 9 Dec 2026): MAX_FAILURES wrong sign-ins for one username within
# FAILURE_WINDOW, from any visitors, lock that account alone for this long.
ACCOUNT_LOCKOUT = timedelta(minutes=15)
MAX_TRACKED_VISITORS = 10_000  # failure counts and lockouts kept at once; oldest go first
# Across all visitors: past this many failures in the window, one login attempt is let
# through every SLOWED_INTERVAL, whoever makes it, so many addresses cannot guess freely.
GLOBAL_FAILURES = 50
GLOBAL_WINDOW = timedelta(minutes=10)
SLOWED_INTERVAL = timedelta(seconds=10)
# The visitor's address as the local proxy sets it (Caddy: header_up X-Real-IP
# {remote_host}, which replaces anything the visitor sent). Read only from 127.0.0.1.
CLIENT_HEADER = "x-real-ip"
MAX_FORM_BYTES = 16_384
MAX_FORM_FIELDS = 10

CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
    "connect-src 'none'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
)
SECURITY_HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    # Not "no-referrer": under it, browsers send "Origin: null" on form POSTs, which the
    # same-origin check rightly refuses. "same-origin" still sends nothing to other sites.
    "Referrer-Policy": "same-origin",
    "X-Frame-Options": "DENY",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Cache-Control": "no-store",
}

LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1", "[::1]")


class DashboardConfigError(ValueError):
    """The dashboard must not start with these settings."""


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def check_bind(host: str, token: str | None, has_account: bool = False) -> None:
    """Refuse a non-loopback address with no way to log in (neither a token nor an
    account), and a token that is too short."""
    if token is not None and len(token) < MIN_TOKEN_LENGTH:
        raise DashboardConfigError(
            f"{TOKEN_ENV} is too short: use at least {MIN_TOKEN_LENGTH} characters"
        )
    if not is_loopback(host) and token is None and not has_account:
        raise DashboardConfigError(
            f"refusing to listen on {host}: a non-loopback address needs {TOKEN_ENV} set"
        )


HOSTNAME_RE = re.compile(
    r"[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?)*"
)


def check_public_url(url: str) -> str:
    """The public address behind an HTTPS reverse proxy: exactly ``https://host[:port]``,
    nothing more. Raises DashboardConfigError otherwise."""
    parts = urlsplit(url)
    try:
        port_ok = parts.port is None or 0 < parts.port < 65536
    except ValueError:
        port_ok = False
    if (
        parts.scheme != "https"
        or not parts.hostname
        or not HOSTNAME_RE.fullmatch(parts.hostname)
        or parts.username is not None
        or parts.password is not None
        or parts.path
        or parts.query
        or parts.fragment
        or url.endswith(("?", "#"))
        or not port_ok
        # As the browser sends it (lowercase, no :443), or the Host check never matches.
        or url != f"https://{parts.hostname}" + ("" if parts.port is None else f":{parts.port}")
        or parts.port == 443
    ):
        raise DashboardConfigError(
            "--public-url must be just https://host or https://host:port, in lowercase and "
            f"without :443, got {url!r}"
        )
    return url


def allowed_hosts(host: str) -> list[str]:
    hosts = list(LOOPBACK_HOSTS)
    if host not in hosts and host not in ("0.0.0.0", "::"):
        hosts.append(host)
    return hosts


def token_from_env(environ) -> str | None:
    value = environ.get(TOKEN_ENV, "")
    return value or None


def _digest(value: str) -> bytes:
    return hashlib.sha256(value.encode("utf-8", "surrogatepass")).digest()


def same(a: str | None, b: str | None) -> bool:
    """Constant-time comparison of two strings of any length."""
    if a is None or b is None:
        return False
    return hmac.compare_digest(_digest(a), _digest(b))


@dataclass
class Session:
    id: str
    csrf: str
    expires_at: datetime
    user: str | None = None  # the account's username; None for the shared token
    # The account object it signed in with: once the account is disabled, deleted or
    # given a new password or key, it is no longer current and the session ends.
    account: Account | None = field(default=None, repr=False, compare=False)
    # Set only for a setup-only session: the invite it was started with (its temporary
    # password's hash, to tell it from a later invite) and the authenticator key made
    # for it, kept here in memory only until setup is finished.
    setup_invite: str | None = field(default=None, repr=False, compare=False)
    setup_secret: str | None = field(default=None, repr=False, compare=False)

    @property
    def setup(self) -> bool:
        return self.setup_invite is not None


_DECOY: list[Account] = []


def _decoy() -> Account:
    """An account no one can sign in to, checked for an unknown or locked username so a
    refusal takes as long as a wrong password."""
    if not _DECOY:
        from finaethrex.api.login_account import Account as _Account
        from finaethrex.api.login_account import hash_password, new_secret

        _DECOY.append(_Account("", hash_password(secrets.token_urlsafe(32)), new_secret()))
    return _DECOY[0]


class Sessions:
    """Server-side sessions. They live in memory: a restart logs everyone out.

    Failed logins are counted per visitor, so one visitor guessing cannot lock out
    another; on loopback every visitor is the same address. Across all visitors, many
    failures slow every login (GLOBAL_FAILURES), so many addresses cannot guess freely.
    ``last_refusal`` says why the last login was refused: "failed" or "slowed"."""

    def __init__(
        self,
        token: str | None,
        clock: Clock,
        account: Account | SingleAccount | AccountBook | None = None,
    ) -> None:
        from finaethrex.api.login_account import Account as _Account
        from finaethrex.api.login_account import SingleAccount as _Single

        # With accounts, only they log in: the shared token is ignored.
        self._token = None if account is not None else token
        self._book = _Single(account) if isinstance(account, _Account) else account
        # The per-account lock only with an accounts file. One account set in the
        # environment is the only way in: others' guesses must not lock it (the visitor
        # lock still applies to them).
        self._per_account_lock = self._book is not None and not isinstance(self._book, _Single)
        self._clock = clock
        self._account_failures: dict[str, deque[datetime]] = {}
        self._account_locked_until: dict[str, datetime] = {}
        self._sessions: dict[str, Session] = {}
        self._failures: dict[str, deque[datetime]] = {}
        self._locked_until: dict[str, datetime] = {}
        self._recent: deque[datetime] = deque()  # every failure, all visitors
        self._next_attempt: datetime | None = None
        self.last_refusal = "failed"
        self.last_result: str = "refused"
        self.last_user: str | None = None
        self.last_checked = False

    @property
    def enabled(self) -> bool:
        return self._token is not None or self._book is not None

    @property
    def uses_account(self) -> bool:
        return self._book is not None

    def locked(self, visitor: str = "") -> bool:
        until = self._locked_until.get(visitor)
        return until is not None and self._clock.now() < until

    def _forget_old(self, now: datetime) -> None:
        for v, until in list(self._locked_until.items()):
            if now >= until:
                del self._locked_until[v]
        for v, times in list(self._failures.items()):
            while times and now - times[0] > FAILURE_WINDOW:
                times.popleft()
            if not times:
                del self._failures[v]
        while len(self._failures) > MAX_TRACKED_VISITORS:
            del self._failures[next(iter(self._failures))]
        while len(self._locked_until) > MAX_TRACKED_VISITORS:
            del self._locked_until[next(iter(self._locked_until))]
        while self._recent and now - self._recent[0] > GLOBAL_WINDOW:
            self._recent.popleft()
        for u, until in list(self._account_locked_until.items()):
            if now >= until:
                del self._account_locked_until[u]
        for u, times in list(self._account_failures.items()):
            while times and now - times[0] > FAILURE_WINDOW:
                times.popleft()
            if not times:
                del self._account_failures[u]

    def _account_locked(self, user: str) -> bool:
        return self._per_account_lock and user in self._account_locked_until

    def _slowed(self, now: datetime) -> bool:
        """Past the ceiling, whether this attempt comes too soon after the last one let
        through; if not, it is let through and the next one must wait."""
        if len(self._recent) < GLOBAL_FAILURES:
            return False
        if self._next_attempt is not None and now < self._next_attempt:
            return True
        self._next_attempt = now + SLOWED_INTERVAL
        return False

    def login(self, form: Mapping[str, str], visitor: str = "") -> Session | None:
        """A new session if the form's credentials are right (the account's username,
        password and code, or else the token); None otherwise or while this visitor is
        locked out or logins are slowed."""
        now = self._clock.now()
        self._forget_old(now)
        self.last_refusal = "failed"
        # For the sign-in record (store 0014): how this attempt ended, and the account's
        # username when it named one (never what was typed for an unknown username).
        # ``last_checked``: whether the details were checked at all. A locked address or
        # the global slowdown refuses without checking, at no cost to the sender, so those
        # are not recorded (else anyone could grow the append-only record without limit).
        self.last_result, self.last_user, self.last_checked = "refused", None, False
        if not self.enabled or self.locked(visitor):
            return None
        if self._slowed(now):
            self.last_refusal = "slowed"
            return None
        self.last_checked = True
        account = invite = None
        name: str | None = None  # the account's username, when the form named one
        if self._book is not None:
            user, password, code = form.get("username"), form.get("password"), form.get("code")
            account = self._book.find(user)
            if account is None:
                invite = self._book.invite(user)
            name = account.user if account else invite.user if invite else None
            if name is None or self._account_locked(name):
                _decoy().check(user, password, code, now)  # the same work, so the same time
                right = False
            elif account is not None:
                # An empty code box is never right here (code_step): it only ever starts
                # setup, below, for an invite, which has no key to check.
                right = account.check(user, password, code, now)
            else:
                right = self._invite_right(invite, password, now)
        else:
            right = same(form.get("token"), self._token)
        if not right:
            if name is not None:
                locked = self._account_locked(name)
                self.last_user = name
                self.last_result = "account_locked" if locked else "refused"
                logger.info("sign-in refused: %s%s", name, " (account locked)" if locked else "")
            elif self._book is not None:
                logger.info("sign-in refused: an unknown username")
            self._count_failure(name, visitor, now)
            return None
        self._failures.pop(visitor, None)
        if name is not None:
            self.last_user = name
            self._account_failures.pop(name, None)
        if invite is not None:
            # The temporary password is used up now (marked in the file, above): this
            # session can set up the account and do nothing else.
            self.last_result = "setup_started"
            logger.info("sign-in: setup started: %s", name)
            session = Session(
                id=secrets.token_urlsafe(32),
                csrf=secrets.token_urlsafe(32),
                expires_at=now + SETUP_TTL,
                user=name,
                setup_invite=invite.invite_hash,
            )
        else:
            self.last_result = "signed_in"
            if name is not None:
                logger.info("sign-in: signed in: %s", name)
            session = Session(
                id=secrets.token_urlsafe(32),
                csrf=secrets.token_urlsafe(32),
                expires_at=now + SESSION_TTL,
                user=name,
                account=account,
            )
        self._sessions[session.id] = session
        return session

    def _invite_right(self, invite: Entry, password: object, now: datetime) -> bool:
        """The invite's temporary password, still open (unused, unexpired), and marked
        used in the file. The hash is checked every time, so an expired or used invite
        takes as long, and is refused the same way, as a wrong password."""
        from finaethrex.api.accounts import normalize_temporary
        from finaethrex.api.login_account import verify_password

        assert invite.invite_hash is not None and invite.invite_expires_at is not None
        typed = normalize_temporary(password) if isinstance(password, str) else None
        right = verify_password(typed, invite.invite_hash)
        if not right or invite.invite_used or invite.invite_expires_at <= now:
            return False
        return self._book.use_invite(invite, now)  # False if it changed meanwhile

    def _count_failure(self, name: str | None, visitor: str, now: datetime) -> None:
        """One failure towards every limit: this account's, this visitor's and everyone's."""
        if name is not None:
            locked = self._account_locked(name)
            # Attempts while locked are refused but not counted: the lock would otherwise
            # come straight back when it ends.
            tries = self._account_failures.setdefault(name, deque())
            if not locked:
                tries.append(now)
            if len(tries) >= MAX_FAILURES and not locked and self._per_account_lock:
                self._account_locked_until[name] = now + ACCOUNT_LOCKOUT
                del self._account_failures[name]
                logger.warning("account %s locked after %d failures", name, len(tries))
        self._recent.append(now)
        if len(self._recent) == GLOBAL_FAILURES:  # the ceiling is reached: slow from now
            self._next_attempt = now + SLOWED_INTERVAL
        times = self._failures.setdefault(visitor, deque())
        times.append(now)
        if len(times) >= MAX_FAILURES:
            self._locked_until[visitor] = now + LOCKOUT
            del self._failures[visitor]

    # setup (invites, part B) -------------------------------------------------------------

    def setup_refusal(self, session: Session, visitor: str) -> str | None:
        """Why a setup code may not be checked now ("failed": this visitor or account is
        locked; "slowed": the global slowdown), or None. The same limits as signing in."""
        now = self._clock.now()
        self._forget_old(now)
        assert session.user is not None
        if self.locked(visitor) or self._account_locked(session.user):
            return "failed"
        if self._slowed(now):
            return "slowed"
        return None

    def setup_failed(self, session: Session, visitor: str) -> None:
        """A wrong code on the setup page: counted like a failed sign-in."""
        logger.info("setup refused: %s", session.user)
        self._count_failure(session.user, visitor, self._clock.now())

    def finish_setup(self, session: Session, password_hash: str, totp_secret: str) -> bool:
        """Write the person's own password and key: the account then awaits approval.
        The setup session ends whatever the outcome: it cannot be used again."""
        self._sessions.pop(session.id, None)
        assert session.user is not None and session.setup_invite is not None
        if self._book is None:
            return False
        done = self._book.complete_setup(
            session.user, session.setup_invite, password_hash, totp_secret, self._clock.now()
        )
        if done:
            logger.info("setup completed: %s awaits approval", session.user)
        return done

    def get(self, session_id: str | None) -> Session | None:
        if not session_id or not self.enabled:
            return None
        session = self._sessions.get(session_id)
        if session is None:
            return None
        if self._clock.now() >= session.expires_at:
            self._sessions.pop(session_id, None)
            return None
        if session.account is not None and (
            self._book is None or not self._book.current(session.account)
        ):  # disabled, deleted or re-enrolled since it signed in
            self._sessions.pop(session_id, None)
            return None
        if session.setup and (
            self._book is None
            or session.user is None
            or not self._book.claim_current(session.user, session.setup_invite)
        ):  # the invite was cancelled or replaced since
            self._sessions.pop(session_id, None)
            return None
        return session

    def logout(self, session_id: str | None) -> None:
        if session_id:
            self._sessions.pop(session_id, None)


def same_origin(origin: str | None, referer: str | None, host: str | None, scheme: str) -> bool:
    """The POST came from a page on this server: Origin (or, if absent, Referer) has
    this request's scheme and Host."""
    if not host:
        return False
    source = origin if origin else referer
    if not source or source == "null":
        return False
    parts = urlsplit(source)
    return parts.scheme == scheme and parts.netloc == host


class BadForm(ValueError):
    pass


def parse_form(body: bytes, content_type: str | None) -> dict[str, str]:
    """A small urlencoded form: no files, no repeated fields, size-limited."""
    if (content_type or "").split(";")[0].strip().lower() != "application/x-www-form-urlencoded":
        raise BadForm("unsupported content type")
    if len(body) > MAX_FORM_BYTES:
        raise BadForm("form too large")
    try:
        text = body.decode("utf-8")
        pairs = parse_qsl(text, keep_blank_values=True, max_num_fields=MAX_FORM_FIELDS)
    except (UnicodeDecodeError, ValueError) as exc:
        raise BadForm("unreadable form") from exc
    form: dict[str, str] = {}
    for key, value in pairs:
        if key in form:
            raise BadForm("repeated field")
        form[key] = value
    return form
