"""The trial's orders placed on prices the source later corrected: a small committed record
(config/trial_corrections.toml), read only to mark them on the Trial page. It never
reaches the simulator, the gate or the database, and changes no figure."""

from __future__ import annotations

import logging
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path

logger = logging.getLogger(__name__)

CORRECTED = "placed on prices later corrected"
FILE = "trial_corrections.toml"
KEYS = {"trial", "run", "prices_of", "proposals"}


class CorrectionsError(ValueError):
    pass


@dataclass(frozen=True)
class Correction:
    trial: str  # the marker's created_at
    run: int
    prices_of: date  # the session whose prices were corrected
    proposals: Mapping[int, str]  # proposal id: its symbol


def load_corrections(path: Path) -> tuple[Correction, ...]:
    """The record, or nothing when there is no file. Raises CorrectionsError."""
    try:
        with Path(path).open("rb") as f:
            data = tomllib.load(f)
    except FileNotFoundError:
        return ()
    except tomllib.TOMLDecodeError as exc:
        raise CorrectionsError(f"{path}: {exc}") from None
    rows = data.get("correction", [])
    if set(data) - {"correction"} or not isinstance(rows, list):
        raise CorrectionsError(f"{path}: only [[correction]] entries are allowed")
    out = []
    for row in rows:
        if not isinstance(row, dict) or set(row) != KEYS:
            raise CorrectionsError(f"{path}: each correction needs exactly {sorted(KEYS)}")
        ids = row["proposals"]
        if (
            type(row["trial"]) is not str
            or type(row["run"]) is not int
            or type(row["prices_of"]) is not date
            or not isinstance(ids, dict)
            or not all(k.isdecimal() and type(v) is str for k, v in ids.items())
        ):
            raise CorrectionsError(f"{path}: a correction has a value of the wrong kind")
        proposals = {int(k): v for k, v in ids.items()}
        out.append(Correction(row["trial"], row["run"], row["prices_of"], proposals))
    return tuple(out)


def mark_for(
    corrections: tuple[Correction, ...], trial: str, run: int, proposal: int, symbol: str
) -> str | None:
    """The mark of one order, or None. A record naming another symbol for that proposal
    marks nothing: a wrong mark is never shown, and a figure never depends on one."""
    for c in corrections:
        if (c.trial, c.run) == (trial, run) and proposal in c.proposals:
            if c.proposals[proposal] != symbol:
                logger.warning(
                    "%s: proposal %s is %s, not %s", FILE, proposal, symbol, c.proposals[proposal]
                )
                return None
            return CORRECTED
    return None
