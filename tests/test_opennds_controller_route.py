"""openNDS must not capture the interface the controller is reached through."""
from dataclasses import dataclass, field

from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.adapters.outbound.openwrt.opennds import (
    OpenNdsPortalAdapter,
    opennds_portal_policy_from_free_policy,
    protected_devices,
)
from open_omada_device_agent.contexts.portal.domain import PortalFreePolicy

CONTROLLER = "192.0.2.10"


@dataclass
class _Runner:
    gateway_interface: str
    default_route: str = "default via 198.51.100.1 dev wan\n"
    controller_route: str = f"{CONTROLLER} dev br-lan src 192.0.2.20 uid 0\n"
    calls: list = field(default_factory=list)

    def run(self, args, *, input_text=None):
        command = tuple(args)
        self.calls.append(command)
        if command == ("nft", "list", "table", "inet", "openomada_guest_guard"):
            return CommandResult(returncode=0, stdout='iifname != "br-guest" accept\n')
        if command == ("uci", "-q", "get", "opennds.@opennds[0].gatewayinterface"):
            return CommandResult(returncode=0, stdout=self.gateway_interface + "\n")
        if command == ("ip", "-4", "route", "show", "default"):
            return CommandResult(returncode=0, stdout=self.default_route)
        if command[:4] == ("ip", "-4", "route", "get"):
            return CommandResult(returncode=0, stdout=self.controller_route)
        return CommandResult(returncode=0)


def _apply(runner):
    policy = opennds_portal_policy_from_free_policy(PortalFreePolicy())
    return OpenNdsPortalAdapter(runner, controller_host=lambda: CONTROLLER).apply(policy)


def test_controller_side_bridge_is_refused_even_with_a_default_route_elsewhere():
    # Internet through wan, controller on br-lan, openNDS pointed at br-lan.
    runner = _Runner("br-lan")

    result = _apply(runner)

    assert result.applied is False and "is the AP's uplink" in result.error
    assert ("/etc/init.d/opennds", "restart") not in runner.calls


def test_default_route_device_is_still_refused():
    result = _apply(_Runner("wan"))

    assert result.applied is False and "is the AP's uplink" in result.error


def test_separate_guest_bridge_is_allowed():
    runner = _Runner("br-guest")

    assert _apply(runner).applied is True
    assert ("/etc/init.d/opennds", "restart") in runner.calls


def test_protected_devices_lists_both_routes_once():
    assert protected_devices(_Runner("br-guest"), CONTROLLER) == ("wan", "br-lan")
    same = _Runner("br-guest", default_route="default via 192.0.2.1 dev br-lan\n")
    assert protected_devices(same, CONTROLLER) == ("br-lan",)
    assert protected_devices(_Runner("br-guest", default_route="", controller_route=""), CONTROLLER) == ()


def test_lan_bridge_is_protected_when_the_uplink_is_a_management_vlan():
    # With a management VLAN on, the AP's address is on br-ovlan30 (port
    # br-lan.30), so its traffic still leaves through br-lan's ports.
    runner = _Runner(
        "br-lan",
        default_route="default via 192.0.2.1 dev br-ovlan30\n",
        controller_route=f"{CONTROLLER} dev br-ovlan30 src 192.0.2.20 uid 0\n",
    )
    assert protected_devices(runner, CONTROLLER) == ("br-ovlan30", "br-lan")
