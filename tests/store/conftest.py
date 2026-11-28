import sqlite3

import pytest

from finaethrex.store import Store, connect, migrate
from tests.store.helpers import T0


@pytest.fixture
def conn() -> sqlite3.Connection:
    """A fresh, fully migrated in-memory database."""
    conn = connect(":memory:")
    migrate(conn, T0)
    yield conn
    conn.close()


@pytest.fixture
def store(conn: sqlite3.Connection) -> Store:
    return Store(conn)
