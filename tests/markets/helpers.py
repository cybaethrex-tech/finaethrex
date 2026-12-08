"""Markets for test holdings, given explicitly: never worked out from a symbol."""

from collections.abc import Iterable

from finaethrex.risk import Position


def markets_for(positions: Iterable[Position], us: Iterable[str] = ()) -> dict[str, str]:
    """Each position in London, except the symbols in ``us``."""
    us = set(us)
    return {p.symbol: "US" if p.symbol in us else "LSE" for p in positions}
