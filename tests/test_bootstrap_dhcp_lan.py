"""The LAN bootstrap must not write a static address onto a DHCP LAN."""
import pytest

from open_omada_device_agent.adapters.outbound.openwrt.bootstrap import OpenWrtStartupBootstrap
from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.application.contracts import PlatformCapabilities


class _Runner:
    def __init__(self, lan):
        self.calls = []
        self._answers = {
            ("uci", "-q", "show", "network"): "network.@device[0]=device\nnetwork.@device[0].name='br-lan'\n",
            ("uci", "-q", "get", "network.@device[0].type"): "bridge\n",
            ("uci", "-q", "get", "network.@device[0].bridge_empty"): "1\n",
            ("uci", "-q", "get", "network.lan"): "interface\n",
            ("uci", "-q", "get", "network.lan.device"): "br-lan\n",
            **{("uci", "-q", "get", f"network.lan.{option}"): value + "\n" for option, value in lan.items()},
        }

    def run(self, args, *, input_text=None):
        command = tuple(args)
        self.calls.append((command, input_text))
        if command in self._answers:
            return CommandResult(returncode=0, stdout=self._answers[command])
        if command[:3] in (("uci", "-q", "get"), ("uci", "-q", "show")):
            return CommandResult(returncode=1)
        return CommandResult(returncode=0)


def _apply(lan):
    runner = _Runner(lan)
    caps = PlatformCapabilities(platform="openwrt", has_uci=True, has_opennds=False)
    result = OpenWrtStartupBootstrap(runner).apply(caps)
    batches = [text or "" for command, text in runner.calls if command == ("uci", "-q", "batch")]
    return result, "\n".join(batches), [command for command, _ in runner.calls]


@pytest.mark.parametrize("proto", ["dhcp", "dhcpv6", "pppoe", "none"])
def test_lan_that_is_not_static_gets_no_address_and_no_reload(proto):
    _result, batch, commands = _apply({"proto": proto})

    assert "ipaddr" not in batch
    assert ("/etc/init.d/network", "reload") not in commands


def test_static_lan_without_an_address_still_gets_the_default():
    _result, batch, commands = _apply({"proto": "static"})

    assert "set network.lan.ipaddr='192.168.1.1/24'" in batch
    assert ("/etc/init.d/network", "reload") in commands
