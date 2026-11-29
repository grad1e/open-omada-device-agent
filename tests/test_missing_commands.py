"""A host without OpenWrt tools (uci, ubus) must not drop the ECSP session.

The session loop treats OSError as a lost socket, so a FileNotFoundError from
running a missing tool ended the session after every SET (Observed: a test
agent on macOS with OMADA_PLATFORM=generic, 2026-11-29).
"""
import subprocess
from dataclasses import replace

import pytest

from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.bootstrap import AgentSettings, build_runtime
from open_omada_device_agent.adapters.outbound.openwrt.command_runner import SubprocessRunner

MISSING = ("uci", "ubus", "wifi", "nft", "iw", "hostapd_cli", "lldpcli")


@pytest.fixture
def no_openwrt_tools(monkeypatch):
    real_run = subprocess.run

    def run(args, *a, **kw):
        if list(args)[0] in MISSING:
            raise FileNotFoundError(2, "No such file or directory", list(args)[0])
        return real_run(args, *a, **kw)

    monkeypatch.setattr(subprocess, "run", run)


def test_runner_reports_a_missing_tool_as_a_failed_command(no_openwrt_tools):
    result = SubprocessRunner().run(["uci", "-q", "show", "wireless"])

    assert result.returncode == 127
    assert result.stderr.startswith("uci: ")


def test_set_and_tick_on_a_generic_host_do_not_raise(no_openwrt_tools, tmp_path):
    settings = replace(
        AgentSettings.from_environment(),
        controller_host="controller.example.test",
        mac="02:aa:bb:cc:dd:51",
        state_file=tmp_path / "managed.json",
        wireless_state_file=tmp_path / "wireless.json",
        client_block_state_file=tmp_path / "blocks.json",
        capability_environment=(
            ("OMADA_PLATFORM", "generic"),
            ("OMADA_CAP_CLIENT_OPERATIONS", "true"),
        ),
    )
    runtime = build_runtime(settings)
    # The keys of the first SET after adoption in the observed run.
    update = parse_config_body(
        {
            "managementVlan": {"managementVlanEnable": "off"},
            "macFilterGlobal": {"enable": True},
            "schedulerGlobal": {"enable": True, "mode": 0},
            "portalFreePolicyConfig": {"portalFreePolicy": [], "urlPortalFreePolicy": []},
            "led": {"enable": "on"},
            "snmp": {"v1v2cEnable": 0, "v3Enable": 0},
            "lldp": {"enable": 1},
            "clientOperation": [{"clientMac": "02-AA-BB-CC-DD-02", "operation": 6}],
        }
    )

    result = runtime.configuration.execute(update)
    runtime.configuration.tick()

    # The SET fails with a reason the controller sees; the session stays up.
    assert result.applied is False
    assert "ubus" in result.error
