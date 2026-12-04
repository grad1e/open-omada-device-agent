"""The agent warns at startup when the AP still serves DHCP on its LAN.

A fresh OpenWrt device is a router with its own DHCP server. Used as an AP it
would hand out addresses next to the real router. The agent only warns and
never changes the DHCP settings.
"""
import pytest

from open_omada_device_agent.adapters.outbound.openwrt.bootstrap import (
    OpenWrtBootstrapConfig,
    OpenWrtStartupBootstrap,
)
from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.application.contracts import PlatformCapabilities

CAPS = PlatformCapabilities(platform="openwrt", has_uci=True, has_opennds=False)
CONFIG = OpenWrtBootstrapConfig(ensure_lan=False, ensure_opennds=False)

FRESH_LAN = """dhcp.@dnsmasq[0]=dnsmasq
dhcp.lan=dhcp
dhcp.lan.interface='lan'
dhcp.lan.start='100'
dhcp.lan.limit='150'
dhcp.lan.dhcpv4='server'
dhcp.lan.dhcpv6='server'
dhcp.lan.ra='server'
dhcp.wan=dhcp
dhcp.wan.interface='wan'
dhcp.wan.ignore='1'
"""


class Runner:
    def __init__(self, dhcp, enabled=("dnsmasq", "odhcpd")):
        self.dhcp = dhcp
        self.enabled = enabled
        self.calls = []

    def run(self, args, *, input_text=None):
        command = tuple(args)
        self.calls.append(command)
        if command == ("uci", "-q", "show", "dhcp"):
            return CommandResult(0 if self.dhcp is not None else 1, self.dhcp or "", "")
        if len(command) == 2 and command[1] == "enabled":
            name = command[0].rsplit("/", 1)[-1]
            return CommandResult(0 if name in self.enabled else 1, "", "")
        if command[:3] in (("uci", "-q", "get"), ("uci", "-q", "show")):
            return CommandResult(1, "", "")
        return CommandResult(0, "", "")


def _warnings(runner, config=CONFIG):
    result = OpenWrtStartupBootstrap(runner, config=config, sleep=lambda _: None).apply(CAPS)
    return [warning for warning in result.warnings if "serves" in warning]


def test_fresh_openwrt_lan_dhcp_server_is_reported():
    runner = Runner(FRESH_LAN)

    (warning,) = _warnings(runner)

    assert "serves DHCP, DHCPv6, IPv6 RA on its 'lan' network" in warning
    assert "uci set dhcp.lan.ignore='1'" in warning
    assert "/etc/init.d/dnsmasq restart; /etc/init.d/odhcpd restart" in warning


def test_warning_changes_nothing():
    runner = Runner(FRESH_LAN)

    _warnings(runner)

    assert not any(command[:3] == ("uci", "-q", "batch") for command in runner.calls)
    assert not any("set" in command or "commit" in command for command in runner.calls)


@pytest.mark.parametrize("value", ["1", "true", "yes", "on", "enabled"])
def test_ignored_lan_is_not_reported(value):
    runner = Runner(FRESH_LAN.replace("dhcp.lan.start='100'", f"dhcp.lan.ignore='{value}'"))

    assert _warnings(runner) == []


def test_dnsmasq_with_dhcpv4_disabled_does_not_serve_dhcp():
    # Observed: /etc/init.d/dnsmasq (OpenWrt 25.12.6) adds no DHCP range then.
    dhcp = "dhcp.lan=dhcp\ndhcp.lan.interface='lan'\ndhcp.lan.dhcpv4='disabled'\n"

    assert _warnings(Runner(dhcp, enabled=("dnsmasq",))) == []


def test_lab_ap_setup_is_not_reported():
    # Observed on the lab AP (OpenWrt 25.12.6) after docs/install-openwrt.md step 1.
    dhcp = "dhcp.lan=dhcp\ndhcp.lan.interface='lan'\ndhcp.lan.dhcpv4='disabled'\ndhcp.lan.ignore='1'\n"

    assert _warnings(Runner(dhcp)) == []


def test_disabled_services_are_not_reported():
    assert _warnings(Runner(FRESH_LAN, enabled=())) == []


def test_only_dnsmasq_reports_dhcp_only():
    dhcp = "dhcp.lan=dhcp\ndhcp.lan.interface='lan'\n"

    (warning,) = _warnings(Runner(dhcp, enabled=("dnsmasq",)))

    assert "serves DHCP on its 'lan' network" in warning
    # No odhcpd: the suggested commands leave it out.
    assert "odhcpd" not in warning
    assert "dhcpv6" not in warning
    assert warning.count("/etc/init.d/dnsmasq restart") == 1


def test_ipv6_only_is_reported():
    dhcp = "dhcp.lan=dhcp\ndhcp.lan.interface='lan'\ndhcp.lan.ra='server'\n"

    (warning,) = _warnings(Runner(dhcp, enabled=("odhcpd",)))

    assert "serves IPv6 RA on its 'lan'" in warning


def test_other_networks_are_not_reported():
    dhcp = "dhcp.guest=dhcp\ndhcp.guest.interface='guest'\n"

    assert _warnings(Runner(dhcp)) == []


def test_warning_shows_with_the_bootstrap_off():
    config = OpenWrtBootstrapConfig(enabled=False)

    (warning,) = _warnings(Runner(FRESH_LAN), config=config)

    assert "serves DHCP" in warning


def test_no_dhcp_config_is_not_reported():
    assert _warnings(Runner(None)) == []
