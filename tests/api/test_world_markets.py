"""The sign-in page's world-markets strip: nothing on it may be untrue.

London and New York say OPEN or CLOSED only when the screener's holiday lists back it
(config/screener.toml [calendar]), in the exchange's local time; the other four
exchanges never make an open or closed claim, only show their usual hours."""

import re
from datetime import UTC, date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from finaethrex.api.main import _market_calendars
from finaethrex.api.world_markets import EXCHANGES, world_markets
from finaethrex.screener import load_config
from tests.api.helpers import make_client

CONFIG = Path(__file__).resolve().parents[2] / "config" / "screener.toml"
SCREENER = load_config(CONFIG)
CALENDARS = {market: SCREENER.calendar_for(market) for market in ("LSE", "US")}
LONDON, NEW_YORK = ZoneInfo("Europe/London"), ZoneInfo("America/New_York")
OTHERS = ("Frankfurt", "Tokyo", "Hong Kong", "Mumbai")


def card(city: str, now: datetime, calendars=CALENDARS):
    return next(c for c in world_markets(now, calendars) if c.city == city)


def at(zone: ZoneInfo, *args) -> datetime:
    return datetime(*args, tzinfo=zone)


# 2026-12-07 is a Monday, an ordinary trading day in both lists.
@pytest.mark.parametrize(
    ("city", "zone", "hm", "is_open"),
    [
        ("London", LONDON, (7, 59), False),  # a minute before the open
        ("London", LONDON, (8, 0), True),  # the opening minute
        ("London", LONDON, (12, 0), True),
        ("London", LONDON, (16, 29), True),
        ("London", LONDON, (16, 30), False),  # the closing minute
        ("New York", NEW_YORK, (9, 29), False),
        ("New York", NEW_YORK, (9, 30), True),
        ("New York", NEW_YORK, (12, 0), True),
        ("New York", NEW_YORK, (15, 59), True),
        ("New York", NEW_YORK, (16, 0), False),
    ],
)
def test_london_and_new_york_open_and_close_on_the_minute(city, zone, hm, is_open):
    assert card(city, at(zone, 2026, 12, 7, *hm)).is_open is is_open


@pytest.mark.parametrize("day", [5, 6])  # Saturday 5, Sunday 6 December 2026
@pytest.mark.parametrize(("city", "zone"), [("London", LONDON), ("New York", NEW_YORK)])
def test_weekends_are_closed(city, zone, day):
    assert card(city, at(zone, 2026, 12, day, 12, 0)).is_open is False


def test_a_london_bank_holiday_is_closed_at_midday():
    assert date(2026, 12, 28) in SCREENER.lse_holidays  # Monday, the Boxing Day substitute
    assert card("London", at(LONDON, 2026, 12, 28, 12, 0)).is_open is False
    assert card("New York", at(NEW_YORK, 2026, 12, 28, 12, 0)).is_open is True


def test_a_us_holiday_is_closed_at_midday():
    assert date(2026, 11, 26) in SCREENER.us_holidays  # Thanksgiving
    assert card("New York", at(NEW_YORK, 2026, 11, 26, 12, 0)).is_open is False
    assert card("London", at(LONDON, 2026, 11, 26, 12, 0)).is_open is True


def test_summer_time_london_and_new_york_in_march():
    # 9 to 27 March 2026: New York is on summer time (from 8 March), London is not
    # (from 29 March), so the gap is 4 hours, not 5. 13:30 UTC is 09:30 in New York.
    now = datetime(2026, 3, 16, 13, 30, tzinfo=UTC)
    assert card("New York", now).local_time == "09:30"
    assert card("New York", now).is_open is True
    assert card("London", now).local_time == "13:30"
    assert card("New York", datetime(2026, 3, 16, 13, 29, tzinfo=UTC)).is_open is False
    # In January, 13:30 UTC is 08:30 in New York: closed.
    assert card("New York", datetime(2026, 1, 12, 13, 30, tzinfo=UTC)).is_open is False
    # After London moves too (30 March), 07:00 UTC is 08:00 in London: open.
    assert card("London", datetime(2026, 3, 30, 7, 0, tzinfo=UTC)).is_open is True
    assert card("London", datetime(2026, 3, 27, 7, 0, tzinfo=UTC)).is_open is False


def test_a_year_the_lists_do_not_cover_makes_no_claim():
    assert 2030 not in CALENDARS["LSE"].years_covered
    assert 2030 not in CALENDARS["US"].years_covered
    now = datetime(2030, 6, 12, 15, 0, tzinfo=UTC)  # a Wednesday, both in session
    for city in ("London", "New York"):
        assert card(city, now).is_open is None


def test_no_calendars_makes_no_claim():
    now = datetime(2026, 12, 7, 15, 0, tzinfo=UTC)
    assert all(c.is_open is None for c in world_markets(now, None))


def test_a_missing_screener_config_makes_no_claim(tmp_path):
    assert _market_calendars(tmp_path / "screener.toml") is None
    calendars = _market_calendars(CONFIG)
    assert calendars is not None and set(calendars) == {"LSE", "US"}


@pytest.mark.parametrize("city", OTHERS)
def test_the_other_four_never_say_open_or_closed(city):
    exchange = next(e for e in EXCHANGES if e.city == city)
    zone = ZoneInfo(exchange.zone)
    moments = [at(zone, 2026, 12, 5, 12, 0), at(zone, 2026, 12, 7, 3, 0)]  # Saturday, night
    for start, end in exchange.sessions:  # mid-session, the open, the close
        moments += [
            at(zone, 2026, 12, 7, start.hour, start.minute),
            at(zone, 2026, 12, 7, end.hour, end.minute),
            at(zone, 2026, 12, 7, (start.hour + end.hour) // 2, 15),
        ]
    for now in moments:
        assert card(city, now).is_open is None, now


def test_the_hours_text_comes_from_the_table():
    hours = {c.city: c.hours for c in world_markets(datetime(2026, 12, 7, 12, tzinfo=UTC))}
    assert hours == {
        "London": ("08:00 to 16:30",),
        "New York": ("09:30 to 16:00",),
        "Frankfurt": ("09:00 to 17:30",),
        "Tokyo": ("09:00 to 11:30", "12:30 to 15:30"),
        "Hong Kong": ("09:30 to 12:00", "13:00 to 16:00"),
        "Mumbai": ("09:15 to 15:30",),
    }


def test_local_times_are_each_exchange_s_own():
    now = datetime(2026, 11, 27, 17, 30, tzinfo=UTC)
    times = {c.city: c.local_time for c in world_markets(now)}
    assert times == {
        "London": "17:30",
        "New York": "12:30",
        "Frankfurt": "18:30",
        "Tokyo": "02:30",
        "Hong Kong": "01:30",
        "Mumbai": "23:00",
    }


def strip(page: str) -> str:
    return re.search(r'<ul class="lg-market-list">.*?</ul>', page, flags=re.S).group(0)


def cards_html(page: str) -> dict[str, str]:
    items = re.findall(r'<li class="lg-market[^"]*">.*?</li>', strip(page), flags=re.S)
    return {re.search(r'lg-market-city">([^<]+)<', li).group(1): li for li in items}


def test_the_page_shows_the_claims_and_the_dot_only_where_backed(store):
    from finaethrex.api import FixedClock

    # Friday 27 November 2026, 17:30 UTC: New York open, London closed.
    with make_client(
        store, FixedClock(datetime(2026, 11, 27, 17, 30, tzinfo=UTC)), market_calendars=CALENDARS
    ) as client:
        page = client.get("/login").text
    cards = cards_html(page)
    assert "OPEN" in cards["New York"] and "lg-live-dot" in cards["New York"]
    assert "CLOSED" in cards["London"] and "lg-live-dot" not in cards["London"]
    for city in OTHERS:
        assert "OPEN" not in cards[city] and "CLOSED" not in cards[city], city
        assert "lg-live-dot" not in cards[city] and "lg-pill" not in cards[city], city
    assert page.count("lg-live-dot") == 1
    assert '<time class="lg-market-time num" datetime="2026-11-27T12:30-05:00">12:30</time>' in page


def test_without_calendars_the_page_makes_no_claim(anon):
    page = anon.get("/login").text
    assert "lg-pill" not in strip(page) and "lg-live-dot" not in page
    assert "OPEN" not in strip(page) and "CLOSED" not in strip(page)
