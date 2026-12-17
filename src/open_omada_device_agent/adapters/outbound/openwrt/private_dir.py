"""A directory in /tmp that only the agent can use.

Every local user can create names in /tmp. A directory or link that another
user put at the agent's path would decide where the agent, which runs as
root, reads and writes.
"""
from __future__ import annotations

import os
import shutil
import stat
from pathlib import Path


def read_private(path: Path) -> str | None:
    """The text of a file in a private directory; None when there is none.

    The directory is checked before the file is read.
    """
    if not os.path.lexists(path.parent):
        return None
    try:
        private_dir(path.parent)
        return path.read_text()
    except (OSError, ValueError):
        return None


def private_dir(path: Path) -> Path:
    """Make ``path`` a directory of ours with mode 0700, and return it.

    A link, a file, or a directory that others own or can write to is removed
    first. Raises OSError when that does not work.
    """
    try:
        found = path.lstat()
    except FileNotFoundError:
        path.parent.mkdir(parents=True, exist_ok=True)
    else:
        if stat.S_ISDIR(found.st_mode) and found.st_uid == os.geteuid() and not found.st_mode & 0o022:
            if found.st_mode & 0o077:
                path.chmod(0o700)
            return path
        if stat.S_ISDIR(found.st_mode):
            shutil.rmtree(path)
        else:
            path.unlink()
    path.mkdir(mode=0o700)  # fails when someone was faster
    return path
