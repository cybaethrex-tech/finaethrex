"""Correct a holding's stored market by hand, with a reason (migration 0012).

``finaethrex-correct-market --db PATH --symbol SYMBOL --market MARKET --reason TEXT
[--who NAME]`` writes one row to ``holding_market_corrections`` and prints it. The next
weekly run applies the latest correction for the symbol before it compares with the data
source, and stamps the new snapshot with it. Nothing is ever updated or deleted: the
corrections table is append-only, like the snapshots.

Use it when a run fails at the packs step because a holding's stored market disagrees
with the data source (or does not fit its symbol): that error names this command. The
symbol must be held in the latest snapshot, and the market must fit the symbol and the
holding's currency; otherwise nothing is written and the command exits non-zero.
"""

from __future__ import annotations

import argparse
import getpass
import sqlite3
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path

from finaethrex.store.db import MigrationError, connect, migrate
from finaethrex.store.store import Store, StoreError

REFUSED = 2


def main(argv: Sequence[str] | None = None, *, clock: Callable[[], datetime] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="finaethrex-correct-market",
        description="Correct a holding's stored market, with a reason (append-only).",
    )
    parser.add_argument("--db", type=Path, required=True, help="the platform's database")
    parser.add_argument("--symbol", required=True, help="the held symbol, as stored")
    parser.add_argument("--market", required=True, help="the right market code, e.g. LSE")
    parser.add_argument("--reason", required=True, help="why the stored market is wrong")
    parser.add_argument("--who", default=None, help="who is correcting it (default: you)")
    args = parser.parse_args(argv)
    now = (clock or (lambda: datetime.now(UTC)))()
    who = args.who
    if who is None:
        try:
            who = getpass.getuser()
        except (OSError, KeyError) as exc:
            print(
                f"refused: no user name to record as who made the correction ({exc}); "
                "pass --who NAME. Nothing was written.",
                file=sys.stderr,
            )
            return REFUSED
    if not args.db.is_file():
        print(f"refused: {args.db} does not exist", file=sys.stderr)
        return REFUSED
    try:
        conn = connect(args.db)
    except (StoreError, sqlite3.Error) as exc:
        print(f"refused: could not open {args.db}: {exc}", file=sys.stderr)
        return REFUSED
    try:
        try:
            migrate(conn, now)
            store = Store(conn)
        except (MigrationError, StoreError, sqlite3.Error) as exc:
            print(
                f"refused: could not prepare {args.db}: {exc}. Nothing was written.",
                file=sys.stderr,
            )
            return REFUSED
        try:
            with store.transaction():
                c = store.add_market_correction(
                    args.symbol,
                    args.market,
                    reason=args.reason,
                    who=who,
                    corrected_at=now,
                )
        except StoreError as exc:
            print(f"refused: {exc}. Nothing was written.", file=sys.stderr)
            return REFUSED
    finally:
        conn.close()
    print(
        f"corrected {c.symbol} ({c.currency}): market {c.old_market or 'none'} -> "
        f"{c.new_market}, by {c.who} at {c.corrected_at:%Y-%m-%d %H:%M UTC}, "
        f"reason: {c.reason}. The next run stamps the holding with {c.new_market}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
