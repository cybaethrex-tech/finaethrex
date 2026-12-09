"""price_entry's skips are public, so code outside the proposer (the outcome ledger's
baseline, docs/design/outcome-ledger.md) can catch them without private names."""

from datetime import date

import pytest

from finaethrex.proposer import (
    CalendarNotCovered,
    PricingSkipped,
    ProposerInputError,
    SkipReason,
    price_entry,
)
from finaethrex.screener.calendar import TradingCalendar
from tests.proposer.helpers import AS_OF, CALENDAR, CONFIG, hand_bars


def test_too_few_bars_is_a_public_skip_with_its_reason():
    bars = hand_bars("atr14")[: CONFIG.atr_period]
    with pytest.raises(PricingSkipped) as caught:
        price_entry(bars, CONFIG, CALENDAR, AS_OF)
    assert caught.value.reason is SkipReason.INSUFFICIENT_BARS
    assert caught.value.detail


def test_a_calendar_that_does_not_cover_the_window_is_public():
    bars = hand_bars("atr14")
    bare = TradingCalendar([date(1999, 12, 31)])  # covers no year the window needs
    with pytest.raises(CalendarNotCovered):
        price_entry(bars, CONFIG, bare, AS_OF)
    assert issubclass(CalendarNotCovered, ProposerInputError)


def test_the_private_names_are_the_public_ones():
    from finaethrex.proposer import proposer

    assert proposer._Skipped is PricingSkipped
    assert proposer._CalendarNotCovered is CalendarNotCovered
