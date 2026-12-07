"""Setting up the account over SSH: ``python -m finaethrex.api.enrol``. It asks for the
password twice, shows the key to add to Google Authenticator, checks one code from the
app, and only then writes the three settings into the environment file, root-only."""

import os
import stat
from datetime import UTC, datetime

import pytest

from finaethrex.api.enrol import enrol
from finaethrex.api.login_account import (
    PASSWORD_ENV,
    TOTP_ENV,
    USER_ENV,
    account_from_env,
    totp,
)

NOW = datetime(2026, 12, 7, 16, 0, 5, tzinfo=UTC)
SECRET = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"
PASSWORD = "correct horse battery staple"


def code(secret=SECRET, when=NOW):
    return totp(secret, int(when.timestamp()) // 30)


def run(tmp_path, *, passwords=(PASSWORD, PASSWORD), codes=None, user="admin", existing=None):
    env_file = tmp_path / "env"
    if existing is not None:
        env_file.write_text(existing)
        env_file.chmod(0o644)
    asked = iter(passwords)
    typed = iter(codes if codes is not None else [code()])
    out: list[str] = []
    status = enrol(
        ["--user", user, "--env-file", str(env_file)],
        getpass=lambda prompt: next(asked),
        read=lambda prompt: next(typed),
        now=lambda: NOW,
        make_secret=lambda: SECRET,
        out=out.append,
    )
    return status, env_file, "\n".join(out)


def settings(env_file):
    return dict(line.split("=", 1) for line in env_file.read_text().splitlines() if "=" in line)


def test_enrol_writes_a_working_account(tmp_path):
    status, env_file, shown = run(tmp_path)
    assert status == 0
    values = settings(env_file)
    acct = account_from_env(values)
    assert acct.user == "admin"
    assert acct.check("admin", PASSWORD, code(when=NOW.replace(minute=1)), NOW.replace(minute=1))
    assert PASSWORD not in env_file.read_text()
    assert stat.S_IMODE(os.stat(env_file).st_mode) == 0o600


def test_enrol_shows_the_key_and_the_setup_uri_but_never_the_password(tmp_path):
    _, _, shown = run(tmp_path)
    assert "JBSW Y3DP EHPK 3PXP" in shown  # grouped as the app asks for it
    assert "otpauth://totp/Tradaethrex:admin?secret=" + SECRET in shown
    assert PASSWORD not in shown


def test_enrol_keeps_the_other_settings_and_replaces_an_old_account(tmp_path):
    existing = (
        "FINAETHREX_DASHBOARD_TOKEN=abc\n"
        f"{USER_ENV}=old\n{PASSWORD_ENV}=scrypt:old\n{TOTP_ENV}=OLD\n"
    )
    status, env_file, _ = run(tmp_path, existing=existing)
    assert status == 0
    values = settings(env_file)
    assert values["FINAETHREX_DASHBOARD_TOKEN"] == "abc"
    assert values[USER_ENV] == "admin" and values[TOTP_ENV] == SECRET
    assert env_file.read_text().count(USER_ENV) == 1


@pytest.mark.parametrize(
    ("passwords", "says"),
    [
        (("short", "short"), "at least 12"),
        ((PASSWORD, PASSWORD + "x"), "do not match"),
    ],
)
def test_a_bad_password_writes_nothing(tmp_path, passwords, says):
    status, env_file, shown = run(tmp_path, passwords=passwords)
    assert status == 2 and says in shown and not env_file.exists()


def test_three_wrong_codes_write_nothing(tmp_path):
    status, env_file, shown = run(tmp_path, codes=["000000", "111111", "222222"])
    assert status == 2 and "nothing was written" in shown and not env_file.exists()


def test_a_wrong_code_then_the_right_one_is_accepted(tmp_path):
    status, env_file, _ = run(tmp_path, codes=["000000", code()])
    assert status == 0 and env_file.exists()


def test_a_bad_username_is_refused(tmp_path):
    status, env_file, shown = run(tmp_path, user="Admin User")
    assert status == 2 and not env_file.exists()
