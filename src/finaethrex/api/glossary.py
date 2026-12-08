"""Plain-English help for every term a newcomer might not know. Written once, here; the
``help`` macro in ``_ui.html`` shows an entry beside the term it explains.

Each entry is (term as shown, one or two sentences). Keep them short, plain and true
to what the code does: they explain this platform, not finance in general.
"""

from __future__ import annotations

GLOSSARY: dict[str, tuple[str, str]] = {
    "equity_used_for_risk": (
        "Equity used for risk",
        "Cash plus the holdings that can be valued now. Every risk limit is a percentage "
        "of it. Holdings with a stale or unknown price, or in another currency, count as "
        "zero, so new positions are sized smaller, never larger.",
    ),
    "cash": ("Cash", "Uninvested money in the account, from the latest account snapshot."),
    "invested": (
        "Invested",
        "The value of the holdings counted in the equity used for risk, at their last "
        "price on the data's as-of date.",
    ),
    "pnl_today": (
        "Today's profit or loss",
        "The change in value since the start of today. A snapshot is taken once per run, "
        "so it cannot know this.",
    ),
    "pnl_total": (
        "Total profit or loss",
        "What the open positions would make or lose if sold at their last price, after "
        "the fees paid, plus what closed trades made or lost. It needs the fills (the "
        "prices actually paid), which the broker module records.",
    ),
    "loss_at_stop": (
        "Loss at the stop",
        "What the trade loses if the price falls to the stop and it is sold there: "
        "(entry price minus stop) times quantity. Fees and slippage are not included.",
    ),
    "reward_to_risk": (
        "Reward to risk",
        "The gain to the target divided by the loss to the stop. 2 means the target is "
        "twice as far above the entry as the stop is below it.",
    ),
    "atr": (
        "ATR (average true range)",
        "The average daily price range over recent days, including overnight gaps. The "
        "proposer places the stop a multiple of it below the entry.",
    ),
    "percentile_score": (
        "Percentile score",
        "Where a stock ranks among this run's eligible stocks, from 0 (worst) to 1 (best): "
        "within its own market for runs that rank each market separately, among all the "
        "eligible stocks for older runs. It compares stocks with each other, not with a "
        "fixed standard.",
    ),
    "data_quality": (
        "Data quality",
        "What the latest market data download found wrong: symbols skipped and why, bars "
        "the provider repaired, splits applied, market caps left out, debt assumed zero and "
        "news items skipped. Written by the importer; the pipeline does not read it.",
    ),
    "debt_assumed_zero": (
        "Debt assumed zero",
        "The company's latest filing had no debt line, which usually means it has no "
        "debt, so its debt to equity was counted as 0 in the quality score. Never done "
        "for banks, insurers or asset managers, or when the sector is unknown.",
    ),
    "combined_score": (
        "Combined score",
        "The weighted average of the momentum, trend, quality and volatility percentile "
        "scores. The screener ranks by it and sends the top of the list to the analyst.",
    ),
    "stale_price": (
        "Stale price",
        "The last price is older than the staleness limit, so the stock may be suspended. "
        "The holding counts as zero in the equity used for risk and is not sent to the "
        "analyst.",
    ),
    "unpriced": (
        "No price",
        "The data source does not list the stock, or has no price for it on the as-of "
        "date. The holding counts as zero and is not sent to the analyst.",
    ),
    "foreign_currency": (
        "Another currency",
        "A holding not in pounds is valued at the run's exchange rate, at the least it "
        "would fetch. Without a fresh rate it cannot be valued: it counts as zero, and new "
        "entries in that currency are blocked until a fresh run or a data refresh.",
    ),
    "foreign_exposure": (
        "Foreign exposure",
        "The most the holdings in other currencies could be worth in pounds, as a share of "
        "the equity used for risk. The risk gate blocks a foreign entry that would take it "
        "over the limit, and every one while a foreign holding has no fresh rate.",
    ),
    "daily_loss_budget": (
        "Daily loss budget",
        "The most the account may lose in a day: today's losses plus the loss at the stop "
        "of every entry placed today. A percentage of the start-of-day equity.",
    ),
    "cash_buffer": (
        "Cash buffer",
        "The share of the equity used for risk that must stay in cash after an entry. "
        "Shown against the minimum the risk limits set.",
    ),
    "largest_position": (
        "Largest position",
        "The biggest single holding as a share of the equity used for risk, against the "
        "most any one position may be.",
    ),
    "new_trades_week": (
        "New trades this week",
        "Entries sent to the broker this market week (Monday to Sunday, market time), "
        "against the weekly limit. Exits do not count.",
    ),
    "open_positions": (
        "Open positions",
        "Holdings that use a position slot, against the most the risk limits allow. A "
        "stale holding still uses a slot until it is sold.",
    ),
    "risk_gate": (
        "Risk gate",
        "The code that checks every order against the risk limits before you can approve "
        "it. PASS means every check passed; BLOCK lists each limit it broke.",
    ),
    "expired": (
        "Expired",
        "A newer run has succeeded since this proposal was made, so it was priced against "
        "an older account. It can be rejected but not approved.",
    ),
    "stub_analyst": (
        "Stub analyst",
        "A stand-in that reads fixed verdicts from a file instead of calling a model. Used "
        "to try the pipeline without an API key. Its text is not analysis.",
    ),
    "distance_to_stop": (
        "Distance to stop",
        "How far the last price must fall to reach the stop, as a percentage of the last price.",
    ),
    "distance_to_target": (
        "Distance to target",
        "How far the last price must rise to reach the target, as a percentage of the last price.",
    ),
    "average_cost": (
        "Average cost",
        "What was paid per share for the shares still held, including fees, from the fills.",
    ),
    "as_of": (
        "Data as of",
        "The trading day the latest run used: no price, filing or news item after that day "
        "was visible to it.",
    ),
    "analyst_cost": (
        "Analyst cost",
        "Estimated from the token counts the model reported and the configured price per "
        "token. Not an invoice.",
    ),
}


def entry(term: str) -> tuple[str, str]:
    """The (title, text) for ``term``. Raises KeyError for an unknown term, so a typo in
    a template fails the page tests rather than showing nothing."""
    return GLOSSARY[term]
