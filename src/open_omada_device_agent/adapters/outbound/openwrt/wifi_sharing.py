"""Prohibit Wi-Fi Sharing (SSID item ``prohibitWifiShare``).

How an EAP does it (Validated: lab EAP225-Outdoor v3, controller 6.3.0.112,
2026-12-15): it sets the TTL of every IPv4 packet it sends to the SSID's
clients to 1. A client still gets its own packets. A client that shares
the Wi-Fi as a hotspot must lower the TTL to pass a packet on, so the
packet dies there. IPv6 hop limits are left alone, as the EAP does.

The SSID writer marks the wifi-iface section with ``openomada_no_share``.
This thread reads the marks back with the interface names and loads an
nftables table with one egress chain per marked Wi-Fi interface. It follows
Wi-Fi reloads, which recreate the interfaces.

Fraglist GRO (``rx-gro-list``, on by default for the Jio's Ethernet ports)
merges a burst of forwarded packets into one list. The egress rule then
changes only the first packet's header, and the rest leave with their own
TTL. On the lab Jio 30 of 273 packets to a client kept their TTL, all QUIC
bursts, with ``rx-gro-list`` on (Observed, 2026-12-15). Fraglist GRO as the
cause is Inferred: a synthetic UDP burst did not reproduce it. So while the table is loaded, the thread
turns ``rx-gro-list`` off on the wired ports of the bridges those SSIDs are
in, and on their lower devices (the DSA conduit), with ``ethtool``. It
turns it back on when the table is removed, also after an agent restart
(the list is kept in /tmp).
"""
from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable, Iterable
from pathlib import Path

from .acl import wifi_devices
from .command_runner import CommandRunner, SubprocessRunner
from .nftables import replace_table_script
from .ppsk_profiles import section_ifnames
from .vlan_bridge import with_client_vlan_interfaces

log = logging.getLogger("open_omada.wifi_sharing")

NO_SHARE_OPTION = "openomada_no_share"
TABLE = "openomada_noshare"
CHECK_SECONDS = 10.0
GRO_STATE_FILE = Path("/tmp/openomada_noshare_gro")
_SAFE_IFNAME = re.compile(r"^[A-Za-z0-9_.@-]{1,15}$")


def no_share_sections(uci_show: str) -> set[str]:
    """wifi-iface sections marked for Prohibit Wi-Fi Sharing, from ``uci -q show wireless``."""
    sections = set()
    for line in uci_show.splitlines():
        key, _, value = line.partition("=")
        parts = key.split(".")
        if len(parts) == 3 and parts[0] == "wireless" and parts[2] == NO_SHARE_OPTION and value.strip("'") == "1":
            sections.add(parts[1])
    return sections


def wired_ports(sys_net: Path, ifnames: Iterable[str]) -> tuple[str, ...]:
    """Wired ports of the bridges these Wi-Fi interfaces are in, with their lower devices."""
    by_index: dict[str, str] = {}
    try:
        entries = list(sys_net.iterdir())
    except OSError:
        return ()
    for entry in entries:
        index = _read(entry / "ifindex")
        if index:
            by_index[index] = entry.name
    found: set[str] = set()
    for ifname in ifnames:
        try:
            bridge = (sys_net / ifname / "master").resolve().name
            ports = [port.name for port in (sys_net / bridge / "brif").iterdir()]
        except OSError:
            continue
        while ports:
            name: str | None = ports.pop()
            while name and name not in found and not (sys_net / name / "phy80211").exists():
                found.add(name)
                # A VLAN bridge's port is br-lan.<id>, on top of br-lan: go on
                # to the ports of br-lan.
                try:
                    ports.extend(port.name for port in (sys_net / name / "brif").iterdir())
                except OSError:
                    pass
                lower = _read(sys_net / name / "iflink")
                name = by_index.get(lower) if lower and lower != _read(sys_net / name / "ifindex") else None
    return tuple(sorted(name for name in found if _SAFE_IFNAME.fullmatch(name)))


def gro_list_on(ethtool_k: str) -> bool:
    """True when ``ethtool -k`` shows ``rx-gro-list: on`` and it can be changed."""
    for line in ethtool_k.splitlines():
        key, _, value = line.strip().partition(":")
        if key == "rx-gro-list":
            return value.split() == ["on"]
    return False


def _read(path: Path) -> str:
    try:
        return path.read_text().strip()
    except OSError:
        return ""


def build_no_share_table(ifnames: Iterable[str]) -> str | None:
    """The table that sets TTL 1 on IPv4 packets leaving these interfaces, or None.

    The netdev family needs no bridge netfilter module, which OpenWrt does
    not install by default. Egress also sees the AP's own packets to the
    clients, as on the EAP.
    """
    names = sorted({name for name in ifnames if _SAFE_IFNAME.fullmatch(name)})
    if not names:
        return None
    chains = "".join(
        f"\tchain ssid_{index} {{\n"
        f'\t\ttype filter hook egress device "{name}" priority filter; policy accept;\n'
        "\t\tmeta protocol ip ip ttl set 1\n"
        "\t}\n"
        for index, name in enumerate(names)
    )
    return f"table netdev {TABLE} {{\n{chains}}}\n"


class WifiSharingBlock:
    """Keeps the TTL table in step with the SSIDs that prohibit sharing."""

    def __init__(
        self,
        *,
        runner: CommandRunner | None = None,
        sys_net: Path = Path("/sys/class/net"),
        gro_state_file: Path = GRO_STATE_FILE,
    ) -> None:
        self._runner = runner or SubprocessRunner()
        self._sys_net = sys_net
        self._gro_state_file = gro_state_file
        self._warned_no_ethtool = False
        self._loaded: str | None = ""
        self._loaded_devices: tuple[tuple[str, str], ...] | None = None
        # (table, devices) of the last failed load: retried once either
        # changes, such as after a Wi-Fi reload that removed an interface.
        self._failed: tuple[str, tuple[tuple[str, str], ...]] | None = None
        self._lock = threading.Lock()

    def start(self, interval: float = CHECK_SECONDS, sleep: Callable[[float], None] = time.sleep) -> threading.Thread:
        def run() -> None:
            while True:
                self.sync()
                sleep(interval)

        thread = threading.Thread(target=run, name="wifi-sharing", daemon=True)
        thread.start()
        return thread

    def sync(self) -> bool:
        """Apply the current settings. Never raises."""
        try:
            with self._lock:
                return self._sync_locked()
        except Exception:  # noqa: BLE001 - a background check must not stop
            log.exception("Prohibit Wi-Fi Sharing sync failed")
            return False

    def _sync_locked(self) -> bool:
        uci = self._runner.run(["uci", "-q", "show", "wireless"])
        status = self._runner.run(["ubus", "call", "network.wireless", "status"])
        if uci.returncode != 0 or status.returncode != 0:
            return False
        ifnames = section_ifnames(status.stdout)
        marked = no_share_sections(uci.stdout)
        marked_ifnames = with_client_vlan_interfaces(
            (name for section in marked for name in ifnames.get(section, ())), self._sys_net
        )
        table = build_no_share_table(marked_ifnames)
        changed = self._load(table)
        if self._loaded == table:
            self._set_gro_list(wired_ports(self._sys_net, marked_ifnames) if table else ())
        return changed

    def _set_gro_list(self, ports: tuple[str, ...]) -> None:
        """Keep rx-gro-list off on ``ports`` and back on where this class turned it off."""
        turned_off = set(_read(self._gro_state_file).split())
        for port in sorted(turned_off - set(ports)):
            if (self._sys_net / port).exists():
                self._ethtool(port, "on")
            turned_off.discard(port)
        for port in ports:
            if port in turned_off:
                continue
            result = self._runner.run(["ethtool", "-k", port])
            if result.returncode == 127 and not self._warned_no_ethtool:
                self._warned_no_ethtool = True
                log.warning("ethtool is not installed: some packets may keep their TTL (rx-gro-list)")
            if result.returncode == 0 and gro_list_on(result.stdout) and self._ethtool(port, "off"):
                turned_off.add(port)
        if turned_off:
            self._gro_state_file.write_text(" ".join(sorted(turned_off)) + "\n")
        else:
            self._gro_state_file.unlink(missing_ok=True)

    def _ethtool(self, port: str, value: str) -> bool:
        result = self._runner.run(["ethtool", "-K", port, "rx-gro-list", value])
        if result.returncode != 0:
            log.warning("Cannot set rx-gro-list %s on %s: %s", value, port, (result.stderr or "").strip())
            return False
        log.info("rx-gro-list %s on %s (Prohibit Wi-Fi Sharing)", value, port)
        return True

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
            log.warning("Prohibit Wi-Fi Sharing table not loaded: %s", error)
            self._failed = (table or "", devices)
            return False
        self._failed = None
        was_loaded = bool(self._loaded)
        self._loaded = table
        self._loaded_devices = devices
        if table is not None:
            log.info("Prohibit Wi-Fi Sharing on %s", ", ".join(re.findall(r'device "([^"]+)"', table)))
        elif was_loaded:
            log.info("Prohibit Wi-Fi Sharing table removed")
        return True
