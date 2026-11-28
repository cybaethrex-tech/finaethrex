"""Write a screen result to the decision log, in one transaction.

``screen_runs`` gets the full result (every exclusion with its reason, every eligible
instrument with its scores, the as_of date and the config hash); ``candidates`` gets
one row per selected instrument, in rank order. Either everything is written or
nothing is.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from finaethrex.screener.models import ScoredInstrument, ScreenResult
from finaethrex.store import Candidate, ScreenRun, Store


def candidate_scores(result: ScreenResult, item: ScoredInstrument) -> dict[str, Any]:
    """What a candidate row records: its scores plus where they came from."""
    return {"as_of": result.as_of.isoformat(), "config_hash": result.config_hash} | (item.to_dict())


def record_screen(
    store: Store, run_id: int, result: ScreenResult, created_at: datetime
) -> tuple[ScreenRun, tuple[Candidate, ...]]:
    with store.transaction():
        screen_run = store.add_screen_run(
            run_id,
            as_of=result.as_of,
            config_hash=result.config_hash,
            result=result.to_dict(),
            created_at=created_at,
        )
        candidates = tuple(
            store.add_candidate(
                run_id, item.symbol, item.currency, candidate_scores(result, item), created_at
            )
            for item in result.selected
        )
    return screen_run, candidates
