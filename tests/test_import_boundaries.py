"""The pipeline does not depend on the dashboard: importing it must not import the web
stack. Checked in a fresh interpreter, where nothing else has imported it already."""

import subprocess
import sys

WEB = ("fastapi", "jinja2", "starlette", "uvicorn", "finaethrex.api")


def imported_after(statement: str) -> set[str]:
    code = f"import sys\n{statement}\nprint('\\n'.join(m for m in {WEB!r} if m in sys.modules))"
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True, timeout=60
    )
    return {line for line in done.stdout.splitlines() if line}


def test_importing_the_pipeline_does_not_import_the_web_stack():
    assert imported_after("import finaethrex.pipeline") == set()


def test_importing_the_pipeline_command_line_does_not_import_the_web_stack():
    assert imported_after("import finaethrex.pipeline.__main__") == set()


def test_the_account_module_is_neutral():
    statement = (
        "from finaethrex.account import (AccountProvider, AccountUnavailable, "
        "SnapshotAccountProvider, day_window, week_window)"
    )
    assert imported_after(statement) == set()


def test_the_dashboard_still_imports_the_web_stack():
    """So the check above can fail: it is not vacuous."""
    assert "fastapi" in imported_after("import finaethrex.api")


def loaded_after(statement: str, prefix: str) -> set[str]:
    found = f"(m for m in sys.modules if m.startswith({prefix!r}))"
    code = f"import sys\n{statement}\nprint('\\n'.join{found})"
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True, timeout=60
    )
    return {line for line in done.stdout.splitlines() if line}


def test_the_ledger_engine_is_pure():
    """It is autopilot's future shadow mode: it may not reach the store, the risk module,
    the proposer, the broker, the screener, the data layer or the dashboard."""
    loaded = loaded_after("import finaethrex.ledger", "finaethrex")
    assert loaded and all(m == "finaethrex" or m.startswith("finaethrex.ledger") for m in loaded)
    assert imported_after("import finaethrex.ledger") == set()


def test_the_ledger_check_can_fail():
    assert "finaethrex.store" in loaded_after("import finaethrex.screener", "finaethrex")
