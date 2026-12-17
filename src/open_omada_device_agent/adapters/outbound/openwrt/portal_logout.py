"""Guest Log Out: send guests who open the logout domain to the controller.

A real EAP answers ``http://<logout domain>/portal/logout`` and redirects the
guest to the controller's ``/portal/logout`` page with the guest's MAC, the
AP's MAC, the SSID and the token the controller gave the AP at login
(Observed: EAP225 and EAP650, controller 6.3.0.112). The controller's page
reads the query names ``clientMac``, ``apMac``, ``ssid`` and
``cliToken`` (Inferred: controller 6.3.0.112 web code). When the guest
presses Log Out, the controller sends ``clientOperation`` 3 and then 2, which
the client control adapter already applies.

Here the agent does the same:

- dnsmasq answers the logout domain with the guest gateway address,
- the firewall sends guest port 80 traffic for that address to a small HTTP
  listener in the agent, and lets guests reach it,
- the listener looks up the guest by its address and redirects it.
"""
from __future__ import annotations

import ipaddress
import logging
import socket
import threading
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlparse

from ....application.commands import ApplyDeviceConfigurationCommand
from ....application.contracts import PlatformCapabilities
from ....contexts.clients.domain import ClientOperationCode
from ....shared.domain import MacAddress
from .command_runner import CommandRunner, SubprocessRunner
from .guest_guard import LOGOUT_PORT, users_to_router_lines
from .opennds import OpenNdsPortalAdapter
from .owed_reload import OwedReloadNote
from .uci_batch import maybe_committed_configs, run_uci_batch

log = logging.getLogger("open_omada.portal_logout")

DEFAULT_LOGOUT_DOMAIN = "portal.tplink.net"
LOGOUT_PATH = "/portal/logout"
DNS_SECTION = "openomada_logout"
FIREWALL_RULE_SECTION = "openomada_guest_logout"
FIREWALL_REDIRECT_SECTION = "openomada_guest_logout_dnat"
# What openNDS 10.3.1 lets guests reach on the AP when users_to_router is
# unset (Observed: nft ndsRTR chain on a Jio). Setting the list replaces these
# defaults, so they are written out too, and the logout port is added.
OPENNDS_LOGOUT_RULE = f"allow tcp port {LOGOUT_PORT}"
ARP_TABLE = "/proc/net/arp"


@dataclass(frozen=True)
class LogoutClient:
    token: str
    ssid: str | None = None
    vid: int | None = None


@dataclass(frozen=True)
class PortalLogoutResult:
    applied: bool
    changed: bool = False
    error: str = ""


class PortalLogoutTokens:
    """The logout token of each logged-in guest, kept in memory only.

    The controller sends it in the ``authedUsers`` entry when the guest logs
    in. It is lost when the agent restarts, so a guest who logged in before
    that cannot use Log Out until it logs in again.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._clients: dict[str, LogoutClient] = {}

    def get(self, mac: str) -> LogoutClient | None:
        with self._lock:
            return self._clients.get(mac)

    def record(self, update: ApplyDeviceConfigurationCommand) -> None:
        with self._lock:
            for item in update.client_configs:
                try:
                    mac = MacAddress(item.client_mac).value
                except ValueError:
                    continue
                if item.unauthenticated:
                    self._clients.pop(mac, None)
                    continue
                token = item.raw.get("token")
                if item.unauthenticated is False and isinstance(token, str) and token:
                    ssid = item.raw.get("ssid")
                    vid = item.raw.get("vid")
                    self._clients[mac] = LogoutClient(
                        token=token,
                        ssid=ssid if isinstance(ssid, str) and ssid else None,
                        vid=vid if isinstance(vid, int) and not isinstance(vid, bool) else None,
                    )
            for operation in update.client_operations:
                if operation.operation_code is ClientOperationCode.PORTAL_UNAUTH:
                    try:
                        self._clients.pop(MacAddress(operation.client_mac).value, None)
                    except ValueError:
                        continue


def mac_for_address(address: str, arp_table: str = ARP_TABLE) -> str | None:
    """The MAC of a neighbour from the kernel ARP table, or None."""
    try:
        lines = Path(arp_table).read_text(encoding="utf-8").splitlines()[1:]
    except OSError:
        return None
    for line in lines:
        fields = line.split()
        # IP address, HW type, Flags, HW address, Mask, Device
        if len(fields) >= 4 and fields[0] == address and fields[2] != "0x0":
            try:
                return MacAddress(fields[3]).value
            except ValueError:
                return None
    return None


def logout_redirect_url(
    controller_portal_base: str,
    *,
    client_mac: str,
    ap_mac: str,
    client: LogoutClient,
) -> str:
    """The controller's logout page for one guest."""
    query: list[tuple[str, str]] = [
        ("clientMac", MacAddress(client_mac).omada),
        ("apMac", MacAddress(ap_mac).omada),
    ]
    if client.ssid:
        query.append(("ssid", client.ssid))
    # No ``vid``: the controller compares it with the login record, which has
    # none for an AP guest, so even ``vid=0`` fails with "Failed to verify
    # logout info" (Observed: home, 6.3.0.112). An EAP does not send it.
    query.append(("cliToken", client.token))
    return f"{controller_portal_base.rstrip('/')}{LOGOUT_PATH}?{urlencode(query)}"


def controller_portal_base(
    controller_host: str | None, portal_ports: tuple[int | None, int | None]
) -> str | None:
    """``http://<controller>:<portal port>``, as for the login redirect."""
    host = (controller_host or "").strip()
    if not host:
        return None
    parsed = urlparse(host if "://" in host else f"//{host}")
    if not parsed.hostname:
        return None
    hostname = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
    # 8088 is the controller's default portal port; a Docker controller may
    # use another (18088 seen), which SYSTEM_NEGOTIATION carries.
    return f"http://{hostname}:{portal_ports[0] or 8088}"


# Open requests to the Log Out page. The page is one short GET, so a phone
# needs one or two. Any guest can open connections and leave them idle, and
# each one holds a thread in the agent.
LOGOUT_TIMEOUT_SECONDS = 10
MAX_REQUESTS = 32
MAX_REQUESTS_PER_GUEST = 4


class _LogoutHandler(BaseHTTPRequestHandler):
    server: _LogoutServer
    timeout = LOGOUT_TIMEOUT_SECONDS

    def do_GET(self) -> None:  # noqa: N802 (http.server API)
        if urlparse(self.path).path.rstrip("/") != LOGOUT_PATH:
            self._send(404, "Not found")
            return
        location = self.server.redirect_for(self.client_address[0])
        if location is None:
            self._send(
                503,
                "Log out is not available. Reconnect to the Wi-Fi and log in again.",
            )
            return
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _send(self, status: int, text: str) -> None:
        body = text.encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        # Guest addresses stay out of the log.
        return


class _LogoutServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: tuple[str, int], redirect_for: Callable[[str], str | None]) -> None:
        super().__init__(address, _LogoutHandler)
        self.redirect_for = redirect_for
        self._open: Counter[str] = Counter()
        self._open_lock = threading.Lock()

    def process_request(self, request: Any, client_address: Any) -> None:
        guest = client_address[0]
        with self._open_lock:
            full = self._open.total() >= MAX_REQUESTS or self._open[guest] >= MAX_REQUESTS_PER_GUEST
            if not full:
                self._open[guest] += 1
        if full:
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._closed(guest)
            raise

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        # However slowly a guest sends its request, the connection ends here.
        deadline = threading.Timer(LOGOUT_TIMEOUT_SECONDS, _hang_up, (request,))
        deadline.daemon = True
        deadline.start()
        try:
            super().process_request_thread(request, client_address)
        finally:
            deadline.cancel()
            self._closed(client_address[0])

    def _closed(self, guest: str) -> None:
        with self._open_lock:
            self._open[guest] -= 1
            if self._open[guest] <= 0:
                del self._open[guest]

    def handle_error(self, request: Any, client_address: Any) -> None:
        # A guest that hangs up is normal; the default prints its address.
        log.debug("Guest Log Out request ended early", exc_info=True)


def _hang_up(request: socket.socket) -> None:
    try:
        request.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass  # already closed


_SERVICES = {
    "firewall": ("/etc/init.d/firewall", "reload"),
    "dnsmasq": ("/etc/init.d/dnsmasq", "reload"),
    "opennds": ("/etc/init.d/opennds", "restart"),
}


class OpenWrtPortalLogout:
    """Command port: keeps guest tokens and the logout domain's DNS record."""

    def __init__(
        self,
        runner: CommandRunner | None = None,
        *,
        tokens: PortalLogoutTokens | None = None,
        ap_mac: str,
        controller_host: Callable[[], str | None] = lambda: None,
        portal_ports: Callable[[], tuple[int | None, int | None]] = lambda: (None, None),
        arp_table: str = ARP_TABLE,
        reload_note: Path | None = None,
    ) -> None:
        # Services that must still read their new config: name -> True. Kept
        # over an agent restart, when UCI already has what is wanted.
        self._note = OwedReloadNote(reload_note)
        self._owed = {name for name, due in self._note.load().items() if due and name in _SERVICES}
        # The start runs on its own thread, SETs on the session thread.
        self._lock = threading.RLock()
        self._runner = runner or SubprocessRunner()
        self.tokens = tokens or PortalLogoutTokens()
        self._ap_mac = ap_mac
        self._controller_host = controller_host
        self._portal_ports = portal_ports
        self._arp_table = arp_table
        self._gateway: str | None = None
        self._domain: str | None = None  # read from UCI first: the controller may not send it again
        self._server: _LogoutServer | None = None

    def redirect_for(self, address: str) -> str | None:
        mac = mac_for_address(address, self._arp_table)
        client = self.tokens.get(mac) if mac else None
        base = controller_portal_base(self._controller_host(), self._portal_ports())
        if mac is None or client is None or base is None:
            return None
        return logout_redirect_url(base, client_mac=mac, ap_mac=self._ap_mac, client=client)

    def start(self, gateway_interface: str, zone: str) -> PortalLogoutResult:
        """Set up DNS, firewall and openNDS for the guest network, then listen."""
        with self._lock:
            return self._start(gateway_interface, zone)

    def _start(self, gateway_interface: str, zone: str) -> PortalLogoutResult:
        gateway = interface_ipv4(self._runner, gateway_interface)
        if gateway is None:
            return PortalLogoutResult(
                applied=False,
                error=f"guest Log Out off: {gateway_interface} has no IPv4 address",
            )
        # First, before anything is written: on the uplink, the redirect below
        # would take the AP's own web page away from the LAN.
        opennds = OpenNdsPortalAdapter(self._runner, controller_host=self._controller_host)
        error = opennds.uplink_capture_error()
        if error is None and opennds.gateway_interface() != gateway_interface:
            error = f"openNDS works on {opennds.gateway_interface()}, not on {gateway_interface}"
        if error := error or opennds.guest_guard_error():
            return PortalLogoutResult(applied=False, error=f"guest Log Out off: {error}")
        self._gateway = gateway
        changed = False
        steps: tuple[Callable[[], PortalLogoutResult], ...] = (
            self._ensure_opennds,
            lambda: self._ensure_firewall(gateway, zone),
            lambda: self._ensure_dns(gateway),
        )
        for step in steps:
            result = step()
            changed = changed or result.changed
            if not result.applied:
                return PortalLogoutResult(applied=False, changed=changed, error=result.error)
        if self._server is None:
            try:
                self._server = _LogoutServer((gateway, LOGOUT_PORT), self.redirect_for)
            except OSError as exc:
                return PortalLogoutResult(
                    applied=False, changed=changed, error=f"guest Log Out listener: {exc}"
                )
            threading.Thread(
                target=self._server.serve_forever, name="portal-logout", daemon=True
            ).start()
            log.info("Guest Log Out: %s/portal/logout on %s", self._logout_domain(), gateway)
        return PortalLogoutResult(applied=True, changed=changed)

    def reconcile(
        self,
        update: ApplyDeviceConfigurationCommand,
        capabilities: PlatformCapabilities,
    ) -> PortalLogoutResult:
        self.tokens.record(update)
        domain = update.portal_logout_domain
        if domain is None:
            return PortalLogoutResult(applied=True)
        with self._lock:
            self._domain = domain
            if self._gateway is None:
                return PortalLogoutResult(applied=True)
            return self._ensure_dns(self._gateway)  # writes only what is different

    def tick(self) -> None:
        """Run a reload that failed again; called about once a minute."""
        with self._lock:
            if self._server is None:
                return  # start() is tried again by itself
            for service in sorted(self._owed):
                if error := self._run_service(service).error:
                    log.warning("Guest Log Out: %s", error)

    def _save_and_run(self, lines: list[str], service: str) -> PortalLogoutResult:
        """Save ``lines`` and let the service read them; only the service when there are none."""
        if not lines:
            return self._run_service(service) if service in self._owed else PortalLogoutResult(applied=True)
        due = service in self._owed
        self._owe(service, True)  # before the commit, in case the agent stops after it
        result = run_uci_batch(self._runner, lines)
        if result.returncode != 0:
            if not due and not maybe_committed_configs(result):
                self._owe(service, False)
            return PortalLogoutResult(
                applied=False, error=(result.stderr or result.stdout or "uci batch failed").strip()
            )
        return self._run_service(service)

    def _run_service(self, service: str) -> PortalLogoutResult:
        command = _SERVICES[service]
        done = self._runner.run(list(command))
        if done.returncode != 0:
            return PortalLogoutResult(
                applied=False, changed=True, error=(done.stderr or done.stdout or f"{command[0]} failed").strip()
            )
        self._owe(service, False)
        return PortalLogoutResult(applied=True, changed=True)

    def _owe(self, service: str, due: bool) -> None:
        (self._owed.add if due else self._owed.discard)(service)
        self._note.save({name: True for name in sorted(self._owed)})

    def _ensure_firewall(self, gateway: str, zone: str) -> PortalLogoutResult:
        wanted = {
            f"firewall.{FIREWALL_RULE_SECTION}": "rule",
            f"firewall.{FIREWALL_RULE_SECTION}.name": "Allow-Guest-Logout",
            f"firewall.{FIREWALL_RULE_SECTION}.src": zone,
            f"firewall.{FIREWALL_RULE_SECTION}.proto": "tcp",
            f"firewall.{FIREWALL_RULE_SECTION}.dest_port": str(LOGOUT_PORT),
            f"firewall.{FIREWALL_RULE_SECTION}.target": "ACCEPT",
            f"firewall.{FIREWALL_REDIRECT_SECTION}": "redirect",
            f"firewall.{FIREWALL_REDIRECT_SECTION}.name": "Guest-Logout",
            f"firewall.{FIREWALL_REDIRECT_SECTION}.src": zone,
            f"firewall.{FIREWALL_REDIRECT_SECTION}.proto": "tcp",
            f"firewall.{FIREWALL_REDIRECT_SECTION}.src_dip": gateway,
            f"firewall.{FIREWALL_REDIRECT_SECTION}.src_dport": "80",
            f"firewall.{FIREWALL_REDIRECT_SECTION}.dest_port": str(LOGOUT_PORT),
            f"firewall.{FIREWALL_REDIRECT_SECTION}.target": "DNAT",
        }
        return self._ensure_options("firewall", wanted, "firewall")

    def _logout_domain(self) -> str:
        if self._domain is None:
            saved = self._runner.run(["uci", "-q", "get", f"dhcp.{DNS_SECTION}.name"])
            self._domain = (saved.returncode == 0 and saved.stdout.strip()) or DEFAULT_LOGOUT_DOMAIN
        return self._domain

    def _ensure_dns(self, gateway: str) -> PortalLogoutResult:
        wanted = {
            f"dhcp.{DNS_SECTION}": "domain",
            f"dhcp.{DNS_SECTION}.name": self._logout_domain(),
            f"dhcp.{DNS_SECTION}.ip": gateway,
        }
        return self._ensure_options("dhcp", wanted, "dnsmasq")

    def _ensure_opennds(self) -> PortalLogoutResult:
        path = "opennds.@opennds[0].users_to_router"
        listed = _uci_list(self._runner, path)
        # DNS and DHCP plus the logout port, never SSH or HTTPS (see
        # ``guest_guard``). An empty list would mean openNDS's defaults.
        lines = users_to_router_lines(path, listed, (OPENNDS_LOGOUT_RULE,))
        if lines:
            lines.append("commit opennds")
        # A restart logs every guest out (Inferred), so this runs once, when
        # the rule is first added.
        return self._save_and_run(lines, "opennds")

    def _ensure_options(
        self, config: str, wanted: dict[str, str], service: str
    ) -> PortalLogoutResult:
        lines = []
        for path, value in wanted.items():
            current = self._runner.run(["uci", "-q", "get", path])
            if current.returncode != 0 or current.stdout.strip() != value:
                lines.append(f"set {path}='{value}'")
        if lines:
            lines.append(f"commit {config}")
        return self._save_and_run(lines, service)


def interface_ipv4(runner: CommandRunner, interface: str) -> str | None:
    result = runner.run(["ip", "-4", "-o", "addr", "show", "dev", interface])
    if result.returncode != 0:
        return None
    for line in result.stdout.splitlines():
        fields = line.split()
        if "inet" in fields:
            raw = fields[fields.index("inet") + 1]
            try:
                return str(ipaddress.ip_interface(raw).ip)
            except ValueError:
                continue
    return None


def firewall_zone_for_network(runner: CommandRunner, network: str) -> str | None:
    """The name of the firewall zone that holds ``network``, or None."""
    result = runner.run(["uci", "-q", "show", "firewall"])
    if result.returncode != 0:
        return None
    names: dict[str, str] = {}
    networks: dict[str, list[str]] = {}
    for line in result.stdout.splitlines():
        key, _, value = line.partition("=")
        parts = key.split(".")
        if len(parts) != 3:
            continue
        if parts[2] == "name":
            names[parts[1]] = value.strip("'")
        elif parts[2] == "network":
            networks[parts[1]] = [item for item in value.split("'") if item.strip()]
    for section, members in networks.items():
        if network in members and section in names:
            return names[section]
    return None


def _uci_list(runner: CommandRunner, path: str) -> list[str]:
    """Items of a uci list. ``uci get`` joins them with spaces, so read
    ``uci show``, which quotes each item: ``path='a b' 'c d'``."""
    result = runner.run(["uci", "-q", "show", path])
    if result.returncode != 0:
        return []
    _, _, value = result.stdout.strip().partition("=")
    return [item for item in value.split("'") if item.strip()]
