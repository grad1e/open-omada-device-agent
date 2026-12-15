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
from .local_radius import pool_vlan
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


# OpenWrt writes ``macaddr_acl 2`` (ask RADIUS) for an SSID with a RADIUS
# server, then ``macaddr_acl 0`` for a deny list, and hostapd takes the last
# one, so a deny list turned the RADIUS check off (Observed: OpenWrt 25.12.6
# ap.uc). This raw line comes after both. hostapd refuses the listed clients
# before it asks RADIUS.
_ASK_RADIUS = "macaddr_acl=2"


def _mac_filter_lines(
    section: str,
    policy: MacFilterPolicy | None,
    *,
    reset: bool,
    asks_radius: bool = False,
    vlan_pool: tuple[int, ...] = (),
) -> tuple[str, ...]:
    """MAC filter of one SSID.

    ``asks_radius``: hostapd asks RADIUS about each client's MAC. An allow
    list comes before that: hostapd lets listed clients in and refuses the
    rest without asking. So with a ``vlan_pool`` each listed client's VLAN is
    written in the list itself.
    """
    lines = []
    if reset:
        lines.append(f"delete wireless.{section}.macfilter")
        lines.append(f"delete wireless.{section}.maclist")
        if asks_radius:
            lines.append(f"del_list wireless.{section}.hostapd_bss_options='{_ASK_RADIUS}'")
    if policy is None:
        return tuple(lines)
    lines.append(_set("wireless", section, "macfilter", "allow" if policy.allow else "deny"))
    if asks_radius and not policy.allow:
        lines.append(f"add_list wireless.{section}.hostapd_bss_options='{_ASK_RADIUS}'")
    for mac in policy.macs:
        entry = _normal_mac(mac)
        if asks_radius and policy.allow and vlan_pool:
            entry += f" {pool_vlan(bytes.fromhex(entry.replace(':', '')), vlan_pool)}"
        lines.append(f"add_list wireless.{section}.maclist='{entry}'")
    return tuple(lines)
