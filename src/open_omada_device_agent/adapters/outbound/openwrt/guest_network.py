"""Guest Network SSIDs: keep their clients off the LAN, as an EAP does.

The controller sends an SSID's Guest Network switch as ``ssidIsolation``
(Observed: lab, 6.3.0.112: turning it on changed only ``ssidIsolation`` in
the SSID item). On an EAP225 a client of such an SSID kept internet access
but could not reach the AP, the gateway or other LAN hosts (Observed: lab,
2026-12-09). TP-Link documents it as blocking 10.0.0.0/8, 172.16.0.0/12 and
192.168.0.0/16.

OpenWrt's ``isolate`` only stops clients of one AP from reaching each other.
So the agent also names each guest SSID's interface ``omguest<band><n>``
and drops, on ingress of those interfaces, IPv4 to the private ranges and
IPv6 to unique local addresses. DHCP and DNS stay allowed, so clients still
get an address and resolve names through LAN servers.

The rules live in the netdev table ``openomada_guest``. A netdev chain can
only name devices that exist, and a Wi-Fi reload recreates them, so the
table is rebuilt whenever the set of guest interfaces (name and ifindex)
changes. A background check looks every second.
"""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path

from .command_runner import CommandRunner, SubprocessRunner
from .nftables import replace_table_script

log = logging.getLogger("open_omada.guest_network")

TABLE = "openomada_guest"
IFNAME_PREFIX = "omguest"
SECTION_PREFIX = "openomada_"
PRIVATE_IPV4 = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
UNIQUE_LOCAL_IPV6 = "fc00::/7"
# Link-local addresses reach the AP itself and LAN hosts on the same
# bridge (LuCI, SSH, a NAS). ICMPv6 stays open so neighbour discovery and
# router advertisements keep working for the guest's own IPv6.
LINK_LOCAL_IPV4 = "169.254.0.0/16"
LINK_LOCAL_IPV6 = "fe80::/10"
CHECK_SECONDS = 1.0
# Linux interface names are at most 15 characters.
MAX_IFNAME = 15


def guest_ifname(section: str) -> str | None:
    """``openomada_5g_1`` -> ``omguest5g1``; None if the name would not fit."""
    suffix = section.removeprefix(SECTION_PREFIX).replace("_", "")
    name = IFNAME_PREFIX + suffix
    if not suffix or len(name) > MAX_IFNAME or not name.isalnum():
        return None
    return name


def is_guest_ifname(ifname: str | None) -> bool:
    return bool(ifname) and ifname.startswith(IFNAME_PREFIX)


def build_guest_table(devices: list[str]) -> str:
    quoted = ", ".join(f'"{device}"' for device in devices)
    return "\n".join(
        [
            f"table netdev {TABLE} {{",
            "  chain guest {",
            f"    type filter hook ingress devices = {{ {quoted} }} priority -100; policy accept;",
            "    udp dport { 53, 67, 547 } accept",
            "    tcp dport 53 accept",
            f"    ip daddr {{ {', '.join((*PRIVATE_IPV4, LINK_LOCAL_IPV4))} }} drop",
            f"    ip6 daddr {UNIQUE_LOCAL_IPV6} drop",
            f"    meta l4proto {{ tcp, udp }} ip6 daddr {LINK_LOCAL_IPV6} drop",
            "  }",
            "}",
            "",
        ]
    )


def guest_devices(sys_net: Path = Path("/sys/class/net")) -> tuple[tuple[str, str], ...]:
    """(name, ifindex) of every guest interface that exists now."""
    found: list[tuple[str, str]] = []
    try:
        entries = sorted(sys_net.iterdir())
    except OSError:
        return ()
    for entry in entries:
        if not is_guest_ifname(entry.name):
            continue
        try:
            index = (entry / "ifindex").read_text().strip()
        except OSError:
            continue
        found.append((entry.name, index))
    return tuple(found)


class GuestNetworkFilter:
    """Keeps ``openomada_guest`` in step with the guest interfaces."""

    def __init__(
        self,
        *,
        runner: CommandRunner | None = None,
        sys_net: Path = Path("/sys/class/net"),
    ) -> None:
        self._runner = runner or SubprocessRunner()
        self._sys_net = sys_net
        self._loaded: tuple[tuple[str, str], ...] | None = None
        self._lock = threading.Lock()

    def sync(self) -> bool:
        """Rebuild the table if the guest interfaces changed. Never raises."""
        try:
            with self._lock:
                return self._sync_locked()
        except Exception:  # noqa: BLE001 - a background check must not stop
            log.exception("guest network filter sync failed")
            return False

    def start(
        self,
        interval: float = CHECK_SECONDS,
        sleep: Callable[[float], None] = time.sleep,
    ) -> threading.Thread:
        def run() -> None:
            while True:
                self.sync()
                sleep(interval)

        thread = threading.Thread(target=run, name="guest-network-filter", daemon=True)
        thread.start()
        return thread

    def _sync_locked(self) -> bool:
        devices = guest_devices(self._sys_net)
        if devices == self._loaded:
            return False
        if devices:
            script = replace_table_script("netdev", TABLE, build_guest_table([name for name, _ in devices]))
        else:
            script = f"table netdev {TABLE} {{}}\ndelete table netdev {TABLE}\n"
        result = self._runner.run(["nft", "-f", "-"], input_text=script)
        if result.returncode != 0:
            # Try again on the next check; an interface may have gone away
            # between listing it and loading the table.
            log.warning("guest network filter not loaded: %s", result.stderr.strip())
            return False
        self._loaded = devices
        if devices:
            log.info("guest network filter on %s", ",".join(name for name, _ in devices))
        else:
            log.info("guest network filter removed (no guest SSID)")
        return True
