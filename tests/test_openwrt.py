from dataclasses import dataclass, field

import pytest

from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.contexts.wireless.domain import RadioBand
from open_omada_device_agent.adapters.outbound.openwrt.uci import (
    OpenWrtUciAdapter,
    build_uci_batch,
    validate_update,
)
from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.adapters.outbound.openwrt.capabilities import detect_platform_capabilities
from open_omada_device_agent.application.contracts import PlatformCapabilities


@dataclass
class RecordingRunner:
    calls: list[tuple[tuple[str, ...], str | None]] = field(default_factory=list)
    fail_wifi_reload: bool = False

    def run(self, args, *, input_text=None):
        self.calls.append((tuple(args), input_text))
        if self.fail_wifi_reload and tuple(args) == ("wifi", "reload"):
            return CommandResult(returncode=1, stderr="reload failed")
        return CommandResult(returncode=0)


def _caps(**overrides):
    values = {
        "platform": "openwrt",
        "radio_bands": (RadioBand.TWO_G, RadioBand.FIVE_G),
        "max_ssids": 4,
        "supports_wlan_config": True,
        "supports_wpa2_psk": True,
    }
    values.update(overrides)
    return PlatformCapabilities(**values)


def test_builds_idempotent_uci_batch_for_radio_and_psk_wlan():
    update = parse_config_body(
        {
            "wirelessBasic_2G": {
                "radioId": 0,
                "radioEnable": True,
                "channel": 11,
                "chanWidth": 2,
                "txPower": 14,
            },
            "ssid_2G": {
                "radioId": 0,
                "ssid": [
                    {
                        "index": 1,
                        "ssidName": "Open Omada",
                        "ssidBcast": True,
                        "ssidIsolation": False,
                        "pskVer": 2,
                        "pskKey": "network-passphrase",
                    }
                ],
            },
        }
    )

    batch = build_uci_batch(update, _caps())

    assert "set wireless.radio0.disabled='0'" in batch
    assert "set wireless.radio0.channel='11'" in batch
    assert "set wireless.radio0.htmode='HT20'" in batch
    assert "set wireless.default_radio0.disabled='1'" in batch
    assert "delete wireless.openomada_2g_1" in batch
    assert "set wireless.openomada_2g_1=wifi-iface" in batch
    assert "set wireless.openomada_2g_1.ssid='Open Omada'" in batch
    assert "set wireless.openomada_2g_1.encryption='psk2'" in batch
    assert "set wireless.openomada_2g_1.key='network-passphrase'" in batch
    assert "openomada_ssid_id" not in batch  # no controller id in this push
    assert batch[-1] == "commit wireless"


@pytest.mark.parametrize(
    ("band_key", "radio_id", "code", "current", "expected"),
    [
        ("wirelessBasic_2G", 0, 2, None, "HT20"),
        ("wirelessBasic_2G", 0, 3, None, "HT40"),
        ("wirelessBasic_5G", 1, 3, None, "VHT40"),
        ("wirelessBasic_5G", 1, 5, None, "VHT80"),
        ("wirelessBasic_5G", 1, 5, "HE20", "HE80"),
        ("wirelessBasic_5G", 1, 7, "HE80", "HE160"),
        ("wirelessBasic_2G", 0, 4, "HE20", "HE40"),
        ("wirelessBasic_5G", 1, 6, "HE40", "HE80"),
        ("wirelessBasic_2G", 0, 2, "HE40", "HE20"),
        ("wirelessBasic_2G", 0, 3, "VHT20", "HT40"),
        ("wirelessBasic_5G", 1, 5, "HT20", "VHT80"),
    ],
)
def test_maps_omada_chan_width_code_to_htmode_keeping_family(
    band_key, radio_id, code, current, expected
):
    update = parse_config_body({band_key: {"radioId": radio_id, "chanWidth": code}})
    section = f"radio{radio_id}"

    batch = build_uci_batch(
        update, _caps(), current_htmodes={section: current} if current else None
    )

    assert f"set wireless.{section}.htmode='{expected}'" in batch


def test_auto_channel_limits_acs_to_controller_channel_range():
    update = parse_config_body(
        {
            "wirelessBasic_5G": {
                "radioId": 1,
                "channel": 0,
                "channelRange": [5180, 5200, 5220, 5240, 5745, 5765, 5785, 5805, 5825],
            }
        }
    )

    batch = build_uci_batch(update, _caps())

    assert "set wireless.radio1.channel='auto'" in batch
    assert "set wireless.radio1.channels='36 40 44 48 149 153 157 161 165'" in batch
    assert "set wireless.radio1.channel='0'" not in batch


def test_auto_channel_maps_2g_frequencies_and_keeps_list_without_range():
    with_range = parse_config_body(
        {"wirelessBasic_2G": {"radioId": 0, "channel": 0, "channelRange": [2412, 2437, 2462]}}
    )
    without_range = parse_config_body({"wirelessBasic_2G": {"radioId": 0, "channel": 0}})

    assert "set wireless.radio0.channels='1 6 11'" in build_uci_batch(with_range, _caps())
    batch = build_uci_batch(without_range, _caps())
    assert "set wireless.radio0.channel='auto'" in batch
    assert not any("radio0.channels" in line for line in batch)


def test_auto_channel_without_range_falls_back_to_advertised_non_dfs_channels():
    from open_omada_device_agent.contexts.wireless.domain import RadioChannel, RadioHardware

    hardware = RadioHardware(
        band=RadioBand.FIVE_G,
        channels=(
            RadioChannel(36, 5180),
            RadioChannel(52, 5260, radar=True),
            RadioChannel(149, 5745),
        ),
    )
    update = parse_config_body({"wirelessBasic_5G": {"radioId": 1, "channel": 0}})

    batch = build_uci_batch(update, _caps(radio_hardware=(hardware,)))

    assert "set wireless.radio1.channels='36 149'" in batch


def test_auto_channel_without_range_includes_radar_channels_when_dfs_works():
    from dataclasses import replace

    from open_omada_device_agent.contexts.wireless.domain import RadioChannel, RadioHardware

    hardware = RadioHardware(
        band=RadioBand.FIVE_G,
        channels=(
            RadioChannel(36, 5180),
            RadioChannel(52, 5260, radar=True),
            RadioChannel(149, 5745),
        ),
    )
    update = parse_config_body({"wirelessBasic_5G": {"radioId": 1, "channel": 0}})

    batch = build_uci_batch(
        update, _caps(radio_hardware=(replace(hardware, dfs=True),))
    )

    assert "set wireless.radio1.channels='36 52 149'" in batch


def test_fixed_channel_does_not_touch_acs_channel_list():
    update = parse_config_body(
        {"wirelessBasic_5G": {"radioId": 1, "channel": 149, "channelRange": [5180, 5745]}}
    )

    batch = build_uci_batch(update, _caps())

    assert "set wireless.radio1.channel='149'" in batch
    assert not any("radio1.channels" in line for line in batch)


def test_unknown_chan_width_code_leaves_htmode_unchanged(caplog):
    update = parse_config_body({"wirelessBasic_5G": {"radioId": 1, "chanWidth": 99}})
    caplog.set_level("WARNING")

    batch = build_uci_batch(update, _caps())

    assert not any(".htmode=" in line for line in batch)
    assert "Unknown Omada chanWidth code 99" in caplog.text


@dataclass
class HtmodeRunner(RecordingRunner):
    htmode: str = "HE80"

    def run(self, args, *, input_text=None):
        if tuple(args[:3]) == ("uci", "-q", "get"):
            self.calls.append((tuple(args), input_text))
            return CommandResult(returncode=0, stdout=f"{self.htmode}\n")
        return super().run(args, input_text=input_text)


def test_reconcile_reads_current_htmode_before_changing_width():
    update = parse_config_body({"wirelessBasic_5G": {"radioId": 1, "chanWidth": 3}})
    runner = HtmodeRunner(htmode="HE80")

    result = OpenWrtUciAdapter(runner).reconcile(update, _caps())

    assert result.applied is True
    assert runner.calls[0][0] == ("uci", "-q", "show", "wireless")
    assert runner.calls[1][0] == ("uci", "-q", "get", "wireless.radio1.htmode")
    assert "set wireless.radio1.htmode='HE40'" in (runner.calls[2][1] or "")


def test_reconcile_runs_uci_batch_and_wifi_reload_without_shell():
    update = parse_config_body(
        {"ssid_2G": {"radioId": 0, "ssid": [{"ssidName": "lab", "pskKey": "secret-passphrase"}]}}
    )
    runner = RecordingRunner()

    result = OpenWrtUciAdapter(runner).reconcile(update, _caps())

    assert result.applied is True
    assert result.changed is True
    calls = _without_state_reads(runner.calls)
    assert calls[0][0] == ("uci", "-q", "batch")
    assert calls[0][1] is not None
    assert calls[1] == (("uci", "changes", "wireless"), None)
    assert calls[2] == (("wifi", "reload"), None)


def test_full_sync_over_the_limit_on_an_empty_band_applies_what_fits(caplog):
    update = parse_config_body(
        {
            "configVersion": 1,
            "ssid_2G": {
                "radioId": 0,
                "ssid": [
                    {"index": 1, "ssidName": "guest"},
                    {"index": 2, "ssidName": "corp", "pskKey": "secret-passphrase"},
                ],
            }
        }
    )
    runner = RecordingRunner()
    caplog.set_level("WARNING")

    result = OpenWrtUciAdapter(runner).reconcile(update, _caps(max_ssids=1))

    assert result.applied is True
    assert result.changed is True
    # Applied, but the SET still fails so the controller sees the left-out SSID.
    assert "SSID 'corp' does not fit" in result.error
    assert "secret-passphrase" not in result.error
    assert "controller requested 2 SSIDs" in caplog.text
    calls = _without_state_reads(runner.calls)
    batch = calls[0][1] or ""
    assert "set wireless.default_radio0.disabled='1'" in batch
    assert "set wireless.openomada_2g_1.ssid='guest'" in batch
    assert "delete wireless.openomada_2g_2" in batch
    assert "set wireless.openomada_2g_2.ssid='corp'" not in batch


def test_reconcile_rejects_vlan_when_capability_is_disabled():
    update = parse_config_body(
        {"ssid_2G": {"radioId": 0, "ssid": [{"ssidName": "lab", "vlanId": 30}]}}
    )
    runner = RecordingRunner()

    result = OpenWrtUciAdapter(runner).reconcile(update, _caps())

    assert result.applied is False
    assert "SSID VLAN requested" in result.error
    assert runner.calls == []


def test_ssid_with_a_vlan_pool_is_refused_without_the_capability():
    # Observed: lab, 6.3.0.112, pool 20,21-22.
    update = parse_config_body(
        {"ssid_2G": {"radioId": 0, "ssid": [{"ssidName": "pool", "vlanId": 20, "vlanPoolIds": ["20", "21-22"]}]}}
    )
    runner = RecordingRunner()

    result = OpenWrtUciAdapter(runner).reconcile(update, _caps(supports_ssid_vlan=True))

    assert result.applied is False
    assert "SSID 'pool' uses a VLAN pool" in result.error
    assert runner.calls == []


def test_one_range_entry_with_two_vlans_is_a_pool():
    update = parse_config_body(
        {"ssid_2G": {"radioId": 0, "ssid": [{"ssidName": "pool", "vlanId": 20, "vlanPoolIds": ["20-21"]}]}}
    )

    assert any("VLAN pool" in error for error in validate_update(update, _caps(supports_ssid_vlan=True)))


def test_malformed_vlan_pool_entry_is_refused():
    update = parse_config_body(
        {"ssid_2G": {"radioId": 0, "ssid": [{"ssidName": "pool", "vlanId": 20, "vlanPoolIds": ["20", "x"]}]}}
    )

    errors = validate_update(update, _caps(supports_ssid_vlan=True))

    assert any("not a VLAN ID or range" in error for error in errors)


def test_single_vlan_with_its_pool_entry_still_applies():
    # Observed: VLAN 20 by VLAN ID sends "vlanId": 20, "vlanPoolIds": ["20"].
    for pool in (["20"], ["20-20"], [], None):
        ssid = {"ssidName": "lab", "vlanId": 20}
        if pool is not None:
            ssid["vlanPoolIds"] = pool
        update = parse_config_body({"ssid_2G": {"radioId": 0, "ssid": [ssid]}})

        assert validate_update(update, _caps(supports_ssid_vlan=True)) == ()
        batch = build_uci_batch(update, _caps(supports_ssid_vlan=True))
        assert "set wireless.openomada_2g_lab.network='openomada_vlan20'" in batch


def test_builds_network_interface_for_enabled_ssid_vlan_capability():
    update = parse_config_body(
        {"ssid_2G": {"radioId": 0, "ssid": [{"ssidName": "lab", "vlanId": 30}]}}
    )

    batch = build_uci_batch(update, _caps(supports_ssid_vlan=True))

    # Wi-Fi joins only a bridge: one per VLAN, holding the tagged br-lan.30.
    assert "set network.openomada_vlan30_dev=device" in batch
    assert "set network.openomada_vlan30_dev.name='br-ovlan30'" in batch
    assert "set network.openomada_vlan30_dev.type='bridge'" in batch
    assert "add_list network.openomada_vlan30_dev.ports='br-lan.30'" in batch
    assert "set network.openomada_vlan30=interface" in batch
    assert "set network.openomada_vlan30.proto='none'" in batch
    assert "set network.openomada_vlan30.device='br-ovlan30'" in batch
    assert "commit network" in batch
    assert "set wireless.openomada_2g_lab.network='openomada_vlan30'" in batch
    # br-lan itself is never touched.
    assert not any(line.startswith(("set network.lan", "delete network.lan")) for line in batch)


def test_ssid_vlan_is_on_by_default_with_uci():
    which = lambda name: f"/usr/bin/{name}" if name in {"uci", "ubus"} else None  # noqa: E731
    no_uci = lambda name: None  # noqa: E731
    assert detect_platform_capabilities(env={}, command_exists=which).supports_ssid_vlan
    assert not detect_platform_capabilities(
        env={"OMADA_CAP_SSID_VLAN": "false"}, command_exists=which
    ).supports_ssid_vlan
    assert not detect_platform_capabilities(env={}, command_exists=no_uci).supports_ssid_vlan



def test_option82_is_on_by_default_with_uci_and_nft():
    tools = lambda names: lambda name: f"/usr/bin/{name}" if name in names else None  # noqa: E731
    with_nft = tools({"uci", "ubus", "nft"})
    assert detect_platform_capabilities(env={}, command_exists=with_nft).supports_option82
    assert not detect_platform_capabilities(
        env={"OMADA_CAP_OPTION82": "false"}, command_exists=with_nft
    ).supports_option82
    assert not detect_platform_capabilities(env={}, command_exists=tools({"uci", "ubus"})).supports_option82

class _NetworkRunner(RecordingRunner):
    def __init__(self, network_show=""):
        super().__init__()
        self.network_show = network_show

    def run(self, args, *, input_text=None):
        if tuple(args) == ("uci", "-q", "show", "network"):
            self.calls.append((tuple(args), input_text))
            return CommandResult(0, self.network_show)
        return super().run(args, input_text=input_text)


def test_ssid_vlan_reloads_netifd_before_wifi():
    update = parse_config_body(
        {"ssid_2G": {"radioId": 0, "ssid": [{"ssidName": "lab", "vlanId": 30}]}}
    )
    runner = _NetworkRunner()

    result = OpenWrtUciAdapter(runner).reconcile(update, _caps(supports_ssid_vlan=True))

    assert result.applied
    commands = [call[0] for call in runner.calls]
    assert commands.index(("ubus", "call", "network", "reload")) < commands.index(("wifi", "reload"))


def test_full_sync_removes_ssid_vlans_no_ssid_uses():
    update = parse_config_body(
        {"configVersion": 3, "ssid_2G": {"radioId": 0, "ssid": [{"ssidName": "lab", "vlanId": 30}]}}
    )
    network = (
        "network.lan=interface\n"
        "network.openomada_vlan30=interface\n"
        "network.openomada_vlan30_dev=device\n"
        "network.openomada_vlan40=interface\n"
        "network.openomada_vlan40_dev=device\n"
    )
    runner = _NetworkRunner(network)

    OpenWrtUciAdapter(runner).reconcile(update, _caps(supports_ssid_vlan=True))

    batch = next(call[1] for call in runner.calls if call[0] == ("uci", "-q", "batch"))
    assert "delete network.openomada_vlan40\n" in batch
    assert "delete network.openomada_vlan40_dev\n" in batch
    assert "set network.openomada_vlan30=interface" in batch
    assert "delete network.lan\n" not in batch


def test_ssid_delete_removes_its_vlan_but_keeps_one_still_used():
    # Observed (lab, 6.3.0.112): deleting an SSID sends only that SSID with
    # operation 2, so the agent must work out which VLANs are left.
    update = parse_config_body(
        {"ssid_2G": {"radioId": 0, "ssid": [{"index": 2, "operation": 2, "ssidName": "gone", "vlanId": 20}]}}
    )
    wireless = {
        "radio0": {".type": "wifi-device", "band": "2g"},
        "openomada_2g_1": {".type": "wifi-iface", "openomada_managed": "1", "network": "openomada_vlan30"},
        "openomada_2g_2": {".type": "wifi-iface", "openomada_managed": "1", "network": "openomada_vlan20"},
    }
    network = {
        "lan": {".type": "interface"},
        "openomada_vlan20": {".type": "interface"},
        "openomada_vlan20_dev": {".type": "device"},
        "openomada_vlan30": {".type": "interface"},
        "openomada_vlan30_dev": {".type": "device"},
    }

    batch = build_uci_batch(
        update, _caps(supports_ssid_vlan=True), wireless_state=wireless, network_state=network
    )

    assert "delete wireless.openomada_2g_2" in batch
    assert "delete network.openomada_vlan20" in batch
    assert "delete network.openomada_vlan20_dev" in batch
    assert not any("openomada_vlan30" in line for line in batch)
    assert "commit network" in batch


def test_ssid_delete_keeps_vlans_when_wireless_config_cannot_be_read():
    class _FailingWireless(_NetworkRunner):
        def run(self, args, *, input_text=None):
            if tuple(args) == ("uci", "-q", "show", "wireless"):
                self.calls.append((tuple(args), input_text))
                return CommandResult(1, "", "uci: Entry not found")
            return super().run(args, input_text=input_text)

    update = parse_config_body(
        {"ssid_2G": {"radioId": 0, "ssid": [{"index": 2, "operation": 2, "ssidName": "gone", "vlanId": 20}]}}
    )
    runner = _FailingWireless("network.openomada_vlan30=interface\nnetwork.openomada_vlan30_dev=device\n")

    OpenWrtUciAdapter(runner).reconcile(update, _caps(supports_ssid_vlan=True))

    batches = [call[1] or "" for call in runner.calls if call[0] == ("uci", "-q", "batch")]
    assert not any("openomada_vlan30" in batch for batch in batches)


def test_ssid_edit_without_vlan_runs_no_network_reload():
    update = parse_config_body({"ssid_2G": {"radioId": 0, "ssid": [{"ssidName": "lab"}]}})
    runner = _NetworkRunner()

    OpenWrtUciAdapter(runner).reconcile(update, _caps(supports_ssid_vlan=True))

    assert ("ubus", "call", "network", "reload") not in [call[0] for call in runner.calls]


def test_management_vlan_keeps_its_bridge_and_untagged_ssids_off_it():
    # network.lan sits on the VLAN 30 bridge (management_vlan.py). A full
    # sync with one SSID without a VLAN keeps that bridge and puts the SSID
    # on the untagged interface, not on lan.
    update = parse_config_body({"configVersion": 3, "ssid_2G": {"radioId": 0, "ssid": [{"ssidName": "lab"}]}})
    network = {
        "lan": {".type": "interface", "device": "br-ovlan30", "openomada_mvlan_device": "br-lan"},
        "openomada_untagged": {".type": "interface", "device": "br-lan"},
        "openomada_vlan30": {".type": "interface"},
        "openomada_vlan30_dev": {".type": "device"},
    }

    batch = build_uci_batch(update, _caps(supports_ssid_vlan=True), network_state=network)

    assert "set wireless.openomada_2g_lab.network='openomada_untagged'" in batch
    assert not any("openomada_vlan30" in line for line in batch)


def test_untagged_ssid_stays_on_lan_without_management_vlan():
    update = parse_config_body({"ssid_2G": {"radioId": 0, "ssid": [{"ssidName": "lab"}]}})

    batch = build_uci_batch(update, _caps(), network_state={"lan": {".type": "interface", "device": "br-lan"}})

    assert "set wireless.openomada_2g_lab.network='lan'" in batch


def test_untagged_ssid_stays_untagged_when_the_network_config_cannot_be_read():
    # Management VLAN on, but `uci show network` failed: the old SSIDs show
    # that untagged SSIDs are on openomada_untagged, not on lan (the VLAN).
    update = parse_config_body({"ssid_2G": {"radioId": 0, "ssid": [{"ssidName": "lab"}]}})
    wireless = {"openomada_2g_old": {".type": "wifi-iface", "network": "openomada_untagged"}}

    batch = build_uci_batch(update, _caps(), wireless_state=wireless, network_state={})

    assert "set wireless.openomada_2g_lab.network='openomada_untagged'" in batch


def test_reconcile_accepts_portal_free_policy_as_passive_global_config():
    update = parse_config_body(
        {"portalFreePolicyConfig": {"portalFreePolicy": [{"value": "192.0.2.10"}]}}
    )
    runner = RecordingRunner()

    result = OpenWrtUciAdapter(runner).reconcile(update, _caps(supports_portal=False))

    assert result.applied is True
    assert result.changed is False
    assert runner.calls == []


def test_reconcile_allows_portal_wlan_when_capability_is_enabled():
    update = parse_config_body(
        {"ssid_2G": {"radioId": 0, "ssid": [{"ssidName": "guest", "portal": True}]}}
    )
    runner = RecordingRunner()

    result = OpenWrtUciAdapter(runner).reconcile(update, _caps(supports_portal=True))

    assert result.applied is True
    assert result.changed is True
    calls = _without_state_reads(runner.calls)
    assert calls[0][0] == ("uci", "-q", "batch")
    assert "set wireless.openomada_2g_guest.ssid='guest'" in (calls[0][1] or "")


def test_reconcile_rejects_wpa3_psk_when_capability_is_disabled():
    update = parse_config_body(
        {
            "ssid_2G": {
                "radioId": 0,
                "ssid": [{"ssidName": "lab", "pskVer": 4, "pskKey": "secret-passphrase"}],
            }
        }
    )
    runner = RecordingRunner()

    result = OpenWrtUciAdapter(runner).reconcile(update, _caps(supports_wpa3_psk=False))

    assert result.applied is False
    assert "WPA3-PSK WLAN requested" in result.error
    assert runner.calls == []


def test_reconcile_reports_wifi_reload_failure():
    update = parse_config_body(
        {"ssid_2G": {"radioId": 0, "ssid": [{"ssidName": "lab", "pskKey": "secret-passphrase"}]}}
    )
    runner = RecordingRunner(fail_wifi_reload=True)

    result = OpenWrtUciAdapter(runner).reconcile(update, _caps())

    assert result.applied is False
    assert result.changed is True
    assert result.error == "reload failed"


def test_controller_channel_range_drops_channels_the_radio_cannot_use():
    from open_omada_device_agent.contexts.wireless.domain import RadioChannel, RadioHardware

    hardware = RadioHardware(
        band=RadioBand.FIVE_G,
        channels=(
            RadioChannel(36, 5180),
            RadioChannel(100, 5500, radar=True),
            RadioChannel(149, 5745),
        ),
    )
    # Range saved while DFS worked (e.g. another country): 36, 100, 149.
    update = parse_config_body(
        {"wirelessBasic_5G": {"radioId": 1, "channel": 0, "channelRange": [5180, 5500, 5745]}}
    )

    batch = build_uci_batch(update, _caps(radio_hardware=(hardware,)))

    assert "set wireless.radio1.channels='36 149'" in batch


def test_wlan_section_records_the_controller_ssid_id_for_inform_stats():
    update = parse_config_body(
        {
            "ssid_5G": {
                "radioId": 1,
                "ssid": [{"id": 180126366, "index": 1, "ssidName": "corp"}],
            },
        }
    )

    batch = build_uci_batch(update, _caps())

    assert "set wireless.openomada_5g_1.openomada_ssid_id='180126366'" in batch


def _without_state_reads(calls):
    """Drop the ``uci show wireless`` read that precedes SSID/radio batches."""
    return [call for call in calls if call[0][:3] != ("uci", "-q", "show")]


def _portal_and_open_wlans():
    return parse_config_body(
        {
            "ssid_2G": {
                "radioId": 0,
                "ssid": [
                    {"ssidName": "guest", "portal": True},
                    {"ssidName": "office"},
                ],
            }
        }
    )


def test_portal_ssids_join_the_portal_network_when_configured():
    batch = "\n".join(
        build_uci_batch(
            _portal_and_open_wlans(), _caps(supports_portal=True), portal_network="guest"
        )
    )

    assert "set wireless.openomada_2g_guest.network='guest'" in batch
    assert "set wireless.openomada_2g_office.network='lan'" in batch


def test_portal_ssids_stay_on_lan_without_a_portal_network():
    batch = "\n".join(build_uci_batch(_portal_and_open_wlans(), _caps(supports_portal=True)))

    assert "set wireless.openomada_2g_guest.network='lan'" in batch
