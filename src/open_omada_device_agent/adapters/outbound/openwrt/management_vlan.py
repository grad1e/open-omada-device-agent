"""Device Config -> Management VLAN on OpenWrt (SET key ``managementVlan``).

The controller sends ``{"managementVlanEnable": "on", "managementVlanId": 30}``
and, on every full sync while it is off, ``{"managementVlanEnable": "off"}``
with no ID (Observed: lab, 6.3.0.112).

On an EAP the AP's own address moves to the VLAN and SSIDs without a VLAN
stay untagged. On OpenWrt the agent:

- moves ``network.lan`` (its address, firewall zone and IP Settings stay with
  it) to ``br-ovlan<id>``, the same bridge an SSID on that VLAN uses, with
  port ``br-lan.<id>``;
- adds interface ``openomada_untagged`` on br-lan and moves the SSIDs that
  were on ``lan`` to it, so they stay untagged on the LAN ports;
- saves the old device in ``network.lan.openomada_mvlan_device``.

"off" undoes this only when that option is there, so a full sync never
touches an AP the agent did not change. The change runs through the IP
Settings rollback (ip_settings.py): it can cut the AP off its network.
"""
from __future__ import annotations

import re
from collections.abc import Mapping

from ....contexts.networking.domain import ManagementVlan
from .uci_syntax import WirelessState, _set
from .vlan_bridge import LAN_BRIDGE, ssid_vlans_in_use, vlan_bridge_lines, vlan_bridge_name

UNTAGGED_INTERFACE = "openomada_untagged"
SAVED_DEVICE_OPTION = "openomada_mvlan_device"

_BRIDGE = re.compile(r"^br-ovlan(\d+)$")


def management_vlan_active(network_state: Mapping[str, Mapping[str, str]], interface: str = "lan") -> bool:
    return bool(network_state.get(interface, {}).get(SAVED_DEVICE_OPTION))


def untagged_network(
    network_state: Mapping[str, Mapping[str, str]],
    wireless_state: WirelessState | None = None,
    interface: str = "lan",
) -> str:
    """The network an SSID without a VLAN joins."""
    if network_state:
        return UNTAGGED_INTERFACE if management_vlan_active(network_state, interface) else interface
    # The network config could not be read: the SSIDs show where the
    # untagged ones went, so they do not land on the management VLAN.
    if any(
        options.get(".type") == "wifi-iface" and options.get("network") == UNTAGGED_INTERFACE
        for options in (wireless_state or {}).values()
    ):
        return UNTAGGED_INTERFACE
    return interface


def management_vlan_id(network_state: Mapping[str, Mapping[str, str]], interface: str = "lan") -> int | None:
    """The VLAN the agent put ``interface`` on, if any."""
    if not management_vlan_active(network_state, interface):
        return None
    match = _BRIDGE.match(network_state.get(interface, {}).get("device", ""))
    return int(match.group(1)) if match else None


def build_management_vlan_batch(
    setting: ManagementVlan,
    network_state: Mapping[str, Mapping[str, str]],
    wireless_state: WirelessState,
    *,
    interface: str = "lan",
    lan_bridge: str = LAN_BRIDGE,
) -> tuple[list[str], str]:
    """``uci batch`` lines for ``setting`` and an error (empty when none)."""
    lan = network_state.get(interface)
    if lan is None:
        return [], f"network.{interface} not found"
    saved = lan.get(SAVED_DEVICE_OPTION, "")
    device = lan.get("device", "")
    old_vlan = management_vlan_id(network_state, interface)
    section = f"network.{interface}"
    lines: list[str] = []

    if not setting.enabled:
        if not saved:
            return [], ""
        lines += [
            _set("network", interface, "device", saved),
            f"delete {section}.{SAVED_DEVICE_OPTION}",
            f"delete network.{UNTAGGED_INTERFACE}",
        ]
        lines += _move_ssids(wireless_state, UNTAGGED_INTERFACE, interface)
        lines += _unused_bridge_lines(old_vlan, network_state, wireless_state)
        return lines, ""

    vlan_id = setting.vlan_id
    if vlan_id is None:
        return [], "enabled management VLAN is missing managementVlanId"
    # VLAN bridges sit on br-lan and the SSID code knows only "lan"
    # (vlan_bridge.py, uci.py), so other names are refused.
    if interface != "lan" or lan_bridge != LAN_BRIDGE:
        return [], (
            f"management VLAN needs interface lan on {LAN_BRIDGE} "
            f"(OMADA_OPENWRT_LAN_INTERFACE/BRIDGE are {interface}/{lan_bridge})"
        )
    base = saved or device
    if base != lan_bridge:
        return [], f"management VLAN needs {section} on {lan_bridge} (it is on {base or 'no device'})"
    target = vlan_bridge_name(vlan_id)
    if device != target or not saved:
        lines += vlan_bridge_lines(vlan_id)
        lines.append(_set("network", interface, "device", target))
        if not saved:
            lines.append(_set("network", interface, SAVED_DEVICE_OPTION, base))
        if old_vlan != vlan_id:
            lines += _unused_bridge_lines(old_vlan, network_state, wireless_state)
    if UNTAGGED_INTERFACE not in network_state or not saved:
        lines += [
            f"delete network.{UNTAGGED_INTERFACE}",
            f"set network.{UNTAGGED_INTERFACE}=interface",
            _set("network", UNTAGGED_INTERFACE, "proto", "none"),
            _set("network", UNTAGGED_INTERFACE, "device", base),
        ]
    lines += _move_ssids(wireless_state, interface, UNTAGGED_INTERFACE)
    return lines, ""


def moves_lan(lines: list[str], interface: str = "lan") -> bool:
    """Whether ``lines`` move ``interface`` to another device."""
    return any(line.startswith(f"set network.{interface}.device=") for line in lines)


def _move_ssids(wireless_state: WirelessState, source: str, target: str) -> list[str]:
    return [
        _set("wireless", name, "network", target)
        for name, options in sorted(wireless_state.items())
        if options.get(".type") == "wifi-iface" and options.get("network") == source
    ]


def _unused_bridge_lines(
    vlan_id: int | None,
    network_state: Mapping[str, Mapping[str, str]],
    wireless_state: WirelessState,
) -> list[str]:
    """Remove VLAN ``vlan_id``'s bridge when no SSID uses it."""
    if vlan_id is None or vlan_id in ssid_vlans_in_use(wireless_state, set()):
        return []
    sections = (f"openomada_vlan{vlan_id}_dev", f"openomada_vlan{vlan_id}")
    return [f"delete network.{name}" for name in sections if name in network_state]
