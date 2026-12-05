"""The banner shows the mode on every page; the store's allow_live follows it."""

import pytest

from finaethrex.account import SnapshotAccountProvider
from finaethrex.api import FixedClock, create_app
from finaethrex.store import Store
from finaethrex.trading_mode import TradingMode
from tests.api.helpers import LIMITS, NOW, ZONE, login, make_client, seeded_store

COMBINATIONS = [
    (False, False, "paper", "PAPER", "Paper trading: no real orders"),
    (False, True, "paper disagree", "PAPER", "The settings disagree: LIVE_TRADING_ENABLED=true"),
    (True, False, "paper disagree", "PAPER", "The settings disagree: live_trading = true"),
    (True, True, "live", "LIVE", "live_trading = true in the trading config and"),
]


@pytest.mark.parametrize("file_live, env_live, css, label, text", COMBINATIONS)
def test_the_banner_for_each_combination(file_live, env_live, css, label, text):
    store = seeded_store()
    mode = TradingMode(file_live=file_live, env_live=env_live)
    store = Store(store.conn, allow_live=mode.live)
    with make_client(store, FixedClock(NOW), mode=mode) as client:
        login(client)
        for page in ["/", "/proposals", "/attention", "/research", "/activity", "/login", "/nope"]:
            body = client.get(page).text
            assert f'<div class="banner {css}" role="status" id="mode-banner">' in body, page
            assert f'<strong class="mode">{label}</strong>' in body
            assert text in body


def test_the_store_must_follow_the_mode():
    store = seeded_store()
    for mode in (TradingMode(True, True), TradingMode(True, False)):
        allow = not mode.live
        with pytest.raises(ValueError):
            create_app(
                Store(store.conn, allow_live=allow),
                limits=LIMITS,
                mode=mode,
                account=SnapshotAccountProvider(store, ZONE),
                clock=FixedClock(NOW),
                token=None,
            )
