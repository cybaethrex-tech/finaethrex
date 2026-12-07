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
import re
import secrets
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta
from urllib.parse import parse_qsl, urlsplit

from finaethrex.api.clock import Clock

TOKEN_ENV = "FINAETHREX_DASHBOARD_TOKEN"
MIN_TOKEN_LENGTH = 16
SESSION_COOKIE = "fx_session"
LOGIN_COOKIE = "fx_login"
SESSION_TTL = timedelta(hours=12)
MAX_FAILURES = 5
FAILURE_WINDOW = timedelta(minutes=5)
LOCKOUT = timedelta(minutes=5)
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


def check_bind(host: str, token: str | None) -> None:
    """Refuse a non-loopback address without a token, and a token that is too short."""
    if token is not None and len(token) < MIN_TOKEN_LENGTH:
        raise DashboardConfigError(
            f"{TOKEN_ENV} is too short: use at least {MIN_TOKEN_LENGTH} characters"
        )
    if not is_loopback(host) and token is None:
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
    ):
        raise DashboardConfigError(
            f"--public-url must be just https://host or https://host:port, got {url!r}"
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


class Sessions:
    """Server-side sessions. They live in memory: a restart logs everyone out."""

    def __init__(self, token: str | None, clock: Clock) -> None:
        self._token = token
        self._clock = clock
        self._sessions: dict[str, Session] = {}
        self._failures: deque[datetime] = deque()
        self._locked_until: datetime | None = None

    @property
    def enabled(self) -> bool:
        return self._token is not None

    def locked(self) -> bool:
        now = self._clock.now()
        return self._locked_until is not None and now < self._locked_until

    def login(self, presented: str | None) -> Session | None:
        """A new session if ``presented`` is the token; None otherwise or while locked."""
        if self._token is None or self.locked():
            return None
        now = self._clock.now()
        if not same(presented, self._token):
            self._failures.append(now)
            while self._failures and now - self._failures[0] > FAILURE_WINDOW:
                self._failures.popleft()
            if len(self._failures) >= MAX_FAILURES:
                self._locked_until = now + LOCKOUT
                self._failures.clear()
            return None
        self._failures.clear()
        session = Session(
            id=secrets.token_urlsafe(32),
            csrf=secrets.token_urlsafe(32),
            expires_at=now + SESSION_TTL,
        )
        self._sessions[session.id] = session
        return session

    def get(self, session_id: str | None) -> Session | None:
        if not session_id or self._token is None:
            return None
        session = self._sessions.get(session_id)
        if session is None:
            return None
        if self._clock.now() >= session.expires_at:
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
