"""The equity used for risk, and every holding it leaves out.

A holding counts as zero in the equity used for risk when its price is stale, when the
data source has no price for it, or when it is held in another currency (it cannot be
valued without currency conversion). Every page that shows equity lists all three,
from the same snapshot the equity came from.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from finaethrex.risk import Position
from finaethrex.store import AccountSnapshot

# equity used for risk --------------------------------------------------------------------


@dataclass(frozen=True)
class Uncounted:
    """A holding left out of the equity used for risk, and why."""

    kind: str  # "stale", "unpriced" or "foreign"
    position: Position

    @property
    def value(self) -> Decimal:
        return self.position.last_price * self.position.qty

    @property
    def term(self) -> str:
        return {"stale": "stale_price", "unpriced": "unpriced", "foreign": "foreign_currency"}[
            self.kind
        ]


def uncounted(snapshot: AccountSnapshot | None) -> tuple[Uncounted, ...]:
    if snapshot is None:
        return ()
    out = []
    for p in snapshot.positions:
        if p.currency != snapshot.currency:
            out.append(Uncounted("foreign", p))
        elif p.stale and p.price_date is None:
            out.append(Uncounted("unpriced", p))
        elif p.stale:
            out.append(Uncounted("stale", p))
    return tuple(out)


@dataclass(frozen=True)
class EquityNote:
    """The equity used for risk and every holding it leaves out, from one snapshot."""

    equity: Decimal
    currency: str
    taken_at: datetime
    run_id: int | None
    uncounted: tuple[Uncounted, ...]

    def totals(self) -> list[tuple[str, Decimal]]:
        """Uncounted value per currency, never added across currencies."""
        sums: dict[str, Decimal] = defaultdict(Decimal)
        for u in self.uncounted:
            sums[u.position.currency] += u.value
        return sorted(sums.items())


def equity_note(snapshot: AccountSnapshot | None) -> EquityNote | None:
    if snapshot is None:
        return None
    return EquityNote(
        snapshot.equity, snapshot.currency, snapshot.taken_at, snapshot.run_id, uncounted(snapshot)
    )
