import importlib

import pytest

MODULES = ["data", "screener", "analyst", "risk", "broker", "api"]


def test_package_imports():
    import finaethrex

    assert finaethrex.__doc__


@pytest.mark.parametrize("name", MODULES)
def test_module_imports(name):
    assert importlib.import_module(f"finaethrex.{name}")
