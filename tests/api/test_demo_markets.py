"""The demo seeds London shares only and has no US holiday list, so its proposer runs
with US entries switched off: a US buy would be skipped, never priced on London's days."""

from tests.api.helpers import PROPOSER, seeded_store


def test_the_demo_proposer_trades_london_only():
    assert PROPOSER.entry_markets == ("LSE", "US")  # the shared config has both
    store = seeded_store()
    record = store.get_proposer_run(store.latest_succeeded_run_id())
    seq = record.config["fields"]["entry_markets"]["seq"]
    assert [m["str"] for m in seq] == ["LSE"]
