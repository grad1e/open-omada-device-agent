"""Guest Log Out: tokens, the redirect, the OpenWrt setup and the listener."""
from __future__ import annotations

import http.client
import socket
import threading
import time

import pytest

from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.adapters.outbound.openwrt import portal_logout
from open_omada_device_agent.adapters.outbound.openwrt.portal_logout import (
    OPENNDS_LOGOUT_RULE,
    LogoutClient,
    OpenWrtPortalLogout,
    PortalLogoutTokens,
    _LogoutServer,
    controller_portal_base,
    firewall_zone_for_network,
    logout_redirect_url,
    mac_for_address,
)
from open_omada_device_agent.application.commands import ApplyDeviceConfigurationCommand
from open_omada_device_agent.application.contracts import PlatformCapabilities
from open_omada_device_agent.contexts.clients.domain import ClientAuthConfig, ClientControlOperation

GUEST_MAC = "02:aa:bb:cc:dd:01"
AP_MAC = "02:aa:bb:cc:dd:02"
GUEST_IP = "10.77.0.23"
GATEWAY = "10.77.0.1"


def _login(token: str = "t0k3n") -> ApplyDeviceConfigurationCommand:
    return ApplyDeviceConfigurationCommand(
        sequence_id=1,
        config_version=None,
        config_version_inc=None,
        client_configs=(
            ClientAuthConfig(
                client_mac="02-AA-BB-CC-DD-01",
                unauthenticated=False,
                raw={"mac": "02-AA-BB-CC-DD-01", "rst": 1, "ssid": "Guest Test", "vid": 0, "token": token},
            ),
        ),
    )


def _arp(tmp_path, mac: str = GUEST_MAC, flags: str = "0x2") -> str:
    path = tmp_path / "arp"
    path.write_text(
        "IP address       HW type     Flags       HW address            Mask     Device\n"
        f"{GUEST_IP}       0x1         {flags}         {mac}     *        br-guest\n"
    )
    return str(path)


class FakeRunner:
    def __init__(self, options: dict[str, str] | None = None, firewall: str = "") -> None:
        self.options = dict(options or {})
        self.firewall = firewall
        self.options.setdefault("opennds.@opennds[0].gatewayinterface", "br-guest")
        self.uplink = "br-lan"
        self.guard = 'iifname != "br-guest" accept'
        self.calls: list[tuple[list[str], str | None]] = []

    def run(self, args, input_text=None):
        args = list(args)
        self.calls.append((args, input_text))
        if args[:3] == ["nft", "list", "table"]:
            return CommandResult(0, self.guard)
        if args[:4] == ["ip", "-4", "-o", "addr"]:
            return CommandResult(0, f"9: br-guest    inet {GATEWAY}/24 brd 10.77.0.255 scope global br-guest\n")
        if args == ["ip", "-4", "route", "show", "default"]:
            return CommandResult(0, f"default via 192.0.2.1 dev {self.uplink}\n" if self.uplink else "")
        if args[:3] == ["uci", "-q", "get"]:
            value = self.options.get(args[3])
            return CommandResult(0, value + "\n") if value is not None else CommandResult(1)
        if args[:3] == ["uci", "-q", "show"]:
            if args[3] == "firewall":
                return CommandResult(0, self.firewall)
            value = self.options.get(args[3])
            return CommandResult(0, f"{args[3]}={value}\n") if value is not None else CommandResult(1)
        if args[:3] == ["uci", "-q", "batch"]:
            for line in (input_text or "").splitlines():
                if line.startswith("set "):
                    path, _, value = line[4:].partition("=")
                    self.options[path] = value.strip("'")
                elif line.startswith("add_list "):
                    path, _, value = line[9:].partition("=")
                    old = self.options.get(path, "")
                    self.options[path] = f"{old} {value}".strip()
        return CommandResult(0)

    def batches(self) -> list[str]:
        return [text or "" for args, text in self.calls if args[:3] == ["uci", "-q", "batch"]]

    def ran(self, *command: str) -> bool:
        return any(args == list(command) for args, _ in self.calls)


def test_set_reads_the_logout_domain():
    update = parse_config_body({"controllerSetting": {"logoutDomain": "Logout.Example.Test."}})
    assert update.portal_logout_domain == "logout.example.test"
    assert "controllerSetting" in update.passive_keys


def test_set_ignores_a_logout_domain_that_is_not_a_host_name():
    for value in ("bad domain", "a/b", "", 5, "x" * 300):
        assert parse_config_body({"controllerSetting": {"logoutDomain": value}}).portal_logout_domain is None


def test_tokens_follow_login_logout_and_unauthorize():
    tokens = PortalLogoutTokens()
    tokens.record(_login())
    assert tokens.get(GUEST_MAC) == LogoutClient(token="t0k3n", ssid="Guest Test", vid=0)

    logged_out = ApplyDeviceConfigurationCommand(
        sequence_id=2,
        config_version=None,
        config_version_inc=None,
        client_configs=(ClientAuthConfig(client_mac=GUEST_MAC, unauthenticated=True, raw={"rst": 0}),),
    )
    tokens.record(logged_out)
    assert tokens.get(GUEST_MAC) is None

    tokens.record(_login())
    unauthorize = ApplyDeviceConfigurationCommand(
        sequence_id=3,
        config_version=None,
        config_version_inc=None,
        client_operations=(ClientControlOperation(client_mac=GUEST_MAC, operation=3),),
    )
    tokens.record(unauthorize)
    assert tokens.get(GUEST_MAC) is None


def test_redirect_carries_the_fields_the_controller_page_reads():
    url = logout_redirect_url(
        "http://192.0.2.10:18088",
        client_mac=GUEST_MAC,
        ap_mac=AP_MAC,
        client=LogoutClient(token="a+b/c", ssid="Guest Test", vid=0),
    )
    assert url == (
        "http://192.0.2.10:18088/portal/logout?clientMac=02-AA-BB-CC-DD-01"
        "&apMac=02-AA-BB-CC-DD-02&ssid=Guest+Test&cliToken=a%2Bb%2Fc"
    )


def test_controller_portal_base_uses_the_negotiated_port():
    assert controller_portal_base("192.0.2.10", (18088, 18843)) == "http://192.0.2.10:18088"
    assert controller_portal_base("192.0.2.10", (None, None)) == "http://192.0.2.10:8088"
    assert controller_portal_base(None, (None, None)) is None


def test_mac_for_address_reads_the_arp_table(tmp_path):
    assert mac_for_address(GUEST_IP, _arp(tmp_path)) == GUEST_MAC
    assert mac_for_address("10.77.0.99", _arp(tmp_path)) is None
    # Flags 0x0: an incomplete entry, no MAC yet.
    assert mac_for_address(GUEST_IP, _arp(tmp_path, flags="0x0")) is None


def test_redirect_for_needs_a_known_guest(tmp_path):
    logout = OpenWrtPortalLogout(
        FakeRunner(),
        ap_mac=AP_MAC,
        controller_host=lambda: "192.0.2.10",
        portal_ports=lambda: (18088, None),
        arp_table=_arp(tmp_path),
    )
    assert logout.redirect_for(GUEST_IP) is None
    logout.reconcile(_login(), PlatformCapabilities(platform="openwrt"))
    assert logout.redirect_for(GUEST_IP).startswith("http://192.0.2.10:18088/portal/logout?clientMac=02-AA")


def test_start_sets_up_firewall_opennds_and_dns_once():
    runner = FakeRunner()
    logout = OpenWrtPortalLogout(runner, ap_mac=AP_MAC)
    logout._server = object()  # do not bind a socket in this test
    result = logout.start("br-guest", "guest")
    assert result.applied and result.changed

    options = runner.options
    assert options["firewall.openomada_guest_logout_dnat.src_dip"] == GATEWAY
    assert options["firewall.openomada_guest_logout_dnat.src_dport"] == "80"
    assert options["firewall.openomada_guest_logout_dnat.dest_port"] == "2080"
    assert options["firewall.openomada_guest_logout.src"] == "guest"
    assert options["dhcp.openomada_logout.name"] == "portal.tplink.net"
    assert options["dhcp.openomada_logout.ip"] == GATEWAY
    rules = "\n".join(runner.batches())
    # Setting the list replaces openNDS's defaults. Guests get DNS and DHCP,
    # not the AP's SSH or HTTPS.
    assert "users_to_router='allow udp port 53'" in rules
    assert "users_to_router='allow udp port 67'" in rules
    assert "allow tcp port 22" not in rules
    assert "allow tcp port 443" not in rules
    assert f"users_to_router='{OPENNDS_LOGOUT_RULE}'" in rules
    assert runner.ran("/etc/init.d/opennds", "restart")
    assert runner.ran("/etc/init.d/firewall", "reload")
    assert runner.ran("/etc/init.d/dnsmasq", "reload")

    # Second start: everything is in place, nothing is written or restarted.
    runner.options["opennds.@opennds[0].users_to_router"] = (
        f"'allow udp port 53' 'allow udp port 67' '{OPENNDS_LOGOUT_RULE}'"
    )
    runner.calls.clear()
    again = logout.start("br-guest", "guest")
    assert again.applied and not again.changed
    assert runner.batches() == []


def test_existing_users_to_router_list_only_gets_the_logout_port():
    runner = FakeRunner({"opennds.@opennds[0].users_to_router": "'allow udp port 53' 'allow udp port 67'"})
    logout = OpenWrtPortalLogout(runner, ap_mac=AP_MAC)
    logout._server = object()
    logout.start("br-guest", "guest")
    rules = "\n".join(runner.batches())
    assert "allow tcp port 22" not in rules
    assert f"users_to_router='{OPENNDS_LOGOUT_RULE}'" in rules


def test_an_old_list_loses_ssh_and_https():
    runner = FakeRunner(
        {
            "opennds.@opennds[0].users_to_router": (
                "'allow udp port 53' 'allow udp port 67' 'allow tcp port 22' "
                f"'allow tcp port 443' '{OPENNDS_LOGOUT_RULE}'"
            )
        }
    )
    logout = OpenWrtPortalLogout(runner, ap_mac=AP_MAC)
    logout._server = object()
    logout.start("br-guest", "guest")
    rules = "\n".join(runner.batches())
    assert "del_list opennds.@opennds[0].users_to_router='allow tcp port 22'" in rules
    assert "del_list opennds.@opennds[0].users_to_router='allow tcp port 443'" in rules
    assert "add_list" not in rules


def test_a_new_logout_domain_updates_the_dns_record():
    runner = FakeRunner()
    logout = OpenWrtPortalLogout(runner, ap_mac=AP_MAC)
    logout._server = object()
    logout.start("br-guest", "guest")
    runner.calls.clear()
    update = parse_config_body({"controllerSetting": {"logoutDomain": "logout.example.test"}})
    result = logout.reconcile(update, PlatformCapabilities(platform="openwrt"))
    assert result.applied and result.changed
    assert runner.options["dhcp.openomada_logout.name"] == "logout.example.test"
    assert runner.ran("/etc/init.d/dnsmasq", "reload")


def test_firewall_zone_for_network():
    firewall = (
        "firewall.@zone[0]=zone\n"
        "firewall.@zone[0].name='lan'\n"
        "firewall.@zone[0].network='lan'\n"
        "firewall.openomada_guest=zone\n"
        "firewall.openomada_guest.name='guest'\n"
        "firewall.openomada_guest.network='guest' 'guest6'\n"
    )
    runner = FakeRunner(firewall=firewall)
    assert firewall_zone_for_network(runner, "guest") == "guest"
    assert firewall_zone_for_network(runner, "guest6") == "guest"
    assert firewall_zone_for_network(runner, "wan") is None


def _get(server: _LogoutServer, path: str) -> http.client.HTTPResponse:
    connection = http.client.HTTPConnection(*server.server_address, timeout=5)
    connection.request("GET", path)
    return connection.getresponse()


def test_listener_redirects_known_guests_and_refuses_others():
    targets = {"127.0.0.1": "http://192.0.2.10:18088/portal/logout?cliToken=x"}
    server = _LogoutServer(("127.0.0.1", 0), targets.get)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        response = _get(server, "/portal/logout")
        assert response.status == 302
        assert response.getheader("Location") == targets["127.0.0.1"]

        assert _get(server, "/other").status == 404

        targets.clear()
        assert _get(server, "/portal/logout").status == 503
    finally:
        server.shutdown()
        server.server_close()


def test_opennds_on_the_uplink_is_never_started_for_log_out():
    runner = FakeRunner({"opennds.@opennds[0].gatewayinterface": "br-lan"})
    result = OpenWrtPortalLogout(runner, ap_mac=AP_MAC).start("br-lan", "guest")
    assert not result.applied
    assert "guest Log Out off" in result.error
    assert not runner.ran("/etc/init.d/opennds", "restart")
    assert runner.batches() == []  # the firewall neither


ALLOWED = f"'allow udp port 53' 'allow udp port 67' '{OPENNDS_LOGOUT_RULE}'"


@pytest.mark.parametrize("listed", ["", ALLOWED])
def test_nothing_is_written_while_the_uplink_is_not_known(listed):
    runner = FakeRunner({"opennds.@opennds[0].users_to_router": listed} if listed else None)
    runner.uplink = ""
    result = OpenWrtPortalLogout(runner, ap_mac=AP_MAC).start("br-guest", "guest")
    assert not result.applied and "guest Log Out off" in result.error
    assert runner.batches() == []


def test_nothing_is_written_when_opennds_works_on_another_bridge():
    runner = FakeRunner({"opennds.@opennds[0].users_to_router": ALLOWED})
    result = OpenWrtPortalLogout(runner, ap_mac=AP_MAC).start("br-other", "guest")
    assert not result.applied and "not on br-other" in result.error
    assert runner.batches() == []


def test_nothing_is_written_without_the_guest_guard():
    runner = FakeRunner({"opennds.@opennds[0].users_to_router": ALLOWED})
    runner.guard = 'iifname != "br-old" accept'
    result = OpenWrtPortalLogout(runner, ap_mac=AP_MAC).start("br-guest", "guest")
    assert not result.applied and "keep guests off the AP" in result.error
    assert runner.batches() == []


def test_all_guests_together_have_a_limit(monkeypatch):
    monkeypatch.setattr(portal_logout, "MAX_REQUESTS", 2)
    server = _serving(monkeypatch)
    idle = [socket.create_connection(server.server_address, timeout=5) for _ in range(2)]
    try:
        with socket.create_connection(server.server_address, timeout=5) as third:
            assert third.recv(1) == b""  # closed at once, below the limit per guest
    finally:
        for connection in idle:
            connection.close()
        server.shutdown()
        server.server_close()


def _serving(monkeypatch, timeout=10):
    monkeypatch.setattr(portal_logout, "LOGOUT_TIMEOUT_SECONDS", timeout)
    server = _LogoutServer(("127.0.0.1", 0), lambda _address: None)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def test_one_guest_cannot_hold_more_than_a_few_connections(monkeypatch):
    server = _serving(monkeypatch)
    idle = [socket.create_connection(server.server_address, timeout=5) for _ in range(4)]
    try:
        with socket.create_connection(server.server_address, timeout=5) as fifth:
            assert fifth.recv(1) == b""  # closed at once
        assert server._open.total() == 4
    finally:
        for connection in idle:
            connection.close()
        server.shutdown()
        server.server_close()
    for _ in range(100):
        if not server._open:
            break
        time.sleep(0.02)
    assert not server._open


def test_a_request_sent_a_byte_at_a_time_is_cut_off(monkeypatch):
    server = _serving(monkeypatch, timeout=0.3)
    started = time.monotonic()
    try:
        with socket.create_connection(server.server_address, timeout=0.05) as slow:
            ended = False
            while not ended and time.monotonic() - started < 5:
                try:
                    slow.sendall(b"G")
                    ended = slow.recv(1) == b""
                except TimeoutError:
                    continue
                except OSError:
                    ended = True
        assert ended
        assert time.monotonic() - started < 2
    finally:
        server.shutdown()
        server.server_close()


class _FailingServices(FakeRunner):
    """UCI works; the services named in ``failing`` do not reload."""

    def __init__(self, *failing: str) -> None:
        super().__init__()
        self.failing = set(failing)

    def run(self, args, input_text=None):
        result = super().run(args, input_text=input_text)
        if args[0].startswith("/etc/init.d/") and args[0].rsplit("/", 1)[1] in self.failing:
            return CommandResult(1, "", "busy")
        return result

    def count(self, service: str) -> int:
        return sum(args[0] == f"/etc/init.d/{service}" for args, _ in self.calls)


@pytest.fixture
def no_listener(monkeypatch):
    class Server:
        def __init__(self, *args):
            pass

        def serve_forever(self):
            pass

    monkeypatch.setattr(portal_logout, "_LogoutServer", Server)


@pytest.mark.parametrize("service", ["firewall", "dnsmasq", "opennds"])
@pytest.mark.parametrize("restarted", [False, True])
def test_a_service_that_did_not_read_its_config_is_tried_again(tmp_path, no_listener, service, restarted):
    runner = _FailingServices(service)
    note = tmp_path / "run" / "logout.json"
    logout = OpenWrtPortalLogout(runner, ap_mac=AP_MAC, reload_note=note)
    assert not logout.start("br-guest", "guest").applied
    if restarted:
        logout = OpenWrtPortalLogout(runner, ap_mac=AP_MAC, reload_note=note)
    assert not logout.start("br-guest", "guest").applied  # UCI has it already, the service does not

    runner.failing.clear()
    assert logout.start("br-guest", "guest").applied
    assert runner.count(service) == 3
    assert not note.exists()
    assert logout.start("br-guest", "guest").applied
    assert runner.count(service) == 3  # no more than needed: an openNDS restart logs guests out


def test_a_domain_change_dnsmasq_did_not_read_is_tried_again(no_listener):
    runner = _FailingServices()
    logout = OpenWrtPortalLogout(runner, ap_mac=AP_MAC)
    assert logout.start("br-guest", "guest").applied
    runner.failing.add("dnsmasq")
    change = parse_config_body({"configVersionInc": 1, "controllerSetting": {"logoutDomain": "logout.example.test"}})
    caps = PlatformCapabilities("openwrt")
    assert not logout.reconcile(change, caps).applied
    assert not logout.reconcile(change, caps).applied  # the same domain again is no success yet
    runner.failing.clear()
    logout.tick()
    count = runner.count("dnsmasq")
    assert logout.reconcile(change, caps).applied
    logout.tick()
    assert runner.count("dnsmasq") == count


@pytest.mark.parametrize("code", [1, 127])
def test_a_logout_config_that_never_got_to_uci_owes_no_reload(tmp_path, no_listener, code):
    class Full(FakeRunner):
        def run(self, args, input_text=None):
            if args[:3] == ["uci", "-q", "batch"]:
                self.calls.append((list(args), input_text))
                return CommandResult(code, "", "no space")
            return super().run(args, input_text=input_text)

    note = tmp_path / "run" / "logout.json"
    logout = OpenWrtPortalLogout(Full(), ap_mac=AP_MAC, reload_note=note)
    assert "no space" in logout.start("br-guest", "guest").error
    # When nobody can tell, a restart too many is the safer choice.
    assert logout._owed == (set() if code == 127 else {"opennds"})
    assert note.exists() is (code == 1)


def test_a_domain_that_was_not_saved_is_saved_when_it_comes_again(no_listener):
    class Full(FakeRunner):
        full = False

        def run(self, args, input_text=None):
            if self.full and args[:3] == ["uci", "-q", "batch"]:
                return CommandResult(127, "", "no memory")
            return super().run(args, input_text=input_text)

    runner = Full()
    logout = OpenWrtPortalLogout(runner, ap_mac=AP_MAC)
    assert logout.start("br-guest", "guest").applied
    change = parse_config_body({"configVersionInc": 1, "controllerSetting": {"logoutDomain": "logout.example.test"}})
    runner.full = True
    assert not logout.reconcile(change, PlatformCapabilities("openwrt")).applied
    runner.full = False
    assert logout.reconcile(change, PlatformCapabilities("openwrt")).applied
    assert runner.options["dhcp.openomada_logout.name"] == "logout.example.test"


def test_a_restart_keeps_the_logout_domain_the_controller_sent(no_listener):
    runner = FakeRunner()
    first = OpenWrtPortalLogout(runner, ap_mac=AP_MAC)
    assert first.start("br-guest", "guest").applied
    change = parse_config_body({"configVersionInc": 1, "controllerSetting": {"logoutDomain": "logout.example.test"}})
    assert first.reconcile(change, PlatformCapabilities("openwrt")).applied

    assert OpenWrtPortalLogout(runner, ap_mac=AP_MAC).start("br-guest", "guest").applied  # the agent restarted
    assert runner.options["dhcp.openomada_logout.name"] == "logout.example.test"
