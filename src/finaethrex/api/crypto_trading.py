"""The Crypto section's Trading page: how crypto trading would work here and how far it
has got. Display only: it reads config (crypto.toml, the risk limits, the trading mode)
and the coin files, and never goes to the network or the store.

A step is shown as working only where its state can be read (the coin files); a step
that is not built says "planned" or "waiting", never more. Every limit shown is the
loaded config's own value; a crypto limit that config does not define says so.
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from datetime import datetime

from finaethrex.api.crypto import CryptoPage, CryptoSection, page
from finaethrex.risk.config import RiskLimits

# The risk limits that apply to every order today, with what each means, in order.
# Currency limits are left out: every pair is quoted in pounds, so no rate is involved.
ACCOUNT_LIMITS = (
    ("max_loss_per_trade_pct", "Most loss at the stop, per trade", "% of equity"),
    ("max_position_pct", "Largest single position", "% of equity"),
    ("max_open_positions", "Most positions open at once", ""),
    ("min_cash_buffer_pct", "Cash kept after an entry", "% of equity, at least"),
    ("max_new_trades_per_week", "Most new trades a week", ""),
    ("max_daily_loss_pct", "Most loss in a day", "% of start-of-day equity"),
    ("min_reward_risk", "Least reward for the risk", "times the loss at the stop"),
    ("allow_short", "Short selling", ""),
    ("allow_margin", "Borrowing (margin)", ""),
    ("allow_options", "Options", ""),
    ("verdict_max_age_seconds", "Gate verdict usable for", "seconds"),
    ("base_currency", "Account currency", ""),
)

# Crypto's own limits, as the crypto design names them. None is defined yet; each is
# read from the loaded limits, so one that is added later shows its value.
CRYPTO_LIMITS = (
    ("max_crypto_exposure_pct", "All crypto held, with a new entry", "% of equity"),
    ("crypto_max_loss_per_trade_pct", "Most loss at the stop, per crypto trade", "% of equity"),
    ("crypto_max_position_pct", "Largest single crypto position", "% of equity"),
    ("crypto_max_open_positions", "Most crypto positions open at once", "positions"),
    ("crypto_max_new_trades_per_week", "Most new crypto trades a week", "trades"),
    ("crypto_stop_slippage_pct", "How far past the stop a stop is assumed to fill", "%"),
    ("crypto_max_quote_age_seconds", "Oldest exchange price an approval may use", "seconds"),
    ("crypto_max_price_band_pct", "Furthest the price may move before approval", "%"),
    ("crypto_allowed_pairs", "Pairs that may be entered", "pairs"),
)
NOT_SET = "Not set for crypto yet"


@dataclass(frozen=True)
class Step:
    name: str
    status: str  # "working", "needs attention", "not set up", "not shown", "planned"
    # or "waiting"
    summary: str
    planned_part: str | None = None  # a part of a working step that is not built yet

    @property
    def css(self) -> str:
        """The step's look: only a working step looks done."""
        return {"working": "is-done", "needs attention": "is-warn", "not set up": "is-failed"}.get(
            self.status, "is-not-reached"
        )


@dataclass(frozen=True)
class Limit:
    key: str
    label: str
    value: str


@dataclass(frozen=True)
class TradingPage:
    steps: tuple[Step, ...]
    account_limits: tuple[Limit, ...]
    crypto_limits: tuple[Limit, ...]
    prices: CryptoPage
    screen_pairs: tuple[str, ...]
    view_only: tuple[str, ...]


def _value(value: object, unit: str = "") -> str:
    if isinstance(value, bool):
        return "Allowed" if value else "Not allowed"
    if isinstance(value, list | tuple):
        return ", ".join(str(v) for v in value)
    if unit.startswith("%"):
        return f"{value}{unit}"
    return f"{value} {unit}".strip()


def limits_shown(limits: RiskLimits) -> tuple[tuple[Limit, ...], tuple[Limit, ...]]:
    account = tuple(
        Limit(key, label, _value(getattr(limits, key), unit)) for key, label, unit in ACCOUNT_LIMITS
    )
    defined = {f.name for f in fields(limits)}
    crypto = tuple(
        Limit(key, label, _value(getattr(limits, key), unit) if key in defined else NOT_SET)
        for key, label, unit in CRYPTO_LIMITS
    )
    return account, crypto


# Nothing runs the crypto importer on a timer yet: the fetch is by hand.
SCHEDULE = "Daily schedule"


def _prices_step(section: CryptoSection | None, prices: CryptoPage) -> Step:
    name = "Daily prices"
    if section is None or section.config is None or prices.problem is not None:
        text = prices.problem or "Crypto is not set up here."
        return Step(name, "not set up", text, SCHEDULE)
    if section.hidden is not None:
        return Step(name, "not shown", section.hidden, SCHEDULE)
    states = [c.state for c in prices.coins]
    fresh = states.count("fresh")
    summary = (
        f"From the exchange's free public daily candles ({section.config.source}). "
        "Fetched when the crypto importer is run (once a day is expected); no schedule "
        f"yet. {fresh} of {len(states)} coins up to date."
    )
    others = [
        f"{states.count(state)} {word}"
        for state, word in (
            ("stale", "stale"),
            ("none", "with no data"),
            ("unreadable", "unreadable"),
            ("hidden", "not shown (another source's figures)"),
        )
        if state in states
    ]
    if others:
        summary += " " + ", ".join(others) + "."
        return Step(name, "needs attention", summary, SCHEDULE)
    return Step(name, "working", summary, SCHEDULE)


def trading(section: CryptoSection | None, limits: RiskLimits, now: datetime) -> TradingPage:
    prices = page(section, now)
    config = section.config if section is not None else None
    screen = config.screen_pairs if config is not None else ()
    view_only = config.view_only if config is not None else ()
    if config is not None and prices.coins:
        # The page agrees with the gate: a pair shown view only (say its figures came from
        # a view-only source) is not screened.
        shown = {c.pair for c in prices.coins if c.view_only}
        screen = tuple(p for p in screen if p not in shown)
        view_only = tuple(p for p in config.pairs if p not in screen)
    screened = ", ".join(screen) if screen else "no pair"
    screen_summary = f"Not built. Would rank {screened} once a week" + (
        f"; {', '.join(view_only)} {'is' if len(view_only) == 1 else 'are'} view only "
        "and never screened."
        if view_only
        else "."
    )
    if section is not None and config is not None and not section.for_analysis:
        # Owner, 9 Dec 2026: a view-only source's figures are never screened.
        screen, view_only = (), config.pairs
        screen_summary = (
            f"Not built. Nothing would be screened: the configured source ({config.source}) "
            "is view only, not for analysis."
        )
    account, crypto = limits_shown(limits)
    set_count = sum(1 for c in crypto if c.value != NOT_SET)
    steps = (
        _prices_step(section, prices),
        Step(
            "Weekly screen",
            "planned",
            screen_summary,
        ),
        Step(
            "AI analyst",
            "waiting",
            "Not built, and waiting: Coinbase's terms bar using its data to operate AI, so "
            "no coin goes to the analyst. The analyst never sets size, stops or limits.",
        ),
        Step(
            "Risk gate",
            "planned",
            "The risk module sizes every order and checks its stop; the AI never does. It "
            "checks share orders today; crypto needs fractional quantities and its own "
            f"limits first ({set_count} of {len(crypto)} crypto limits set).",
        ),
        Step(
            "Owner approval",
            "planned",
            "Every share order already waits for the owner. Not built for crypto: there "
            "are no crypto orders to look at.",
        ),
        Step(
            "Paper order",
            "planned",
            "Not built: nothing can send a crypto order. Broker work is guarded and "
            "checked independently before it is merged.",
        ),
    )
    return TradingPage(steps, account, crypto, prices, screen, view_only)
