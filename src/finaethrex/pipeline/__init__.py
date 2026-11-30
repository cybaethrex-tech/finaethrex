"""Pipeline: the weekly run as one command, from data to proposals. No broker yet.

    python -m finaethrex.pipeline weekly --analyst stub --data sample_data --db finaethrex.db

See ``weekly`` for the steps and how a failure is recorded, and ``__main__`` for the
command line.
"""

from finaethrex.pipeline.account import PipelineAccount
from finaethrex.pipeline.weekly import (
    ANALYSTS,
    STEPS,
    Configs,
    FailureNotRecorded,
    PipelineRefused,
    StepFailed,
    WeeklyResult,
    WeeklyRun,
    abandon,
    check_can_start,
    default_as_of,
    run_weekly,
)

__all__ = [
    "ANALYSTS",
    "STEPS",
    "Configs",
    "FailureNotRecorded",
    "PipelineAccount",
    "PipelineRefused",
    "StepFailed",
    "WeeklyResult",
    "WeeklyRun",
    "abandon",
    "check_can_start",
    "default_as_of",
    "run_weekly",
]
