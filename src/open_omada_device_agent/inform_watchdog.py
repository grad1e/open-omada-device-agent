"""Notice a controller that stopped answering INFORMs.

Every INFORM sets ``needReply`` 1, as an EAP225 does (Observed: lab,
6.3.0.112). A TCP session can stay open while the controller behind it is
gone (it restarted, or a NAT dropped the flow), so after
``MISSED_INFORM_LIMIT`` unanswered INFORMs in a row the session is dropped
and the agent reconnects.
"""
from __future__ import annotations

# 6 INFORMs at the usual 30 s interval: about 3 minutes.
MISSED_INFORM_LIMIT = 6


class InformWatchdog:
    def __init__(self, limit: int = MISSED_INFORM_LIMIT) -> None:
        self._limit = limit
        self._unanswered = 0

    @property
    def unanswered(self) -> int:
        return self._unanswered

    def sent(self) -> None:
        self._unanswered += 1

    def answered(self) -> None:
        self._unanswered = 0

    def expired(self) -> bool:
        """True when ``limit`` INFORMs in a row got no answer."""
        return self._unanswered >= self._limit
