"""The proposer's run-level warnings (a market's stale holiday list) reach the run's
notes, which the command line prints, as well as the proposer's logged result."""

from dataclasses import replace

from finaethrex.pipeline import weekly
from tests.pipeline.helpers import new_store, run

WARNING = (
    "no US holidays are listed for 2027: the holiday list is stale, so trading days "
    "cannot be counted; add that year's closures to the screener config"
)


def test_the_proposers_warnings_are_in_the_runs_notes(monkeypatch):
    real = weekly.propose

    def stale_us(*args, **kwargs):
        # The sample data has no US entry to skip, so the warning the proposer gives
        # for one (tests/proposer/test_markets.py) is added to its real summary here.
        return replace(real(*args, **kwargs), warnings=(WARNING,))

    monkeypatch.setattr(weekly, "propose", stale_us)
    result = run(new_store())
    assert result.run.status.value == "succeeded"
    assert WARNING in result.notes
