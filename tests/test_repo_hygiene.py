"""Nothing private is ever committed: no SQLite database or side file, no key or secret
file, and no real market data. The rule is `forbidden_reason`; the last test runs it on
every path `git ls-files` lists, and sniffs each tracked file's first 16 bytes for the
SQLite header, so a database under an innocent name is caught too.

sample_data/ (the pipeline fixture) and tests/fixtures/ may be committed, but only as
non-database files: the header sniff applies to them like everything else."""

import re
import shutil
import subprocess
from pathlib import Path, PurePosixPath

import pytest

SQLITE_HEADER = b"SQLite format 3\x00"

# File names (lower-cased) that are SQLite databases, their side files or their backups.
DATABASE_NAME = re.compile(
    r"\.(db|sqlite|sqlite3)(-wal|-shm|-journal)?$"  # finaethrex.db, x.sqlite3, x.db-wal
    r"|\.sqlite3?-.+$"  # x.sqlite3-anything
    r"|\.db\.bak$|\.pre-.+\.bak$"  # backups: finaethrex.db.bak, x.pre-migrate.bak
)
# Key and secret files. .env.example is the one committed template (values left empty).
SECRET_NAME = re.compile(r"\.(pem|key|p12|pfx)$|^\.env(\..+)?$|^id_rsa|^id_ed25519|^id_ecdsa")
ALLOWED_SECRET_NAMES = {".env.example"}
# Directories that only ever hold real or private data.
FORBIDDEN_DIRS = ("market_data", "backups")


def forbidden_reason(path: str, head: bytes = b"") -> str | None:
    """Why the tracked `path` (whose first bytes are `head`) must not be committed, or None."""
    parts = PurePosixPath(path).parts
    name = parts[-1].lower()
    for directory in FORBIDDEN_DIRS:
        if directory in parts[:-1]:
            return f"under {directory}/"
    if DATABASE_NAME.search(name):
        return "SQLite database, side file or backup (by name)"
    if head.startswith(SQLITE_HEADER):
        return "SQLite database (by its file header)"
    if SECRET_NAME.search(name) and name not in ALLOWED_SECRET_NAMES:
        return "key or secret file"
    return None


@pytest.mark.parametrize(
    "path, head",
    [
        ("finaethrex.db", b""),
        ("finaethrex.db-wal", b""),
        ("finaethrex-real.db-shm", b""),
        ("data/x.db-journal", b""),
        ("x.sqlite", b""),
        ("x.sqlite3", b""),
        ("x.sqlite-wal", b""),
        ("x.sqlite3-shm", b""),
        ("x.SQLITE3-journal", b""),
        ("finaethrex.db.bak", b""),
        ("finaethrex-real.pre-migrate.bak", b""),
        ("backups/finaethrex-2026-12-08.gz", b""),
        (".env", b""),
        (".env.local", b""),
        ("config/.env.production", b""),
        ("certs/server.pem", b""),
        ("ibkr.key", b""),
        ("client.p12", b""),
        ("id_rsa", b""),
        ("id_rsa.pub", b""),
        ("market_data/prices/AZN.csv", b""),
        ("market_data/manifest.json", b""),
        ("docs/notes.txt", SQLITE_HEADER + b"\x10\x00"),
        ("sample_data/bars/AZN.csv", SQLITE_HEADER),
        ("tests/fixtures/store/store.json", SQLITE_HEADER),
    ],
)
def test_private_files_are_flagged(path, head):
    assert forbidden_reason(path, head) is not None


@pytest.mark.parametrize(
    "path, head",
    [
        ("sample_data/bars/AZN.L.csv", b"date,open,high,low,close"),
        ("sample_data/manifest.json", b"{"),
        ("tests/fixtures/store/positions.json", b"{"),
        ("tests/fixtures/importer/history.csv", b"Date,Open"),
        (".env.example", b"# Copy to .env"),
        ("src/finaethrex/store/db.py", b'"""SQLite store'),
        ("src/finaethrex/data/market_data.py", b""),
        ("docs/keys-and-secrets.md", b"# Keys"),
        ("README.md", b"SQLite format 2"),
    ],
)
def test_ordinary_files_are_allowed(path, head):
    assert forbidden_reason(path, head) is None


def test_the_env_template_holds_no_values():
    """.env.example is allowed only because every setting in it is empty or a safe flag."""
    root = Path(__file__).resolve().parents[1]
    template = root / ".env.example"
    if not template.exists():
        pytest.skip(".env.example is not here (not a source checkout)")
    for line in template.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        _, _, value = line.partition("=")
        assert value.strip().lower() in ("", "true", "false"), line


def tracked_paths(root: Path) -> list[str]:
    if shutil.which("git") is None:
        pytest.skip("git is not installed, so the tracked files cannot be listed")
    found = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
    )
    if found.returncode != 0 or Path(found.stdout.strip()).resolve() != root:
        pytest.skip("not running from a git checkout of the project (e.g. an installed wheel)")
    listed = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z"], capture_output=True, check=True
    )
    return [p for p in listed.stdout.decode().split("\0") if p]


def test_no_database_key_or_market_data_file_is_tracked():
    root = Path(__file__).resolve().parents[1]
    problems = []
    for path in tracked_paths(root):
        file = root / path
        head = b""
        if file.is_file() and not file.is_symlink():
            with file.open("rb") as handle:
                head = handle.read(len(SQLITE_HEADER))
        reason = forbidden_reason(path, head)
        if reason:
            problems.append(f"{path}: {reason}")
    assert problems == [], "tracked files that must not be committed:\n" + "\n".join(problems)
