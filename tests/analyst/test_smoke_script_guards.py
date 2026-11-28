"""scripts/analyst_smoke.py: its guards and its pack, checked without ever calling the API.

The script itself is never run here: these tests only call main() on the paths that
must refuse, with the Anthropic client replaced by one that fails if it is built, and
the network blocked (see conftest).
"""

import importlib.util
import tomllib
from pathlib import Path

import pytest

from finaethrex.analyst import anthropic_client as anthropic_client_module
from finaethrex.analyst import check_pack

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "analyst_smoke.py"


def load_script():
    spec = importlib.util.spec_from_file_location("analyst_smoke", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # defines functions only: nothing runs on import
    return module


@pytest.fixture
def no_client(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("the smoke script built a live client")

    monkeypatch.setattr(anthropic_client_module, "AnthropicClient", refuse)


def test_it_refuses_without_live(monkeypatch, capsys, no_client):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-a-real-key")
    assert load_script().main([]) == 2
    assert "pass --live" in capsys.readouterr().err


@pytest.mark.parametrize("value", [None, "", "   "])
def test_it_refuses_without_an_api_key(monkeypatch, capsys, no_client, value):
    if value is None:
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    else:
        monkeypatch.setenv("ANTHROPIC_API_KEY", value)
    assert load_script().main(["--live"]) == 2
    assert "ANTHROPIC_API_KEY is not set" in capsys.readouterr().err


def test_its_pack_is_valid():
    assert check_pack(load_script().build_pack()).symbol == "ZZQX"


def test_pytest_and_ci_never_collect_it():
    config = tomllib.loads((REPO / "pyproject.toml").read_text())
    assert config["tool"]["pytest"]["ini_options"]["testpaths"] == ["tests"]
    assert not SCRIPT.name.startswith("test_")
    assert SCRIPT.parent.name == "scripts"
