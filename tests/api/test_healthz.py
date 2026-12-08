"""GET /healthz: what the deploy tool checks after a restart. It answers without a login
with only {"status": "ok", "version": ...}, and fails (503, no detail) when the database
cannot be opened at the migration this code expects."""

from datetime import timedelta
from pathlib import Path

from finaethrex.account import SnapshotAccountProvider
from finaethrex.api import create_app, health
from finaethrex.api.security import CSP
from finaethrex.store import connect, load_migrations, migrate
from tests.api.helpers import BASE, LIMITS, PAPER, RUN_AT, TOKEN, ZONE, make_client

ROOT = Path(__file__).resolve().parents[2]


def _client(store, clock, db_path):
    from fastapi.testclient import TestClient

    app = create_app(
        store,
        limits=LIMITS,
        mode=PAPER,
        account=SnapshotAccountProvider(store, ZONE),
        clock=clock,
        token=TOKEN,
        db_path=str(db_path),
        read_only=True,
    )
    return TestClient(app, base_url=BASE, headers={"Origin": BASE}, follow_redirects=False)


def _db_at(path: Path, count: int | None = None) -> Path:
    conn = connect(path)
    migrations = load_migrations()
    migrate(conn, RUN_AT - timedelta(days=1), migrations[:count] if count else None)
    conn.close()
    return path


def test_answers_without_a_login_with_status_and_version_only(anon):
    response = anon.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": health.version()}
    assert "set-cookie" not in response.headers
    assert response.headers["content-security-policy"] == CSP
    assert response.headers["cache-control"] == "no-store"


def test_other_pages_still_need_a_login(anon):
    assert anon.get("/").status_code == 303
    assert anon.get("/healthz/").status_code in (303, 307, 404)


def test_read_only_still_refuses_changes(store, clock):
    with make_client(store, clock, read_only=True) as client:
        assert client.get("/healthz").status_code == 200
        assert client.post("/healthz").status_code == 403
        assert client.post("/proposals/1/approve").status_code == 403


def test_a_database_file_at_the_expected_migration_is_ok(store, clock, tmp_path):
    with _client(store, clock, _db_at(tmp_path / "f.db")) as client:
        assert client.get("/healthz").json()["status"] == "ok"


def test_a_database_behind_the_code_fails(store, clock, tmp_path):
    old = _db_at(tmp_path / "old.db", count=10)
    with _client(store, clock, old) as client:
        response = client.get("/healthz")
    assert response.status_code == 503
    assert response.json() == {"status": "unavailable"}


def test_a_missing_database_fails_and_is_not_created(store, clock, tmp_path):
    missing = tmp_path / "missing.db"
    with _client(store, clock, missing) as client:
        assert client.get("/healthz").status_code == 503
    assert not missing.exists()


def test_a_file_that_is_not_a_database_fails(store, clock, tmp_path):
    junk = tmp_path / "junk.db"
    junk.write_bytes(b"not a database at all" * 100)
    with _client(store, clock, junk) as client:
        assert client.get("/healthz").status_code == 503


def test_version_is_the_archived_commit_or_the_package_version(monkeypatch):
    monkeypatch.setattr(health, "REVISION", "$Format:%H$")
    assert not health.version().startswith("$")
    monkeypatch.setattr(health, "REVISION", "7a94638" + "0" * 33)
    assert health.version() == "7a94638" + "0" * 33


def test_git_archive_writes_the_commit_into_the_revision():
    attributes = (ROOT / ".gitattributes").read_text().split("\n")
    assert "src/finaethrex/api/health.py export-subst" in attributes
    assert 'REVISION = "$Format:%H$"' in (ROOT / "src/finaethrex/api/health.py").read_text()


def test_a_migration_error_is_a_failure_not_a_crash(anon, monkeypatch):
    from finaethrex.store import MigrationError

    def broken():
        raise MigrationError("two migration files have number 0003")

    monkeypatch.setattr(health, "load_migrations", broken)
    assert anon.get("/healthz").status_code == 503


def test_a_probe_that_hangs_fails_after_the_timeout(anon, monkeypatch):
    import time

    monkeypatch.setattr(health, "TIMEOUT", 0.05)
    monkeypatch.setattr(health, "database_ok", lambda *a, **k: time.sleep(0.5) or True)
    assert anon.get("/healthz").status_code == 503


def test_a_file_database_is_probed_without_the_app_connection(tmp_path):
    import threading

    lock = threading.Lock()
    lock.acquire()  # held: a probe that waited on it would hang
    assert health.database_ok(str(_db_at(tmp_path / "f.db")), None, lock)


def test_failures_are_logged_as_a_warning_at_most_once_a_minute(store, clock, tmp_path, caplog):
    monkey_clock = iter([1000.0, 1010.0, 1070.0])
    health._last_warning = None
    health.monotonic = lambda: next(monkey_clock)
    try:
        with _client(store, clock, tmp_path / "missing.db") as client, caplog.at_level("INFO"):
            for _ in range(3):
                assert client.get("/healthz").status_code == 503
    finally:
        import time

        health.monotonic = time.monotonic
    records = [r for r in caplog.records if r.name == "finaethrex.api.health"]
    assert [r.levelname for r in records] == ["WARNING", "WARNING"]
