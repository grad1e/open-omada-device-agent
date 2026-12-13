"""Broadcast and multicast counts on the uplink for INFORM ``lanMCastStat``.

An EAP225 sends running packet totals per kind of broadcast or multicast
frame (Observed: lab controller log, 2026-12-09). The controller reads every
key (Observed: controller 6.3.0.112 code). Linux keeps no count per kind, so
the agent loads an nftables table with one named counter per kind on the
ingress hook of the uplink port. The rules only count and accept: they never
drop a frame. The table is the agent's own, so a firewall reload leaves it
alone (Observed: OpenWrt 25.12).
"""
from __future__ import annotations

import json
import logging
import re
from typing import Callable

from .command_runner import CommandRunner, SubprocessRunner
from .nftables import replace_table_script

log = logging.getLogger("open_omada.openwrt.lan_multicast")

NFT_LAN_MULTICAST_TABLE = "openomada_lan_mcast"
_SAFE_PORT = re.compile(r"^[A-Za-z0-9_.@-]{1,15}$")

# Counter name -> nft match. Rules run in this order and stop at the first
# match, so a frame is counted once. ``m_`` keeps names off nft keywords.
_RULES = (
    ("m_arp", "ether type arp"),
    ("m_v4_igmp", "ip protocol igmp"),
    ("m_v4_mdns", "ether type ip udp dport 5353"),
    ("m_v4_ssdp", "ether type ip udp dport 1900"),
    ("m_v4_dhcp", "ether type ip udp dport { 67, 68 }"),
    (
        "m_v6_mld",
        "icmpv6 type { mld-listener-query, mld-listener-report, mld-listener-done, mld2-listener-report }",
    ),
    ("m_v6_nsna", "icmpv6 type { nd-neighbor-solicit, nd-neighbor-advert }"),
    ("m_v6_rsra", "icmpv6 type { nd-router-solicit, nd-router-advert }"),
    ("m_v6_redirect", "icmpv6 type nd-redirect"),
    ("m_v6_mdns", "ether type ip6 udp dport 5353"),
    ("m_v6_ssdp", "ether type ip6 udp dport 1900"),
    ("m_v6_dhcp", "ether type ip6 udp dport { 546, 547 }"),
    ("m_other_bcast", "meta pkttype broadcast"),
    ("m_other_mcast", "meta pkttype multicast"),
)

# IEEE 802.1 link-local frames (STP, LLDP, LACP, pause) go to
# 01:80:c2:00:00:00 to 01:80:c2:00:00:0f. An EAP does not count them: on a
# LAN where the switch sends STP every 2 s and LLDP every 30 s, EAPs counted
# 8 to 178 ``other_mcast`` frames in 8 hours (Observed: home controller log,
# 2026-12-13). So the table lets them through uncounted.
LINK_LOCAL_SKIP = "ether daddr 01:80:c2:00:00:00-01:80:c2:00:00:0f accept"


def build_lan_multicast_table(port: str) -> str:
    counters = "\n".join(f"  counter {name} {{}}" for name, _match in _RULES)
    rules = "\n".join(f"    {match} counter name {name} accept" for name, match in _RULES)
    return (
        f"table netdev {NFT_LAN_MULTICAST_TABLE} {{\n"
        f"{counters}\n"
        "  chain ingress {\n"
        f'    type filter hook ingress device "{port}" priority -500; policy accept;\n'
        "    meta pkttype != { broadcast, multicast } accept\n"
        f"    {LINK_LOCAL_SKIP}\n"
        f"{rules}\n"
        "  }\n"
        "}\n"
    )


def lan_multicast_item(packets: dict[str, int]) -> dict[str, object]:
    def count(name: str) -> int:
        return packets.get(name, 0)

    return {
        "ARP": count("m_arp"),
        "IPV4": {
            "IGMP": count("m_v4_igmp"),
            "MDNS": count("m_v4_mdns"),
            "SSDP": count("m_v4_ssdp"),
            "DHCP": count("m_v4_dhcp"),
        },
        "IPV6": {
            "MLD": count("m_v6_mld"),
            "MDNS": count("m_v6_mdns"),
            "SSDP": count("m_v6_ssdp"),
            "NS/NA": count("m_v6_nsna"),
            "RS/RA": count("m_v6_rsra"),
            "REDIRECT": count("m_v6_redirect"),
            "DHCPv6": count("m_v6_dhcp"),
        },
        "other_bcast": count("m_other_bcast"),
        "other_mcast": count("m_other_mcast"),
    }


def parse_counter_packets(text: str) -> dict[str, int] | None:
    """Packets per counter from ``nft -j list counters table ...``."""
    try:
        items = json.loads(text)["nftables"]
    except (ValueError, KeyError, TypeError):
        return None
    packets: dict[str, int] = {}
    for item in items if isinstance(items, list) else ():
        counter = item.get("counter") if isinstance(item, dict) else None
        if isinstance(counter, dict) and isinstance(counter.get("name"), str):
            try:
                packets[counter["name"]] = int(counter.get("packets", 0))
            except (TypeError, ValueError):
                continue
    return packets


class LanMulticastStats:
    """Keeps the counter table on the uplink port and reads it each INFORM.

    The table is loaded again when the uplink changes, which starts the
    totals from 0, as an EAP's do after a reboot.
    """

    def __init__(self, uplink: Callable[[], str | None], runner: CommandRunner | None = None) -> None:
        self._uplink = uplink
        self._runner = runner or SubprocessRunner()
        self._port: str | None = None
        self._failed_port: str | None = None

    def inform_item(self) -> dict[str, object] | None:
        port = self._uplink()
        if port is None or not _SAFE_PORT.match(port) or port == self._failed_port:
            # A port whose load failed is tried again when the uplink moves
            # or the agent restarts, not on every INFORM.
            return None
        if port != self._port and not self._load(port):
            return None
        result = self._runner.run(["nft", "-j", "list", "counters", "table", "netdev", NFT_LAN_MULTICAST_TABLE])
        packets = parse_counter_packets(result.stdout) if result.returncode == 0 else None
        if packets is None:
            # The table is gone (someone flushed the ruleset): load it again.
            self._port = None
            return None
        return lan_multicast_item(packets)

    def _load(self, port: str) -> bool:
        result = self._runner.run(
            ["nft", "-f", "-"],
            input_text=replace_table_script("netdev", NFT_LAN_MULTICAST_TABLE, build_lan_multicast_table(port)),
        )
        if result.returncode != 0:
            log.warning(
                "Could not load broadcast counters on %s: %s",
                port,
                (result.stderr or result.stdout).strip(),
            )
            self._failed_port = port
            return False
        log.info("Counting broadcast and multicast frames on uplink %s", port)
        self._port = port
        self._failed_port = None
        return True
