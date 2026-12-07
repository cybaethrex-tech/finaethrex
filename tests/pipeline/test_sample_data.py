"""The committed sample data is exactly what the generator writes, and is invented."""

import importlib.util
import json
from datetime import date

from tests.pipeline.helpers import ROOT, SAMPLE


def generator():
    spec = importlib.util.spec_from_file_location(
        "make_sample_data", ROOT / "scripts" / "make_sample_data.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_committed_sample_data_matches_the_generator():
    expected = generator().build()
    on_disk = {
        str(p.relative_to(SAMPLE)): p.read_text(encoding="utf-8")
        for p in SAMPLE.rglob("*")
        if p.is_file()
    }
    assert sorted(on_disk) == sorted(expected)
    for rel, text in expected.items():
        assert on_disk[rel] == text, f"{rel} differs: run python scripts/make_sample_data.py"


def test_generator_is_deterministic():
    g = generator()
    assert g.build() == g.build()


def test_sample_data_shape():
    manifest = json.loads((SAMPLE / "manifest.json").read_text())["symbols"]
    assert len(manifest) == 30
    stub = json.loads((SAMPLE / "stub_verdicts.json").read_text())
    assert set(manifest) - set(stub) == {"ORBX"}  # left out on purpose: fails closed
    for symbol in manifest:
        assert (SAMPLE / "bars" / f"{symbol}.csv").exists()
        assert (SAMPLE / "evidence" / f"{symbol}.json").exists()


def test_no_sample_bar_falls_on_a_weekend_or_a_listed_holiday():
    """Checked against the generator's own list and the screener config's list, which
    must agree over the data's dates (a bar on a listed holiday is bad data)."""
    import tomllib

    g = generator()
    config = tomllib.loads((ROOT / "config" / "screener.toml").read_text())
    lse = set(g.HOLIDAYS) | set(config["calendar"]["lse_holidays"])
    us = set(g.US_HOLIDAYS) | set(config["calendar"]["us_holidays"])
    markets = {
        s: e["market"]
        for s, e in json.loads((SAMPLE / "manifest.json").read_text())["symbols"].items()
    }
    for path in sorted((SAMPLE / "bars").glob("*.csv")):
        closed = us if markets[path.name.removesuffix(".csv")] == "US" else lse
        for line in path.read_text().splitlines()[1:]:
            day = date.fromisoformat(line.split(",", 1)[0])
            assert day.weekday() < 5, f"{path.name}: {day} is a weekend"
            assert day not in closed, f"{path.name}: {day} is a listed holiday"


def test_the_generator_has_its_own_holidays_for_every_year_it_covers():
    """So the sample data does not change when config/screener.toml does."""
    g = generator()
    years = {d.year for d in g.HOLIDAYS}
    assert set(range(g.START.year, g.END.year + 1)) <= years
    source = (ROOT / "scripts" / "make_sample_data.py").read_text()
    assert "screener.toml" not in source
    assert set(range(g.START.year, g.END.year + 1)) <= {d.year for d in g.US_HOLIDAYS}
    in_range = {d for d in g.HOLIDAYS if g.START <= d <= g.END}
    assert date(2024, 12, 25) in in_range and date(2024, 12, 26) in in_range
