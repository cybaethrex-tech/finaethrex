"""The summary of the paper trial for the demo server (docs/trial.md, sections 1 and 3):
percentages, counts, dates and share symbols. No share price, no position's value now and
no account value. The only money in it is the trial's own (owner, 13 Dec 2026): its
starting cash, its settled cash, what the analyst cost and, from version 2, the number of
shares of each order, what was paid for those bought and the most a waiting one could
cost at its limit, before costs. The owner approved those amounts knowing the price paid
can be worked out from them. Version 3 adds a mark on an order placed on prices later
corrected. The index mix is never in it: only the local page shows that figure.

One check (:func:`parse`) is used on the file just made and again on every read by the
server's page. It knows every key and the exact
form of every value, so anything else is refused:

* money is text in a fixed form ("GBP 10000.00"), allowed in those named places only;
* a percentage is text ending in ``%`` with two decimals ("-1.25%"), so a price or an
  amount, as a number or as text, does not pass as one;
* a count is a whole number from 0 to 9,999;
* a date is YYYY-MM-DD;
* a symbol holds capital letters and dots only, no digit;
* any other text comes from a short fixed list. Free text (why a trial stopped or was
  closed can name an amount) is never in the summary.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable, Mapping
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from finaethrex.ledger.models import Ended
from finaethrex.markets import BASE_MARKET, MARKETS
from finaethrex.trial.book import CASH_BUFFER, FOREIGN_EXPOSURE, POSITION_COUNT
from finaethrex.trial.corrections import CORRECTED
from finaethrex.trial.view import Row, TrialView

KIND = "finaethrex-trial-summary"
VERSION = 3
MAX_BYTES = 1 << 20
CENT = Decimal("0.01")
LOWEST, HIGHEST = Decimal(-100), Decimal(1000)
EXIT_ORDER = "exit order"
HOW = frozenset(
    {EXIT_ORDER}
    | {
        e.value.replace("_", " ")
        for e in (Ended.TARGET, Ended.TARGET_GAP, Ended.STOP, Ended.STOP_GAP, Ended.TIME_LIMIT)
    }
)
LIMITS = (POSITION_COUNT, FOREIGN_EXPOSURE, CASH_BUFFER)

_PERCENT = re.compile(r"-?[0-9]{1,4}\.[0-9]{2}%")
_MONEY = re.compile(r"(GBP|USD) ([0-9]{1,9}\.[0-9]{2})")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_SYMBOL = re.compile(r"[A-Z]{1,6}(\.[A-Z]{1,2}){0,2}")


class SummaryRefused(ValueError):
    """The summary holds something it must not, or is not one: it is not used."""


# the check ------------------------------------------------------------------------------

Check = Callable[[Any, str], Any]


def _refuse(where: str, wanted: str) -> SummaryRefused:
    # The value itself is not repeated: it may be the amount that must not get out.
    return SummaryRefused(f"{where} is not {wanted}")


def _percent(value: Any, where: str) -> Decimal:
    if type(value) is not str or not _PERCENT.fullmatch(value):
        raise _refuse(where, 'a percentage like "1.25%"')
    number = Decimal(value[:-1])
    if not LOWEST <= number <= HIGHEST:
        raise _refuse(where, f"between {LOWEST}% and {HIGHEST}%")
    return number


def _money(currency: str) -> Check:
    def check(value: Any, where: str) -> Decimal:
        found = _MONEY.fullmatch(value) if type(value) is str else None
        if found is None or found[1] != currency:
            raise _refuse(where, f'an amount like "{currency} 1.00"')
        return Decimal(found[2])

    return check


def _order_amount(value: Any, where: str) -> tuple[str, Decimal]:
    """An order's amount in its share's own currency."""
    found = _MONEY.fullmatch(value) if type(value) is str else None
    if found is None:
        raise _refuse(where, 'an amount like "USD 1.00"')
    return found[1], Decimal(found[2])


def _shares(value: Any, where: str) -> int:
    if type(value) is not int or not 1 <= value <= 999_999:
        raise _refuse(where, "a number of shares")
    return value


def _count(value: Any, where: str) -> int:
    if type(value) is not int or not 0 <= value <= 9999:
        raise _refuse(where, "a count")
    return value


def _day(value: Any, where: str) -> date:
    if type(value) is str and _DATE.fullmatch(value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    raise _refuse(where, "a date")


def _symbol(value: Any, where: str) -> str:
    if type(value) is not str or not _SYMBOL.fullmatch(value):
        raise _refuse(where, "a share symbol")
    return value


def _flag(value: Any, where: str) -> bool:
    if type(value) is not bool:
        raise _refuse(where, "true or false")
    return value


def _one_of(*allowed: Any) -> Check:
    def check(value: Any, where: str) -> Any:
        if not any(type(value) is type(a) and value == a for a in allowed):
            raise _refuse(where, "one of the allowed values")
        return value

    return check


def _or_none(inner: Check) -> Check:
    return lambda value, where: None if value is None else inner(value, where)


def _list(inner: Check) -> Check:
    def check(value: Any, where: str) -> list:
        if type(value) is not list:
            raise _refuse(where, "a list")
        return [inner(v, f"{where}[{i}]") for i, v in enumerate(value)]

    return check


def _object(fields: Mapping[str, Check]) -> Check:
    def check(value: Any, where: str) -> dict:
        if type(value) is not dict or set(value) != set(fields):
            raise _refuse(where, "an object with exactly the expected keys")
        return {k: inner(value[k], f"{where}.{k}") for k, inner in fields.items()}

    return check


_share = {"symbol": _symbol, "market": _one_of(*MARKETS)}
_result = {"after_costs": _percent, "before_costs": _percent, "unchecked": _flag}
_bought = {"shares": _shares, "invested": _money("GBP")}  # with the buy's estimated costs
_ordered = {"shares": _shares, "at_most": _order_amount}  # at its limit, before costs
_note = {"note": _or_none(_one_of(CORRECTED))}
_FIELDS: dict[str, Check] = {
    "kind": _one_of(KIND),
    "version": _one_of(VERSION),
    "simulated": _one_of(True),
    "made_on": _day,
    "started": _or_none(_day),
    "prices_to": _or_none(_object({m: _day for m in MARKETS})),
    "period_end_earliest": _or_none(_day),
    "runs": _count,
    "paid_runs": _count,
    "paid_runs_approved": _count,
    "stopped_early": _flag,
    "placeholder_spreads": _flag,
    "account_change": _percent,
    "starting_cash": _money("GBP"),
    "cash": _money("GBP"),
    "analyst_cost": _money("USD"),
    "analyst_cost_approved": _money("USD"),
    "proposals": _object(
        {
            "entries_placed": _count,
            "exits_placed": _count,
            "blocked": _count,
            "too_small": _count,
            "too_small_rate": _or_none(_percent),
        }
    ),
    "open": _list(_object({**_share, "bought": _day, **_bought, **_result, **_note})),
    "closed": _list(
        _object(
            {**_share, "bought": _day, "sold": _day, "how": _one_of(*sorted(HOW))}
            | _bought
            | _result
            | _note
        )
    ),
    "waiting": _list(_object({**_share, "placed": _day, **_ordered, **_note})),
    "cancelled_at_fill": _list(
        _object({**_share, "would_have_filled": _day, "limits": _list(_one_of(*LIMITS)), **_note})
    ),
    "never_filled": _count,
    "earlier_trials": _list(
        _object(
            {
                "starting_cash": _money("GBP"),
                "started": _or_none(_day),
                "closed": _day,
                "runs": _count,
                "entries_placed": _count,
                "account_change": _percent,
            }
        )
    ),
}
_SUMMARY = _object(_FIELDS)
# Earlier versions are still read, so the website can be updated before the trial writes its
# first version 3. Version 2 had no marks; version 1 also no share counts or amounts.
_CANCELLED = {**_share, "would_have_filled": _day, "limits": _list(_one_of(*LIMITS))}
_CLOSED = {**_share, "bought": _day, "sold": _day, "how": _one_of(*sorted(HOW)), **_result}
_ROWS = {
    1: {
        "open": {**_share, "bought": _day, **_result},
        "closed": _CLOSED,
        "waiting": {**_share, "placed": _day},
        "cancelled_at_fill": _CANCELLED,
    },
    2: {
        "open": {**_share, "bought": _day, **_bought, **_result},
        "closed": _CLOSED | _bought,
        "waiting": {**_share, "placed": _day, **_ordered},
        "cancelled_at_fill": _CANCELLED,
    },
}
_EARLIER = {
    version: _object(
        _FIELDS
        | {"version": _one_of(version)}
        | {k: _list(_object(row)) for k, row in rows.items()}
    )
    for version, rows in _ROWS.items()
}
_AMOUNTS = {"open": _bought, "closed": _bought, "waiting": _ordered}


def _no_repeats(pairs: list[tuple[str, Any]]) -> dict:
    out = dict(pairs)
    if len(out) != len(pairs):  # the first value would be in the file but never checked
        raise SummaryRefused("the summary names a key twice")
    return out


def parse(raw: bytes) -> dict[str, Any]:
    """The checked summary, its percentages as Decimals and its dates as dates. Raises
    :class:`SummaryRefused` if it holds anything but what the module's text allows."""
    if len(raw) > MAX_BYTES:
        raise SummaryRefused("the summary is too large")
    try:
        data = json.loads(raw.decode("ascii"), object_pairs_hook=_no_repeats)
    except SummaryRefused:
        raise
    except (ValueError, RecursionError):
        raise SummaryRefused("the summary is not readable JSON") from None
    version = data.get("version") if type(data) is dict else None
    if type(version) is not int or version not in _EARLIER:
        return _SUMMARY(data, "summary")
    checked = _EARLIER[version](data, "summary")
    for kind in _ROWS[version]:
        for row in checked[kind]:
            row["note"] = None
            if version == 1:
                row.update(dict.fromkeys(_AMOUNTS.get(kind, ())))  # None: not known
    return checked


def read_summary(path: Path) -> dict[str, Any]:
    """Raises OSError if the file cannot be read, SummaryRefused if it does not pass."""
    with Path(path).open("rb") as f:
        return parse(f.read(MAX_BYTES + 1))


# making it ------------------------------------------------------------------------------


def _pct(value: Decimal) -> str:
    q = value.quantize(CENT)
    return f"{abs(q) if q == 0 else q}%"


def _amount(currency: str, value: Decimal) -> str:
    return f"{currency} {value.quantize(CENT)}"


def _change(view: TrialView) -> str:
    return _pct(view.change_pct)


def _who(row: Row) -> dict[str, str]:
    return {"symbol": row.symbol, "market": row.market}


def _buy(row: Row) -> dict[str, Any]:
    return {"shares": row.qty, "invested": _amount("GBP", row.paid)}


def _results(row: Row) -> dict[str, Any]:
    return {
        "after_costs": _pct(row.result.pct_after),
        "before_costs": _pct(row.result.pct_before),
        "unchecked": row.undecided,
        "note": row.note,
    }


def _limits(how: str | None) -> list[str]:
    """The limits named in "cancelled: would break <limit>, <limit>"; never its text."""
    return [limit for limit in LIMITS if limit in (how or "")]


def make_summary(
    view: TrialView, *, made_on: date, earlier: tuple[tuple[TrialView, date], ...] = ()
) -> bytes:
    """The summary of ``view``, checked. ``earlier``: closed trials, with when each closed.
    Raises :class:`SummaryRefused` rather than return one that does not pass."""

    def iso(d: date | None) -> str | None:
        return None if d is None else d.isoformat()

    p = view.proposals
    data = {
        "kind": KIND,
        "version": VERSION,
        "simulated": True,
        "made_on": iso(made_on),
        "started": iso(view.started),
        "prices_to": None if view.upto is None else {m: iso(view.upto[m]) for m in MARKETS},
        "period_end_earliest": iso(view.period_end_earliest),
        "runs": view.runs,
        "paid_runs": view.spend.paid_runs,
        "paid_runs_approved": view.trial_config.approved_paid_runs,
        "stopped_early": view.stop is not None,
        "placeholder_spreads": view.placeholder_spreads,
        "account_change": _change(view),
        "starting_cash": _amount("GBP", view.starting_cash),
        "cash": _amount("GBP", view.cash),
        "analyst_cost": _amount(view.trial_config.cost_currency, view.spend.total),
        "analyst_cost_approved": _amount(
            view.trial_config.cost_currency, view.trial_config.approved_total_cost
        ),
        "proposals": {
            "entries_placed": p.entries_placed,
            "exits_placed": p.exits_placed,
            "blocked": p.blocked,
            "too_small": p.too_small,
            "too_small_rate": None if p.too_small_rate is None else _pct(p.too_small_rate),
        },
        "open": [
            {**_who(r), "bought": iso(r.entry_date), **_buy(r), **_results(r)} for r in view.open
        ],
        "closed": [
            {
                **_who(r),
                "bought": iso(r.entry_date),
                "sold": iso(r.exit_date),
                "how": r.how,
                **_buy(r),
                **_results(r),
            }
            for r in view.closed
        ],
        "waiting": [
            {
                **_who(r),
                "placed": iso(r.placed),
                "shares": r.qty,
                "at_most": _amount(r.currency, r.limit * r.qty),
                "note": r.note,
            }
            for r in view.waiting
        ],
        "cancelled_at_fill": [
            {
                **_who(r),
                "would_have_filled": iso(r.entry_date),
                "limits": _limits(r.how),
                "note": r.note,
            }
            for r in view.cancelled_at_fill
        ],
        "never_filled": sum(view.never_filled.values()),
        "earlier_trials": [
            {
                "starting_cash": _amount("GBP", v.starting_cash),
                "started": iso(v.started),
                "closed": iso(closed),
                "runs": v.runs,
                "entries_placed": v.proposals.entries_placed,
                "account_change": _change(v),
            }
            for v, closed in earlier
        ],
    }
    raw = (json.dumps(data, indent=2) + "\n").encode("ascii")
    parse(raw)
    return raw


def write_summary(path: Path, raw: bytes, *, group_read: bool = False) -> None:
    """Whole or not at all. Only the owner can read it, or with ``group_read`` also the
    file's group: on the server, the website's user."""
    parse(raw)
    path = Path(path)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
            if group_read:  # set, not asked of open(): the umask takes it away there
                os.fchmod(f.fileno(), 0o640)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def london_date(summary: Mapping[str, Any]) -> date | None:
    return None if summary["prices_to"] is None else summary["prices_to"][BASE_MARKET]
