"""Uplink traffic counters for the INFORM ``lanTraffic`` object."""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from .lldp import wired_bridge_ports

# INFORM key -> file under /sys/class/net/<port>/statistics. An EAP225 sends
# running totals since boot under these keys (Observed, lab controller log).
_COUNTERS = (
    ("rxP", "rx_packets"),
    ("txP", "tx_packets"),
    ("rx", "rx_bytes"),
    ("tx", "tx_bytes"),
    ("rxDP", "rx_dropped"),
    ("txDP", "tx_dropped"),
    ("rxEP", "rx_errors"),
    ("txEP", "tx_errors"),
)


_FDB_ENTRY_SIZE = 16  # struct __fdb_entry in linux/if_bridge.h


class LanTraffic:
    """Reads the counters of the wired bridge port that carries the uplink.

    The uplink is the wired port the default gateway is learned on, read
    from the bridge's forwarding table. Other wired ports may lead to a PC or
    a printer, and a busy one would otherwise look like the uplink. Without a
    gateway on a wired port (no default route, an ARP entry not learned yet),
    the last uplink is kept while it stays up, and else the wired port that
    is up and has moved the most bytes is used.
    """

    def __init__(
        self,
        bridge: str,
        *,
        sys_net: Path = Path("/sys/class/net"),
        proc_net: Path = Path("/proc/net"),
        ports: Callable[[str, Path], tuple[str, ...]] = wired_bridge_ports,
    ) -> None:
        self._bridge = bridge
        self._sys_net = sys_net
        self._proc_net = proc_net
        self._ports = ports
        self._port: str | None = None

    def uplink_port(self) -> str | None:
        """The wired port toward the gateway, or None if no wired port is up."""
        return self._uplink()

    def inform_item(self) -> dict[str, int] | None:
        port = self._uplink()
        if port is None:
            return None
        counters = self._counters(port)
        if counters is None:
            self._port = None
            return None
        item = dict(counters)
        # The EAP225 sends these as 0 (Observed: lab controller log,
        # 2026-12-11). A wired port has no retries, and the agent does not
        # measure link use.
        item["rxRP"] = 0
        item["txRP"] = 0
        item["uti"] = 0
        return item

    def _uplink(self) -> str | None:
        wired = self._ports(self._bridge, self._sys_net)
        gateway_port = self._gateway_port()
        if gateway_port in wired and self._is_up(gateway_port):
            self._port = gateway_port
            return gateway_port
        if self._port is not None and self._is_up(self._port):
            return self._port
        best: tuple[int, str] | None = None
        for port in wired:
            if not self._is_up(port):
                continue
            counters = self._counters(port)
            if counters is None:
                continue
            moved = counters["rx"] + counters["tx"]
            if best is None or moved > best[0]:
                best = (moved, port)
        self._port = best[1] if best is not None else None
        return self._port

    def _gateway_port(self) -> str | None:
        mac = self._gateway_mac()
        if mac is None:
            return None
        try:
            table = (self._sys_net / self._bridge / "brforward").read_bytes()
        except OSError:
            return None
        wanted = bytes.fromhex(mac.replace(":", ""))
        for start in range(0, len(table) - _FDB_ENTRY_SIZE + 1, _FDB_ENTRY_SIZE):
            entry = table[start:start + _FDB_ENTRY_SIZE]
            if entry[:6] == wanted and not entry[7]:
                return self._port_name(entry[6] | entry[12] << 8)
        return None

    def _gateway_mac(self) -> str | None:
        gateway = self._gateway()
        if gateway is None:
            return None
        address, interface = gateway
        try:
            lines = (self._proc_net / "arp").read_text().splitlines()[1:]
        except OSError:
            return None
        for line in lines:
            fields = line.split()
            # IP, HW type, flags, MAC, mask, device; flags 0x0 is incomplete.
            if len(fields) >= 6 and fields[0] == address and fields[2] != "0x0" and fields[5] == interface:
                return fields[3].lower()
        return None

    def _gateway(self) -> tuple[str, str] | None:
        """The default gateway's address and the interface it is reached on.

        Any interface, not only the bridge: with Management VLAN on, the AP's
        address and its default route move to ``br-ovlan<id>``, whose port is
        ``br-lan.<id>``. The gateway's frames still cross the bridge, so its
        MAC is in the bridge's forwarding table either way.
        """
        try:
            lines = (self._proc_net / "route").read_text().splitlines()[1:]
        except OSError:
            return None
        for line in lines:
            fields = line.split()
            if len(fields) >= 3 and fields[1] == "00000000":
                try:
                    raw = int(fields[2], 16)
                except ValueError:
                    continue
                if raw:
                    address = ".".join(str(raw >> shift & 0xFF) for shift in (0, 8, 16, 24))
                    return address, fields[0]
        return None

    def _port_name(self, number: int) -> str | None:
        try:
            ports = list((self._sys_net / self._bridge / "brif").iterdir())
        except OSError:
            return None
        for port in ports:
            try:
                if int((port / "port_no").read_text().strip(), 16) == number:
                    return port.name
            except (OSError, ValueError):
                continue
        return None

    def _is_up(self, port: str) -> bool:
        try:
            state = (self._sys_net / port / "operstate").read_text().strip()
        except OSError:
            return False
        return state == "up"

    def _counters(self, port: str) -> dict[str, int] | None:
        statistics = self._sys_net / port / "statistics"
        counters: dict[str, int] = {}
        try:
            for key, name in _COUNTERS:
                counters[key] = int((statistics / name).read_text().strip())
        except (OSError, ValueError):
            return None
        return counters
