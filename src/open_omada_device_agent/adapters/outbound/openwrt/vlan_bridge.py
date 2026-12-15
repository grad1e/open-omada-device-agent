"""VLAN bridges on top of the LAN bridge, shared by SSID VLANs.

Wi-Fi joins only a bridge, so an SSID on VLAN ``<id>`` cannot sit on
``br-lan.<id>`` itself. The agent adds bridge ``br-ovlan<id>`` with one port,
``br-lan.<id>``, which netifd creates as an 802.1Q device on top of br-lan:
frames from the bridge leave through the LAN ports tagged with ``<id>``.
br-lan is not changed.
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from pathlib import Path

from .command_runner import CommandRunner
from .uci_syntax import WirelessState, _set

LAN_BRIDGE = "br-lan"
VLAN_BRIDGE_PREFIX = "br-ovlan"

# What hostapd calls its VLAN devices with ``vlan_naming`` 0.
HOSTAPD_VLAN_PREFIX = "vlan"

_BRIDGE_PORT = re.compile(rf"add_list network\.openomada_vlan\d+_dev\.ports='{re.escape(LAN_BRIDGE)}\.(\d+)'")
_VLAN_SECTION = re.compile(r"^openomada_vlan(\d+)(_dev)?$")


def vlan_bridge_name(vlan_id: int) -> str:
    return f"{VLAN_BRIDGE_PREFIX}{vlan_id}"


def network_vlan_id(networks: object) -> int:
    """The VLAN of an SSID from its ``network`` option, 0 without one."""
    names = networks.split() if isinstance(networks, str) else networks
    if not isinstance(names, (list, tuple)):
        return 0
    for name in names:
        match = _VLAN_SECTION.match(str(name))
        if match and not match.group(2):
            return int(match.group(1))
    return 0


def client_vlan_of(ifname: str, name: str) -> int | None:
    """The VLAN of ``name`` when it is a client VLAN interface of SSID ``ifname``.

    hostapd puts a client with its own VLAN (a PPSK key or RADIUS) on
    ``<ifname>.<vlan>`` (Observed: ``phy1-ap1.20``), which it adds with the
    VLAN's first client and removes with the last.
    """
    suffix = name.removeprefix(f"{ifname}.")
    if suffix == name or not (suffix.isascii() and suffix.isdigit()):
        return None
    return int(suffix)


def with_client_vlan_interfaces(
    ifnames: Iterable[str], sys_net: Path = Path("/sys/class/net")
) -> tuple[str, ...]:
    """These SSID interfaces, each followed by its client VLAN interfaces.

    Frames of a client on its own VLAN pass only its VLAN interface, so a
    filter on the SSID's interface alone does not see them.
    """
    found: list[str] = []
    for ifname in ifnames:
        found.append(ifname)
        found.extend(
            path.name for path in sorted(sys_net.glob(f"{ifname}.*")) if client_vlan_of(ifname, path.name) is not None
        )
    return tuple(found)


def vlan_bridge_lines(vlan_id: int) -> tuple[str, ...]:
    """``uci batch`` lines for the bridge of VLAN ``vlan_id`` and its interface."""
    interface = f"openomada_vlan{vlan_id}"
    device = f"{interface}_dev"
    bridge = vlan_bridge_name(vlan_id)
    return (
        f"delete network.{device}",
        f"set network.{device}=device",
        _set("network", device, "name", bridge),
        _set("network", device, "type", "bridge"),
        _set("network", device, "bridge_empty", "1"),
        f"add_list network.{device}.ports='{LAN_BRIDGE}.{vlan_id}'",
        f"delete network.{interface}",
        f"set network.{interface}=interface",
        _set("network", interface, "proto", "none"),
        _set("network", interface, "device", bridge),
    )


def release_vlan_bridges(
    runner: CommandRunner, batch: Iterable[str], sys_net: Path = Path("/sys/class/net")
) -> None:
    """Remove hostapd's VLAN devices that block the bridges in this batch.

    Call it before the network reload. While a client is on VLAN ``<id>``
    through RADIUS or its PPSK key, hostapd has its own device ``vlan<id>`` on
    br-lan. The kernel allows one device per VLAN, so netifd could not add
    ``br-lan.<id>`` and the bridge had no port to the LAN (Observed: OpenWrt
    25.12.6).
    """
    for line in batch:
        match = _BRIDGE_PORT.fullmatch(line)
        if match is None:
            continue
        vlan_id = int(match.group(1))
        device = f"{HOSTAPD_VLAN_PREFIX}{vlan_id}"
        # Only hostapd's: a device of that name elsewhere is the user's own.
        if (sys_net / vlan_bridge_name(vlan_id) / "brif" / device).exists():
            runner.run(["ip", "link", "del", device])


def ssid_vlans_in_use(wireless_state: WirelessState, replaced: set[str]) -> set[int]:
    """VLANs used by SSIDs other than those in ``replaced``."""
    in_use = set()
    for name, options in wireless_state.items():
        if name in replaced or options.get(".type") != "wifi-iface":
            continue
        match = _VLAN_SECTION.match(options.get("network", ""))
        if match and not match.group(2):
            in_use.add(int(match.group(1)))
    return in_use


def stale_vlan_bridge_lines(network_state: Mapping[str, Mapping[str, str]], keep: set[int]) -> list[str]:
    """Remove the agent's VLAN bridges whose VLAN is not in ``keep``."""
    lines = []
    for section in sorted(network_state):
        match = _VLAN_SECTION.match(section)
        if match and int(match.group(1)) not in keep:
            lines.append(f"delete network.{section}")
    return lines
