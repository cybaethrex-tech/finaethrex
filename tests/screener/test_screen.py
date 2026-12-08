"""The screen end to end: scores, ordering, determinism, look-ahead and missing data."""

import random
from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest

from finaethrex.screener import (
    COMPONENTS,
    Fundamentals,
    Instrument,
    QualityMissing,
    screen,
)
from finaethrex.store.codec import decode_json, encode_json
from tests.screener.helpers import AS_OF, by_symbol, config, future_bars, series, universe


@pytest.fixture(scope="module")
def result():
    return screen(universe(), AS_OF, config())


def scored(result):
    return {s.symbol: s for s in result.scored}


# ordering and selection ----------------------------------------------------------------


def test_ranked_best_first_with_top_n_selected(result):
    combined = [s.combined for s in result.scored]
    assert combined == sorted(combined, reverse=True)
    assert [s.rank for s in result.scored] == list(range(1, len(result.scored) + 1))
    assert [s.symbol for s in result.selected] == ["MOMO", "EDGEHIST", "CALM", "NEGEQ", "NOFUN"]
    assert all(s.selected == (s.rank <= 5) for s in result.scored)


def test_counts(result):
    assert result.universe_size == 22
    assert len(result.scored) == 14
    assert len(result.excluded) == 8
    assert [e.symbol for e in result.excluded] == sorted(e.symbol for e in result.excluded)


def test_top_n_larger_than_the_eligible_universe_selects_everyone():
    result = screen(universe(), AS_OF, config(top_n=40))
    assert len(result.selected) == len(result.scored) == 14


def test_strong_uptrend_ranks_first_and_downtrend_last(result):
    assert result.scored[0].symbol == "MOMO"
    assert result.scored[-1].symbol == "DOWN"
    s = scored(result)
    assert s["MOMO"].components["momentum"] == 1.0
    assert s["DOWN"].components["momentum"] == 0.0
    assert s["DOWN"].raw.trend_conditions_met == 0
    assert s["DOWN"].raw.momentum_return < 0


def test_volatility_lower_is_better(result):
    s = scored(result)
    assert s["CALM"].components["volatility"] == 1.0
    assert s["CHOP"].components["volatility"] == 0.0
    assert s["CHOP"].raw.realised_volatility > 10 * s["CALM"].raw.realised_volatility


# scoring -------------------------------------------------------------------------------


def test_combined_is_the_weighted_average_of_the_components(result):
    weights = config().weights.normalised()
    assert result.weights == weights
    for s in result.scored:
        expected = sum(weights[c] * s.components[c] for c in COMPONENTS)
        assert s.combined == round(expected, 6)


def test_every_score_is_a_percentile_rounded_to_the_precision(result):
    for s in result.scored:
        for c in COMPONENTS:
            value = s.components[c]
            assert 0.0 <= value <= 1.0
            assert value == round(value, 6)
        assert s.combined == round(s.combined, 6)
        assert s.raw.momentum_return == round(s.raw.momentum_return, 6)


def test_trend_conditions_rank_before_distance():
    """Two conditions met always beats one, whatever the distances."""
    up = [Decimal(10)] * 200 + [Decimal(20)] * 60  # well above both averages
    barely = [Decimal(10)] * 259 + [Decimal("10.01")]  # just above sma200, sma50 ~= sma200
    # close just below sma200 (about -7%) but sma50 far above it (about +43%)
    rolling_over = [Decimal(10)] * 150 + [Decimal(40)] * 100 + [Decimal(24)] * 10
    universe_ = [
        Instrument("UP", "GBP", series(up), (), market="LSE"),
        Instrument("BARELY", "GBP", series(barely), (), market="LSE"),
        Instrument("ROLL", "GBP", series(rolling_over), (), market="LSE"),
    ]
    s = scored(screen(universe_, AS_OF, config()))

    def mean_distance(symbol):
        raw = s[symbol].raw
        return (raw.close_vs_sma_long + raw.sma_short_vs_sma_long) / 2

    assert s["UP"].raw.trend_conditions_met == 2
    assert s["BARELY"].raw.trend_conditions_met == 2
    assert s["ROLL"].raw.trend_conditions_met == 1  # sma50 above sma200, close below
    assert mean_distance("ROLL") > mean_distance("BARELY") + 0.1
    assert s["UP"].components["trend"] == 1.0
    assert s["BARELY"].components["trend"] == 0.5
    assert s["ROLL"].components["trend"] == 0.0


def test_raw_values_carry_money_as_decimal(result):
    momo = scored(result)["MOMO"].raw
    assert isinstance(momo.last_close, Decimal)
    assert momo.last_close == by_symbol("MOMO").bars[-1].close
    assert isinstance(momo.median_traded_value, Decimal)
    assert isinstance(momo.sma_long, Decimal)
    assert momo.market_cap == Decimal("2500000000")
    assert momo.roe == Decimal("0.22")
    assert momo.fundamentals_published_on == date(2026, 3, 12)


# missing quality data ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("symbol", "reason"),
    [
        ("NOFUN", QualityMissing.NO_FUNDAMENTALS),
        ("FUTFUN", QualityMissing.NO_FUNDAMENTALS),  # only published after as_of
        ("NOROE", QualityMissing.ROE_MISSING),
        ("NEGEQ", QualityMissing.NEGATIVE_EQUITY),
    ],
)
def test_missing_quality_is_neutral_and_flagged(result, symbol, reason):
    s = scored(result)[symbol]
    assert s.quality_missing is reason
    assert s.flags == ("quality_missing",)
    assert s.components["quality"] == 0.5
    assert s.raw.roe_percentile is None and s.raw.debt_to_equity_percentile is None
    assert s.to_dict()["quality_missing_reason"] == reason.value


def test_missing_debt_to_equity():
    momo = by_symbol("MOMO")
    no_de = replace(
        momo, symbol="NODE", fundamentals=(replace(momo.fundamentals[0], debt_to_equity=None),)
    )
    s = scored(screen([*universe(), no_de], AS_OF, config()))["NODE"]
    assert s.quality_missing is QualityMissing.DEBT_TO_EQUITY_MISSING
    assert s.components["quality"] == 0.5


def test_missing_quality_is_never_counted_as_zero(result):
    """With fundamentals that are all zero, quality would rank; missing does not."""
    nofun = scored(result)["NOFUN"]
    assert nofun.raw.roe is None
    assert nofun.components["quality"] == 0.5 != scored(result)["DOWN"].components["quality"]


def test_missing_quality_does_not_reweight_the_other_components(result):
    """Neutral 0.5, not re-normalised weights: momentum alone cannot carry it."""
    nofun = scored(result)["NOFUN"]
    w = config().weights.normalised()
    others = sum(w[c] * nofun.components[c] for c in COMPONENTS if c != "quality")
    assert nofun.combined == round(others + w["quality"] * 0.5, 6)


def test_instruments_with_quality_are_ranked_only_among_themselves(result):
    with_quality = [s for s in result.scored if s.quality_missing is None]
    values = sorted(s.components["quality"] for s in with_quality)
    assert values[0] == 0.0 and values[-1] > 0.9  # spans the full range on its own
    assert scored(result)["DOWN"].components["quality"] == 0.0  # worst ROE and D/E


def test_latest_fundamentals_published_by_as_of_are_used(result):
    restate = scored(result)["RESTATE"].raw
    assert restate.roe == Decimal("0.09")  # not the 0.35 published in March 2027
    assert restate.fundamentals_published_on == date(2026, 3, 12)


def test_fundamentals_become_known_on_their_published_date():
    futfun = by_symbol("FUTFUN")
    published = futfun.fundamentals[0].published_on  # 2026-12-15
    extended = replace(futfun, bars=futfun.bars + future_bars(AS_OF, 20, "12.00"))
    before = screen([extended], published.replace(day=14), config())
    on_the_day = screen([extended], published, config())
    assert before.scored[0].quality_missing is QualityMissing.NO_FUNDAMENTALS
    assert on_the_day.scored[0].raw.roe == Decimal("0.40")


# determinism, ties and look-ahead ------------------------------------------------------


def test_same_input_same_output(result):
    again = screen(universe(), AS_OF, config())
    assert again == result
    assert encode_json(again.to_dict(), "r") == encode_json(result.to_dict(), "r")


def test_input_order_does_not_matter(result):
    rng = random.Random(7)
    for _ in range(5):
        shuffled = list(universe())
        rng.shuffle(shuffled)
        assert screen(shuffled, AS_OF, config()) == result


def test_ties_are_broken_by_symbol(result):
    s = scored(result)
    assert s["TIEA"].combined == s["TIEB"].combined
    assert s["TIEA"].components == s["TIEB"].components
    assert s["TIEB"].rank == s["TIEA"].rank + 1


def test_tie_break_does_not_follow_input_order():
    tiea = by_symbol("TIEA")
    # Ten of them, so the market is not thin (min_eligible_per_market).
    names = ["ZED", "ALF", "MID", "QA", "QB", "QC", "QD", "QE", "QF", "QG"]
    twins = [replace(tiea, symbol=name) for name in names]
    for order in (twins, twins[::-1]):
        result = screen(order, AS_OF, config(top_n=2, min_per_market=1))
        assert [s.symbol for s in result.scored] == sorted(names)
        assert [s.symbol for s in result.selected] == ["ALF", "MID"]
        assert len({s.combined for s in result.scored}) == 1


def test_appending_future_bars_changes_nothing(result):
    """No look-ahead: wild bars and new fundamentals after as_of are ignored."""
    future = []
    for inst in universe():
        after = max([AS_OF, *(b.date for b in inst.bars)])
        extra = future_bars(after, 30) if inst.bars else ()
        restated = Fundamentals(date(2026, 12, 1), Decimal("9.99"), Decimal(0), Decimal(1))
        future.append(
            replace(inst, bars=inst.bars + extra, fundamentals=(*inst.fundamentals, restated))
        )
    assert all(len(f.bars) > len(i.bars) for f, i in zip(future, universe(), strict=True))
    assert screen(future, AS_OF, config()) == result


def test_as_of_cuts_history():
    """Screening at an earlier date equals screening data that stops there."""
    as_of = date(2026, 9, 30)
    cut = [replace(i, bars=tuple(b for b in i.bars if b.date <= as_of)) for i in universe()]
    assert screen(universe(), as_of, config()) == screen(cut, as_of, config())
    assert screen(universe(), as_of, config()).as_of == as_of


def test_as_of_on_a_weekend_uses_fridays_bars(result):
    saturday = screen(universe(), date(2026, 11, 28), config())
    assert [s.to_dict() for s in saturday.scored] == [s.to_dict() for s in result.scored]


# output --------------------------------------------------------------------------------


def test_to_dict_is_json_safe_and_complete(result):
    data = decode_json(encode_json(result.to_dict(), "result"))
    assert data["as_of"] == "2026-11-27"
    assert data["config_hash"] == config().config_hash()
    assert data["eligible_count"] == 14 and data["excluded_count"] == 8
    assert {e["symbol"]: e["code"] for e in data["excluded"]}["THIN"] == "illiquid"
    momo = data["scored"][0]
    assert momo["symbol"] == "MOMO" and momo["selected"] is True
    assert set(momo["components"]) == set(COMPONENTS)
    assert momo["raw"]["last_close"] == by_symbol("MOMO").bars[-1].close  # Decimal round-trip
    assert momo["raw"]["fundamentals_published_on"] == "2026-03-12"


def test_negative_zero_is_normalised():
    flat = [Decimal(10)] * 260
    result = screen([Instrument("FLAT", "GBP", series(flat), (), market="LSE")], AS_OF, config())
    raw = result.scored[0].raw
    assert raw.momentum_return == 0.0
    assert str(raw.close_vs_sma_long) == "0.0"


# quality with too few instruments to rank ---------------------------------------------


def test_a_single_instrument_with_fundamentals_gets_the_neutral_quality():
    """Ranked against nobody, it would score 1.0 just for having data."""
    only_momo = [i if i.symbol == "MOMO" else replace(i, fundamentals=()) for i in universe()]
    result = screen(only_momo, AS_OF, config())
    momo = scored(result)["MOMO"]
    assert momo.quality_missing is None  # it has data; there is nothing to rank it against
    assert momo.components["quality"] == 0.5
    assert momo.raw.roe_percentile is None and momo.raw.debt_to_equity_percentile is None
    assert {s.components["quality"] for s in result.scored} == {0.5}


def test_two_instruments_with_fundamentals_are_still_ranked():
    keep = {"MOMO", "DOWN"}
    two = [i if i.symbol in keep else replace(i, fundamentals=()) for i in universe()]
    s = scored(screen(two, AS_OF, config()))
    assert sorted(s[x].components["quality"] for x in keep) == [0.0, 1.0]


# values beyond the default decimal precision -------------------------------------------


def test_a_huge_market_cap_does_not_crash_the_screen():
    momo = by_symbol("MOMO")
    huge = replace(
        momo,
        symbol="HUGE",
        fundamentals=(replace(momo.fundamentals[0], market_cap=Decimal("1E+30")),),
    )
    raw = scored(screen([*universe(), huge], AS_OF, config()))["HUGE"].raw
    assert raw.market_cap == Decimal("1E+30")
    assert raw.market_cap.as_tuple().exponent == 0  # plain notation, storable exactly
    assert decode_json(encode_json(raw.to_dict(), "raw"))["market_cap"] == Decimal("1E+30")


def test_a_huge_traded_value_does_not_crash_the_screen():
    """close * volume can pass the precision even when the close itself does not."""
    closes = [Decimal("1E+25")] * 300
    inst = Instrument("BIG", "GBP", series(closes, volume=10**7), (), market="LSE")
    raw = scored(screen([inst], AS_OF, config()))["BIG"].raw
    assert raw.median_traded_value == Decimal("1E+32")
    assert raw.median_traded_value.as_tuple().exponent == 0


def test_returns_use_the_dividend_adjusted_close_and_trend_and_levels_the_traded_one():
    """The traded close is flat at 10 (dividends paid out drop it back each time); the
    dividend-adjusted close rises steadily. Momentum and volatility follow the adjusted
    close; trend, the last close and the traded value follow the traded one."""
    from finaethrex.screener.models import Bar
    from tests.screener.helpers import trading_days_ending

    days = trading_days_ending(AS_OF, 300)
    bars = tuple(
        Bar(d, Decimal(10), Decimal(10), Decimal(10), Decimal(10),
            Decimal(8) + Decimal(2) * i / 299 + (Decimal("0.01") if i % 2 else 0), 1_000_000)
        for i, d in enumerate(days)
    )  # fmt: skip
    flat = series([Decimal(10)] * 300)
    pair = [
        Instrument("DIV", "GBP", bars, (), market="LSE"),
        Instrument("FLAT", "GBP", flat, (), market="LSE"),
    ]
    s = scored(screen(pair, AS_OF, config()))
    div, plain = s["DIV"].raw, s["FLAT"].raw
    assert div.momentum_return > 0 and plain.momentum_return == 0
    assert div.trend_conditions_met == plain.trend_conditions_met == 0
    assert div.sma_short == div.sma_long == Decimal(10)
    assert div.close_vs_sma_long == div.sma_short_vs_sma_long == 0
    assert div.realised_volatility > 0 and plain.realised_volatility == 0
    assert div.last_close == Decimal(10)
    assert div.median_traded_value == plain.median_traded_value == Decimal(10_000_000)


TREND_FIELDS = (
    "last_close",
    "sma_short",
    "sma_long",
    "close_vs_sma_long",
    "sma_short_vs_sma_long",
    "trend_conditions_met",
)


def test_a_redownload_with_one_more_dividend_leaves_every_trend_value_unchanged():
    """A new dividend rescales every earlier adjusted close; the traded closes do not
    move. Everything trend logs and shows (levels and ratios) must stay the same, so a
    past decision's inputs can be reproduced from a later download."""
    from finaethrex.screener.models import Bar
    from tests.screener.helpers import trading_days_ending

    days = trading_days_ending(AS_OF, 300)
    closes = [Decimal(10) + Decimal(i) / 50 + (Decimal("0.3") if i % 3 else 0)
              for i in range(300)]  # fmt: skip

    def bars(adjust_before: int | None) -> tuple[Bar, ...]:
        out = []
        for i, (d, c) in enumerate(zip(days, closes, strict=True)):
            adj = c * Decimal("0.97") if adjust_before is not None and i < adjust_before else c
            out.append(Bar(d, c, c, c, c, adj, 1_000_000))
        return tuple(out)

    before = scored(
        screen([Instrument("X", "GBP", bars(None), (), market="LSE")], AS_OF, config())
    )["X"]
    after = scored(screen([Instrument("X", "GBP", bars(280), (), market="LSE")], AS_OF, config()))[
        "X"
    ]
    for name in TREND_FIELDS:
        assert getattr(after.raw, name) == getattr(before.raw, name), name
    assert after.raw.realised_volatility != before.raw.realised_volatility  # returns do


def test_the_raw_values_say_when_no_debt_was_assumed():
    f = Fundamentals(date(2026, 3, 1), Decimal("0.1"), Decimal(0), None, debt_assumed_zero=True)
    insts = [
        Instrument("A", "GBP", series([Decimal(10)] * 300), (f,), market="LSE"),
        Instrument(
            "B",
            "GBP",
            series([Decimal(10)] * 300),
            (replace(f, debt_assumed_zero=False),),
            market="LSE",
        ),
    ]
    s = scored(screen(insts, AS_OF, config()))
    assert s["A"].raw.debt_assumed_zero is True and s["B"].raw.debt_assumed_zero is False
    assert s["A"].raw.to_dict()["debt_assumed_zero"] is True
    assert s["A"].quality_missing is None  # a counted zero, not missing data


@pytest.mark.parametrize(("de", "flag"), [(Decimal("0.4"), True), (None, True), (Decimal(0), 1)])
def test_a_debt_assumption_that_does_not_fit_is_bad_data(de, flag):
    f = Fundamentals(date(2026, 3, 1), Decimal("0.1"), de, None, debt_assumed_zero=flag)
    inst = Instrument("A", "GBP", series([Decimal(10)] * 300), (f,), market="LSE")
    result = screen([inst], AS_OF, config(max_bad_data_pct=Decimal(100)))
    (e,) = result.excluded
    assert e.code.value == "bad_data" and "debt_assumed_zero" in e.detail
