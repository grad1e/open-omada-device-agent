"""Whether the ECSP session with the controller is up, for other threads.

Conditional SSID Broadcast needs it: with Internet tracking, an EAP225 kept
the SSID on while it had its controller or the internet, and turned it off
only when it had neither (Observed: lab, 2026-12-13). The session counts as
up from the first INFORM_RESPONSE until the session ends, which the INFORM
watchdog forces when the controller stops answering.
"""
from __future__ import annotations


class ControllerLink:
    def __init__(self) -> None:
        self._up = False

    def answered(self) -> None:
        """The controller answered an INFORM in this session."""
        self._up = True

    def ended(self) -> None:
        """The session ended, for any reason."""
        self._up = False

    def up(self) -> bool:
        return self._up


CONTROLLER_LINK = ControllerLink()
