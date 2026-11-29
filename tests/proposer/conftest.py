from datetime import timedelta

import pytest

from finaethrex.store import Store, connect, migrate
from tests.proposer.helpers import NOW, Scenario


@pytest.fixture
def store():
    conn = connect(":memory:")
    migrate(conn, NOW)
    yield Store(conn)
    conn.close()


@pytest.fixture
def scenario(store):
    return Scenario(store, store.start_run(NOW - timedelta(hours=3)))
