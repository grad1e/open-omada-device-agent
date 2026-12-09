"""Controller addresses from DHCP option 138, as an EAP learns them.

A broadcast DISCOVERY does not cross a router. An EAP can also learn the
controller's address from DHCP option 138 (CAPWAP access controller, RFC
5417: a list of IPv4 addresses), which TP-Link documents for Omada. On
OpenWrt the deploy script asks the DHCP client for option 138, and a
udhcpc hook writes the value it gets to ``OPTION_138_FILE``: the raw hex
string udhcpc exports as ``opt138`` (for example ``c0000201``).
"""
from __future__ import annotations

import ipaddress
import logging
from pathlib import Path

log = logging.getLogger("open_omada.discovery")

OPTION_138_FILE = Path("/tmp/open-omada-agent/dhcp-option-138")
_last_bad: str | None = None


def parse_option_138(value: str) -> tuple[str, ...]:
    """IPv4 addresses from option 138 as udhcpc exports it (hex, 4 bytes each)."""
    text = "".join(value.split()).lower()
    if not text or len(text) % 8 or any(c not in "0123456789abcdef" for c in text):
        return ()
    addresses: list[str] = []
    for start in range(0, len(text), 8):
        address = ipaddress.IPv4Address(bytes.fromhex(text[start : start + 8]))
        if address.is_unspecified or address.is_multicast or address.is_loopback or str(address) == "255.255.255.255":
            continue
        if str(address) not in addresses:
            addresses.append(str(address))
    return tuple(addresses)


def option_138_controllers(path: Path = OPTION_138_FILE) -> tuple[str, ...]:
    """The controller addresses the last DHCP lease named, if any."""
    try:
        raw = path.read_text(encoding="ascii", errors="replace")
    except OSError:
        return ()
    addresses = parse_option_138(raw)
    global _last_bad
    if raw.strip() and not addresses:
        # Read before every DISCOVERY: warn once per value, not every 5 s.
        if raw != _last_bad:
            log.warning("Ignoring DHCP option 138 value %r: not a list of IPv4 addresses", raw.strip()[:64])
        _last_bad = raw
    else:
        _last_bad = None
    return addresses
