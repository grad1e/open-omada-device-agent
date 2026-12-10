"""MAC filter UCI: per-SSID allow and deny lists."""
from __future__ import annotations

import re

from ....contexts.wireless.domain import (
    MAC_FILTER_ANY_LIST,
    MAC_FILTER_DELETE,
    MAC_FILTER_OPERATIONS,
    MAC_FILTER_TYPE_GROUP,
    MAC_FILTER_TYPE_MULTICAST,
    MacFilterChange,
    MacFilterPolicy,
    RadioBand,
)
from .uci_syntax import _normal_mac, _set


# macFilterAssoc and schedulerAssoc ``band``: 0 = 2.4 GHz, 1 = 5 GHz (Observed). Other bands are
# Unknown and refused.
MAC_FILTER_BANDS = {RadioBand.TWO_G: 0, RadioBand.FIVE_G: 1}


_MAC = re.compile(r"^[0-9a-fA-F]{2}([-:]?[0-9a-fA-F]{2}){5}$")


def _mac_filter_errors(change: MacFilterChange) -> list[str]:
    errors = []
    for rule in change.list_rules:
        if rule.operation not in MAC_FILTER_OPERATIONS:
            errors.append(f"unsupported macFilterList operation {rule.operation}")
        if rule.mac is not None and not _MAC.fullmatch(rule.mac):
            errors.append("macFilterList has an invalid MAC address")
    for rule in change.assoc_rules:
        if rule.operation not in MAC_FILTER_OPERATIONS:
            errors.append(f"unsupported macFilterAssoc operation {rule.operation}")
        if rule.operation != MAC_FILTER_DELETE:
            if rule.band not in MAC_FILTER_BANDS.values():
                errors.append(f"unsupported macFilterAssoc band {rule.band}")
            if rule.type not in (MAC_FILTER_TYPE_GROUP, MAC_FILTER_TYPE_MULTICAST):
                errors.append(f"unsupported macFilterAssoc type {rule.type}")
            if rule.action not in (0, 1):
                errors.append(f"unsupported macFilterAssoc action {rule.action}")
        elif rule.list_id != MAC_FILTER_ANY_LIST and rule.list_id < 0:
            errors.append(f"unsupported macFilterAssoc listId {rule.list_id}")
    return errors


def _mac_filter_lines(section: str, policy: MacFilterPolicy | None, *, reset: bool) -> tuple[str, ...]:
    lines = []
    if reset:
        lines.append(f"delete wireless.{section}.macfilter")
        lines.append(f"delete wireless.{section}.maclist")
    if policy is None:
        return tuple(lines)
    lines.append(_set("wireless", section, "macfilter", "allow" if policy.allow else "deny"))
    for mac in policy.macs:
        lines.append(f"add_list wireless.{section}.maclist='{_normal_mac(mac)}'")
    return tuple(lines)
