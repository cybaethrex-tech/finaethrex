"""The committed sample data is exactly what the generator writes, and is invented."""

import importlib.util
import json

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
