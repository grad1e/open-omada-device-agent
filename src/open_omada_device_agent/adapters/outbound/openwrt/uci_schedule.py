"""WLAN schedule UCI: turn SSIDs off outside their schedule."""
from __future__ import annotations

from collections.abc import Mapping

from ....contexts.wireless.schedule import (
    MINUTES_PER_DAY,
    SCHEDULE_DELETE,
    SCHEDULE_OPERATIONS,
    SCHEDULE_SELECT_DAYS,
    SCHEDULE_TYPES,
    ScheduleChange,
)
from .uci_mac_filter import MAC_FILTER_BANDS
from .ssid_condition import COND_OFF_OPTION
from .uci_syntax import _set


# wifi-iface option marking an SSID the WLAN schedule turned off, so the agent
# only ever turns back on what it turned off itself.
SCHEDULE_OFF_OPTION = "openomada_schedule_off"


def _schedule_lines(section: str, options: Mapping[str, str], off: bool) -> tuple[str, ...]:
    marked = options.get(SCHEDULE_OFF_OPTION) == "1"
    if off and not marked:
        return (
            _set("wireless", section, "disabled", "1"),
            _set("wireless", section, SCHEDULE_OFF_OPTION, "1"),
        )
    if not off and marked:
        if options.get(COND_OFF_OPTION) == "1":
            # Conditional SSID Broadcast still holds it off.
            return (f"delete wireless.{section}.{SCHEDULE_OFF_OPTION}",)
        return (f"delete wireless.{section}.disabled", f"delete wireless.{section}.{SCHEDULE_OFF_OPTION}")
    return ()


def _schedule_errors(change: ScheduleChange) -> list[str]:
    errors = []
    for rule in change.list_rules:
        if rule.operation not in SCHEDULE_OPERATIONS:
            errors.append(f"unsupported schedulerList operation {rule.operation}")
        period = rule.period
        if period is None or rule.operation == SCHEDULE_DELETE:
            continue
        if period.type not in SCHEDULE_TYPES and period.type != SCHEDULE_SELECT_DAYS:
            errors.append(f"unsupported schedulerList type {period.type!r}")
        elif period.type == SCHEDULE_SELECT_DAYS and not 1 <= period.day <= 7:
            errors.append(f"unsupported schedulerList day {period.day}")
        if not (0 <= period.start < MINUTES_PER_DAY and 0 <= period.end <= MINUTES_PER_DAY):
            errors.append("schedulerList has a time outside 00:00-24:00")
    for rule in change.assoc_rules:
        if rule.profile_id is None:
            continue
        if rule.band not in MAC_FILTER_BANDS.values():
            errors.append(f"unsupported schedulerAssoc band {rule.band}")
        if rule.action not in (0, 1):
            errors.append(f"unsupported schedulerAssoc action {rule.action}")
    return errors
