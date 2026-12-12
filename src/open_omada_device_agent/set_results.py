"""SET results the controller may not have received, for ``cfgResults``.

An EAP225 sends ``cfgResults.setResults`` in an INFORM after it reconnects.
The list holds SET replies, including one for a ``lanSetting`` change whose
reply never reached the controller (Observed: lab controller log,
2026-12-09). The agent does the same: it keeps each SET reply until the
controller answers an INFORM sent after it. TCP delivers in order, so that
answer proves the reply arrived. Replies still unconfirmed when a session
ends are sent in the next session's INFORMs until one is answered.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

# A session that never confirms anything must not grow the list for ever.
MAX_ENTRIES = 16


@dataclass
class _Entry:
    body: dict[str, Any]
    inform_seq: int | None = None
    report: bool = False


class SetResultLedger:
    def __init__(self, limit: int = MAX_ENTRIES) -> None:
        self._limit = limit
        self._entries: list[_Entry] = []

    def record(self, body: dict[str, Any], *, report: bool = False) -> None:
        """Keep a SET reply body until the controller confirms it.

        ``report`` sends it in the next INFORM too. A SET reply needs that
        only after a reconnect, but a rebuild result has no reply of its own.
        """
        self._entries.append(_Entry(dict(body), report=report))
        del self._entries[: max(0, len(self._entries) - self._limit)]

    def start_session(self) -> None:
        """A new session: report every reply the last one did not confirm."""
        for entry in self._entries:
            entry.inform_seq = None
            entry.report = True

    def needs_reply(self) -> bool:
        """True when the next INFORM must ask for INFORM_RESPONSE."""
        return any(entry.inform_seq is None for entry in self._entries)

    def take_for_inform(self, seq: int) -> list[dict[str, Any]]:
        """Tie waiting replies to INFORM ``seq``; return those to report in it."""
        for entry in self._entries:
            if entry.inform_seq is None:
                entry.inform_seq = seq
        return [dict(entry.body) for entry in self._entries if entry.report and entry.inform_seq == seq]

    def confirm(self, seq: int) -> None:
        """INFORM_RESPONSE for ``seq``: everything sent before it arrived."""
        self._entries = [
            entry for entry in self._entries if entry.inform_seq is None or entry.inform_seq > seq
        ]

    def __len__(self) -> int:
        return len(self._entries)


SET_RESULTS = SetResultLedger()
