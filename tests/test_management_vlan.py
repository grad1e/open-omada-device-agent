from pathlib import Path

from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.adapters.outbound.openwrt.capabilities import detect_platform_capabilities
from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.adapters.outbound.openwrt.ip_settings import OpenWrtIpSettings
from open_omada_device_agent.adapters.outbound.openwrt.management_vlan import (
    build_management_vlan_batch,
    moves_lan,
)
from open_omada_device_agent.application.contracts import PlatformCapabilities
from open_omada_device_agent.contexts.networking.domain import ManagementVlan

ON_30 = ManagementVlan(enabled=True, vlan_id=30)
OFF = ManagementVlan(enabled=False)
PLAIN = {"lan": {".type": "interface", "device": "br-lan", "proto": "dhcp"}}
WIRELESS = {
    "radio0": {".type": "wifi-device"},
    "openomada_2g_1": {".type": "wifi-iface", "network": "lan"},
    "openomada_2g_2": {".type": "wifi-iface", "network": "openomada_vlan20"},
}
ACTIVE = {
    "lan": {".type": "interface", "device": "br-ovlan30", "openomada_mvlan_device": "br-lan"},
    "openomada_untagged": {".type": "interface", "device": "br-lan"},
    "openomada_vlan30_dev": {".type": "device"},
    "openomada_vlan30": {".type": "interface"},
}
ACTIVE_WIRELESS = {"openomada_2g_1": {".type": "wifi-iface", "network": "openomada_untagged"}}


def test_on_moves_lan_to_the_vlan_bridge_and_keeps_ssids_untagged():
    lines, error = build_management_vlan_batch(ON_30, PLAIN, WIRELESS)

    assert error == ""
    assert "add_list network.openomada_vlan30_dev.ports='br-lan.30'" in lines
    assert "set network.lan.device='br-ovlan30'" in lines
    assert "set network.lan.openomada_mvlan_device='br-lan'" in lines
    assert "set network.openomada_untagged.device='br-lan'" in lines
    # The SSID without a VLAN stays on br-lan; the VLAN 20 SSID is left alone.
    assert "set wireless.openomada_2g_1.network='openomada_untagged'" in lines
    assert not any("openomada_2g_2" in line for line in lines)
    assert moves_lan(lines)


def test_off_from_a_full_sync_leaves_an_ap_the_agent_did_not_change():
    # Observed: every full sync sends "off" with no ID while it is off.
    assert build_management_vlan_batch(OFF, PLAIN, WIRELESS) == ([], "")
    other = {"lan": {".type": "interface", "device": "eth0"}}
    assert build_management_vlan_batch(OFF, other, {}) == ([], "")


def test_same_vlan_again_changes_nothing():
    assert build_management_vlan_batch(ON_30, ACTIVE, ACTIVE_WIRELESS) == ([], "")


def test_off_puts_everything_back():
    lines, error = build_management_vlan_batch(OFF, ACTIVE, ACTIVE_WIRELESS)

    assert error == ""
    assert lines == [
        "set network.lan.device='br-lan'",
        "delete network.lan.openomada_mvlan_device",
        "delete network.openomada_untagged",
        "set wireless.openomada_2g_1.network='lan'",
        "delete network.openomada_vlan30_dev",
        "delete network.openomada_vlan30",
    ]


def test_off_keeps_the_bridge_an_ssid_still_uses():
    wireless = {**ACTIVE_WIRELESS, "openomada_5g_1": {".type": "wifi-iface", "network": "openomada_vlan30"}}

    lines, _ = build_management_vlan_batch(OFF, ACTIVE, wireless)

    assert not any(line.startswith("delete network.openomada_vlan30") for line in lines)


def test_change_to_another_vlan_keeps_the_saved_device_and_drops_the_old_bridge():
    lines, _ = build_management_vlan_batch(ManagementVlan(enabled=True, vlan_id=40), ACTIVE, ACTIVE_WIRELESS)

    assert "set network.lan.device='br-ovlan40'" in lines
    assert not any("openomada_mvlan_device" in line for line in lines)
    assert "delete network.openomada_vlan30_dev" in lines


def test_refuses_without_an_id_or_when_lan_is_not_on_the_lan_bridge():
    assert build_management_vlan_batch(ManagementVlan(enabled=True), PLAIN, {})[1]
    other = {"lan": {".type": "interface", "device": "eth0"}}
    assert "br-lan" in build_management_vlan_batch(ON_30, other, {})[1]
    assert "not found" in build_management_vlan_batch(ON_30, {}, {})[1]


def test_refuses_a_non_default_lan_bridge_or_interface():
    # VLAN bridges always use port br-lan.<id>, so another bridge would leave
    # the AP on a bridge with no port.
    other_bridge = {"lan": {".type": "interface", "device": "br-lan2"}}
    lines, error = build_management_vlan_batch(ON_30, other_bridge, {}, lan_bridge="br-lan2")
    assert lines == [] and "br-lan2" in error
    other_interface = {"mgmt": {".type": "interface", "device": "br-lan"}}
    lines, error = build_management_vlan_batch(ON_30, other_interface, {}, interface="mgmt")
    assert lines == [] and "mgmt" in error


def test_capability_is_on_by_default_with_uci():
    which = lambda name: f"/usr/bin/{name}" if name in {"uci", "ubus"} else None  # noqa: E731
    assert detect_platform_capabilities(env={}, command_exists=which).supports_management_vlan
    assert not detect_platform_capabilities(
        env={"OMADA_CAP_MANAGEMENT_VLAN": "false"}, command_exists=which
    ).supports_management_vlan
    assert not detect_platform_capabilities(env={}, command_exists=lambda name: None).supports_management_vlan


NETWORK_SHOW = """\
network.lan=interface
network.lan.device='br-lan'
network.lan.proto='dhcp'
"""
WIRELESS_SHOW = """\
wireless.openomada_2g_1=wifi-iface
wireless.openomada_2g_1.network='lan'
"""


class _Runner:
    def __init__(self):
        self.calls = []
        self.batch = None

    def run(self, args, *, input_text=None):
        self.calls.append(list(args))
        if args[:4] == ["uci", "-q", "show", "network"] or args == ["uci", "-q", "show", "network.lan"]:
            return CommandResult(0, NETWORK_SHOW)
        if args == ["uci", "-q", "show", "wireless"]:
            return CommandResult(0, WIRELESS_SHOW)
        if args[:3] == ["uci", "-q", "batch"]:
            self.batch = input_text
        if args[:2] == ["ubus", "call"]:
            return CommandResult(0, '{"proto": "dhcp"}')
        return CommandResult(0)


def _adapter(tmp_path: Path, runner, scheduled, spawned, reachable=True):
    (tmp_path / "network").write_text("config interface 'lan'\n")
    (tmp_path / "wireless").write_text("config wifi-iface\n")
    clock = [0.0]
    adapter = OpenWrtIpSettings(
        runner=runner,
        controller_endpoint=lambda: ("192.0.2.10", 29814),
        connect=lambda host, port: reachable,
        schedule=scheduled.append,
        spawn=spawned.append,
        sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds),
        clock=lambda: clock[0],
        network_config=tmp_path / "network",
        wireless_config=tmp_path / "wireless",
        state_dir=tmp_path / "state",
        runtime_dir=tmp_path / "run",
        boot_id=lambda: "boot-1",
        watchdog_alive=lambda token: False,
        confirm_timeout=60,
        on_address_changed=lambda: resets.append(clock[0]),
    )
    resets: list[float] = []
    adapter.resets = resets
    return adapter


def _update(enabled="on", vlan_id=30):
    return parse_config_body({"managementVlan": {"managementVlanEnable": enabled, "managementVlanId": vlan_id}})


def test_adapter_applies_with_the_ip_settings_rollback(tmp_path):
    runner, scheduled, spawned = _Runner(), [], []
    adapter = _adapter(tmp_path, runner, scheduled, spawned)

    result = adapter.reconcile(_update(), PlatformCapabilities(platform="openwrt", supports_management_vlan=True))

    assert result.applied and result.changed and runner.batch is None
    scheduled[0]()
    assert "set network.lan.device='br-ovlan30'" in runner.batch
    assert "commit network" in runner.batch and "commit wireless" in runner.batch
    assert ["wifi", "reload"] in runner.calls
    (script,) = spawned
    # The watchdog puts the wireless config back too.
    assert f"cat '{tmp_path / 'state'}/wireless." in script and "wifi reload" in script
    # The address moved to another VLAN, so the session starts again.
    assert adapter.resets


def test_adapter_refuses_when_the_capability_is_off(tmp_path):
    runner, scheduled, spawned = _Runner(), [], []
    adapter = _adapter(tmp_path, runner, scheduled, spawned)

    on = adapter.reconcile(_update(), PlatformCapabilities(platform="openwrt"))
    off = adapter.reconcile(_update("off", None), PlatformCapabilities(platform="openwrt"))

    assert not on.applied and "capability" in on.error
    assert off.applied and not off.changed
    assert scheduled == []


def test_ip_settings_and_management_vlan_in_one_set_share_one_rollback(tmp_path):
    # A full sync after "on" carries both keys.
    runner, scheduled, spawned = _Runner(), [], []
    adapter = _adapter(tmp_path, runner, scheduled, spawned)
    update = parse_config_body(
        {
            "lanSetting": {"connType": 0, "ipAddr": "192.0.2.20", "netMask": "255.255.255.0", "gateway": "192.0.2.1"},
            "managementVlan": {"managementVlanEnable": "on", "managementVlanId": 30},
        }
    )

    result = adapter.reconcile(
        update, PlatformCapabilities(platform="openwrt", supports_ip_settings=True, supports_management_vlan=True)
    )

    assert result.changed and len(scheduled) == 1
    scheduled[0]()
    assert "set network.lan.ipaddr='192.0.2.20/24'" in runner.batch
    assert "set network.lan.device='br-ovlan30'" in runner.batch
    assert len(spawned) == 1
