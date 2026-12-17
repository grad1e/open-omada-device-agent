"""SSID Multicast Filtering and the multicast-to-unicast channel use limit.

The SSID writer (uci_multicast.py) keeps each SSID's settings in its
wifi-iface section. This thread reads them back with the interface names
and:

- loads an nftables table that drops the chosen multicast on its way
  to the SSID's clients, except from the exception MAC group;
- turns the bridge port's multicast-to-unicast off while the channel is
  busier than the SSID's limit, and on again below it.

What the filter drops, by ``mode`` bit (protocol names from the controller
UI, Observed: lab, 6.3.0.112):

- IGMP: IGMP, and MLD for IPv6 (Inferred: the "Others" tooltip names IGMP,
  MLD, mDNS and ND as the protocols it leaves alone).
- mDNS: UDP 5353 to 224.0.0.251 or ff02::fb.
- ND: ICMPv6 router and neighbour discovery to a multicast address. The UI
  warns that clients then cannot get IPv6 addresses.
- Others: any other IPv4 or IPv6 multicast.

It matches on the IP destination, so multicast the bridge already turned
into unicast frames is still caught. Only SSIDs the agent manages are
covered, with the VLAN interfaces of clients on their own VLAN.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from ....contexts.wireless.domain import (
    MCAST_FILTER_IGMP,
    MCAST_FILTER_MDNS,
    MCAST_FILTER_ND,
    MCAST_FILTER_OTHERS,
)
from .acl import wifi_devices
from .command_runner import CommandRunner, SubprocessRunner
from .nftables import replace_table_script
from .ppsk_profiles import section_ifnames
from .telemetry import ChannelSurvey, channel_utilization, parse_in_use_survey
from .uci_multicast import MCAST_ALLOW_OPTION, MCAST_FILTER_OPTION, MCAST_LIMIT_OPTION
from .vlan_bridge import with_client_vlan_interfaces

log = logging.getLogger("open_omada.multicast")

TABLE = "openomada_mcast"
CHECK_SECONDS = 10.0
_MATCHES = {
    MCAST_FILTER_IGMP: (
        "ip protocol igmp",
        "ip6 daddr ff00::/8 icmpv6 type { mld-listener-query, mld-listener-report, mld-listener-done, mld2-listener-report }",
    ),
    MCAST_FILTER_MDNS: (
        "ip daddr 224.0.0.251 udp dport 5353",
        "ip6 daddr ff02::fb udp dport 5353",
    ),
    MCAST_FILTER_ND: (
        "ip6 daddr ff00::/8 icmpv6 type { nd-router-solicit, nd-router-advert, nd-neighbor-solicit, nd-neighbor-advert, nd-redirect }",
    ),
}
_OTHERS = ("ip daddr 224.0.0.0/4", "ip6 daddr ff00::/8")
_SAFE_IFNAME = re.compile(r"^[A-Za-z0-9_.@-]{1,15}$")


@dataclass(frozen=True)
class SsidMulticast:
    section: str
    filter_mode: int = 0
    exceptions: tuple[str, ...] = ()
    channel_limit: int | None = None


def parse_multicast_sections(uci_show: str) -> dict[str, SsidMulticast]:
    """Agent multicast options per wifi-iface, from ``uci -q show wireless``."""
    found: dict[str, dict[str, str]] = {}
    for line in uci_show.splitlines():
        key, _, value = line.partition("=")
        parts = key.split(".")
        if len(parts) != 3 or parts[0] != "wireless":
            continue
        if parts[2] in (MCAST_FILTER_OPTION, MCAST_ALLOW_OPTION, MCAST_LIMIT_OPTION):
            found.setdefault(parts[1], {})[parts[2]] = value
    result = {}
    for section, options in found.items():
        mode = _int(options.get(MCAST_FILTER_OPTION)) or 0
        limit = _int(options.get(MCAST_LIMIT_OPTION))
        macs = tuple(
            word for word in options.get(MCAST_ALLOW_OPTION, "").replace("'", " ").split() if _is_mac(word)
        )
        result[section] = SsidMulticast(section, mode, macs, limit if limit is not None and 0 <= limit < 100 else None)
    return result


def build_multicast_table(filters: Mapping[str, tuple[int, tuple[str, ...]]]) -> str | None:
    """The table for {ifname: (mode, exception MACs)}, or None.

    One egress chain per Wi-Fi interface: the netdev family needs no bridge
    netfilter module, which OpenWrt does not install by default.
    """
    filters = {name: value for name, value in sorted(filters.items()) if value[0] and _SAFE_IFNAME.fullmatch(name)}
    if not filters:
        return None
    chains = []
    for index, (name, (mode, macs)) in enumerate(filters.items()):
        rules = []
        if macs:
            rules.append(f"ether saddr {{ {', '.join(macs)} }} accept")
        for bit, matches in _MATCHES.items():
            if mode & bit:
                rules.extend(f"{match} drop" for match in matches)
            elif mode & MCAST_FILTER_OTHERS:
                # Not chosen: keep it out of "Others".
                rules.extend(f"{match} accept" for match in matches)
        if mode & MCAST_FILTER_OTHERS:
            rules.extend(f"{match} drop" for match in _OTHERS)
        chains.append(
            f"\tchain ssid_{index} {{\n"
            f'\t\ttype filter hook egress device "{name}" priority filter; policy accept;\n'
            + "".join(f"\t\t{rule}\n" for rule in rules)
            + "\t}\n"
        )
    return f"table netdev {TABLE} {{\n{''.join(chains)}}}\n"


class MulticastFilter:
    """Keeps the multicast filter table and conversion limits applied."""

    def __init__(
        self,
        *,
        runner: CommandRunner | None = None,
        sys_net: Path = Path("/sys/class/net"),
    ) -> None:
        self._runner = runner or SubprocessRunner()
        self._sys_net = sys_net
        self._loaded: str | None = ""
        self._loaded_devices: tuple[tuple[str, str], ...] | None = None
        # (table, devices) of the last failed load: retried once either changes,
        # such as after a Wi-Fi reload that removed an interface mid-load.
        self._failed: tuple[str, tuple[tuple[str, str], ...]] | None = None
        self._surveys: dict[str, ChannelSurvey] = {}
        self._lock = threading.Lock()

    def start(self, interval: float = CHECK_SECONDS, sleep: Callable[[float], None] = time.sleep) -> threading.Thread:
        def run() -> None:
            while True:
                self.sync()
                sleep(interval)

        thread = threading.Thread(target=run, name="multicast-filter", daemon=True)
        thread.start()
        return thread

    def sync(self) -> bool:
        """Apply the current settings. Never raises."""
        try:
            with self._lock:
                return self._sync_locked()
        except Exception:  # noqa: BLE001 - a background check must not stop
            log.exception("Multicast filter sync failed")
            return False

    def _sync_locked(self) -> bool:
        uci = self._runner.run(["uci", "-q", "show", "wireless"])
        status = self._runner.run(["ubus", "call", "network.wireless", "status"])
        if uci.returncode != 0 or status.returncode != 0:
            return False
        settings = parse_multicast_sections(uci.stdout)
        ifnames = section_ifnames(status.stdout)
        filters: dict[str, tuple[int, tuple[str, ...]]] = {}
        limits: dict[str, int] = {}
        for section, ssid in settings.items():
            for ifname in with_client_vlan_interfaces(ifnames.get(section, ()), self._sys_net):
                if ssid.filter_mode:
                    filters[ifname] = (ssid.filter_mode, ssid.exceptions)
                if ssid.channel_limit is not None:
                    limits[ifname] = ssid.channel_limit
        self._apply_limits(limits)
        return self._load(build_multicast_table(filters))

    def _load(self, table: str | None) -> bool:
        devices = wifi_devices(self._sys_net)
        if table == self._loaded and (table is None or devices == self._loaded_devices):
            return False
        if self._failed == ((table or ""), devices):
            return False
        if table is None:
            script = f"table netdev {TABLE} {{}}\ndelete table netdev {TABLE}\n"
        else:
            script = replace_table_script("netdev", TABLE, table)
        result = self._runner.run(["nft", "-f", "-"], input_text=script)
        if result.returncode != 0:
            error = (result.stderr or result.stdout or "nft failed").strip()
            log.warning("Multicast filter table not loaded: %s", error)
            self._failed = (table or "", devices)
            return False
        self._failed = None
        was_loaded = bool(self._loaded)
        self._loaded = table
        self._loaded_devices = devices
        if table is not None:
            log.info("Multicast filter table loaded")
        elif was_loaded:
            log.info("Multicast filter table removed")
        return True

    def _apply_limits(self, limits: Mapping[str, int]) -> None:
        for ifname in list(self._surveys):
            if ifname not in limits:
                self._surveys.pop(ifname)
        for ifname, limit in limits.items():
            result = self._runner.run(["iw", "dev", ifname, "survey", "dump"])
            survey = parse_in_use_survey(result.stdout) if result.returncode == 0 else None
            if survey is None:
                continue
            busy = channel_utilization(self._surveys.get(ifname), survey)["busyUti"]
            self._surveys[ifname] = survey
            self._set_conversion(ifname, busy < limit, busy, limit)

    def _set_conversion(self, ifname: str, on: bool, busy: int, limit: int) -> None:
        path = self._sys_net / ifname / "brport" / "multicast_to_unicast"
        try:
            current = path.read_text().strip()
            wanted = "1" if on else "0"
            if current != wanted:
                path.write_text(wanted)
                log.info(
                    "Multicast-to-unicast %s on %s (channel use %d%%, limit %d%%)",
                    "on" if on else "off", ifname, busy, limit,
                )
        except OSError as exc:
            log.debug("Cannot set multicast-to-unicast on %s: %s", ifname, exc)


def _int(value: str | None) -> int | None:
    try:
        return int((value or "").strip("'"))
    except ValueError:
        return None


def _is_mac(word: str) -> bool:
    parts = word.split(":")
    return len(parts) == 6 and all(len(part) == 2 and all(c in "0123456789abcdef" for c in part) for part in parts)
