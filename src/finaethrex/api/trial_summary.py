"""The demo server's Trial page: the summary the trial writes (docs/trial.md, section 3).
The file is read and checked again for every page, so a new one shows without a restart,
and one holding anything it should not, such as a share price, is never shown."""

from __future__ import annotations

import logging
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


def demo_account_label(store: Store) -> str:
    """ "No trades placed" is checked, not assumed: an order or a fill takes it away."""
    traded = store.conn.execute(
        "SELECT EXISTS (SELECT 1 FROM orders) OR EXISTS (SELECT 1 FROM fills)"
    ).fetchone()[0]
    return (
        "Demo account (not the trial)"
        if traded
        else ("Demo account (not the trial; no trades placed)")
    )
