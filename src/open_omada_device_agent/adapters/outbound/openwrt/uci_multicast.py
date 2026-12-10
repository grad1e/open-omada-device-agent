"""Multicast/Broadcast Management for one SSID (SSID item ``multiCast``).

- Multicast-to-Unicast: OpenWrt already converts multicast to unicast on
  every SSID by default (the bridge port's ``multicast_to_unicast`` is 1, as
  seen on the Jio with OpenWrt 25.12). So nothing is written while either box
  is on. With both IPv4 and IPv6 off, ``multicast_to_unicast`` 0 turns it
  off. The bridge cannot convert one family only.
- The channel use limit is kept in ``openomada_mcast_limit``; the
  MulticastFilter thread turns conversion off while the channel is busier.
- ARP-to-Unicast: ``proxy_arp`` 1. hostapd then answers ARP for its clients.
  OpenWrt also sets ``ap_isolate`` with it, so clients reach each other only
  through the bridge.
- Multicast Filtering: the ``mode`` bits go to ``openomada_mcast_filter``
  and the exception MACs to ``openomada_mcast_allow``. The MulticastFilter
  thread turns them into an nftables bridge table.
"""
from __future__ import annotations

from collections.abc import Iterable

from ....contexts.wireless.domain import MulticastSettings
from .uci_syntax import _normal_mac, _set

MCAST_FILTER_OPTION = "openomada_mcast_filter"
MCAST_LIMIT_OPTION = "openomada_mcast_limit"
MCAST_ALLOW_OPTION = "openomada_mcast_allow"


def multicast_lines(section: str, settings: MulticastSettings | None) -> tuple[str, ...]:
    """Lines for a freshly rebuilt SSID section (no deletes needed)."""
    if settings is None:
        return ()
    lines = []
    converting = settings.ipv4_to_unicast or settings.ipv6_to_unicast
    if not converting:
        lines.append(_set("wireless", section, "multicast_to_unicast", "0"))
    elif settings.channel_limit < 100:
        lines.append(_set("wireless", section, MCAST_LIMIT_OPTION, str(settings.channel_limit)))
    if settings.arp_to_unicast:
        lines.append(_set("wireless", section, "proxy_arp", "1"))
    if settings.filter_mode:
        lines.append(_set("wireless", section, MCAST_FILTER_OPTION, str(settings.filter_mode)))
    return tuple(lines)


def multicast_exception_lines(section: str, macs: Iterable[str], *, reset: bool) -> tuple[str, ...]:
    lines = [f"delete wireless.{section}.{MCAST_ALLOW_OPTION}"] if reset else []
    for mac in macs:
        lines.append(f"add_list wireless.{section}.{MCAST_ALLOW_OPTION}='{_normal_mac(mac)}'")
    return tuple(lines)
