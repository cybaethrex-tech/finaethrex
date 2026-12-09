"""Fetch crypto prices into a data directory for the dashboard's Crypto section.

    python -m finaethrex.data.crypto_importer --out market_data

Reads config/crypto.toml (its pairs and source) and writes ``<out>/crypto/<PAIR>.json``
per pair. Run it once a day: the prices are free public data, and the dashboard shows
a coin as stale once its last good fetch is older than ``stale_after_hours`` (36: a
daily run plus a missed-run margin). A pair that cannot be fetched keeps its last good
figures, and the reason is written beside them and shown on the page; if its
existing file cannot be read, the file is left untouched and both reasons are printed.
The exit code is 1 if any pair failed.

This and the source adapters are the only crypto code that goes to the network; the
dashboard and the tests read files.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path

from finaethrex.data.crypto import (
    CoinKeptError,
    CoinWriteError,
    CryptoConfigError,
    CryptoSource,
    load_crypto_config,
    refresh,
    source_note,
    source_use,
)
from finaethrex.data.crypto_coinbase import CoinbaseSource

# Every exchange adapter, by the name config/crypto.toml's ``source`` gives.
SOURCES: Mapping[str, Callable[[], CryptoSource]] = {"coinbase": CoinbaseSource}
FOLDER = "crypto"


def main(
    argv: list[str] | None = None,
    *,
    sources: Mapping[str, Callable[[], CryptoSource]] = SOURCES,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> int:
    parser = argparse.ArgumentParser(description="Fetch crypto prices for the Crypto section")
    parser.add_argument("--out", type=Path, required=True, help="the data directory")
    parser.add_argument("--config", type=Path, default=Path("config/crypto.toml"))
    args = parser.parse_args(argv)
    try:
        config = load_crypto_config(args.config, sources)
    except CryptoConfigError as exc:
        print(f"crypto prices not fetched: {exc}", file=sys.stderr)
        return 2
    try:
        source = sources[config.source]()
    except Exception as exc:
        print(
            f"crypto prices not fetched: the {config.source} source could not start: "
            f"{type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        return 1
    folder = args.out / FOLDER
    print(f"source: {source.name}: marked {source_use(source).value} ({source_note(source)})")
    failed = 0
    for pair in config.pairs:
        try:
            coin = refresh(source, folder, pair, now())
        except CoinKeptError as exc:
            failed += 1
            print(
                f"{pair}: fetch failed: {exc.fetch_reason}; its file was left as it is, "
                f"as it could not be read: {exc.read_reason}"
            )
            continue
        except CoinWriteError as exc:
            failed += 1
            if exc.fetch_reason is None:
                print(f"{pair}: fetched, but could not write its file: {exc}")
            else:
                print(
                    f"{pair}: fetch failed: {exc.fetch_reason}; and could not write its file: {exc}"
                )
            continue
        except Exception as exc:  # one pair's surprise never stops the others
            failed += 1
            print(f"{pair}: failed: {type(exc).__name__}: {exc}")
            continue
        if coin.last_error is None:
            print(f"{pair}: ok")
        else:
            failed += 1
            print(f"{pair}: fetch failed: {coin.last_error}")
    print(f"wrote {folder}; {failed} of {len(config.pairs)} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
