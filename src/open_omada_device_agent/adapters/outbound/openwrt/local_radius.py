"""A small RADIUS server on loopback, between hostapd and the real servers.

It does two things hostapd has no setting for: VLAN pools, and the MAC Address
Format and Empty Password of RADIUS MAC authentication.

An SSID can use a VLAN pool: each client gets one of its VLANs. hostapd has
no setting for that, but it takes a client's VLAN from a RADIUS server. So for
an SSID with a pool the agent names itself as the RADIUS server:

- Without RADIUS on the SSID, hostapd asks about the client's MAC address
  (``macaddr_acl`` 2) and this server answers yes, with the VLAN.
- With RADIUS on the SSID, this server passes each request on to the real
  server and adds the VLAN to its yes. The real server decides who joins.

For MAC authentication hostapd always sends ``aabbccddeeff`` as name and
password. This server writes both the way the controller asks.

With more than one real server, this server also does the failover: when
hostapd has to send a request again, it goes to the next server. With the first
server dead, the first client joined after 10 s this way, and after 51 s with
hostapd's own failover (Observed: hostapd 2025.08.26, a virtual client).

Each SSID section has its own UDP port. The settings are options on the
wifi-iface section, read again when ``/etc/config/wireless`` changes.

New clients cannot join these SSIDs while the agent is stopped.
"""
from __future__ import annotations

import logging
import selectors
import socket
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from ....contexts.networking.domain import InvalidVlanId, expand_vlan_pool
from ....contexts.wireless.domain import MAC_AUTH_FORMATS
from . import radius_packet as radius
from .command_runner import CommandRunner, SubprocessRunner
from .uci_syntax import WirelessState, parse_uci_show

log = logging.getLogger("open_omada.openwrt.local_radius")

POOL_OPTION = "openomada_radius_pool"
HOSTS_OPTION = "openomada_radius_hosts"
PORT_OPTION = "openomada_radius_port"
SERVER_VLAN_OPTION = "openomada_radius_vlan"
MAC_FORMAT_OPTION = "openomada_radius_mac_format"
EMPTY_PASSWORD_OPTION = "openomada_radius_empty_password"
FIRST_PORT = 18120
# hostapd needs a secret to talk to this server. It guards nothing: both ends
# are on loopback and the answer is only a VLAN number.
LOOPBACK_SECRET = "openomada-loopback"
MAX_SERVERS = 8
MAX_UPSTREAMS = 64
MAX_WAITING = 1024
UPSTREAM_IDLE_SECONDS = 120.0
# After this long on a backup server, try the first one again.
RETRY_FIRST_SECONDS = 600.0
CHECK_SECONDS = 1.0

LOOPBACK_HOST = "127.0.0.1"

Address = tuple[str, int]


def pool_vlan(mac: bytes, pool: tuple[int, ...]) -> int:
    """The VLAN an EAP gives a client, from its MAC and the sorted pool.

    Observed (EAP225-Outdoor v3, firmware 5.3.2, 30 of 30 clients): the first
    three bytes of the MAC plus the last three, as numbers, modulo the size.
    """
    return pool[(int.from_bytes(mac[:3], "big") + int.from_bytes(mac[3:6], "big")) % len(pool)]


@dataclass(frozen=True)
class LocalRadiusSection:
    """What the server does for one SSID section."""

    port: int
    pool: tuple[int, ...] = ()
    # Real servers, the first one preferred. Empty: answer every client itself.
    servers: tuple[Address, ...] = ()
    secret: bytes = field(default=b"", repr=False)
    # Keep a VLAN the real server names (VLAN Assignment in the profile).
    server_vlan: bool = False
    # How a MAC check names the client (``MAC_AUTH_FORMATS``). None: as hostapd does.
    mac_format: int | None = None
    empty_password: bool = False


def uses_local_radius(options: Mapping[str, str]) -> bool:
    """Whether a wifi-iface section sends its requests to this server."""
    return POOL_OPTION in options or HOSTS_OPTION in options


def format_mac(mac: bytes, code: int) -> str:
    """The MAC as ``macFmt`` asks, by the example of that format."""
    example = MAC_AUTH_FORMATS[code]
    separator = example[2] if len(example) == 17 else ""
    text = separator.join(f"{byte:02x}" for byte in mac)
    return text.upper() if example.isupper() else text


def parse_local_radius(uci_show: str) -> dict[str, LocalRadiusSection]:
    """The SSID sections that use this server, from ``uci show wireless``."""
    found = {}
    for name, options in parse_uci_show(uci_show).items():
        if options.get("openomada_managed") != "1" or not uses_local_radius(options) or options.get("disabled") == "1":
            continue
        try:
            pool = tuple(sorted(expand_vlan_pool(tuple(options.get(POOL_OPTION, "").split()))))
            port = int(options.get("auth_port", ""))
            hosts = options.get(HOSTS_OPTION, "").split()[:MAX_SERVERS]
            servers = tuple((host, int(options.get(PORT_OPTION, ""))) for host in hosts)
            mac_format = int(options[MAC_FORMAT_OPTION]) if MAC_FORMAT_OPTION in options else None
            if mac_format is not None and mac_format not in MAC_AUTH_FORMATS:
                raise ValueError(mac_format)
        except (InvalidVlanId, ValueError):
            log.warning("wireless.%s has broken local RADIUS settings; clients cannot join it", name)
            continue
        found[name] = LocalRadiusSection(
            port=port,
            pool=pool,
            servers=servers,
            secret=options.get("auth_secret", "").replace("'\\''", "'").encode(),
            server_vlan=options.get(SERVER_VLAN_OPTION) == "1",
            mac_format=mac_format,
            empty_password=options.get(EMPTY_PASSWORD_OPTION) == "1",
        )
    return found


def pool_option(options: Mapping[str, str]) -> tuple[int, ...]:
    """The VLAN pool of a wifi-iface section, empty without one."""
    try:
        return tuple(sorted(expand_vlan_pool(tuple(options.get(POOL_OPTION, "").split()))))
    except InvalidVlanId:
        return ()


def local_radius_ports(wanted: set[str], wireless_state: WirelessState) -> dict[str, int]:
    """A port for each section in ``wanted``. A section keeps the one it has."""
    taken = {}
    for name, options in wireless_state.items():
        if uses_local_radius(options) and options.get("auth_port", "").isdigit():
            taken[name] = int(options["auth_port"])
    ports = {name: taken[name] for name in sorted(wanted) if name in taken}
    used = set(taken.values())
    for name in sorted(wanted - set(ports)):
        port = FIRST_PORT
        while port in used:
            port += 1
        used.add(port)
        ports[name] = port
    return ports


def client_mac(attributes: radius.Attributes) -> bytes | None:
    """The client's MAC: Calling-Station-Id, or User-Name for a MAC check."""
    for kind in (radius.CALLING_STATION_ID, radius.USER_NAME):
        text = (radius.first(attributes, kind) or b"").decode(errors="replace")
        digits = text.replace("-", "").replace(":", "")
        if len(digits) == 12:
            try:
                return bytes.fromhex(digits)
            except ValueError:
                continue
    return None


def answer(packet: bytes, section: LocalRadiusSection) -> bytes | None:
    """The reply to a MAC check of an SSID without a real server."""
    code, identifier, authenticator, attributes = radius.parse(packet)
    mac = client_mac(attributes)
    if code != radius.ACCESS_REQUEST or mac is None or not section.pool:
        return None
    reply = [
        (radius.MESSAGE_AUTHENTICATOR, bytes(16)),
        *radius.vlan_attributes(pool_vlan(mac, section.pool)),
    ]
    return radius.build_reply(radius.ACCESS_ACCEPT, identifier, authenticator, reply, section.secret)


def with_nas_ip(packet: bytes, address: str, secret: bytes) -> bytes:
    """The request with the AP's address as NAS-IP-Address.

    hostapd writes the address it sends from, which is 127.0.0.1 here.
    """
    _, identifier, authenticator, attributes = radius.parse(packet)
    try:
        own = socket.inet_aton(address)
    except OSError:
        return packet  # an IPv6 server
    if radius.first(attributes, radius.NAS_IP_ADDRESS) in (None, own):
        return packet
    attributes = [(kind, own if kind == radius.NAS_IP_ADDRESS else value) for kind, value in attributes]
    return radius.build_request(identifier, authenticator, attributes, secret)


def with_mac_login(packet: bytes, section: LocalRadiusSection) -> bytes:
    """The MAC check with the name and password the controller asks for.

    The password is the same text as the name, or empty (Observed: EAP225,
    all six formats). EAP requests are left alone.
    """
    if section.mac_format is None:
        return packet
    _, identifier, authenticator, attributes = radius.parse(packet)
    mac = client_mac(attributes)
    if mac is None or radius.first(attributes, radius.EAP_MESSAGE) is not None:
        return packet
    name = format_mac(mac, section.mac_format).encode()
    password = radius.encrypt_password(b"" if section.empty_password else name, authenticator, section.secret)
    new = {radius.USER_NAME: name, radius.USER_PASSWORD: password}
    attributes = [(kind, new.get(kind, value)) for kind, value in attributes]
    return radius.build_request(identifier, authenticator, attributes, section.secret)


def with_pool_vlan(packet: bytes, request: bytes, section: LocalRadiusSection) -> bytes | None:
    """The real server's reply, with the client's pool VLAN in an Access-Accept.

    None for a reply that does not fit the request and the secret: signing it
    again would turn a forged reply into a valid one.
    """
    _, _, request_authenticator, asked = radius.parse(request)
    if not radius.reply_is_valid(packet, request_authenticator, section.secret):
        return None
    code, identifier, _, attributes = radius.parse(packet)
    mac = client_mac(asked)
    if code != radius.ACCESS_ACCEPT or mac is None or not section.pool:
        return packet
    if section.server_vlan and radius.first(attributes, radius.TUNNEL_PRIVATE_GROUP_ID) is not None:
        return packet
    kept = [(kind, value) for kind, value in attributes if kind not in radius.VLAN_ATTRIBUTES]
    kept += radius.vlan_attributes(pool_vlan(mac, section.pool))
    return radius.build_reply(code, identifier, request_authenticator, kept, section.secret)


@dataclass
class _Listener:
    """The socket of one SSID section, and the real server in use."""

    sock: socket.socket
    section: LocalRadiusSection
    active: int = 0
    switched: float = 0.0
    # Requests without an answer yet, by hostapd socket and id, with the
    # server each one went to.
    waiting: dict[tuple[Address, int], tuple[bytes, int]] = field(default_factory=dict)


@dataclass
class _Upstream:
    """One socket to a real server, for one hostapd socket.

    Request ids stay as hostapd chose them, so each hostapd socket needs its
    own socket here.
    """

    sock: socket.socket
    listener: _Listener
    client: Address
    index: int
    used: float


_UpstreamKey = tuple[int, Address, int]


def _connect(address: Address) -> socket.socket:
    family, kind, protocol, _, target = socket.getaddrinfo(*address, type=socket.SOCK_DGRAM)[0]
    sock = socket.socket(family, kind, protocol)
    try:
        sock.connect(target)
    except OSError:
        sock.close()
        raise
    return sock


class LocalRadiusServer:
    def __init__(
        self,
        *,
        runner: CommandRunner | None = None,
        config: Path = Path("/etc/config/wireless"),
        connect: Callable[[Address], socket.socket] = _connect,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._runner = runner or SubprocessRunner()
        self._config = config
        self._connect = connect
        self._clock = clock
        self._selector = selectors.DefaultSelector()
        self._listeners: dict[int, _Listener] = {}
        self._upstreams: dict[_UpstreamKey, _Upstream] = {}
        self._stamp: tuple[int, int, int] | None = None
        self._complete = False

    def start(self) -> threading.Thread:
        thread = threading.Thread(target=self._serve, name="local-radius", daemon=True)
        thread.start()
        return thread

    def _serve(self) -> None:
        while True:
            try:
                self.sync()
                self.step(CHECK_SECONDS)
            except Exception:  # noqa: BLE001 - clients cannot join without it
                log.exception("Local RADIUS server failed; going on")
                time.sleep(CHECK_SECONDS)

    def sync(self) -> None:
        """Follow the SSIDs. Reads the settings only when the file changed."""
        try:
            stat = self._config.stat()
        except OSError:
            return
        stamp = (stat.st_mtime_ns, stat.st_size, stat.st_ino)
        if stamp == self._stamp and self._complete:
            return
        result = self._runner.run(["uci", "-q", "show", "wireless"])
        if result.returncode != 0:
            return
        self._stamp = stamp
        self._complete = self._listen(parse_local_radius(result.stdout))

    def _listen(self, sections: Mapping[str, LocalRadiusSection]) -> bool:
        wanted = {section.port: section for section in sections.values()}
        for port, listener in list(self._listeners.items()):
            if wanted.get(port) != listener.section:
                self._close(port)
        complete = True
        for port, section in wanted.items():
            if port in self._listeners:
                continue
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                sock.bind((LOOPBACK_HOST, port))
            except OSError as error:
                sock.close()
                complete = False
                log.warning("Local RADIUS server cannot use UDP %s (%s); retrying", port, error)
                continue
            sock.setblocking(False)
            listener = _Listener(sock, section)
            self._listeners[port] = listener
            self._selector.register(sock, selectors.EVENT_READ, listener)
        return complete

    def _close(self, port: int) -> None:
        listener = self._listeners.pop(port)
        for key, upstream in list(self._upstreams.items()):
            if upstream.listener is listener:
                self._close_upstream(key)
        self._selector.unregister(listener.sock)
        listener.sock.close()

    def _close_upstream(self, key: _UpstreamKey) -> None:
        upstream = self._upstreams.pop(key)
        self._selector.unregister(upstream.sock)
        upstream.sock.close()

    def close(self) -> None:
        for port in list(self._listeners):
            self._close(port)
        self._selector.close()

    def step(self, timeout: float) -> None:
        """Handle the packets that are here, or wait for one."""
        for key, _ in self._selector.select(timeout):
            if key.fileobj.fileno() < 0:  # type: ignore[union-attr]
                continue  # closed while handling an earlier packet
            try:
                if isinstance(key.data, _Listener):
                    self._request(key.data)
                else:
                    self._reply(key.data)
            except radius.InvalidRadiusPacket as error:
                log.warning("Local RADIUS server dropped a broken packet: %s", error)
            except OSError as error:
                # A server that is down may answer with an ICMP error. hostapd
                # then sends the request again, and the next server gets it.
                log.debug("Local RADIUS server: %s", error)
        now = self._clock()
        for name, upstream in list(self._upstreams.items()):
            if now - upstream.used > UPSTREAM_IDLE_SECONDS:
                self._close_upstream(name)

    def _request(self, listener: _Listener) -> None:
        packet, client = listener.sock.recvfrom(radius.MAX_PACKET_BYTES)
        if not listener.section.servers:
            reply = answer(packet, listener.section)
            if reply is not None:
                listener.sock.sendto(reply, client)
            return
        if radius.parse(packet)[0] != radius.ACCESS_REQUEST:
            return
        name = (client, packet[1])
        self._choose_server(listener, packet, listener.waiting.get(name))
        if len(listener.waiting) >= MAX_WAITING:
            listener.waiting.pop(next(iter(listener.waiting)))
        listener.waiting[name] = (packet, listener.active)
        upstream = self._upstream(listener, client)
        request = with_mac_login(packet, listener.section)
        request = with_nas_ip(request, upstream.sock.getsockname()[0], listener.section.secret)
        try:
            upstream.sock.send(request)
        except OSError:
            # The error of an earlier packet, which keeps this one from going.
            upstream.sock.send(request)

    def _choose_server(self, listener: _Listener, packet: bytes, earlier: tuple[bytes, int] | None) -> None:
        """Go to the next server when the one in use did not answer this request."""
        servers = listener.section.servers
        if listener.active and self._clock() - listener.switched > RETRY_FIRST_SECONDS:
            listener.active = 0
        if len(servers) < 2 or earlier != (packet, listener.active):
            return
        silent = listener.active
        listener.active = (silent + 1) % len(servers)
        listener.switched = self._clock()
        log.warning(
            "RADIUS server %s does not answer; using %s", servers[silent][0], servers[listener.active][0]
        )

    def _upstream(self, listener: _Listener, client: Address) -> _Upstream:
        key = (listener.section.port, client, listener.active)
        upstream = self._upstreams.get(key)
        if upstream is None:
            if len(self._upstreams) >= MAX_UPSTREAMS:
                self._close_upstream(min(self._upstreams, key=lambda name: self._upstreams[name].used))
            sock = self._connect(listener.section.servers[listener.active])
            sock.setblocking(False)
            upstream = _Upstream(sock, listener, client, listener.active, self._clock())
            self._upstreams[key] = upstream
            self._selector.register(sock, selectors.EVENT_READ, upstream)
        upstream.used = self._clock()
        return upstream

    def _reply(self, upstream: _Upstream) -> None:
        packet = upstream.sock.recv(radius.MAX_PACKET_BYTES)
        if len(packet) < radius.HEADER_BYTES:
            return
        name = (upstream.client, packet[1])
        waiting = upstream.listener.waiting.get(name)
        if waiting is None or waiting[1] != upstream.index:
            return
        reply = with_pool_vlan(packet, waiting[0], upstream.listener.section)
        if reply is None:
            log.warning("Local RADIUS server dropped a reply that does not fit the shared secret")
            return
        del upstream.listener.waiting[name]
        upstream.listener.sock.sendto(reply, upstream.client)
