"""DHCP Option 82 for SSIDs (SSID item ``dhcpOp82``).

OpenWrt has no setting that adds Option 82 on a Wi-Fi interface, so the
agent does it itself:

1. An nftables netdev table drops client DHCP requests (UDP port 67) as they
   come in on each Option 82 SSID interface, before the bridge sees them.
2. A packet socket for all protocols on the same interface still gets a copy:
   such taps run before the ingress hook. The agent adds Option 82 as the last option and
   sends the request out through the interface's bridge, so it reaches the
   DHCP server as before, with the client's MAC address.

The drop only matches while the interface is in a set whose element times
out after ``ALIVE_SECONDS``. The agent renews it every ``CHECK_SECONDS``, so
if the agent stops, DHCP works again without Option 82 within that time.

The SSID writer keeps the controller's settings in the wifi-iface section:
``openomada_opt82_circuit`` and ``openomada_opt82_remote`` (field codes),
``openomada_opt82_delim``, ``openomada_opt82_site`` and
``openomada_opt82_vlan``.

Field codes (Observed: lab, 6.3.0.112, from the UI order and a captured SET):
1 Wireless VLAN ID, 2 AP Radio MAC, 3 SSID Type, 4 SSID Name, 5 AP Ethernet
MAC, 6 Site Name. ASCII format only: the fields joined by the delimiter. How
an EAP writes a MAC address or VLAN 1 here is Unknown. The agent writes MACs
as ``AA-BB-CC-DD-EE-FF``, as the controller shows them (Inferred). SSID Type
and the binary format are refused.

Not covered (Unknown on an EAP): Option 82 in the server's replies is left
in place. The relayed request leaves through the bridge device, so a
broadcast also goes back out the SSID it came from. Portal SSIDs are refused: their DHCP server runs on the
AP, which a request sent out through the bridge never reaches.
"""
from __future__ import annotations

import logging
import re
import select
import socket
import struct
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path

from ....contexts.wireless.domain import WirelessDhcpOption82Intent
from .acl import wifi_devices
from .command_runner import CommandRunner, SubprocessRunner
from .nftables import replace_table_script
from .ppsk_profiles import section_ifnames
from .uci_syntax import _set
from .vlan_bridge import client_vlan_of, with_client_vlan_interfaces

log = logging.getLogger("open_omada.option82")

TABLE = "openomada_opt82"
CHECK_SECONDS = 10.0
ALIVE_SECONDS = 30
CIRCUIT_OPTION = "openomada_opt82_circuit"
REMOTE_OPTION = "openomada_opt82_remote"
DELIMITER_OPTION = "openomada_opt82_delim"
SITE_OPTION = "openomada_opt82_site"
VLAN_OPTION = "openomada_opt82_vlan"
OPTIONS = (CIRCUIT_OPTION, REMOTE_OPTION, DELIMITER_OPTION, SITE_OPTION, VLAN_OPTION)

CODE_VLAN = 1
CODE_RADIO_MAC = 2
CODE_SSID_TYPE = 3
CODE_SSID_NAME = 4
CODE_ETHERNET_MAC = 5
CODE_SITE_NAME = 6
SUPPORTED_CODES = frozenset({CODE_VLAN, CODE_RADIO_MAC, CODE_SSID_NAME, CODE_ETHERNET_MAC, CODE_SITE_NAME})
FORMAT_ASCII = 0

ETH_P_ALL = 0x0003
PACKET_OUTGOING = 4
SO_ATTACH_FILTER = 26
DHCP_MAGIC = b"\x63\x82\x53\x63"
BOOTP_MIN = 300
_SAFE_IFNAME = re.compile(r"^[A-Za-z0-9_.@-]{1,15}$")
# Classic BPF for "ip and udp dst port 67" (not a fragment).
_BPF = (
    (0x28, 0, 0, 0x0000000C),
    (0x15, 0, 8, 0x00000800),
    (0x30, 0, 0, 0x00000017),
    (0x15, 0, 6, 0x00000011),
    (0x28, 0, 0, 0x00000014),
    (0x45, 4, 0, 0x00001FFF),
    (0xB1, 0, 0, 0x0000000E),
    (0x48, 0, 0, 0x00000010),
    (0x15, 0, 1, 0x00000043),
    (0x06, 0, 0, 0x00040000),
    (0x06, 0, 0, 0x00000000),
)


@dataclass(frozen=True)
class Option82Spec:
    circuit: tuple[int, ...] = ()
    remote: tuple[int, ...] = ()
    delimiter: str = ""
    site: str = ""
    vlan: int = 1
    ssid: str = ""


def option82_errors(enabled: bool, fmt: int | None, codes: tuple[int, ...]) -> tuple[str, ...]:
    """Why the agent cannot apply these settings, if it cannot."""
    if not enabled:
        return ()
    errors = []
    if fmt not in (None, FORMAT_ASCII):
        errors.append("DHCP Option 82 binary format is not implemented")
    if CODE_SSID_TYPE in codes:
        errors.append("DHCP Option 82 field SSID Type is not implemented")
    unknown = sorted(code for code in set(codes) - SUPPORTED_CODES if code != CODE_SSID_TYPE)
    if unknown:
        errors.append(f"DHCP Option 82 field codes {unknown} are not known")
    return tuple(errors)


def option82_lines(section: str, intent: WirelessDhcpOption82Intent | None, vlan_id: int | None) -> tuple[str, ...]:
    """Lines for a freshly rebuilt SSID section (no deletes needed)."""
    if intent is None or not intent.enabled or not (intent.circuit_id or intent.remote_id):
        return ()
    lines = [
        _set("wireless", section, CIRCUIT_OPTION, " ".join(str(code) for code in intent.circuit_id)),
        _set("wireless", section, REMOTE_OPTION, " ".join(str(code) for code in intent.remote_id)),
        _set("wireless", section, VLAN_OPTION, str(vlan_id if vlan_id is not None else 1)),
    ]
    if intent.delimiter:
        lines.append(_set("wireless", section, DELIMITER_OPTION, intent.delimiter))
    if intent.site_name:
        lines.append(_set("wireless", section, SITE_OPTION, intent.site_name))
    return tuple(lines)


def format_mac(mac: str) -> str:
    """``aa:bb:cc:dd:ee:ff`` or ``AA-BB-...`` as ``AA-BB-CC-DD-EE-FF``."""
    return mac.strip().replace(":", "-").upper()


def field_values(spec: Option82Spec, codes: tuple[int, ...], *, radio_mac: str, ethernet_mac: str) -> str:
    values = {
        CODE_VLAN: str(spec.vlan),
        CODE_RADIO_MAC: format_mac(radio_mac),
        CODE_SSID_NAME: spec.ssid,
        CODE_ETHERNET_MAC: format_mac(ethernet_mac),
        CODE_SITE_NAME: spec.site,
    }
    return spec.delimiter.join(values[code] for code in codes if code in values)


def build_option82(spec: Option82Spec, *, radio_mac: str, ethernet_mac: str) -> bytes | None:
    """The whole option 82 (code, length, sub-options), or None if empty or too long."""
    body = b""
    for sub, codes in ((1, spec.circuit), (2, spec.remote)):
        if not codes:
            continue
        value = field_values(spec, codes, radio_mac=radio_mac, ethernet_mac=ethernet_mac).encode("utf-8")
        if len(value) > 255:
            return None
        if value:
            body += bytes((sub, len(value))) + value
    if not body or len(body) > 255:
        return None
    return bytes((82, len(body))) + body


def insert_option82(frame: bytes, option: bytes) -> bytes | None:
    """``frame`` (Ethernet, IPv4, UDP to port 67, BOOTP) with ``option`` added.

    Any Option 82 the client sent is removed. Returns None for anything that
    is not such a frame, so it can be sent on unchanged.
    """
    if len(frame) < 14 + 20 + 8 + 240 or frame[12:14] != b"\x08\x00":
        return None
    ip_start = 14
    if frame[ip_start] >> 4 != 4:
        return None
    ihl = (frame[ip_start] & 0x0F) * 4
    if ihl < 20 or frame[ip_start + 9] != 17:
        return None
    total = struct.unpack("!H", frame[ip_start + 2 : ip_start + 4])[0]
    udp_start = ip_start + ihl
    if struct.unpack("!H", frame[ip_start + 6 : ip_start + 8])[0] & 0x3FFF:
        return None  # a fragment
    if struct.unpack("!H", frame[udp_start + 2 : udp_start + 4])[0] != 67:
        return None
    udp_len = struct.unpack("!H", frame[udp_start + 4 : udp_start + 6])[0]
    end = min(len(frame), ip_start + total, udp_start + udp_len)
    bootp = frame[udp_start + 8 : end]
    if len(bootp) < 240 or bootp[0] != 1 or bootp[236:240] != DHCP_MAGIC:
        return None
    options = _strip_option82(bootp[240:])
    if options is None:
        return None
    new_bootp = bootp[:240] + options + option + b"\xff"
    if len(new_bootp) < BOOTP_MIN:
        new_bootp += b"\x00" * (BOOTP_MIN - len(new_bootp))
    if 14 + ihl + 8 + len(new_bootp) > 1514:
        return None
    ip_header = bytearray(frame[ip_start:udp_start])
    struct.pack_into("!H", ip_header, 2, ihl + 8 + len(new_bootp))
    struct.pack_into("!H", ip_header, 10, 0)
    struct.pack_into("!H", ip_header, 10, _checksum(bytes(ip_header)))
    udp_header = bytearray(frame[udp_start : udp_start + 8])
    struct.pack_into("!H", udp_header, 4, 8 + len(new_bootp))
    struct.pack_into("!H", udp_header, 6, 0)
    pseudo = bytes(ip_header[12:20]) + struct.pack("!BBH", 0, 17, 8 + len(new_bootp))
    udp_sum = _checksum(pseudo + bytes(udp_header) + new_bootp) or 0xFFFF
    struct.pack_into("!H", udp_header, 6, udp_sum)
    return frame[:ip_start] + bytes(ip_header) + bytes(udp_header) + new_bootp


def _strip_option82(options: bytes) -> bytes | None:
    """The options up to (not including) END, without option 82."""
    kept = bytearray()
    index = 0
    while index < len(options):
        code = options[index]
        if code == 255:
            return bytes(kept)
        if code == 0:
            index += 1
            continue
        if index + 1 >= len(options):
            return None
        length = options[index + 1]
        chunk = options[index : index + 2 + length]
        if len(chunk) != 2 + length:
            return None
        if code != 82:
            kept += chunk
        index += 2 + length
    return None  # no END option


def _checksum(data: bytes) -> int:
    if len(data) % 2:
        data += b"\x00"
    total = sum(struct.unpack(f"!{len(data) // 2}H", data))
    while total >> 16:
        total = (total & 0xFFFF) + (total >> 16)
    return ~total & 0xFFFF


def parse_option82_sections(uci_show: str) -> dict[str, Option82Spec]:
    """Option 82 settings per wifi-iface, from ``uci -q show wireless``."""
    found: dict[str, dict[str, str]] = {}
    for line in uci_show.splitlines():
        key, _, value = line.partition("=")
        parts = key.split(".")
        if len(parts) != 3 or parts[0] != "wireless":
            continue
        if parts[2] in OPTIONS or parts[2] in ("ssid", "disabled"):
            found.setdefault(parts[1], {})[parts[2]] = _unquote(value)
    result = {}
    for section, options in found.items():
        if options.get("disabled") == "1":
            continue
        circuit = _codes(options.get(CIRCUIT_OPTION))
        remote = _codes(options.get(REMOTE_OPTION))
        if not circuit and not remote:
            continue
        try:
            vlan = int(options.get(VLAN_OPTION) or "1")
        except ValueError:
            vlan = 1
        result[section] = Option82Spec(
            circuit=circuit,
            remote=remote,
            delimiter=options.get(DELIMITER_OPTION, ""),
            site=options.get(SITE_OPTION, ""),
            vlan=vlan,
            ssid=options.get("ssid", ""),
        )
    return result


def build_drop_table(ifnames: tuple[str, ...]) -> str | None:
    """Drop client DHCP requests on these interfaces while they are in ``alive``."""
    names = sorted(name for name in set(ifnames) if _SAFE_IFNAME.fullmatch(name))
    if not names:
        return None
    chains = "".join(
        f"\tchain ssid_{index} {{\n"
        f'\t\ttype filter hook ingress device "{name}" priority filter; policy accept;\n'
        "\t\tiifname @alive ip protocol udp udp dport 67 drop\n"
        "\t}\n"
        for index, name in enumerate(names)
    )
    return f"table netdev {TABLE} {{\n\tset alive {{\n\t\ttype ifname\n\t\tflags timeout\n\t}}\n{chains}}}\n"


def alive_script(ifnames: tuple[str, ...]) -> str:
    """Renew the ``alive`` set in one transaction."""
    names = sorted(name for name in set(ifnames) if _SAFE_IFNAME.fullmatch(name))
    elements = ", ".join(f'"{name}" timeout {ALIVE_SECONDS}s' for name in names)
    script = f"flush set netdev {TABLE} alive\n"
    if elements:
        script += f"add element netdev {TABLE} alive {{ {elements} }}\n"
    return script


@dataclass
class _Tap:
    ifname: str
    bridge: str
    option: bytes
    sock: socket.socket
    ifindex: str | None = None


class DhcpOption82Relay:
    """Adds Option 82 to client DHCP requests on the SSIDs that ask for it."""

    def __init__(
        self,
        ethernet_mac: str,
        *,
        runner: CommandRunner | None = None,
        sys_net: Path = Path("/sys/class/net"),
        open_socket: Callable[[str], socket.socket] | None = None,
        open_sender: Callable[[str], socket.socket] | None = None,
    ) -> None:
        self._ethernet_mac = ethernet_mac
        self._runner = runner or SubprocessRunner()
        self._sys_net = sys_net
        self._open_socket = open_socket or _open_tap
        self._open_sender = open_sender or _open_sender
        self._taps: dict[str, _Tap] = {}
        self._senders: dict[str, socket.socket] = {}
        self._table: str | None = None
        # The table is loaded again when an interface is made again with the
        # same name (wifi reload): the kernel removes a netdev chain whose
        # device goes away.
        self._table_key: tuple[str, ...] | None = None
        self._lock = threading.Lock()

    def start(self) -> threading.Thread:
        thread = threading.Thread(target=self._run, name="dhcp-option82", daemon=True)
        thread.start()
        return thread

    def _run(self) -> None:
        next_sync = 0.0
        devices: tuple[tuple[str, str], ...] = ()
        while True:
            now = time.monotonic()
            # Look for new interfaces each second: a client that is the first
            # on its VLAN asks for an address right after it joins.
            current = wifi_devices(self._sys_net)
            if now >= next_sync or current != devices:
                devices = current
                self.sync()
                next_sync = now + CHECK_SECONDS
            self.poll(min(1.0, max(0.0, next_sync - time.monotonic())))

    def sync(self) -> None:
        """Follow the current settings and renew the alive set. Never raises."""
        try:
            with self._lock:
                self._sync_locked()
        except Exception:  # noqa: BLE001 - a background check must not stop
            log.exception("DHCP Option 82 sync failed")

    def _sync_locked(self) -> None:
        uci = self._runner.run(["uci", "-q", "show", "wireless"])
        status = self._runner.run(["ubus", "call", "network.wireless", "status"])
        if uci.returncode != 0 or status.returncode != 0:
            return
        specs = parse_option82_sections(uci.stdout)
        ifnames = section_ifnames(status.stdout)
        wanted: dict[str, tuple[str, bytes]] = {}
        for section, spec in specs.items():
            names = ifnames.get(section, ())
            for ifname in with_client_vlan_interfaces(names, self._sys_net):
                bridge = self._bridge(ifname)
                radio_mac = self._read(ifname, "address")
                if not bridge or not radio_mac or not _SAFE_IFNAME.fullmatch(ifname):
                    continue
                # A client on its own VLAN sends that VLAN as Wireless VLAN ID.
                vlans = [vlan for name in names if (vlan := client_vlan_of(name, ifname)) is not None]
                client_spec = replace(spec, vlan=vlans[0]) if vlans else spec
                option = build_option82(client_spec, radio_mac=radio_mac, ethernet_mac=self._ethernet_mac)
                if option is not None:
                    wanted[ifname] = (bridge, option)
        self._update_taps(wanted)
        indexes = tuple(f"{name}={tap.ifindex}" for name, tap in sorted(self._taps.items()))
        self._load_table(build_drop_table(tuple(self._taps)), indexes)
        if self._table is not None:
            result = self._runner.run(["nft", "-f", "-"], input_text=alive_script(tuple(self._taps)))
            if result.returncode != 0:
                log.warning("DHCP Option 82 alive set not renewed: %s", (result.stderr or "").strip())

    def _update_taps(self, wanted: Mapping[str, tuple[str, bytes]]) -> None:
        for ifname in list(self._taps):
            tap = self._taps[ifname]
            # A tap stays bound to the interface it was opened on. After a
            # wifi reload the name may come back with a new index: open again.
            if wanted.get(ifname, (None, None))[0] != tap.bridge or self._read(ifname, "ifindex") != tap.ifindex:
                tap.sock.close()
                del self._taps[ifname]
        for ifname, (bridge, option) in wanted.items():
            if ifname in self._taps:
                self._taps[ifname].option = option
                continue
            try:
                sock = self._open_socket(ifname)
            except OSError as exc:
                log.warning("DHCP Option 82 cannot listen on %s: %s", ifname, exc)
                continue
            self._taps[ifname] = _Tap(ifname, bridge, option, sock, self._read(ifname, "ifindex"))
            log.info("DHCP Option 82 on %s (bridge %s)", ifname, bridge)

    def _load_table(self, table: str | None, indexes: tuple[str, ...] = ()) -> None:
        if table == self._table and indexes == self._table_key:
            return
        if table is None:
            script = f"table netdev {TABLE} {{}}\ndelete table netdev {TABLE}\n"
        else:
            script = replace_table_script("netdev", TABLE, table)
        result = self._runner.run(["nft", "-f", "-"], input_text=script)
        if result.returncode != 0:
            log.warning("DHCP Option 82 table not loaded: %s", (result.stderr or result.stdout or "").strip())
            self._table = None
            self._table_key = None
            return
        self._table = table
        self._table_key = indexes

    def poll(self, timeout: float) -> int:
        """Relay what arrives within ``timeout`` seconds; returns frames sent."""
        with self._lock:
            taps = list(self._taps.values())
        if not taps:
            time.sleep(timeout)
            return 0
        try:
            ready, _, _ = select.select([tap.sock for tap in taps], [], [], timeout)
        except (OSError, ValueError):
            return 0
        sent = 0
        for tap in taps:
            if tap.sock not in ready:
                continue
            try:
                frame, address = tap.sock.recvfrom(2048)
            except OSError:
                continue
            if len(address) > 2 and address[2] == PACKET_OUTGOING:
                continue
            sent += self.relay(tap, frame)
        return sent

    def relay(self, tap: _Tap, frame: bytes) -> int:
        new_frame = insert_option82(frame, tap.option)
        if new_frame is None:
            # Not a DHCP request we can change: pass it on as it was.
            new_frame = frame
        try:
            sender = self._senders.get(tap.bridge)
            if sender is None:
                sender = self._open_sender(tap.bridge)
                self._senders[tap.bridge] = sender
            sender.send(new_frame)
            return 1
        except OSError as exc:
            self._senders.pop(tap.bridge, None)
            log.debug("DHCP Option 82 send on %s failed: %s", tap.bridge, exc)
            return 0

    def _bridge(self, ifname: str) -> str | None:
        try:
            return (self._sys_net / ifname / "master").resolve().name or None
        except OSError:
            return None

    def _read(self, ifname: str, name: str) -> str | None:
        try:
            return (self._sys_net / ifname / name).read_text().strip() or None
        except OSError:
            return None


def _open_tap(ifname: str) -> socket.socket:
    """A packet socket that gets client DHCP requests on ``ifname``."""
    import ctypes

    program = ctypes.create_string_buffer(b"".join(struct.pack("HBBI", *insn) for insn in _BPF))
    # struct sock_fprog: the kernel copies the program when it is attached.
    fprog = struct.pack("HL", len(_BPF), ctypes.addressof(program))
    # ETH_P_ALL: only these taps run before the bridge takes the frame and
    # before the ingress hook drops it. A socket for ETH_P_IP alone never sees
    # frames on a bridge port (Observed: lab Jio, 2026-12-11).
    # Protocol 0 receives nothing until bind, so no frame from another
    # interface is queued before the filter and the bind are in place.
    sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, 0)
    try:
        sock.setsockopt(socket.SOL_SOCKET, SO_ATTACH_FILTER, fprog)
        sock.bind((ifname, ETH_P_ALL))  # CPython converts to network order
    except OSError:
        sock.close()
        raise
    return sock


def _open_sender(ifname: str) -> socket.socket:
    """A packet socket that only sends (protocol 0 receives nothing)."""
    sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, 0)
    try:
        sock.bind((ifname, 0))
    except OSError:
        sock.close()
        raise
    return sock


def _codes(value: str | None) -> tuple[int, ...]:
    codes = []
    for word in (value or "").split():
        try:
            codes.append(int(word))
        except ValueError:
            continue
    return tuple(codes)


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] == "'":
        return value[1:-1].replace("'\\''", "'")
    return value
