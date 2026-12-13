"""How far a free update has followed the trial: the date its prices reach in each
market, kept beside the database so the status command and the Trial page move on with
the free updates, not only with the paid runs. A damaged record is ignored (the paid
runs' dates are used), never fatal."""

from __future__ import annotations

import json
import os
from datetime import date
from pathlib import Path

UPDATE_SUFFIX = ".trial-last-update"


def update_path(db: Path) -> Path:
    real = Path(db).resolve()
    return real.with_name(real.name + UPDATE_SUFFIX)


def write_update(db: Path, upto: dict[str, date]) -> None:
    path = update_path(db)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump({m: d.isoformat() for m, d in upto.items()}, f)
        os.replace(tmp, path)  # whole or not at all
    finally:
        tmp.unlink(missing_ok=True)


def read_update(db: Path) -> dict[str, date] | None:
    try:
        data = json.loads(update_path(db).read_text())
        return {str(m): date.fromisoformat(d) for m, d in data.items()}
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def latest_upto(db: Path | None, upto: dict[str, date]) -> dict[str, date]:
    """Per market, the later of ``upto`` (the last paid run's) and the last free update's."""
    update = read_update(db) if db is not None else None
    if not update or set(update) != set(upto):
        return upto
    return {m: max(upto[m], update[m]) for m in upto}
