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

log = logging.getLogger("open_omada.wifi_sharing")

NO_SHARE_OPTION = "openomada_no_share"
TABLE = "openomada_noshare"
CHECK_SECONDS = 10.0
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
    ) -> None:
        self._runner = runner or SubprocessRunner()
        self._sys_net = sys_net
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
        table = build_no_share_table(name for section in marked for name in ifnames.get(section, ()))
        return self._load(table)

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
