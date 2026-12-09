"""Reboot from the controller: SET key ``system``.

Bodies as Observed in the lab (Controller 6.3.0.112): the device list's
Reboot sends {"action": 0}, a Reboot Schedule {"action": 2, "param":
{"rebootDelay": 60000}}.
"""
import pytest

from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.adapters.outbound.openwrt.capabilities import detect_platform_capabilities
from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.adapters.outbound.openwrt.reboot import OpenWrtReboot
from open_omada_device_agent.application.contracts import PlatformCapabilities


class Runner:
    def __init__(self, returncode=0):
        self.calls = []
        self.returncode = returncode

    def run(self, argv, **kwargs):
        self.calls.append(list(argv))
        return CommandResult(self.returncode, "", "failed" if self.returncode else "")


def _adapter(returncode=0):
    runner, timers = Runner(returncode), []
    adapter = OpenWrtReboot(runner, schedule=lambda delay, target: timers.append((delay, target)))
    return adapter, runner, timers


def _caps(**overrides):
    return PlatformCapabilities(**{"platform": "openwrt", "supports_reboot": True, **overrides})


def test_the_parser_reads_both_bodies():
    now = parse_config_body({"system": {"action": 0}})
    later = parse_config_body({"system": {"action": 2, "param": {"rebootDelay": 60000}}})

    assert not now.unhandled_keys
    assert (now.system.action, now.system.reboot_delay_ms) == (0, None)
    assert (later.system.action, later.system.reboot_delay_ms) == (2, 60000)


def test_reboot_now_waits_a_few_seconds_for_the_answer():
    adapter, runner, timers = _adapter()

    result = adapter.reconcile(parse_config_body({"system": {"action": 0}}), _caps())

    assert result.applied and result.changed
    assert [delay for delay, _ in timers] == [3.0]
    assert runner.calls == []
    timers[0][1]()
    assert runner.calls == [["reboot"]]


def test_a_scheduled_reboot_waits_the_given_delay():
    adapter, _, timers = _adapter()

    adapter.reconcile(parse_config_body({"system": {"action": 2, "param": {"rebootDelay": 60000}}}), _caps())

    assert [delay for delay, _ in timers] == [60.0]


def test_a_second_request_does_not_start_a_second_timer():
    adapter, _, timers = _adapter()
    update = parse_config_body({"system": {"action": 0}})

    adapter.reconcile(update, _caps())
    second = adapter.reconcile(update, _caps())

    assert second.applied and not second.changed
    assert len(timers) == 1


def test_a_failed_reboot_allows_a_new_request():
    adapter, _, timers = _adapter(returncode=1)
    update = parse_config_body({"system": {"action": 0}})

    adapter.reconcile(update, _caps())
    timers[0][1]()
    adapter.reconcile(update, _caps())

    assert len(timers) == 2


@pytest.mark.parametrize(
    ("body", "caps", "message"),
    [
        ({"action": 1}, {}, "unsupported system action 1"),
        ({}, {}, "unsupported system action None"),
        ({"action": 0}, {"supports_reboot": False}, "reboot requested but the reboot capability is disabled"),
        ({"action": 2, "param": {"rebootDelay": 7200000}}, {}, "reboot delay 7200 s is too long"),
    ],
)
def test_other_requests_are_refused(body, caps, message):
    adapter, runner, timers = _adapter()

    result = adapter.reconcile(parse_config_body({"system": body}), _caps(**caps))

    assert not result.applied
    assert result.error == message
    assert timers == [] and runner.calls == []


def test_no_system_key_does_nothing():
    adapter, _, timers = _adapter()

    result = adapter.reconcile(parse_config_body({"led": {"enable": 1}}), _caps())

    assert result.applied and not result.changed
    assert timers == []


def test_reboot_is_on_by_default_and_can_be_turned_off():
    which = lambda name: f"/usr/bin/{name}"  # noqa: E731

    assert detect_platform_capabilities(env={}, command_exists=which).supports_reboot
    assert not detect_platform_capabilities(env={"OMADA_CAP_REBOOT": "false"}, command_exists=which).supports_reboot
