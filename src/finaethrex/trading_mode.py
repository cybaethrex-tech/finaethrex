"""Paper or live: read from two keys that must agree.

Live trading needs ``live_trading = true`` in ``config/trading.toml`` AND
``LIVE_TRADING_ENABLED=true`` in the environment. Anything else is paper:

* both off: paper.
* only one on: paper, and ``disagree`` is set so the dashboard can say so.
* both on: live.

The environment value counts as on only when it is exactly ``true``; anything else,
including ``True``, ``1`` or ``yes``, is off. The file must hold exactly one key,
``live_trading``, as a TOML boolean, or loading fails: a typo never turns live on, and
never silently turns it off either.

This module only reads. Nothing in the platform writes the file or the environment.
"""

from __future__ import annotations

import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

ENV_VAR = "LIVE_TRADING_ENABLED"
FILE_KEY = "live_trading"


class TradingModeError(ValueError):
    """The trading config is missing or invalid."""


@dataclass(frozen=True)
class TradingMode:
    file_live: bool  # live_trading in config/trading.toml
    env_live: bool  # LIVE_TRADING_ENABLED is exactly "true"

    @property
    def live(self) -> bool:
        return self.file_live and self.env_live

    @property
    def disagree(self) -> bool:
        return self.file_live != self.env_live

    @property
    def label(self) -> str:
        return "LIVE" if self.live else "PAPER"

    @property
    def explanation(self) -> str:
        if self.live:
            return f"{FILE_KEY} = true in the trading config and {ENV_VAR}=true."
        if self.file_live:
            return (
                f"The settings disagree: {FILE_KEY} = true in the trading config, but "
                f"{ENV_VAR} is not true. Paper trading until both say live."
            )
        if self.env_live:
            return (
                f"The settings disagree: {ENV_VAR}=true, but {FILE_KEY} = false in the "
                "trading config. Paper trading until both say live."
            )
        return "Paper trading: no real orders can be recorded."


def env_live(environ: Mapping[str, str]) -> bool:
    return environ.get(ENV_VAR) == "true"


def load_trading_mode(path: str | Path, environ: Mapping[str, str]) -> TradingMode:
    """Read the file flag and the environment flag. Fails on a missing or bad file."""
    try:
        with open(path, "rb") as fh:
            data = tomllib.load(fh)
    except FileNotFoundError as exc:
        raise TradingModeError(f"trading config not found: {path}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise TradingModeError(f"trading config is not valid TOML: {exc}") from exc
    if set(data) != {FILE_KEY}:
        extra = sorted(set(data) - {FILE_KEY})
        missing = sorted({FILE_KEY} - set(data))
        raise TradingModeError(
            f"trading config must hold exactly {FILE_KEY!r} "
            f"(missing: {missing or 'none'}, unknown: {extra or 'none'})"
        )
    value = data[FILE_KEY]
    if not isinstance(value, bool):
        raise TradingModeError(f"{FILE_KEY} must be true or false, got {value!r}")
    return TradingMode(file_live=value, env_live=env_live(environ))
