"""The demo script, run for real: a new process seeding a temporary database, as the
README tells people to run it. It does not start the server (--seed-only)."""

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_the_demo_script_seeds_a_new_database(tmp_path):
    db = tmp_path / "demo.db"
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    env.pop("FINAETHREX_DASHBOARD_TOKEN", None)
    done = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "dashboard_demo.py"),
            "--db",
            str(db),
            "--seed-only",
        ],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
    )
    assert done.returncode == 0, done.stderr
    assert f"seeded run #1 into {db}" in done.stdout
    conn = sqlite3.connect(db)
    try:
        assert conn.execute("SELECT count(*) FROM runs").fetchone() == (1,)
        assert conn.execute("SELECT count(*) FROM proposals").fetchone()[0] > 0
    finally:
        conn.close()


def test_the_demo_script_refuses_an_existing_file(tmp_path):
    db = tmp_path / "demo.db"
    db.write_text("")
    done = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "dashboard_demo.py"),
            "--db",
            str(db),
            "--seed-only",
        ],
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
        timeout=120,
    )
    assert done.returncode == 2 and "already exists" in done.stderr
