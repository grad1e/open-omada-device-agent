"""How often to send INFORM, from the controller's ``informInterval``.

SYSTEM_NEGOTIATION carries ``informInterval`` as a map of steps per INFORM
key, for example ``{"base": 3, "wSettings_2G": 15, "chanRec": 6, ...}``
(Observed: lab, 6.3.0.112). An EAP225 given that map sends an INFORM about
every 30 s, ``chanRec`` about every 60 s, ``wSettings_*`` about every 150 s
and ``bSteerRec`` (30) about every 300 s. So one step is 10 s (Inferred from
those timings).

Only ``base`` is used for now: the agent sends every key in every INFORM.
"""
from __future__ import annotations

import logging
from typing import Any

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
