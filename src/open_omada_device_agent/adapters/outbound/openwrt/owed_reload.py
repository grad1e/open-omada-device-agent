"""Remember a reload that is still due when the agent restarts.

UCI is committed first and reloaded after. When the reload fails, or the agent
stops in between, the new config is saved but not live. The next SET then finds
nothing to change. The note is in RAM: a reboot makes the saved config live.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

from .private_dir import private_dir

log = logging.getLogger("open_omada.owed_reload")

NOTE_DIR = Path("/tmp/open-omada-reload")


class OwedReloadNote:
    def __init__(self, path: Path | None) -> None:
        self._path = path

    def load(self) -> dict[str, Any]:
        if self._path is None:
            return {}
        if not self._path.parent.exists():
            return {}
        try:
            private_dir(self._path.parent)
            note = json.loads(self._path.read_text())
        except (OSError, ValueError):
            return {}
        return note if isinstance(note, dict) else {}

    def save(self, note: dict[str, Any]) -> None:
        """Write the note; one with nothing due removes the file."""
        if self._path is None:
            return
        try:
            if not any(note.values()):
                if self._path.parent.exists():
                    (private_dir(self._path.parent) / self._path.name).unlink(missing_ok=True)
                return
            private_dir(self._path.parent)
            temporary = self._path.with_name(self._path.name + ".new")
            temporary.unlink(missing_ok=True)
            with open(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as handle:
                handle.write(json.dumps(note))
            os.replace(temporary, self._path)
        except OSError as exc:
            log.warning("Could not note a reload that is due in %s: %s", self._path, exc)
