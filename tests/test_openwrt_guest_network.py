"""The startup bootstrap builds a routed guest network for portal SSIDs."""
from dataclasses import dataclass, field

import pytest

from open_omada_device_agent import config
from open_omada_device_agent.adapters.outbound.openwrt.bootstrap import (
    OpenWrtBootstrapConfig,
    OpenWrtStartupBootstrap,
)
from open_omada_device_agent.bootstrap.settings import AgentSettings
from open_omada_device_agent.openwrt import CommandResult
from open_omada_device_agent.platform_capabilities import PlatformCapabilities

ROUTE = ("ip", "-4", "route", "show", "default")
ADDRS = ("ip", "-4", "-o", "addr", "show")
LAN_FIREWALL = (
    "firewall.@zone[0]=zone\n"
    "firewall.@zone[0].name='lan'\n"
    "firewall.@zone[0].network='lan'\n"
    "firewall.@zone[1]=zone\n"
    "firewall.@zone[1].name='wan'\n"
    "firewall.@zone[1].network='wan' 'wan6'\n"
)


@dataclass
class Runner:
    """Answers commands from a table; a list answers in turn, keeping the last."""

    responses: dict = field(default_factory=dict)
    calls: list = field(default_factory=list)

    def run(self, args, *, input_text=None):
        command = tuple(args)
        self.calls.append((command, input_text))
        answer = self.responses.get(command)
        if isinstance(answer, list):
            return answer.pop(0) if len(answer) > 1 else answer[0]
        if answer is not None:
            return answer
        if command[:3] in (("uci", "-q", "get"), ("uci", "-q", "show")):
            return CommandResult(returncode=1)
        return CommandResult(returncode=0)


def _ok(stdout=""):
    return CommandResult(returncode=0, stdout=stdout)


def _runner(extra=None):
    responses = {
        ROUTE: _ok("default via 192.0.2.1 dev br-lan\n"),
        ADDRS: _ok(
            "1: lo    inet 127.0.0.1/8 scope host lo\n"
            "5: br-lan    inet 192.0.2.20/24 brd 192.0.2.255 scope global br-lan\n"
        ),
        ("uci", "-q", "show", "firewall"): _ok(LAN_FIREWALL),
    }
    responses.update(extra or {})
    return Runner(responses=responses)


def _bootstrap(runner, **overrides):
    values = {"ensure_lan": False, "ensure_guest": True}
    values.update(overrides)
    return OpenWrtStartupBootstrap(
        runner, config=OpenWrtBootstrapConfig(**values), sleep=lambda _: None
    )


def _caps():
    return PlatformCapabilities(platform="openwrt", has_uci=True, has_opennds=False)


def _batch(runner, name):
    for command, text in runner.calls:
        if command == ("uci", "-q", "batch") and f"commit {name}\n" in (text or ""):
            return text
    return ""


def test_builds_guest_bridge_dhcp_and_firewall():
    runner = _runner()

    result = _bootstrap(runner).apply(_caps())

    assert result.changed is True
    assert result.warnings == ()
    network = _batch(runner, "network")
    assert "set network.openomada_guest_dev=device" in network
    assert "set network.openomada_guest_dev.name='br-guest'" in network
    assert "set network.openomada_guest_dev.bridge_empty='1'" in network
    assert "set network.guest=interface" in network
    assert "set network.guest.device='br-guest'" in network
    assert "set network.guest.ipaddr='10.77.0.1/24'" in network
    dhcp = _batch(runner, "dhcp")
    assert "set dhcp.guest.interface='guest'" in dhcp
    firewall = _batch(runner, "firewall")
    assert "set firewall.openomada_guest.input='REJECT'" in firewall
    assert "set firewall.openomada_guest.forward='REJECT'" in firewall
    assert "set firewall.openomada_guest_fwd.dest='lan'" in firewall
    assert "set firewall.openomada_guest_nat.src='lan'" in firewall
    assert "set firewall.openomada_guest_nat.src_ip='10.77.0.0/24'" in firewall
    assert "set firewall.openomada_guest_nat.target='MASQUERADE'" in firewall
    assert "set firewall.openomada_guest_portal.dest_port='2050'" in firewall
    assert "set firewall.openomada_guest_dhcp.dest_port='67-68'" in firewall
    assert "set firewall.openomada_guest_dns.dest_port='53'" in firewall
    # The LAN zone itself is never changed.
    assert "@zone[0]" not in firewall
    reloads = [c for c, _ in runner.calls if c[0].startswith("/etc/init.d/")]
    assert reloads == [
        ("/etc/init.d/network", "reload"),
        ("/etc/init.d/dnsmasq", "reload"),
        ("/etc/init.d/firewall", "reload"),
    ]


def test_off_by_default():
    runner = _runner()

    OpenWrtStartupBootstrap(
        runner, config=OpenWrtBootstrapConfig(ensure_lan=False), sleep=lambda _: None
    ).apply(_caps())

    assert _batch(runner, "network") == ""
    assert _batch(runner, "firewall") == ""


def test_uses_the_configured_subnet_and_portal_port():
    runner = _runner()

    _bootstrap(runner, guest_ipaddr="172.31.9.1/25", opennds_gateway_port=2060).apply(
        _caps()
    )

    assert "set network.guest.ipaddr='172.31.9.1/25'" in _batch(runner, "network")
    firewall = _batch(runner, "firewall")
    assert "src_ip='172.31.9.0/25'" in firewall
    assert "set firewall.openomada_guest_portal.dest_port='2060'" in firewall


@pytest.mark.parametrize(
    ("overrides", "extra", "reason"),
    [
        ({}, {ROUTE: _ok("")}, "uplink is unknown"),
        ({"guest_ipaddr": "192.0.2.1/24"}, {}, "overlaps 192.0.2.20/24 on br-lan"),
        ({"guest_ipaddr": "not-an-ip"}, {}, "is not an IPv4"),
        ({"guest_ipaddr": "10.77.0.1/31"}, {}, "/30 or shorter"),
        ({"guest_bridge": "br-lan"}, {}, "would be the LAN"),
        ({"guest_interface": "lan"}, {}, "would be the LAN"),
        ({}, {("uci", "-q", "show", "firewall"): _ok("")}, "no firewall zone"),
        (
            {},
            {
                ("uci", "-q", "get", "network.guest"): _ok("interface\n"),
                ("uci", "-q", "get", "network.guest.device"): _ok("br-wlan\n"),
            },
            "already exists on br-wlan",
        ),
    ],
)
def test_refuses_unsafe_setups_without_changes(overrides, extra, reason):
    runner = _runner(extra)

    result = _bootstrap(runner, **overrides).apply(_caps())

    assert any(reason in warning for warning in result.warnings), result.warnings
    assert _batch(runner, "network") == ""
    assert _batch(runner, "firewall") == ""


def test_reuses_an_existing_guest_bridge_and_zone():
    runner = _runner(
        {
            ("uci", "-q", "show", "network"): _ok(
                "network.br_guest=device\nnetwork.br_guest.name='br-guest'\n"
            ),
            ("uci", "-q", "show", "firewall"): _ok(
                LAN_FIREWALL
                + "firewall.guest=zone\nfirewall.guest.name='guest'\n"
                + "firewall.guest.network='guest'\n"
            ),
        }
    )

    _bootstrap(runner).apply(_caps())

    network = _batch(runner, "network")
    assert "openomada_guest_dev" not in network
    assert "set network.br_guest.bridge_empty='1'" in network
    firewall = _batch(runner, "firewall")
    assert "set firewall.openomada_guest=zone" not in firewall
    assert "set firewall.guest.input='REJECT'" in firewall


def test_removes_what_it_created_when_the_uplink_disappears():
    runner = _runner({ROUTE: [_ok("default via 192.0.2.1 dev br-lan\n"), _ok("")]})

    result = _bootstrap(runner).apply(_caps())

    assert any("removed again" in warning for warning in result.warnings)
    deletes = "".join(
        text or "" for command, text in runner.calls if command == ("uci", "-q", "batch")
    )
    for section in (
        "network.openomada_guest_dev",
        "network.guest",
        "dhcp.guest",
        "firewall.openomada_guest",
        "firewall.openomada_guest_nat",
        "firewall.openomada_guest_portal",
    ):
        assert f"delete {section}\n" in deletes


def test_settings_point_portal_ssids_at_the_guest_network(monkeypatch):
    monkeypatch.setattr(config, "OPENWRT_BOOTSTRAP_GUEST", True)
    monkeypatch.setattr(config, "PORTAL_NETWORK", "")
    monkeypatch.setattr(config, "OPENNDS_INTERFACE", "")

    settings = AgentSettings.from_environment()

    assert settings.portal_network == "guest"
    assert settings.opennds_interface == "br-guest"
    assert settings.openwrt_bootstrap_guest is True


def test_explicit_portal_settings_win(monkeypatch):
    monkeypatch.setattr(config, "OPENWRT_BOOTSTRAP_GUEST", True)
    monkeypatch.setattr(config, "PORTAL_NETWORK", "hotspot")
    monkeypatch.setattr(config, "OPENNDS_INTERFACE", "br-hotspot")

    settings = AgentSettings.from_environment()

    assert settings.portal_network == "hotspot"
    assert settings.opennds_interface == "br-hotspot"


def test_settings_unchanged_when_off(monkeypatch):
    monkeypatch.setattr(config, "OPENWRT_BOOTSTRAP_GUEST", False)
    monkeypatch.setattr(config, "PORTAL_NETWORK", "")
    monkeypatch.setattr(config, "OPENNDS_INTERFACE", "")

    settings = AgentSettings.from_environment()

    assert settings.portal_network == ""
    assert settings.opennds_interface == ""
