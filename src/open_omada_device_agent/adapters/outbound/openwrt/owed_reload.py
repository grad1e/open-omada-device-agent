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

log = logging.getLogger("open_omada.owed_reload")

NOTE_DIR = Path("/tmp/open-omada-reload")


class OwedReloadNote:
    def __init__(self, path: Path | None) -> None:
        self._path = path

    def load(self) -> dict[str, Any]:
        if self._path is None:
            return {}
        try:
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
                self._path.unlink(missing_ok=True)
                return
            self._path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            temporary = self._path.with_name(self._path.name + ".new")
            temporary.write_text(json.dumps(note))
            os.replace(temporary, self._path)
        except OSError as exc:
            log.warning("Could not note a reload that is due in %s: %s", self._path, exc)
