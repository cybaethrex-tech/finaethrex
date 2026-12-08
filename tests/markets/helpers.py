"""Markets for test holdings, given explicitly: never worked out from a symbol."""

from collections.abc import Iterable

from finaethrex.risk import Position


def markets_for(positions: Iterable[Position], us: Iterable[str] = ()) -> dict[str, str]:
    """Each position in London, except the symbols in ``us``."""
    us = set(us)
    return {p.symbol: "US" if p.symbol in us else "LSE" for p in positions}


THIRD = "EU"  # a test-only market with no suffix, as London has: a symbol fits both


def add_third_market(conn, monkeypatch) -> str:
    """Register a third market in the database's markets table and in markets.MARKETS,
    as a migration and its matching MARKETS entry would. With it, the same symbol can
    fit two markets, so a stored market and the data source can genuinely disagree."""
    from zoneinfo import ZoneInfo

    from finaethrex import markets

    conn.execute(
        "INSERT INTO markets (code, suffix, required_currency, name)"
        " VALUES (?, '', '', 'Test exchange')",
        (THIRD,),
    )
    monkeypatch.setitem(
        markets.MARKETS,
        THIRD,
        markets.Market(THIRD, "EUR", ZoneInfo("Europe/Berlin"), "", currency_required=False),
    )
    return THIRD
