"""The local Trial page (docs/trial.md, section 3): the £1,000 paper trial, read only.

Local dashboard only: the page shows prices and amounts, which the server never does (its
percentages-only page is T5). The trial database is opened read-only for each request,
since a run on the timer may be writing to it, and the page must never change it.
"""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass, replace
from pathlib import Path

from finaethrex.data import FileDataProvider
from finaethrex.pipeline import Configs
from finaethrex.store import StoreError
from finaethrex.trial.account import trial_setup
from finaethrex.trial.book import Setup, SimulationError
from finaethrex.trial.config import TrialConfig, load_trial_config
from finaethrex.trial.corrections import FILE, Correction, load_corrections
from finaethrex.trial.db import TrialRefused, open_trial_db_read_only, read_closed
from finaethrex.trial.view import TrialView, trial_view

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class TrialSection:
    db: Path
    data: Path
    setup: Setup
    config: TrialConfig
    closed: tuple[Path, ...] = ()  # earlier trials' databases, each marked closed
    corrections: tuple[Correction, ...] = ()  # marks shown beside orders, nothing else


@dataclass(frozen=True)
class ClosedTrial:
    db: Path
    record: dict | None  # the closed file: reason, starting cash, time
    view: TrialView | None
    problem: str | None


def trial_section(
    config_dir: Path,
    db: Path | None,
    data: Path | None,
    closed: tuple[Path, ...] = (),
) -> TrialSection | None:
    """None (no page, no nav link) unless a trial database is given. Raises ValueError
    (a config error) on a bad config, so the dashboard does not start half set up."""
    if db is None:
        if closed:
            raise ValueError("--closed-trial-db needs --trial-db, the trial now running")
        return None
    if data is None:
        raise ValueError("--trial-db needs --trial-data, the trial's own prices folder")
    if Path(db).resolve() in {Path(c).resolve() for c in closed}:
        raise ValueError(f"{db} is given both as the current trial and as a closed one")
    try:
        if read_closed(Path(db)) is not None:
            raise ValueError(
                f"{db} is a closed trial: give it with --closed-trial-db, and the current "
                "trial's database with --trial-db"
            )
    except TrialRefused as exc:
        raise ValueError(str(exc)) from None
    config = load_trial_config(config_dir / "trial.toml")
    setup = trial_setup(Configs.load(config_dir), config, config_dir / "ledger.toml")
    return TrialSection(
        db=Path(db),
        data=Path(data),
        setup=setup,
        config=config,
        closed=tuple(Path(c) for c in closed),
        corrections=load_corrections(config_dir / FILE),
    )


def closed_trials(section: TrialSection) -> tuple[ClosedTrial, ...]:
    """Each earlier trial, worked out with its own starting cash from its closed file."""
    out = []
    for db in section.closed:
        try:
            record = read_closed(db)
        except TrialRefused as exc:
            out.append(ClosedTrial(db, None, None, str(exc)))
            continue
        if record is None:
            out.append(ClosedTrial(db, None, None, "This database is not marked closed."))
            continue
        setup = replace(section.setup, starting_cash=record["starting_cash"])
        view, problem = page(replace(section, db=db, setup=setup, closed=()), closed_ok=True)
        out.append(ClosedTrial(db, record, view, problem))
    return tuple(out)


def page(section: TrialSection, *, closed_ok: bool = False) -> tuple[TrialView | None, str | None]:
    """The view, or why it cannot be shown (the page says so instead of guessing).
    The current trial must not be closed (``closed_ok`` is for the closed list)."""
    if not closed_ok:
        try:
            if read_closed(section.db) is not None:
                return None, "This trial has been closed: start the dashboard with the current one."
        except TrialRefused as exc:
            return None, str(exc)
    try:
        store, marker = open_trial_db_read_only(section.db)
    except (TrialRefused, OSError, sqlite3.Error) as exc:
        return None, f"The trial database cannot be read: {exc}"
    try:
        # One read transaction for the whole page: a run the timer is writing is seen
        # whole or not at all, never half.
        store.conn.execute("BEGIN")
        view = trial_view(
            store,
            marker,
            FileDataProvider(section.data),
            section.setup,
            section.config,
            section.db,
            corrections=section.corrections,
            index_data=None if closed_ok else section.data,
        )
    except (
        TrialRefused,
        SimulationError,
        StoreError,
        OSError,
        sqlite3.Error,
        ValueError,
        KeyError,
        ArithmeticError,
    ) as exc:
        logger.warning("trial page: %s", exc)
        return None, f"The simulated account cannot be worked out: {exc}"
    finally:
        store.conn.close()  # a read-only transaction: closing ends it
    return view, None
