"""openNDS is only started while the guest guard table is in the kernel."""
from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.adapters.outbound.openwrt.guest_guard import GUARD_PATH, GUARD_TABLE
from open_omada_device_agent.adapters.outbound.openwrt.opennds import OpenNdsPortalAdapter


class Runner:
    def __init__(self, *failing):
        self.failing = failing
        self.calls = []

    def run(self, args, *, input_text=None):
        args = tuple(args)
        self.calls.append(args)
        if args == ("ip", "-4", "route", "show", "default"):
            return CommandResult(0, "default via 192.0.2.1 dev br-lan\n")
        if args[-1:] == ("opennds.@opennds[0].gatewayinterface",):
            return CommandResult(0, "br-guest\n")
        return CommandResult(1, "", "no") if args in self.failing else CommandResult(0)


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
