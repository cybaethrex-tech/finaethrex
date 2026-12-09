"""The API key, read from a file only the owner can read.

Never from the command line or the environment, and never logged: error messages name
the file and the problem, not its contents.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path


class KeyFileError(RuntimeError):
    pass


def read_key(path: Path) -> str:
    path = Path(path).expanduser()
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError as exc:
        raise KeyFileError(f"cannot open the key file {path}: {exc.strerror}") from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise KeyFileError(f"the key file {path} is not a regular file")
        if info.st_uid != os.getuid():
            raise KeyFileError(f"the key file {path} is not owned by this user")
        if info.st_mode & 0o077:
            raise KeyFileError(
                f"the key file {path} can be read by others (mode "
                f"{stat.S_IMODE(info.st_mode):o}): chmod 600 it"
            )
        with os.fdopen(fd, "r", encoding="utf-8") as f:
            fd = -1
            text = f.read()
    finally:
        if fd >= 0:
            os.close(fd)
    key = text.strip()
    if not key or any(c.isspace() for c in key):
        raise KeyFileError(f"the key file {path} must hold the key alone, on one line")
    return key
