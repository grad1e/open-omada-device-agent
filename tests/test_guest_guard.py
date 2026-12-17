"""openNDS is only started while the guest guard table is in the kernel."""
import pytest

from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.adapters.outbound.openwrt.guest_guard import (
    GUARD_PATH,
    GUARD_TABLE,
    RequiredGuard,
    guest_guard_script,
)
from open_omada_device_agent.adapters.outbound.openwrt.opennds import OpenNdsPortalAdapter
from open_omada_device_agent.adapters.outbound.openwrt.portal_runtime import OpenWrtPortalRuntime
from open_omada_device_agent.application.contracts import PlatformCapabilities


SCRIPT = guest_guard_script("br-guest", (2050,))


class Runner:
    def __init__(self, *failing, guard=SCRIPT):
        self.failing = failing
        self.guard = guard
        self.calls = []

    def run(self, args, *, input_text=None):
        args = tuple(args)
        self.calls.append(args)
        if args == ("ip", "-4", "route", "show", "default"):
            return CommandResult(0, "default via 192.0.2.1 dev br-lan\n")
        if args[-1:] == ("opennds.@opennds[0].gatewayinterface",):
            return CommandResult(0, "br-guest\n")
        if args[:3] == ("uci", "-q", "get") and args[3].startswith("network."):
            return CommandResult(0, "br-guest\n")
        if args in self.failing:
            return CommandResult(1, "", "no")
        return CommandResult(0, self.guard if args in (NOT_LOADED, NO_FILE) else "")


STOPPED = ("ndsctl", "status")
NOT_LOADED = ("nft", "list", "table", "inet", GUARD_TABLE)
LOAD = ("nft", "-f", GUARD_PATH)
NO_FILE = ("cat", GUARD_PATH)
RESTART = ("/etc/init.d/opennds", "restart")


def test_missing_guard_is_loaded_before_opennds_starts():
    runner = Runner(STOPPED, NOT_LOADED)
    assert OpenNdsPortalAdapter(runner).ensure_running().applied
    assert runner.calls.index(LOAD) < runner.calls.index(RESTART)


def test_opennds_does_not_start_when_the_guard_fails_to_load():
    runner = Runner(STOPPED, NOT_LOADED, LOAD)
    result = OpenNdsPortalAdapter(runner).ensure_running()
    assert not result.applied and "keep guests off the AP" in result.error
    assert RESTART not in runner.calls


def test_an_opennds_the_user_set_up_needs_no_guard():
    runner = Runner(STOPPED, NOT_LOADED, NO_FILE)
    assert OpenNdsPortalAdapter(runner).ensure_running().applied
    assert LOAD not in runner.calls and RESTART in runner.calls


def test_a_required_guard_is_loaded_without_its_file(monkeypatch):
    monkeypatch.setattr(RequiredGuard, "script", SCRIPT)
    runner = Runner(STOPPED, NOT_LOADED, NO_FILE)
    assert OpenNdsPortalAdapter(runner).ensure_running().applied
    assert runner.calls.index(("nft", "-f", "-")) < runner.calls.index(RESTART)


@pytest.mark.parametrize("running", [True, False])
def test_a_required_guard_that_does_not_load_fails_the_portal(monkeypatch, running):
    monkeypatch.setattr(RequiredGuard, "script", SCRIPT)
    runner = Runner(NOT_LOADED, NO_FILE, ("nft", "-f", "-"), *(() if running else (STOPPED,)))
    result = OpenNdsPortalAdapter(runner).ensure_running()
    assert not result.applied and "keep guests off the AP" in result.error
    assert RESTART not in runner.calls


def test_a_portal_ssid_is_refused_before_it_is_written(monkeypatch):
    monkeypatch.setattr(RequiredGuard, "script", SCRIPT)
    update = parse_config_body({"ssid_2G": {"ssid": [{"ssidName": "guest", "portal": True}]}})
    caps = PlatformCapabilities(platform="openwrt", has_uci=True, has_opennds=True, supports_portal=True, max_ssids=4)
    failing = OpenWrtPortalRuntime(Runner(NOT_LOADED, ("nft", "-f", "-")), ssid_network=lambda: "guest")
    assert "keep guests off the AP" in failing.preflight(update, caps)
    assert OpenWrtPortalRuntime(Runner(NOT_LOADED), ssid_network=lambda: "guest").preflight(update, caps) is None


def test_a_table_for_another_bridge_is_replaced(monkeypatch):
    monkeypatch.setattr(RequiredGuard, "script", SCRIPT)
    runner = Runner(STOPPED, guard=guest_guard_script("br-old", (2050,)))
    assert OpenNdsPortalAdapter(runner).ensure_running().applied
    assert runner.calls.index(("nft", "-f", "-")) < runner.calls.index(RESTART)


@pytest.mark.parametrize("required", [None, guest_guard_script("br-old", (2050,))])
def test_rules_for_another_bridge_do_not_count(monkeypatch, required):
    monkeypatch.setattr(RequiredGuard, "script", required)
    runner = Runner(STOPPED, guard=guest_guard_script("br-old", (2050,)))
    result = OpenNdsPortalAdapter(runner).ensure_running()
    assert not result.applied and "not for its bridge br-guest" in result.error
    assert RESTART not in runner.calls
