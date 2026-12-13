"""The demo server's Trial page: the summary the trial writes (docs/trial.md, section 3).
The file is read and checked again for every page, so a new one shows without a restart,
and one holding anything it should not, such as a share price, is never shown."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from finaethrex.store import Store
from finaethrex.trial.summary import SummaryRefused, london_date, read_summary

logger = logging.getLogger(__name__)

OLD_AFTER_DAYS = 5  # a long weekend passes without a new summary; a week does not


@dataclass(frozen=True)
class SummaryPage:
    summary: dict[str, Any] | None
    problem: str | None = None
    old: bool = False

    @property
    def closed_count(self) -> int:
        """Closed trades towards the 30: one not yet checked against the limits may
        still be cancelled, as on the local page."""
        return sum(1 for t in self.summary["closed"] if not t["unchecked"])


def summary_page(path: Path, today: date) -> SummaryPage:
    try:
        summary = read_summary(path)
    except FileNotFoundError:
        return SummaryPage(None, "No summary has been written yet.")
    except OSError as exc:
        logger.warning("trial summary: %s", exc)
        return SummaryPage(None, "The summary file cannot be read.")
    except SummaryRefused as exc:
        logger.warning("trial summary refused: %s", exc)
        return SummaryPage(
            None, "The summary file did not pass its check, so nothing from it is shown."
        )
    newest = london_date(summary) or summary["made_on"]
    return SummaryPage(summary, old=(today - newest).days > OLD_AFTER_DAYS)


NEVER_TRADED = "No trades were ever placed from this account."
TRADED = "Orders or fills are recorded for this account."

# Account figures inside stored sentences (a skipped candidate's sizing, a run's snapshot
# step, a gate verdict's detail), which the store keeps as they were written.
_SIZING = re.compile(r",? ?equity -?[\d.]+, cash left -?[\d.]+")
_CASH = re.compile(r",? ?cash -?[£$€]-?[\d,.]+")
_LIMITS = re.compile(r"\b(cash|equity|exceeds?|buffer|foreign exposure)\b.*\d", re.I)
_BY_HAND = re.compile(r" ?\bExit (?:it )?by hand\b[^.]*\.")  # nothing can be exited on the demo
HIDDEN = "Its figures are the demo account's, so they are not shown here."


def without_account_figures(text: str | None) -> str | None:
    """A sentence about the demo's own runs without its account's figures, or a call for a
    decision: the trial asks for none. Display only."""
    if not text:
        return text
    text = _BY_HAND.sub("", text.replace("waiting for your decision", "not decided"))
    text = _CASH.sub("", _SIZING.sub("", text))
    return HIDDEN if _LIMITS.search(text) else text


def demo_account_line(store: Store) -> str:
    """Checked, not assumed: an order or a fill takes the first sentence away."""
    traded = store.conn.execute(
        "SELECT EXISTS (SELECT 1 FROM orders) OR EXISTS (SELECT 1 FROM fills)"
    ).fetchone()[0]
    return TRADED if traded else NEVER_TRADED


def held_in_trial(page: SummaryPage, symbol: str) -> tuple[str, dict[str, Any]] | None:
    """What the trial has in ``symbol``: ("open" or "waiting", its row), or None."""
    for kind in ("open", "waiting"):
        for row in (page.summary or {}).get(kind, ()):
            if row["symbol"] == symbol:
                return kind, row
    return None
