"""Every reason the proposer can skip an analysis for has words on the dashboard."""

from finaethrex.api.reasons import SKIP
from finaethrex.proposer import SkipReason


def test_every_skip_reason_has_text():
    missing = sorted(r.value for r in SkipReason if r.value not in SKIP)
    assert missing == []
    assert all(isinstance(SKIP[r.value], str) and SKIP[r.value] for r in SkipReason)
