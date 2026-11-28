import pytest

from finaethrex.risk import AccountState, RiskLimits, load_limits
from tests.risk.helpers import FIXTURES, load_account


@pytest.fixture
def limits() -> RiskLimits:
    return load_limits(FIXTURES / "limits_default.toml")


@pytest.fixture
def flat() -> AccountState:
    """Cash 100,000, no positions. Equity 100,000."""
    return load_account("account_flat.json")


@pytest.fixture
def invested() -> AccountState:
    """Cash 30,000; AAPL 250 @ 200, MSFT 50 @ 400. Equity 100,000."""
    return load_account("account_invested.json")


@pytest.fixture
def exhausted() -> AccountState:
    return load_account("account_exhausted.json")
