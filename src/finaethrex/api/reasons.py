# ruff: noqa: E501  (one sentence per line: easier to read and review than wrapped prose)
"""Plain English for every reason something was blocked, skipped, excluded or failed.

Each page shows the sentence here beside the recorded code and detail, so the reason
is readable without the code and checkable against it. An unknown code falls back to
saying so: never to a guess.
"""

from __future__ import annotations

RISK = {
    "MALFORMED": "The order is not well formed: a field is missing, of the wrong kind, or contradicts another.",
    "NO_STOP": "An entry must have a stop, and this one has none.",
    "STOP_WRONG_SIDE": "The stop is on the wrong side of the entry price, so it would not limit the loss.",
    "LOSS_PER_TRADE": "The loss at the stop is more than the most one trade may lose.",
    "REWARD_RISK": "The target is not far enough above the entry compared with how far the stop is below it.",
    "POSITION_SIZE": "The position would be bigger than the most any one holding may be.",
    "OPEN_POSITIONS": "It would open more positions than the risk limits allow at once.",
    "CASH_BUFFER": "It would leave less cash than the minimum cash buffer.",
    "WEEKLY_TRADES": "It would be more new entries this week than the weekly limit.",
    "DAILY_LOSS": "Today's losses plus the risk of today's entries would pass the daily loss budget.",
    "DUPLICATE": "An entry for this stock on the same side was already placed today.",
    "ALREADY_EXITING": "Another exit, approved and not yet sent, already sells these shares.",
    "SHORT_DISABLED": "Short selling is turned off.",
    "SHORT_UNSUPPORTED": "Short selling has no risk model yet, so it is blocked.",
    "MARGIN_DISABLED": "It costs more than the cash available, and borrowing is turned off.",
    "MARGIN_UNSUPPORTED": "It would need borrowing, which has no risk model yet.",
    "OPTIONS_DISABLED": "Options are turned off.",
    "OPTIONS_UNSUPPORTED": "Options have no risk model yet, so they are blocked.",
    "CURRENCY_UNSUPPORTED": "It is priced in pence (GBX); prices must be converted to pounds first.",
    "FX_RATE_MISSING": "It cannot be valued in pounds: there is no fresh exchange rate for its currency (a rate expires after a few weekdays). A fresh run or a data refresh is needed. Exits are never blocked by this.",
    "FOREIGN_EXPOSURE": "It would take the holdings in other currencies past the most of the account allowed outside pounds.",
    "INVALID_ACCOUNT": "The account state could not be trusted, so every entry is blocked until it is put right.",
    "INVALID_LIMITS": "The risk limits are invalid, so everything is blocked.",
    "INTERNAL_ERROR": "The risk gate hit an error and blocked the order to be safe.",
}

SKIP = {
    "low_confidence": "The analyst's confidence was below the minimum for a proposal.",
    "already_held": "It is already held, so no second entry was proposed.",
    "already_proposed_today": "An entry for it was already proposed today.",
    "no_slots": "No room for another entry this run: the open-position limit or the weekly limit on new trades is reached.",
    "no_bars": "The data source has no prices for it, so no order could be priced.",
    "bad_bars": "Its prices failed the data checks, so no order could be priced.",
    "insufficient_bars": "There is not enough price history to size and place a stop.",
    "stale_price": "Its latest price is too old to price an order from.",
    "zero_atr": "Its price has not moved recently, so a stop distance could not be set.",
    "stop_not_positive": "The stop would have been at or below zero.",
    "size_zero": "Sized to the loss limit, the order came to zero shares.",
    "account_not_funded": "The account has no money to size an entry against.",
    "not_held": "The analyst said sell, but it is not held.",
    "fx_rate_missing": "It is priced in another currency and there is no fresh exchange rate to size it in pounds, so no entry was proposed.",
    "market_not_traded": "Research only: entries in this market are switched off in the proposer's settings (entry_markets). It was still screened and analysed.",
    "calendar_not_covered": "Its market's holiday list does not cover the dates needed to count trading days, so no entry was priced. The list needs that year's closures.",
    "holding_market_mismatch": "The analyst said sell, but the holding's recorded market does not match its review, so no exit was proposed. It can still be exited by hand.",
    "market_not_traded": "Entries in its market are switched off, so no entry was proposed.",
    "fx_rate_missing": "Not proposed: there is no fresh exchange rate for its currency, so it cannot be sized or valued in pounds.",
    "calendar_not_covered": "Not proposed: its market's holiday calendar does not cover the dates needed; update the calendar config.",
}

EXCLUSION = {
    "bad_data": "Its price or fundamentals data failed the checks.",
    "currency": "It is priced in a currency its market is not screened in.",
    "insufficient_history": "It does not have enough price history yet.",
    "stale": "Its latest price is too old: it may be suspended.",
    "gap": "Its price history has too long a gap.",
    "price_below_min": "Its price is below the minimum the screen accepts.",
    "illiquid": "Too little of it trades each day.",
}

OUTCOME = {
    "agreed": "Both analyst calls gave the same verdict.",
    "disagreed": "The two analyst calls gave different verdicts, so there is no verdict.",
    "failed": "At least one analyst call gave no usable answer, so there is no verdict.",
    "invalid_pack": "Its evidence pack was rejected before the analyst was asked.",
    "budget_exhausted": "The analyst's budget for the run ran out before it was reached.",
}

VERDICT = {
    "buy": "The analyst's verdict was buy.",
    "sell": "The analyst's verdict was sell.",
    "hold": "The analyst's verdict was hold, so nothing was proposed.",
    "avoid": "The analyst's verdict was avoid, so nothing was proposed.",
}

TABLES = {
    "risk": RISK,
    "skip": SKIP,
    "exclusion": EXCLUSION,
    "outcome": OUTCOME,
    "verdict": VERDICT,
}


def plain(kind: str, code: object) -> str:
    """The sentence for ``code`` of ``kind``; an honest fallback when there is none."""
    text = TABLES[kind].get(str(getattr(code, "value", code)))
    return text or f"Recorded as {code}: no plain-English explanation is written for it yet."
