"""How often to send INFORM, from the controller's ``informInterval``.

SYSTEM_NEGOTIATION carries ``informInterval`` as a map of steps per INFORM
key, for example ``{"base": 3, "wSettings_2G": 15, "chanRec": 6, ...}``
(Observed: lab, 6.3.0.112). An EAP225 given that map sends an INFORM about
every 30 s, ``chanRec`` about every 60 s, ``wSettings_*`` about every 150 s
and ``bSteerRec`` (30) about every 300 s. So one step is 10 s (Inferred from
those timings).

``base`` sets how often an INFORM goes out. ``InformSchedule`` uses the
other values to choose which keys go in each one.
"""
from __future__ import annotations

import logging
import time
from typing import Any, Callable

log = logging.getLogger("open_omada.adoption")

STEP_SECONDS = 10.0
# What an EAP225 sends at when the controller sends no usable value.
DEFAULT_SECONDS = 30.0
MIN_SECONDS = 0.5
# An EAP sends a small INFORM right after each SET reply (Observed: EAP225).
INFORM_AFTER_SET_SECONDS = 1.0


def inform_interval_seconds(system_body: Any, override: float | None) -> float:
    """Seconds between INFORMs: the override if set, else the controller's base."""
    if override is not None:
        return max(MIN_SECONDS, override)
    steps = _base_steps(system_body)
    if steps is None:
        log.info("No usable informInterval.base from the controller; sending INFORM every %.0f s", DEFAULT_SECONDS)
        return DEFAULT_SECONDS
    seconds = steps * STEP_SECONDS
    log.info("Sending INFORM every %.0f s (informInterval.base=%s)", seconds, steps)
    return seconds


def _base_steps(system_body: Any) -> int | None:
    if not isinstance(system_body, dict):
        return None
    interval = system_body.get("informInterval")
    if not isinstance(interval, dict):
        return None
    base = interval.get("base")
    if isinstance(base, bool) or not isinstance(base, int) or base <= 0:
        return None
    return base


def send_nothing_due(_key: str) -> bool:
    """For the small INFORM after a SET: no scheduled key goes in it."""
    return False


# An EAP225 sends these only in the first INFORM of a session (Observed).
ONCE_PER_SESSION = frozenset({"lanInfo", "lldp"})
# Sent again after this long, although the EAP225 does not. The controller
# keeps the last lanInfo and never clears it, but it lost the value after a
# session rebuild and then logged "Missing lan info for wired ap" each time
# it drew the topology (Observed: home controller, 6.3.0.112, 2026-12-13,
# every Jio; Inferred cause). A resend fills it again.
RESEND_SECONDS = {"lanInfo": 600.0}
# Also sent in this many INFORMs in a row at the start of a session. The
# warning still came in the first minutes after the Jios re-adopted, though
# the first INFORM carried lanInfo, and stopped after the resend (Observed:
# home controller, 2026-12-13 16:22 to 16:25). Inferred: the controller
# drops the value it gets while the session is still being set up.
FIRST_SENDS = {"lanInfo": 3}
# INFORM times drift by a second or so; a key due within this is sent now.
DUE_TOLERANCE_SECONDS = STEP_SECONDS / 2


class InformSchedule:
    """Which INFORM keys are due, from the controller's ``informInterval`` map.

    ``take(key)`` says whether ``key`` goes in this INFORM and, if so,
    notes the time. A key the map does not name goes in every INFORM. Without
    a map every key goes in every INFORM, as before.
    """

    def __init__(self, system_body: Any, *, clock: Callable[[], float] = time.monotonic) -> None:
        interval = system_body.get("informInterval") if isinstance(system_body, dict) else None
        self._steps: dict[str, int] = {}
        if isinstance(interval, dict):
            for key, steps in interval.items():
                if isinstance(key, str) and isinstance(steps, int) and not isinstance(steps, bool) and steps > 0:
                    self._steps[key] = steps
        self._clock = clock
        self._last: dict[str, float] = {}
        self._sends: dict[str, int] = {}

    @property
    def active(self) -> bool:
        return bool(self._steps)

    def period(self, key: str) -> float | None:
        """Seconds between sends of ``key``, or None to send it every time.

        A family name such as ``wSettings`` uses its band keys
        (``wSettings_2G``); they all have the same value today.
        """
        steps = self._steps.get(key)
        if steps is None:
            family = [value for name, value in self._steps.items() if name.startswith(key + "_")]
            steps = max(family) if family else None
        return None if steps is None else steps * STEP_SECONDS

    def take(self, key: str) -> bool:
        if not self.active:
            return True
        now = self._clock()
        last = self._last.get(key)
        if key in ONCE_PER_SESSION:
            resend = RESEND_SECONDS.get(key)
            due = (
                last is None
                or self._sends.get(key, 0) < FIRST_SENDS.get(key, 1)
                or (resend is not None and now - last >= resend - DUE_TOLERANCE_SECONDS)
            )
        else:
            period = self.period(key)
            due = period is None or last is None or now - last >= period - DUE_TOLERANCE_SECONDS
        if due:
            self._last[key] = now
            self._sends[key] = self._sends.get(key, 0) + 1
        return due


def send_everything(_key: str) -> bool:
    return True
