"""The dashboard: server-rendered pages to review a run and decide on each proposal.

GET requests only read. Every POST needs a logged-in session and its CSRF token, and
none of them sends an order: approving records a decision, the broker sends later.
There is no route that changes the trading mode; the banner only shows it.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import re
import secrets
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlsplit

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape
from markupsafe import Markup
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware

from finaethrex.account import AccountProvider
from finaethrex.api import crypto as crypto_view
from finaethrex.api import (
    crypto_trading,
    decisions,
    holdings,
    pages,
    queries,
    trial_page,
    trial_summary,
    workspace,
)
from finaethrex.api import format as fmt
from finaethrex.api.account_setup import SETUP_PATHS, password_problem, qr_svg
from finaethrex.api.accounts import AccountBook
from finaethrex.api.clock import Clock
from finaethrex.api.decisions import BadText, Result, clean_text
from finaethrex.api.glossary import GLOSSARY
from finaethrex.api.listing import Listings
from finaethrex.api.login_account import (
    ISSUER,
    MIN_PASSWORD,
    Account,
    SingleAccount,
    code_step,
    hash_password,
    new_secret,
    otpauth_uri,
)
from finaethrex.api.login_art import market_art
from finaethrex.api.security import (
    CLIENT_HEADER,
    LOGIN_COOKIE,
    LOOPBACK_HOSTS,
    SECURITY_HEADERS,
    SESSION_COOKIE,
    SESSION_TTL,
    SETUP_TTL,
    TOKEN_ENV,
    BadForm,
    DashboardConfigError,
    Sessions,
    check_public_url,
    is_loopback,
    parse_form,
    same,
    same_origin,
)
from finaethrex.api.world_markets import world_markets
from finaethrex.data import DataProvider
from finaethrex.ledger.build import LedgerSetup, symbol_outcomes
from finaethrex.markets import BASE_MARKET, MARKETS
from finaethrex.risk import RiskLimits
from finaethrex.risk.gate import SYMBOL_RE
from finaethrex.screener.calendar import TradingCalendar
from finaethrex.store import Store, StoreError
from finaethrex.trading_mode import TradingMode
from finaethrex.trial.view import NO_VERDICT, NOTICE, TRADES_TO_JUDGE

logger = logging.getLogger(__name__)

HERE = Path(__file__).resolve().parent
NONCE_RE = re.compile(r"[A-Za-z0-9_-]{32}")  # secrets.token_urlsafe(24)
CURRENCY_SIGNS = {"GBP": "£", "USD": "$", "EUR": "€"}

MESSAGES: dict[str, tuple[str, str]] = {
    Result.APPROVED: (
        "ok",
        "Approved. The fresh risk check passed and your approval is recorded. Nothing has "
        "been sent: sending is the broker module's job.",
    ),
    Result.REJECTED: ("ok", "Rejected. Your decision is recorded."),
    Result.NOW_BLOCKED: (
        "error",
        "Not approved. The risk gate re-checked this order against the current account "
        "and now blocks it. The reasons are below. Nothing was approved.",
    ),
    Result.BLOCKED: (
        "error",
        "This entry is blocked by the risk gate. A blocked entry can be rejected but never "
        "approved.",
    ),
    Result.EXIT_BLOCKED: (
        "error",
        "Checked again: the risk gate still blocks this exit, so nothing was approved. The "
        "reasons are below. A blocked exit can be re-checked at any time.",
    ),
    Result.RUN_NOT_SUCCEEDED: (
        "error",
        "This proposal comes from a run that did not succeed, so it cannot be approved. "
        "You can reject it, or exit a held position by hand from Needs attention.",
    ),
    Result.RUN_STILL_RUNNING: (
        "error",
        "This proposal's run is still running, so it cannot be approved yet. Nothing was "
        "recorded. Try again once the run has finished: if it succeeds, this can be approved.",
    ),
    Result.EXPIRED: (
        "error",
        "This proposal has expired: a newer run has succeeded since, and only the most "
        "recent successful run's proposals can be approved. Nothing was recorded. You can "
        "still reject it.",
    ),
    Result.ALREADY_DECIDED: (
        "error",
        "This proposal already has a decision. Each proposal can be decided only once.",
    ),
    Result.NO_VERDICT: ("error", "This proposal has no risk verdict, so it cannot be decided."),
    Result.NO_ACCOUNT: (
        "error",
        "No account state is available, so the order cannot be re-checked. Nothing was recorded.",
    ),
    Result.EXIT_PROPOSED: (
        "ok",
        "Manual exit proposed and checked by the risk gate. Approve or reject it below.",
    ),
    Result.EXIT_NOT_HELD: ("error", "That symbol is not held in the latest account state."),
    Result.EXIT_PENDING: (
        "error",
        "An exit for this symbol is already on its way: this one. Reject it, or wait for its "
        "order to finish, before proposing another.",
    ),
    Result.REASON_REQUIRED: ("error", "A manual exit needs a reason."),
    Result.BAD_TEXT: (
        "error",
        "The note or reason was refused: at most 2000 characters, no control characters.",
    ),
    "bad_form": ("error", "The form could not be read. Reload the page and try again."),
    # Neither says which part was wrong. The token form's wording is used where the
    # dashboard logs in with a token (no account configured).
    "login_failed": (
        "error",
        "Wrong username, password or code, or too many attempts. Wait and try again.",
    ),
    "login_failed_token": ("error", "Wrong token, or too many attempts. Wait and try again."),
    "login_slowed": (
        "error",
        "Too many failed logins: logins are slowed for everyone. Wait 10 seconds and try again.",
    ),
    "logged_out": ("ok", "Logged out."),
}


@dataclass(frozen=True)
class Deps:
    store: Store
    limits: RiskLimits
    mode: TradingMode
    account: AccountProvider
    clock: Clock
    sessions: Sessions
    data: DataProvider | None = None
    db_path: str | None = None


def _money(value: Any, currency: str | None = None) -> str:
    if value is None:
        return "—"
    amount = Decimal(value)
    sign = CURRENCY_SIGNS.get(currency or "", "")
    text = f"{abs(amount):,.2f}"
    prefix = "-" if amount < 0 else ""
    return f"{prefix}{sign}{text}" if sign else f"{prefix}{text} {currency or ''}".strip()


def _pct(value: Any) -> str:
    return "—" if value is None else f"{Decimal(value):.2f}%"


def _ts(value: datetime | None) -> str:
    return "—" if value is None else value.strftime("%Y-%m-%d %H:%M:%S UTC")


def _opt(value: Any) -> Any:
    return "—" if value is None else value


def _environment() -> Environment:
    env = Environment(
        loader=FileSystemLoader(HERE / "templates"),
        autoescape=select_autoescape(default=True, default_for_string=True),
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.filters.update(money=_money, pct=_pct, ts=_ts, opt=_opt)
    env.filters.update({k: v for k, v in fmt.FILTERS.items() if k not in ("money", "pct")})
    env.globals["GLOSSARY"] = GLOSSARY
    # True on a demo that shows the paper trial: the store's own account is then on its own
    # page only (create_app sets it).
    env.globals["trial_first"] = False
    env.filters["stored_text"] = lambda text: text
    env.globals["exit_anchor"] = queries.exit_anchor
    env.globals["currency_noun"] = lambda code: workspace.CURRENCY_NOUNS.get(code, code)
    # tojson for stored JSON, which holds Decimals. Jinja's tojson still escapes < > & '.
    env.policies["json.dumps_function"] = _dumps
    return env


def _dumps(value: Any, **kwargs: Any) -> str:
    kwargs.setdefault("default", str)
    return json.dumps(value, **kwargs)


def _secure(response: Response) -> Response:
    for name, value in SECURITY_HEADERS.items():
        response.headers[name] = value
    return response


def create_app(
    store: Store,
    *,
    limits: RiskLimits,
    mode: TradingMode,
    account: AccountProvider,
    clock: Clock,
    token: str | None,
    allowed_hosts: list[str] | tuple[str, ...] = LOOPBACK_HOSTS,
    data: DataProvider | None = None,
    db_path: str | None = None,
    public_url: str | None = None,
    read_only: bool = False,
    login_account: Account | SingleAccount | AccountBook | None = None,
    market_calendars: Mapping[str, TradingCalendar] | None = None,
    crypto: crypto_view.CryptoSection | None = None,
    ledger: LedgerSetup | None = None,
    trial: trial_page.TrialSection | None = None,
    trial_summary_file: Path | None = None,
) -> FastAPI:
    """Build the app around an open store. The caller owns the connection.

    ``public_url`` (``https://host``) is the address an HTTPS reverse proxy serves the app
    at: that host is allowed, a form post addressed to it must come from exactly that
    origin, and cookies set on it are marked Secure. It needs the token.

    ``read_only`` (a demo): every state-changing request but logging in and out is
    refused, and the controls that make them are not shown.

    ``market_calendars`` ("LSE", "US": the screener's holiday lists) back the sign-in
    page's OPEN or CLOSED for London and New York, and let a Research heatmap's day or
    week span a holiday; display only. Without them those
    cards show their usual hours, as the others do.

    ``ledger``: what the outcome ledger's cards need (proposal and symbol pages);
    display only. Without it the cards say the ledger is not set up.

    ``crypto``: the read-only Crypto section's config and folder of fetched prices;
    display only, read from files. None (the default) turns the section off: no route,
    no nav link.

    ``trial``: the local Trial page of the paper trial, read only; None (the default):
    no route, no nav link.

    ``trial_summary_file``: the demo server's Trial page instead, from the summary
    the trial writes, for a ``read_only`` demo. The top bar, Home, Portfolio and
    Performance then show the trial, and the store's own account is on /demo-account
    only. Not together with ``trial``."""
    if trial is not None and trial_summary_file is not None:
        raise DashboardConfigError("give the Trial page its database or its summary, not both")
    if trial_summary_file is not None and not read_only:
        raise DashboardConfigError("the trial summary is for the read-only demo: use --read-only")
    if public_url is not None and token is None and login_account is None:
        raise DashboardConfigError(
            f"--public-url needs an account or {TOKEN_ENV} set: the portal must not be "
            "readable by anyone"
        )
    proxy = None if public_url is None else urlsplit(check_public_url(public_url))
    if proxy is not None:
        allowed_hosts = [*allowed_hosts, proxy.hostname]
    if store.allow_live != mode.live:
        raise ValueError("Store(allow_live=...) must come from the trading mode")
    deps = Deps(
        store, limits, mode, account, clock, Sessions(token, clock, login_account), data, db_path
    )
    env = _environment()
    # Where each symbol is listed, from the data source's stored markets (display only).
    # It reads deps.data as the page left it: every page refreshes the source first.
    listings = Listings(lambda: deps.data, clock)
    env.globals["listing"] = listings
    # One request at a time touches the store. Re-entrant: render() reads the store for
    # the top bar, and is also called from inside a handler's ``with lock``.
    lock = threading.RLock()

    # The demo server with the paper trial: every view shows the trial, and the store's own
    # account has a page to itself (/demo-account). Owner, 13 Dec 2026.
    trial_first = read_only and trial_summary_file is not None
    if trial_first:
        env.globals["trial_first"] = True
        env.filters["stored_text"] = trial_summary.without_account_figures

    def trial_summary_now():
        if trial_summary_file is None:
            return None
        return trial_summary.summary_page(trial_summary_file, deps.clock.now().date())

    def via_proxy(request: Request) -> bool:
        """Addressed to the public host: the browser's page is https."""
        return proxy is not None and request.headers.get("host") == proxy.netloc

    def cookie_flags(request: Request) -> dict[str, Any]:
        return {"secure": via_proxy(request), "httponly": True, "samesite": "strict"}

    def visitor(request: Request) -> str:
        """Who is logging in, for counting failures. From the proxy on this machine, the
        one address it set in CLIENT_HEADER; anything else (a direct request, no header,
        two of them, not an address) counts under the connection's own address. Headers
        a visitor can write, such as X-Forwarded-For, are never read."""
        peer = request.client.host if request.client else ""
        if proxy is not None and is_loopback(peer):
            values = request.headers.getlist(CLIENT_HEADER)
            if len(values) == 1:
                try:
                    return str(ipaddress.ip_address(values[0].strip()))
                except ValueError:
                    pass
        return peer

    def data_source() -> DataProvider | None:
        """The data source, re-read first if its files changed since the last request."""
        refresh = getattr(deps.data, "refresh", None)
        if refresh is not None:
            refresh()
        return deps.data

    def if_placed(proposals) -> dict[int, Any] | None:
        """Each entry proposal's simulated outcome by id; None when the ledger is off."""
        source = data_source()
        if ledger is None or source is None:
            return None
        today = deps.clock.now().astimezone(MARKETS[BASE_MARKET].zone).date()
        return symbol_outcomes(ledger, deps.store, source, proposals, today)

    def data_quality():
        """The data directory's quality report, or None without a data directory."""
        source = data_source()
        quality = getattr(source, "quality", None)
        return None if quality is None else quality()

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.deps = deps
    app.state.store_lock = lock  # tests check what runs under it
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")

    def render(request: Request, name: str, status: int = 200, **context: Any) -> HTMLResponse:
        session = getattr(request.state, "session", None)
        csrf_token = session.csrf if session else ""
        if session is not None and session.setup:
            session = None  # a setup-only session sees no dashboard: no top bar, no nav
        code = request.query_params.get("result")
        if code == "login_failed" and not deps.sessions.uses_account:
            code = "login_failed_token"
        message = MESSAGES.get(code) if code else None
        context.setdefault("flags", None)
        shell = None
        # The top bar shows the store's runs: only to a visitor who may read the dashboard.
        may_read = session is not None or not deps.sessions.enabled
        if may_read:
            try:
                with lock:
                    shell = workspace.shell(deps.store)
            except Exception as exc:  # the top bar must never stop a page, least an error page
                logger.error("dashboard shell failed: %s", type(exc).__name__)
        # The trial in the top bar of every page, for the same visitors only. It needs the
        # summary file and not the store, so it is there when the store cannot be read.
        context.setdefault("trial_page", None)
        if trial_first and may_read:
            context["trial_page"] = context["trial_page"] or trial_summary_now()
        html = env.get_template(name).render(
            shell=shell,
            mode=deps.mode,
            session=session,
            csrf=csrf_token,
            read_only=read_only or not deps.sessions.enabled,
            no_token=not deps.sessions.enabled,
            account_login=deps.sessions.uses_account,
            demo=read_only,
            crypto_nav=crypto is not None,
            trial_nav=trial is not None or trial_summary_file is not None,
            token_env=TOKEN_ENV,
            trial_notice=NOTICE,
            message=None if message is None else {"level": message[0], "text": message[1]},
            path=request.url.path,
            **context,
        )
        return _secure(HTMLResponse(html, status_code=status))

    def page_error(request: Request, status: int, text: str) -> HTMLResponse:
        try:
            return render(
                request,
                "error.html",
                status=status,
                title=f"Error {status}",
                status_code=status,
                text=text,
            )
        except Exception as exc:  # never let the error page itself fail open
            logger.error("dashboard error page failed: %s", type(exc).__name__)
            return _secure(HTMLResponse("Error", status_code=status))

    def redirect(url: str, **params: Any) -> RedirectResponse:
        if params:
            url = f"{url}?{urlencode(params)}"
        return _secure(RedirectResponse(url, status_code=303))

    # middleware ---------------------------------------------------------------------

    @app.middleware("http")
    async def retry_listings(request: Request, call_next):
        """Display only: a failed universe read is tried again on each request. Kept out of
        the guard middleware, which handles sessions."""
        listings.retry()
        return await call_next(request)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        session = deps.sessions.get(request.cookies.get(SESSION_COOKIE))
        request.state.session = session
        path = request.url.path
        public = path in ("/login", "/favicon.ico") or path.startswith("/static/")
        if (
            session is not None
            and session.setup
            and not (path in SETUP_PATHS or path.startswith("/static/"))
        ):
            # A setup-only session opens the setup page and nothing else; no route turns
            # it into a dashboard session (signing in again included).
            if request.method in ("GET", "HEAD"):
                return redirect("/setup")
            return page_error(request, 403, "Refused: finish setting up your account first.")
        if request.method not in ("GET", "HEAD"):
            if not deps.sessions.enabled:
                return page_error(
                    request, 403, f"Read-only: {TOKEN_ENV} is not set, so nothing can change."
                )
            # Setup is the one write the demo allows, and only for a setup-only session.
            setup_post = path == "/setup" and session is not None and session.setup
            if read_only and path not in ("/login", "/logout") and not setup_post:
                return page_error(
                    request, 403, "Read-only demo: nothing can be approved, rejected or exited."
                )
            host = request.headers.get("host")
            # Behind the proxy the app is reached over plain http, but the browser's page
            # was https: a post addressed to the public host must come from its https page.
            scheme = "https" if via_proxy(request) else request.url.scheme
            if not same_origin(
                request.headers.get("origin"), request.headers.get("referer"), host, scheme
            ):
                return page_error(request, 403, "Refused: the request did not come from this site.")
            if session is None and path != "/login":
                return page_error(request, 403, "Refused: log in first.")
        elif deps.sessions.enabled and session is None and not public:
            return redirect("/login")
        try:
            return _secure(await call_next(request))
        except Exception as exc:
            # Handled here, not by Starlette's last-resort handler, which re-raises so the
            # server logs the full traceback. Log the type only: an exception message can
            # carry data from the request or the store.
            logger.error("dashboard error on %s %s: %s", request.method, path, type(exc).__name__)
            return page_error(request, 500, "Something went wrong. Nothing was changed.")

    # Added last, so it runs first: a request for a foreign Host (DNS rebinding) is
    # refused before anything else looks at it.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(allowed_hosts))

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        if exc.status_code == 404:
            return page_error(request, 404, "Not found.")
        if exc.status_code == 405:
            return page_error(request, 405, "Method not allowed.")
        return page_error(request, exc.status_code, "The request was refused.")

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        return page_error(request, 400, "Bad request.")

    async def form_or_refusal(request: Request) -> dict[str, str] | Response:
        """The POSTed form, with its CSRF token checked against the session."""
        try:
            form = parse_form(await request.body(), request.headers.get("content-type"))
        except BadForm:
            return page_error(request, 400, "The form could not be read.")
        session = request.state.session
        if session is None or not same(form.get("csrf_token"), session.csrf):
            return page_error(
                request, 403, "Refused: the form's security token is missing or stale."
            )
        return form

    # login ----------------------------------------------------------------------------

    @app.get("/login")
    async def login_page(request: Request):
        # Reuse the nonce already in the cookie: a second load of this page (another tab,
        # or the browser's own background requests redirected here) must not make the
        # form already on screen stale.
        nonce = ""
        if deps.sessions.enabled:
            nonce = request.cookies.get(LOGIN_COOKIE) or ""
            if not NONCE_RE.fullmatch(nonce):
                nonce = secrets.token_urlsafe(24)
        response = render(
            request,
            "login.html",
            title="Sign in",
            login_nonce=nonce,
            market_art=market_art(),
            today=deps.clock.now(),
            markets=world_markets(deps.clock.now(), market_calendars),
        )
        if nonce:
            response.set_cookie(
                LOGIN_COOKIE,
                nonce,
                max_age=600,
                httponly=True,
                samesite="strict",
                path="/login",
                secure=via_proxy(request),
            )
        return response

    @app.get("/favicon.ico")
    async def favicon():
        # Browsers ask for it on every page; answer here rather than redirect to /login.
        return _secure(Response(status_code=204))

    @app.post("/login")
    async def login(request: Request):
        try:
            form = parse_form(await request.body(), request.headers.get("content-type"))
        except BadForm:
            return page_error(request, 400, "The form could not be read.")
        if not same(form.get("login_nonce"), request.cookies.get(LOGIN_COOKIE)):
            return page_error(request, 403, "Refused: the login form is stale. Reload it.")
        with lock:
            session = deps.sessions.login(form, visitor(request))
            refusal = deps.sessions.last_refusal
            # The decision log's sign-in record (0014), inside the store lock like every
            # store access. It never decides the sign-in: the result above is final, a
            # busy database is waited for only briefly, and a failure is only logged.
            if deps.sessions.last_checked:
                try:
                    deps.store.add_sign_in(
                        deps.clock.now(), deps.sessions.last_user, deps.sessions.last_result
                    )
                except Exception as exc:  # noqa: BLE001 - see above
                    logger.error("sign-in could not be recorded: %s", type(exc).__name__)
        if session is None:
            return redirect("/login", result=f"login_{refusal}")
        response = redirect("/setup" if session.setup else "/")
        response.set_cookie(
            SESSION_COOKIE,
            session.id,
            max_age=int((SETUP_TTL if session.setup else SESSION_TTL).total_seconds()),
            httponly=True,
            samesite="strict",
            path="/",
            secure=via_proxy(request),
        )
        response.delete_cookie(LOGIN_COOKIE, path="/login", **cookie_flags(request))
        return response

    @app.post("/logout")
    async def logout(request: Request):
        form = await form_or_refusal(request)
        if isinstance(form, Response):
            return form
        deps.sessions.logout(request.state.session.id)
        response = redirect("/login", result="logged_out")
        response.delete_cookie(SESSION_COOKIE, path="/", **cookie_flags(request))
        return response

    # account setup (invites, part B) ---------------------------------------------------

    def setup_form(request: Request, status: int = 200, problem: str | None = None):
        """The setup page: a key made here for this session (kept in memory until setup
        is finished, so a reload shows the same one), as a QR code drawn here and as
        text. Never logged; the response is no-store like every page."""
        session = request.state.session
        if session.setup_secret is None:
            session.setup_secret = new_secret()
        key = session.setup_secret
        return render(
            request,
            "setup.html",
            status=status,
            title="Set up your account",
            user=session.user,
            key=key,
            grouped_key=" ".join(key[i : i + 4] for i in range(0, len(key), 4)),
            qr_svg=Markup(qr_svg(otpauth_uri(session.user, key))),
            issuer=ISSUER,
            min_password=MIN_PASSWORD,
            problem=problem,
            expires=session.expires_at,
        )

    @app.get("/setup")
    async def setup_page(request: Request):
        session = request.state.session
        if session is None:
            return redirect("/login")
        if not session.setup:
            return redirect("/")
        return setup_form(request)

    @app.post("/setup")
    async def setup_save(request: Request):
        session = request.state.session
        if session is None or not session.setup or session.setup_secret is None:
            return page_error(request, 403, "Refused: there is no account setup to finish.")
        form = await form_or_refusal(request)
        if isinstance(form, Response):
            return form
        with lock:
            # The limits first: a locked visitor or account gets no work done here at all.
            refusal = deps.sessions.setup_refusal(session, visitor(request))
        if refusal is not None:
            return setup_form(request, 429, MESSAGES[f"login_{refusal}"][1])
        password = form.get("password") or ""
        problem = password_problem(
            session.user, session.setup_invite, password, form.get("password_again") or ""
        )
        if problem is not None:
            return setup_form(request, 400, problem)
        with lock:
            now = deps.clock.now()
            if code_step(session.setup_secret, form.get("code"), now) is None:
                deps.sessions.setup_failed(session, visitor(request))
                record(now, session.user, "setup_refused")
                return setup_form(
                    request,
                    400,
                    "That code is not right. Check the app shows this account, and the "
                    "phone's time.",
                )
            hashed = hash_password(password)
            done = deps.sessions.finish_setup(session, hashed, session.setup_secret)
            record(now, session.user, "setup_completed" if done else "setup_refused")
        response = render(request, "setup_done.html", title="Account set up", done=done)
        response.delete_cookie(SESSION_COOKIE, path="/", **cookie_flags(request))
        return response

    def record(at: datetime, user: str | None, result: str) -> None:
        """A setup step into the sign-in record; never decides anything (as at sign-in)."""
        try:
            deps.store.add_sign_in(at, user, result)
        except Exception as exc:  # noqa: BLE001
            logger.error("setup could not be recorded: %s", type(exc).__name__)

    # pages ----------------------------------------------------------------------------

    def chosen_run(run: int | None):
        return queries.latest_run(deps.store) if run is None else queries.get_run(deps.store, run)

    @app.get("/")
    async def home(request: Request, sort: str = "symbol", dir: str = "asc", movers: str = "day"):
        now = deps.clock.now()
        with lock:
            source = data_source()
            moved = pages.home_movers(
                deps.store, source, listings, now.date(), movers, market_calendars
            )
            # The account is read once per page: the tiles, the meters and the holdings
            # card all describe this one measure of it.
            spread = holdings.breakdown(
                deps.account, deps.limits, listings, now, deps.store.latest_snapshot()
            )
            view = workspace.home(
                deps.store,
                limits=deps.limits,
                account=deps.account,
                provider=source,
                now=now,
                today=now.date(),
                sort=sort,
                direction=dir,
                spread=spread,
            )
            run = queries.latest_run(deps.store)
            flags = None if run is None else queries.run_flags(deps.store, run.id)
        return render(
            request,
            "home.html",
            title="Home",
            home=view,
            holdings=spread,
            movers=moved,
            markets=world_markets(now, market_calendars),
            flags=flags,
            db_path=deps.db_path or "finaethrex.db",
            quality=data_quality(),
        )

    @app.get("/data-quality")
    async def data_quality_page(request: Request):
        return render(request, "data_quality.html", title="Data quality", quality=data_quality())

    if trial_first:  # the trial's own: it places its orders itself, and asks for nothing

        @app.get("/proposals")
        async def trial_recommendations(request: Request):
            if request.query_params:  # a link to a list of the demo account's proposals
                return redirect("/demo-account/proposals", **request.query_params)
            return render(
                request, "recommendations_trial.html", title="Recommendations", trial_only=True
            )

    @app.get("/demo-account/proposals" if trial_first else "/proposals")
    async def proposals(request: Request, tab: str = "awaiting", run: int | None = None):
        with lock:
            chosen = None
            if run is not None:
                chosen = queries.get_run(deps.store, run)
                if chosen is None:
                    return page_error(request, 404, "No such run.")
            rec = pages.recommendations(deps.store, data_source(), tab, chosen, deps.limits)
            account_line = deps.account.describe()
            flags = None if chosen is None else queries.run_flags(deps.store, chosen.id)
        return render(
            request,
            "recommendations.html",
            title="Demo account's old proposals" if trial_first else "Recommendations",
            flags=flags,
            rec=rec,
            tabs=pages.DEMO_TABS if trial_first else pages.TABS,
            account_line=account_line,
        )

    @app.get("/proposals/{pid}")
    async def proposal(request: Request, pid: int):
        with lock:
            try:
                view = queries.proposal_view(deps.store, pid, deps.limits)
            except StoreError:
                return page_error(request, 404, "No such proposal.")
            card = pages.rec_card(deps.store, data_source(), view)
            account_line = deps.account.describe()
            flags = queries.run_flags(deps.store, view.proposal.run_id)
            outcomes = if_placed([view.proposal])
        return render(
            request,
            "proposal.html",
            title=f"Proposal #{pid}",
            card=card,
            account_line=account_line,
            flags=flags,
            outcome=None if outcomes is None else outcomes.get(pid),
            ledger_rules=None if ledger is None else ledger.rules,
        )

    @app.get("/proposals/{pid}/trace")
    async def trace(request: Request, pid: int):
        with lock:
            try:
                t = deps.store.trace(pid)
            except StoreError:
                return page_error(request, 404, "No such proposal.")
            calls = []
            if t.candidate is not None:
                calls = queries.analyses_for_candidate(
                    deps.store, t.candidate.run_id, t.candidate.id
                )
            card = queries.proposal_view(deps.store, pid)
            flags = queries.run_flags(deps.store, t.proposal.run_id)
        return render(
            request, "trace.html", title=f"Trace #{pid}", t=t, calls=calls, card=card, flags=flags
        )

    @app.get("/attention")
    async def attention(request: Request):
        with lock:
            run = queries.latest_run(deps.store)
            items = [] if run is None else queries.needs_attention(deps.store, run.id)
            flags = None if run is None else queries.run_flags(deps.store, run.id)
        return render(
            request, "attention.html", title="Needs attention", run=run, items=items, flags=flags
        )

    @app.get("/why-not")
    async def why_not(request: Request, symbol: str = "", run: int | None = None):
        # Replaced by Research, which shows the same path for every symbol at once.
        params: dict[str, Any] = {}
        if run is not None:
            params["run"] = run
        if symbol.strip():
            params["q"] = symbol.strip().upper()[:64]
        return redirect("/research", **params)

    @app.get("/history")
    async def history(request: Request):
        return redirect("/activity", type="run")

    @app.get("/research")
    async def research(
        request: Request,
        run: int | None = None,
        q: str = "",
        status: str = "",
        sort: str = "rank",
        dir: str = "asc",
        country: str = "",
        currency: str = "",
        view: str = "table",
        heat: str = "day",
    ):
        with lock:
            chosen = chosen_run(run)
            if run is not None and chosen is None:
                return page_error(request, 404, "No such run.")
            res = pages.research(
                deps.store,
                data_source(),
                chosen,
                q=q[:64],
                status=status,
                sort=sort,
                direction=dir,
                listing=listings,
                country=country,
                currency=currency,
                view=view,
                heat=heat,
                calendars=market_calendars,
            )
            flags = None if chosen is None else queries.run_flags(deps.store, chosen.id)
        return render(
            request,
            "research.html",
            title="Research",
            res=res,
            statuses=pages.STATUSES,
            flags=flags,
        )

    @app.get("/symbols/{symbol}")
    async def symbol_page(request: Request, symbol: str):
        symbol = symbol.upper()
        if not SYMBOL_RE.fullmatch(symbol):
            return page_error(request, 404, "No such symbol.")
        with lock:
            sv = pages.symbol_view(deps.store, data_source(), symbol)
            outcomes = None if sv is None else if_placed(v.proposal for v, _ in sv.proposals)
        if sv is None:
            return page_error(request, 404, f"Nothing is recorded for {symbol}.")
        trial_now = trial_summary_now() if trial_first else None  # one read for the whole page
        return render(
            request,
            "symbol.html",
            title=symbol,
            sv=sv,
            outcomes=outcomes,
            in_trial=None if trial_now is None else trial_summary.held_in_trial(trial_now, symbol),
            trial_page=trial_now,
        )

    # The Crypto section exists only when the dashboard is started with it (local use:
    # Coinbase's terms forbid showing its data to anyone else). Off, there is no route.
    if crypto is not None:

        @app.get("/crypto")
        async def crypto_page(request: Request):
            view = crypto_view.page(crypto, deps.clock.now())
            return render(request, "crypto.html", title="Crypto", crypto=view)

        @app.get("/crypto/trading")  # before /crypto/{pair}, which would take it
        async def crypto_trading_page(request: Request):
            view = crypto_trading.trading(crypto, deps.limits, deps.clock.now())
            return render(
                request,
                "crypto_trading.html",
                title="Crypto trading",
                t=view,
                not_set=crypto_trading.NOT_SET,
            )

        @app.get("/crypto/{pair}")
        async def crypto_coin(request: Request, pair: str):
            pair = pair.upper()
            view = crypto_view.detail(crypto, pair, deps.clock.now())
            if view is None:
                return page_error(request, 404, "No such coin in the Crypto section.")
            if crypto.config is None:  # the pair cannot be checked: not a page for it
                return page_error(request, 404, view.problem or "Crypto is not set up.")
            return render(request, "crypto_coin.html", title=pair, pair=pair, crypto=view)

    if trial is not None:

        @app.get("/trial")
        async def trial_view_page(request: Request):
            view, problem = trial_page.page(trial)
            return render(
                request,
                "trial.html",
                title="Paper trial",
                trial=view,
                problem=problem,
                closed=trial_page.closed_trials(trial),
                notice=NOTICE,
                no_verdict=NO_VERDICT,
                to_judge=TRADES_TO_JUDGE,
                trial_only=True,
            )

    if trial_summary_file is not None:

        @app.get("/trial")
        async def trial_summary_page(request: Request):
            return render(
                request,
                "trial_summary.html",
                title="Paper trial",
                trial_page=trial_summary_now(),
                notice=NOTICE,
                no_verdict=NO_VERDICT,
                to_judge=TRADES_TO_JUDGE,
                trial_only=True,
            )

    if trial_first:

        @app.get("/portfolio")
        async def trial_portfolio(request: Request):
            return render(request, "portfolio_trial.html", title="Portfolio", trial_only=True)

    @app.get("/demo-account" if trial_first else "/portfolio")
    async def portfolio(request: Request, sort: str = "symbol", dir: str = "asc"):
        now = deps.clock.now()
        with lock:
            spread = holdings.breakdown(
                deps.account, deps.limits, listings, now, deps.store.latest_snapshot()
            )
            view = pages.portfolio(deps.store, data_source(), sort, dir, now.date(), spread)
            if trial_first:
                source = data_source()
                return render(
                    request,
                    "demo_account.html",
                    title="Demo account (not the trial)",
                    line=trial_summary.demo_account_line(deps.store),
                    home=workspace.home(
                        deps.store,
                        limits=deps.limits,
                        account=deps.account,
                        provider=source,
                        now=now,
                        today=now.date(),
                        spread=spread,
                    ),
                    perf=pages.performance(deps.store, source),
                    portfolio=view,
                    holdings=spread,
                )
        return render(request, "portfolio.html", title="Portfolio", portfolio=view, holdings=spread)

    @app.get("/performance")
    async def performance(request: Request):
        with lock:
            view = pages.performance(deps.store, data_source())
        return render(
            request,
            "performance.html",
            title="Performance",
            perf=view,
        )

    @app.get("/activity")
    async def activity(request: Request, type: str = ""):
        with lock:
            events, kind = pages.activity(deps.store, type)
        return render(request, "activity.html", title="Activity", events=events, kind=kind)

    # decisions ------------------------------------------------------------------------

    async def decide(request: Request, pid: int, approve: bool):
        form = await form_or_refusal(request)
        if isinstance(form, Response):
            return form
        try:
            note = clean_text(form.get("note"), required=False)
        except BadText:
            return redirect(f"/proposals/{pid}", result=Result.BAD_TEXT.value)
        with lock:
            if approve:
                outcome = decisions.approve(
                    deps.store,
                    pid,
                    note,
                    account_provider=deps.account,
                    limits=deps.limits,
                    clock=deps.clock,
                )
            else:
                outcome = decisions.reject(deps.store, pid, note, clock=deps.clock)
        if outcome.result is Result.NOT_FOUND:
            return page_error(request, 404, "No such proposal.")
        return redirect(f"/proposals/{pid}", result=outcome.result.value)

    @app.post("/proposals/{pid}/approve")
    async def approve(request: Request, pid: int):
        return await decide(request, pid, approve=True)

    @app.post("/proposals/{pid}/reject")
    async def reject(request: Request, pid: int):
        return await decide(request, pid, approve=False)

    @app.post("/attention/exit")
    async def manual_exit(request: Request):
        form = await form_or_refusal(request)
        if isinstance(form, Response):
            return form
        symbol = (form.get("symbol") or "").strip()
        if not SYMBOL_RE.fullmatch(symbol):
            return redirect("/attention", result=Result.EXIT_NOT_HELD.value)
        try:
            reason = clean_text(form.get("reason"), required=True)
        except BadText as exc:
            code = Result.REASON_REQUIRED if str(exc) == "required" else Result.BAD_TEXT
            return redirect("/attention", result=code.value)
        with lock:
            outcome = decisions.propose_manual_exit(
                deps.store,
                symbol,
                reason,
                account_provider=deps.account,
                limits=deps.limits,
                clock=deps.clock,
            )
        if outcome.result is Result.EXIT_PROPOSED:
            return redirect(f"/proposals/{outcome.proposal_id}", result=outcome.result.value)
        if outcome.result is Result.EXIT_PENDING:
            return redirect(f"/proposals/{outcome.existing}", result=outcome.result.value)
        return redirect("/attention", result=outcome.result.value)

    return app
