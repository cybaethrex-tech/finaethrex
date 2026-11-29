import pytest

from finaethrex.api import FixedClock
from tests.api.helpers import NOW, login, make_client, seeded_store


@pytest.fixture
def store():
    store = seeded_store()
    yield store
    store.conn.close()


@pytest.fixture
def clock():
    return FixedClock(NOW)


@pytest.fixture
def anon(store, clock):
    """A client that has not logged in. The token is set."""
    with make_client(store, clock) as client:
        yield client


@pytest.fixture
def client(store, clock):
    """A logged-in client."""
    with make_client(store, clock) as client:
        assert login(client).status_code == 303
        yield client


@pytest.fixture
def readonly(store, clock):
    """No token configured: read-only on loopback."""
    with make_client(store, clock, token=None) as client:
        yield client
