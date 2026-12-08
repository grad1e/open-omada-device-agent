"""The startup bootstrap builds a routed guest network for portal SSIDs."""
import re
from dataclasses import dataclass, field

import pytest

from open_omada_device_agent.adapters.outbound.openwrt.bootstrap import (
    OpenWrtBootstrapConfig,
    OpenWrtStartupBootstrap,
)
from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.application.contracts import PlatformCapabilities

ROUTE = ("ip", "-4", "route", "show", "default")
ADDRS = ("ip", "-4", "-o", "addr", "show")
LAN_ZONES = {
    "firewall.lan_zone": "zone",
    "firewall.lan_zone.name": "lan",
    "firewall.lan_zone.network": "lan",
    "firewall.wan_zone": "zone",
    "firewall.wan_zone.name": "wan",
    "firewall.wan_zone.network": "wan wan6",
}


def _ok(stdout=""):
    return CommandResult(returncode=0, stdout=stdout)


@dataclass
class Uci:
    """A small in-memory uci plus fixed answers for other commands.

    A list answer is used in turn, keeping the last one.
    """

    state: dict = field(default_factory=dict)
    responses: dict = field(default_factory=dict)
    fail_commit: set = field(default_factory=set)
    # Real uci: a commit that cannot write exits 0 and leaves the changes staged.
    silent_fail_commit: set = field(default_factory=set)
    staged: set = field(default_factory=set)
    calls: list = field(default_factory=list)

    def run(self, args, *, input_text=None):
        command = tuple(args)
        self.calls.append((command, input_text))
        answer = self.responses.get(command)
        if isinstance(answer, list):
            return answer.pop(0) if len(answer) > 1 else answer[0]
        if answer is not None:
            return answer
        if command[:3] == ("uci", "-q", "get"):
            value = self.state.get(command[3])
            return _ok(value + "\n") if value is not None else CommandResult(returncode=1)
        if command[:3] == ("uci", "-q", "show"):
            prefix = command[3] + "."
            lines = []
            for key, value in self.state.items():
                if key.startswith(prefix):
                    shown = value if key.count(".") == 1 else " ".join(
                        f"'{part}'" for part in value.split()
                    )
                    lines.append(f"{key}={shown}")
            return _ok("\n".join(lines) + "\n") if lines else CommandResult(returncode=1)
        if command == ("uci", "-q", "batch"):
            return self._batch(input_text or "")
        if command[:2] == ("uci", "changes"):
            return _ok(f"{command[2]}.staged='1'\n" if command[2] in self.staged else "")
        if command[:2] == ("uci", "revert"):
            self.staged.discard(command[2])
        return _ok()

    def _batch(self, text):
        pending = dict(self.state)
        for line in text.splitlines():
            if line.startswith("commit "):
                if line.split()[1] in self.fail_commit:
                    return CommandResult(returncode=1, stderr="uci: I/O error")
                if line.split()[1] in self.silent_fail_commit:
                    self.staged.add(line.split()[1])
                    return CommandResult(returncode=0, stderr="uci: I/O error")
                continue
            if line.startswith("delete "):
                path = line.split()[1]
                for key in [k for k in pending if k == path or k.startswith(path + ".")]:
                    del pending[key]
                continue
            match = re.match(r"^set ([^=]+)=(.*)$", line)
            assert match, line
            pending[match.group(1)] = match.group(2).strip("'")
        self.state = pending
        return _ok()

    def batches(self, config=None):
        return [
            text
            for command, text in self.calls
            if command == ("uci", "-q", "batch")
            and (config is None or f"commit {config}\n" in (text or ""))
        ]

    def reloads(self):
        return [c for c, _ in self.calls if c[0].startswith("/etc/init.d/")]


def _uci(state=None, responses=None, **kwargs):
    base = dict(LAN_ZONES)
    base.update(state or {})
    answers = {
        ROUTE: _ok("default via 192.0.2.1 dev br-lan\n"),
        ADDRS: _ok(
            "1: lo    inet 127.0.0.1/8 scope host lo\n"
            "5: br-lan    inet 192.0.2.20/24 brd 192.0.2.255 scope global br-lan\n"
        ),
        ("ip", "-4", "route", "get", "192.0.2.50"): _ok(
            "192.0.2.50 dev br-lan src 192.0.2.20\n"
        ),
    }
    answers.update(responses or {})
    return Uci(state=base, responses=answers, **kwargs)


def _bootstrap(runner, controller="192.0.2.50", **overrides):
    values = {"ensure_lan": False, "ensure_guest": True}
    values.update(overrides)
    return OpenWrtStartupBootstrap(
        runner,
        config=OpenWrtBootstrapConfig(**values),
        sleep=lambda _: None,
        controller_host=lambda: controller,
    )


def _caps():
    return PlatformCapabilities(platform="openwrt", has_uci=True, has_opennds=False)


def test_builds_guest_bridge_dhcp_and_firewall():
    runner = _uci()
    bootstrap = _bootstrap(runner)

    result = bootstrap.apply(_caps())

    assert result.changed is True
    assert result.warnings == ()
    state = runner.state
    assert state["network.openomada_guest_dev"] == "device"
    assert state["network.openomada_guest_dev.name"] == "br-guest"
    assert state["network.openomada_guest_dev.bridge_empty"] == "1"
    assert state["network.guest.device"] == "br-guest"
    assert state["network.guest.ipaddr"] == "10.77.0.1/24"
    assert state["dhcp.guest.interface"] == "guest"
    assert state["firewall.openomada_guest.input"] == "REJECT"
    assert state["firewall.openomada_guest.forward"] == "REJECT"
    assert state["firewall.openomada_guest_fwd.dest"] == "lan"
    assert state["firewall.openomada_guest_nat.src"] == "lan"
    assert state["firewall.openomada_guest_nat.src_ip"] == "10.77.0.0/24"
    assert state["firewall.openomada_guest_nat.target"] == "MASQUERADE"
    assert state["firewall.openomada_guest_portal.dest_port"] == "2050"
    assert state["firewall.openomada_guest_dhcp.dest_port"] == "67-68"
    assert state["firewall.openomada_guest_dns.dest_port"] == "53"
    # The LAN zone itself is never changed.
    assert {k: v for k, v in state.items() if k.startswith("firewall.lan_zone")} == {
        k: v for k, v in LAN_ZONES.items() if k.startswith("firewall.lan_zone")
    }
    assert runner.reloads() == [
        ("/etc/init.d/network", "reload"),
        ("/etc/init.d/dnsmasq", "reload"),
        ("/etc/init.d/firewall", "reload"),
    ]
    assert bootstrap.portal_network() == "guest"
    assert bootstrap.opennds_interface() == "br-guest"


def test_second_start_changes_nothing():
    runner = _uci()
    _bootstrap(runner).apply(_caps())
    runner.calls.clear()

    bootstrap = _bootstrap(runner)
    result = bootstrap.apply(_caps())

    assert result.changed is False
    assert result.warnings == ()
    assert runner.batches() == []
    assert runner.reloads() == []
    assert bootstrap.portal_network() == "guest"


def test_off_by_default():
    runner = _uci()
    bootstrap = OpenWrtStartupBootstrap(
        runner, config=OpenWrtBootstrapConfig(ensure_lan=False), sleep=lambda _: None
    )

    bootstrap.apply(_caps())

    assert runner.batches() == []
    assert bootstrap.portal_network() == ""
    assert bootstrap.opennds_interface() == "br-lan"


def test_uses_the_configured_subnet_and_portal_port():
    runner = _uci()

    _bootstrap(runner, guest_ipaddr="172.31.8.1/22", opennds_gateway_port=2060).apply(_caps())

    assert runner.state["network.guest.ipaddr"] == "172.31.8.1/22"
    assert runner.state["firewall.openomada_guest_nat.src_ip"] == "172.31.8.0/22"
    assert runner.state["firewall.openomada_guest_portal.dest_port"] == "2060"


@pytest.mark.parametrize(
    ("overrides", "controller", "extra", "reason"),
    [
        ({}, None, {ROUTE: _ok("")}, "uplink is unknown"),
        ({"guest_ipaddr": "192.0.2.1/24"}, None, {}, "overlaps 192.0.2.20/24 on br-lan"),
        ({"guest_ipaddr": "not-an-ip"}, None, {}, "is not an IPv4"),
        ({"guest_ipaddr": "10.77.0.1/25"}, None, {}, "/24 or shorter"),
        ({"guest_bridge": "br-lan"}, None, {}, "would be the LAN"),
        ({"guest_interface": "lan"}, None, {}, "would be the LAN"),
        ({}, "10.77.0.5", {}, "controller 10.77.0.5 is inside 10.77.0.0/24"),
    ],
)
def test_refuses_unsafe_setups_without_changes(overrides, controller, extra, reason):
    runner = _uci(responses=extra)
    bootstrap = _bootstrap(runner, controller=controller, **overrides)

    result = bootstrap.apply(_caps())

    assert any(reason in warning for warning in result.warnings), result.warnings
    assert runner.batches() == []
    assert bootstrap.portal_network() == ""


def test_refused_build_keeps_portal_ssids_off_the_missing_network():
    runner = _uci(responses={ROUTE: _ok("")})
    bootstrap = _bootstrap(runner, controller=None)

    bootstrap.apply(_caps())

    assert bootstrap.portal_network() == ""
    assert bootstrap.opennds_interface() == "br-lan"


@pytest.mark.parametrize(
    ("state", "reason"),
    [
        ({k: v for k, v in LAN_ZONES.items() if "lan_zone" not in k}, "no firewall zone"),
        (
            {"network.guest": "interface", "network.guest.device": "br-wlan"},
            "already exists on br-wlan",
        ),
        (
            {"firewall.z9": "zone", "firewall.z9.name": "guest", "firewall.z9.network": "iot"},
            "zone named 'guest' exists",
        ),
    ],
)
def test_refuses_conflicting_existing_config(state, reason):
    runner = _uci()
    if "firewall.lan_zone" not in state and "no firewall zone" in reason:
        runner.state = dict(state)
    else:
        runner.state.update(state)

    result = _bootstrap(runner).apply(_caps())

    assert any(reason in warning for warning in result.warnings), result.warnings
    assert runner.batches() == []


def test_existing_guest_network_and_zone_are_only_added_to():
    runner = _uci(
        state={
            "network.br_guest": "device",
            "network.br_guest.name": "br-guest",
            "network.guest": "interface",
            "network.guest.proto": "static",
            "network.guest.device": "br-guest",
            "network.guest.ipaddr": "172.30.5.1",
            "network.guest.netmask": "255.255.255.0",
            "firewall.gz": "zone",
            "firewall.gz.name": "guest",
            "firewall.gz.network": "guest iot",
            "firewall.gz.input": "DROP",
        }
    )

    result = _bootstrap(runner).apply(_caps())

    assert result.warnings == ()
    state = runner.state
    assert "network.openomada_guest_dev" not in state
    assert state["network.br_guest.bridge_empty"] == "1"
    assert state["network.guest.ipaddr"] == "172.30.5.1"
    assert state["network.guest.netmask"] == "255.255.255.0"
    assert state["firewall.gz.network"] == "guest iot"
    assert state["firewall.gz.input"] == "DROP"
    assert "firewall.openomada_guest" not in state
    assert state["firewall.openomada_guest_fwd.src"] == "guest"
    assert state["firewall.openomada_guest_nat.src_ip"] == "172.30.5.0/24"


def test_removes_what_it_created_when_the_uplink_disappears():
    runner = _uci(responses={ROUTE: [_ok("default via 192.0.2.1 dev br-lan\n"), _ok("")]})
    bootstrap = _bootstrap(runner, controller=None)

    result = bootstrap.apply(_caps())

    assert any("uplink br-lan was gone" in warning for warning in result.warnings)
    assert not any("guest" in key for key in runner.state)
    assert bootstrap.portal_network() == ""


def test_removes_what_it_created_when_the_controller_route_moves():
    route = ("ip", "-4", "route", "get", "192.0.2.50")
    runner = _uci(
        responses={
            route: [
                _ok("192.0.2.50 dev br-lan src 192.0.2.20\n"),
                _ok("192.0.2.50 dev br-guest src 10.77.0.1\n"),
            ]
        }
    )

    result = _bootstrap(runner).apply(_caps())

    assert any("route to the controller 192.0.2.50 moved" in w for w in result.warnings)
    assert not any("guest" in key for key in runner.state)


def test_a_failed_step_removes_the_earlier_ones():
    runner = _uci(fail_commit={"dhcp"})
    bootstrap = _bootstrap(runner)

    result = bootstrap.apply(_caps())

    assert any("the dhcp change failed" in warning for warning in result.warnings)
    assert not any("guest" in key for key in runner.state)
    assert runner.batches("firewall") == []
    assert bootstrap.portal_network() == ""


def test_a_firewall_commit_that_cannot_write_removes_the_new_sections():
    runner = _uci(silent_fail_commit={"firewall"})
    bootstrap = _bootstrap(runner)

    result = bootstrap.apply(_caps())

    assert bootstrap.guest_ready is False
    assert any("firewall change failed" in warning for warning in result.warnings)
    assert "network.guest" not in runner.state
    assert "dhcp.guest" not in runner.state
    assert ("uci", "revert", "firewall") in [command for command, _ in runner.calls]


def test_a_second_guest_network_does_not_rewrite_the_first_ones_sections():
    runner = _uci()
    _bootstrap(runner).apply(_caps())
    built = dict(runner.state)

    second = _bootstrap(runner, guest_interface="guest2", guest_bridge="br-guest2", guest_ipaddr="10.78.0.1/24")
    result = second.apply(_caps())

    assert second.guest_ready is False
    assert any("already serve bridge br-guest" in warning for warning in result.warnings)
    assert runner.state == built
