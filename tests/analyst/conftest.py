import socket

import pytest

from finaethrex.store import Store, connect, migrate
from tests.analyst.helpers import T0, Clock


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Every analyst test runs offline: any attempt to open a connection fails."""

    def refuse(*args, **kwargs):
        raise AssertionError("analyst tests must not touch the network")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


@pytest.fixture
def store():
    conn = connect(":memory:")
    migrate(conn, T0)
    yield Store(conn)
    conn.close()


@pytest.fixture
def run(store):
    return store.start_run(T0)


@pytest.fixture
def clock():
    return Clock()
