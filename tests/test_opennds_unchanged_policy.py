"""An unchanged portal policy must not restart openNDS."""
from dataclasses import dataclass, field

from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.adapters.outbound.openwrt.opennds import (
    OpenNdsPortalAdapter,
    opennds_portal_policy_from_free_policy,
)
from open_omada_device_agent.contexts.portal.domain import PortalFreePolicy

RESTART = ("/etc/init.d/opennds", "restart")


@dataclass
class _Runner:
    running: bool = True
    calls: list = field(default_factory=list)

    def run(self, args, *, input_text=None):
        command = tuple(args)
        self.calls.append(command)
        if command == ("nft", "list", "table", "inet", "openomada_guest_guard"):
            return CommandResult(returncode=0, stdout='iifname != "br-guest" accept\n')
        if command == ("uci", "-q", "get", "opennds.@opennds[0].gatewayinterface"):
            return CommandResult(returncode=0, stdout="br-guest\n")
        if command == ("ip", "-4", "route", "show", "default"):
            return CommandResult(returncode=0, stdout="default via 192.0.2.1 dev br-lan\n")
        if command == ("ndsctl", "status"):
            return CommandResult(returncode=0 if self.running else 1)
        return CommandResult(returncode=0)


def _policy(*hosts):
    return opennds_portal_policy_from_free_policy(
        PortalFreePolicy(url_rules=tuple({"url": host} for host in hosts))
    )


def _apply(runner, applied, *hosts):
    # The portal runtime builds a new adapter for every SET and keeps `applied`.
    return OpenNdsPortalAdapter(runner, applied=applied).apply(_policy(*hosts))


def test_same_policy_twice_restarts_opennds_once():
    runner, applied = _Runner(), {}

    first = _apply(runner, applied, "portal.example")
    second = _apply(runner, applied, "portal.example")

    assert (first.changed, second.changed) == (True, False)
    assert second.applied is True
    assert runner.calls.count(RESTART) == 1
    assert runner.calls.count(("uci", "commit", "opennds")) == 1


def test_changed_policy_is_applied_again():
    runner, applied = _Runner(), {}

    _apply(runner, applied, "portal.example")
    second = _apply(runner, applied, "portal.example", "cdn.example")

    assert second.changed is True
    assert runner.calls.count(RESTART) == 2


def test_same_policy_is_applied_again_when_opennds_is_not_running():
    runner, applied = _Runner(), {}

    _apply(runner, applied, "portal.example")
    runner.running = False
    second = _apply(runner, applied, "portal.example")

    assert second.changed is True
    assert runner.calls.count(RESTART) == 2


def test_failed_apply_is_not_remembered():
    @dataclass
    class _FailingCommit(_Runner):
        fail: bool = True

        def run(self, args, *, input_text=None):
            if self.fail and tuple(args) == ("uci", "commit", "opennds"):
                self.calls.append(tuple(args))
                return CommandResult(returncode=1, stderr="commit failed")
            return super().run(args, input_text=input_text)

    runner, applied = _FailingCommit(), {}

    assert _apply(runner, applied, "portal.example").applied is False
    runner.fail = False
    assert _apply(runner, applied, "portal.example").changed is True
    assert runner.calls.count(RESTART) == 1


def test_adapter_without_shared_memory_always_applies():
    runner = _Runner()

    OpenNdsPortalAdapter(runner).apply(_policy("portal.example"))
    OpenNdsPortalAdapter(runner).apply(_policy("portal.example"))

    assert runner.calls.count(RESTART) == 2
