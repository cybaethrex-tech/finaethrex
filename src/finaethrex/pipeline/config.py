"""The pipeline's own settings, from ``config/pipeline.toml``. A missing file means the
defaults; an unknown key or a value out of range is refused."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

DEFAULT_MIN_AS_OF_COVERAGE_PCT = Decimal(80)
KEYS = ("min_as_of_coverage_pct",)


class PipelineConfigError(ValueError):
    """config/pipeline.toml is invalid."""


@dataclass(frozen=True)
class PipelineConfig:
    # The share of the universe that must have a bar dated exactly as_of before a run
    # may start: below it, that day's prices are not in the data yet.
    min_as_of_coverage_pct: Decimal = DEFAULT_MIN_AS_OF_COVERAGE_PCT

    def __post_init__(self) -> None:
        value = self.min_as_of_coverage_pct
        if not isinstance(value, Decimal) or not value.is_finite() or not 0 < value <= 100:
            raise PipelineConfigError(
                f"min_as_of_coverage_pct must be more than 0 and at most 100, got {value!r}"
            )


def load_pipeline_config(path: str | Path) -> PipelineConfig:
    path = Path(path)
    if not path.exists():
        return PipelineConfig()
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise PipelineConfigError(f"{path}: {exc}") from exc
    unknown = sorted(set(data) - set(KEYS))
    if unknown:
        raise PipelineConfigError(f"{path}: unknown keys: {', '.join(unknown)}")
    raw = data.get("min_as_of_coverage_pct", DEFAULT_MIN_AS_OF_COVERAGE_PCT)
    if isinstance(raw, bool) or not isinstance(raw, int | float | Decimal):
        raise PipelineConfigError(f"{path}: min_as_of_coverage_pct must be a number")
    try:
        value = Decimal(str(raw))
    except InvalidOperation as exc:
        raise PipelineConfigError(f"{path}: min_as_of_coverage_pct is not a number") from exc
    return PipelineConfig(min_as_of_coverage_pct=value)
