"""The invited person's setup page (invites, part B; owner, 9 Dec 2026): the rules for
their own password, and the QR code, drawn on the server as inline SVG (no script, no
outside library or CDN, nothing for the strict CSP to allow)."""

from __future__ import annotations

from finaethrex.api.accounts import normalize_temporary
from finaethrex.api.login_account import MIN_PASSWORD, verify_password

# What a setup-only session may open; everything else sends it back to /setup.
SETUP_PATHS = ("/setup", "/logout", "/favicon.ico")


def qr_svg(uri: str) -> str:
    """The authenticator link as an inline SVG QR code: plain shapes, no style or script."""
    import segno

    return segno.make(uri, error="m").svg_inline(
        scale=4, border=4, omitsize=True, svgclass="su-qr", lineclass=None, light="#fff"
    )


def password_problem(
    user: str | None, invite_hash: str | None, password: str, again: str
) -> str | None:
    """Why the chosen password is refused, or None. Not the temporary password (in any
    case or spacing) and not the username; at least MIN_PASSWORD characters."""
    if len(password) < MIN_PASSWORD:
        return f"Choose a password of at least {MIN_PASSWORD} characters."
    if password != again:
        return "The two passwords do not match."
    lowered = password.lower()
    if user and (lowered == user or (len(user) >= 4 and user in lowered)):
        return "The password must not contain your username."
    if invite_hash is not None and verify_password(normalize_temporary(password), invite_hash):
        return "Choose your own password, not the temporary one."
    return None
