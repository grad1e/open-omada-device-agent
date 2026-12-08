from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import (
    parse_config_body,
)
from open_omada_device_agent.adapters.outbound.openwrt.uci import (
    OpenWrtUciAdapter,
    _wlan_section,
    build_uci_batch,
    validate_update,
)
from open_omada_device_agent.adapters.outbound.openwrt.uci_syntax import parse_uci_show
from open_omada_device_agent.application.contracts import PlatformCapabilities
from open_omada_device_agent.capabilities import ap_components_v2
from open_omada_device_agent.contexts.wireless.domain import ClientLimit, RadioBand
from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult

UCI_SHOW = """wireless.radio0=wifi-device
wireless.radio0.band='2g'
wireless.radio0.maxassoc='30'
wireless.radio1=wifi-device
wireless.radio1.band='5g'
wireless.radio1.openomada_uapsd='0'
wireless.radio1.openomada_dtim='2'
wireless.radio1.rssi_reject_assoc_rssi='-75'
wireless.openomada_2g_1=wifi-iface
wireless.openomada_2g_1.device='radio0'
wireless.openomada_2g_1.openomada_managed='1'
wireless.default_radio0=wifi-iface
wireless.default_radio0.device='radio0'
"""


def _caps(**overrides):
    values = {
        "platform": "openwrt",
        "has_uci": True,
        "radio_bands": (RadioBand.TWO_G, RadioBand.FIVE_G),
        "max_ssids": 4,
        "supports_wlan_config": True,
        "supports_wpa2_psk": True,
    }
    values.update(overrides)
    return PlatformCapabilities(**values)


def test_parse_uci_show_keeps_types_and_options():
    state = parse_uci_show(UCI_SHOW)

    assert state["radio1"][".type"] == "wifi-device"
    assert state["radio1"]["rssi_reject_assoc_rssi"] == "-75"
    assert state["openomada_2g_1"]["device"] == "radio0"


def test_mapper_merges_advanced_keys_per_band():
    update = parse_config_body(
        {
            "loadBalance_2G": {"radioId": 0, "enable": 1, "maxAssocClient": 20},
            "rssi_2G": {"enable": False, "threshold": -95},
            "qosConfig_2G": {"radioId": 0, "uapsdEnable": 0, "wmmEnable": 1},
            "wirelessAdv_5G": {"radioId": 1, "ofdma": 1, "dtimPeriod": 1},
            "rssi_5G": {"enable": True, "threshold": -80},
        }
    )

    assert update.unhandled_keys == ()
    by_band = {advanced.band: advanced for advanced in update.radio_advanced}
    two_g = by_band[RadioBand.TWO_G]
    assert two_g.radio_id == 0
    assert two_g.max_clients == ClientLimit(enabled=True, value=20)
    assert two_g.rssi_threshold == ClientLimit(enabled=False, value=-95)
    assert two_g.uapsd is False
    five_g = by_band[RadioBand.FIVE_G]
    assert five_g.rssi_threshold == ClientLimit(enabled=True, value=-80)
    assert five_g.ofdma is True
    assert five_g.max_clients is None and five_g.uapsd is None


def test_batch_sets_radio_limits_and_uapsd_on_managed_ssids():
    update = parse_config_body(
        {
            "loadBalance_2G": {"radioId": 0, "enable": 1, "maxAssocClient": 20},
            "qosConfig_2G": {"radioId": 0, "uapsdEnable": 0},
            "rssi_5G": {"enable": 1, "threshold": -80},
        }
    )

    batch = build_uci_batch(update, _caps(), wireless_state=parse_uci_show(UCI_SHOW))

    assert "set wireless.radio0.maxassoc='20'" in batch
    assert "set wireless.radio0.openomada_uapsd='0'" in batch
    assert "set wireless.openomada_2g_1.uapsd='0'" in batch
    # Unmanaged SSIDs (OpenWrt defaults) are left alone.
    assert not any("default_radio0.uapsd" in line for line in batch)
    assert "set wireless.radio1.rssi_reject_assoc_rssi='-80'" in batch
    assert batch[-1] == "commit wireless"


def test_batch_removes_limits_only_when_they_are_set():
    update = parse_config_body(
        {
            "loadBalance_2G": {"radioId": 0, "enable": 0, "maxAssocClient": 1},
            "loadBalance_5G": {"radioId": 1, "enable": 0, "maxAssocClient": 1},
            "rssi_5G": {"enable": 0, "threshold": -95},
        }
    )

    batch = build_uci_batch(update, _caps(), wireless_state=parse_uci_show(UCI_SHOW))

    assert "delete wireless.radio0.maxassoc" in batch
    assert "delete wireless.radio1.rssi_reject_assoc_rssi" in batch
    assert not any("radio1.maxassoc" in line for line in batch)


def test_rebuilt_ssids_get_the_radio_uapsd_setting_again():
    update = parse_config_body(
        {"ssid_5G": {"ssid": [{"ssidName": "lab", "ssidId": 7}]}}
    )
    section = _wlan_section(update.wlans[0])

    batch = build_uci_batch(update, _caps(), wireless_state=parse_uci_show(UCI_SHOW))

    assert f"set wireless.{section}.uapsd='0'" in batch
    assert batch.index(f"set wireless.{section}.uapsd='0'") > batch.index(
        f"delete wireless.{section}"
    )


def test_ofdma_alone_changes_nothing():
    update = parse_config_body({"wirelessAdv_2G": {"radioId": 0, "ofdma": 0}})

    assert build_uci_batch(update, _caps(), wireless_state={}) == ()


def test_validation_rejects_bad_limits():
    update = parse_config_body(
        {
            "loadBalance_2G": {"enable": 1, "maxAssocClient": 0},
            "rssi_5G": {"enable": 1, "threshold": 10},
        }
    )

    errors = validate_update(update, _caps())

    assert any("Maximum Associated Clients" in error for error in errors)
    assert any("RSSI Threshold" in error for error in errors)
    assert validate_update(update, _caps(supports_wlan_config=False))


class _Runner:
    def __init__(self):
        self.calls = []

    def run(self, args, *, input_text=None):
        self.calls.append((tuple(args), input_text))
        if tuple(args) == ("uci", "-q", "show", "wireless"):
            return CommandResult(0, UCI_SHOW)
        return CommandResult(0)


def test_adapter_reads_state_then_applies_and_reloads():
    runner = _Runner()
    update = parse_config_body({"qosConfig_5G": {"radioId": 1, "uapsdEnable": 1}})

    result = OpenWrtUciAdapter(runner).reconcile(update, _caps())

    assert (result.applied, result.changed) == (True, True)
    assert [call[0] for call in runner.calls] == [
        ("uci", "-q", "show", "wireless"),
        ("uci", "-q", "batch"),
        ("uci", "changes", "wireless"),
        ("wifi", "reload"),
    ]
    assert "set wireless.radio1.openomada_uapsd='1'" in runner.calls[1][1]


def test_components_follow_wlan_support():
    assert "rssiFilter" not in ap_components_v2(_caps(supports_wlan_config=False))
    components = ap_components_v2(_caps())
    assert components["lb"] == "1.0"
    assert components["rssiFilter"] == "1.0"
    assert components["qos"] == "1.0"
    assert components["wlanAdv"] == "1.1"


def test_batch_sets_dtim_on_the_radio_and_its_managed_ssids():
    update = parse_config_body({"wirelessAdv_2G": {"radioId": 0, "dtimPeriod": 3}})

    batch = build_uci_batch(update, _caps(), wireless_state=parse_uci_show(UCI_SHOW))

    assert "set wireless.radio0.openomada_dtim='3'" in batch
    assert "set wireless.openomada_2g_1.dtim_period='3'" in batch
    assert not any("default_radio0.dtim_period" in line for line in batch)


def test_dtim_outside_the_controller_range_is_ignored():
    update = parse_config_body({"wirelessAdv_2G": {"radioId": 0, "dtimPeriod": 0}})

    batch = build_uci_batch(update, _caps(), wireless_state=parse_uci_show(UCI_SHOW))

    assert not any("dtim" in line for line in batch)


def test_rebuilt_ssids_get_the_radio_dtim_setting_again():
    update = parse_config_body(
        {"ssid_5G": {"ssid": [{"ssidName": "lab", "ssidId": 7}]}}
    )
    section = _wlan_section(update.wlans[0])

    batch = build_uci_batch(update, _caps(), wireless_state=parse_uci_show(UCI_SHOW))

    assert f"set wireless.{section}.dtim_period='2'" in batch


def test_full_sync_sets_dtim_on_rebuilt_ssids():
    update = parse_config_body(
        {
            "ssid_2G": {"ssid": [{"ssidName": "lab", "ssidId": 7}]},
            "wirelessAdv_2G": {"radioId": 0, "dtimPeriod": 3},
        }
    )
    section = _wlan_section(update.wlans[0])

    batch = build_uci_batch(update, _caps(), wireless_state=parse_uci_show(UCI_SHOW))

    assert f"set wireless.{section}.dtim_period='3'" in batch
    assert batch.index(f"set wireless.{section}.dtim_period='3'") > batch.index(
        f"delete wireless.{section}"
    )


def test_invalid_dtim_keeps_the_value_already_on_the_radio():
    state = parse_uci_show(UCI_SHOW)
    update = parse_config_body(
        {
            "ssid_5G": {"ssid": [{"ssidName": "lab", "ssidId": 7}]},
            "wirelessAdv_5G": {"radioId": 1, "dtimPeriod": 300},
        }
    )
    section = _wlan_section(update.wlans[0])

    batch = build_uci_batch(update, _caps(), wireless_state=state)

    assert not any("openomada_dtim" in line for line in batch)
    assert f"set wireless.{section}.dtim_period='2'" in batch


OWNED_STATE = """wireless.radio0=wifi-device
wireless.radio0.band='2g'
wireless.radio0.beacon_int='200'
wireless.radio0.openomada_beacon_int='1'
wireless.radio1=wifi-device
wireless.radio1.band='5g'
wireless.radio1.beacon_int='150'
"""


def test_mapper_reads_the_custom_beacon_interval():
    update = parse_config_body(
        {
            "wirelessAdv_2G": {"radioId": 0, "beaconIntvMode": 1, "beaconInterval": 200},
            "wirelessAdv_5G": {"radioId": 1, "beaconIntvMode": 0, "beaconInterval": 300},
        }
    )

    by_band = {advanced.band: advanced for advanced in update.radio_advanced}
    assert by_band[RadioBand.TWO_G].beacon_interval == ClientLimit(enabled=True, value=200)
    assert by_band[RadioBand.FIVE_G].beacon_interval == ClientLimit(enabled=False, value=300)


def test_custom_beacon_interval_is_set_on_the_radio():
    update = parse_config_body(
        {"wirelessAdv_2G": {"radioId": 0, "beaconIntvMode": 1, "beaconInterval": 200}}
    )

    batch = build_uci_batch(update, _caps(), wireless_state=parse_uci_show(UCI_SHOW))

    assert "set wireless.radio0.beacon_int='200'" in batch
    assert "set wireless.radio0.openomada_beacon_int='1'" in batch


def test_auto_beacon_interval_removes_only_what_the_agent_set():
    update = parse_config_body(
        {
            "wirelessAdv_2G": {"radioId": 0, "beaconIntvMode": 0, "beaconInterval": 300},
            "wirelessAdv_5G": {"radioId": 1, "beaconIntvMode": 0, "beaconInterval": 300},
        }
    )

    batch = build_uci_batch(update, _caps(), wireless_state=parse_uci_show(OWNED_STATE))

    assert "delete wireless.radio0.beacon_int" in batch
    assert "delete wireless.radio0.openomada_beacon_int" in batch
    # The 5 GHz beacon interval was not set by the agent: leave it alone.
    assert not any("radio1" in line for line in batch)


def test_beacon_interval_outside_the_controller_range_is_ignored():
    update = parse_config_body(
        {"wirelessAdv_2G": {"radioId": 0, "beaconIntvMode": 1, "beaconInterval": 10}}
    )

    batch = build_uci_batch(update, _caps(), wireless_state=parse_uci_show(UCI_SHOW))

    assert not any("beacon_int" in line for line in batch)


def test_airtime_fairness_sets_airtime_mode_on_the_radio():
    update = parse_config_body(
        {
            "wirelessAdv_2G": {"radioId": 0, "airtimeFairness": True},
            "wirelessAdv_5G": {"radioId": 1, "airtimeFairness": False},
        }
    )

    batch = build_uci_batch(update, _caps(), wireless_state=parse_uci_show(UCI_SHOW))

    assert "set wireless.radio0.airtime_mode='1'" in batch
    assert "set wireless.radio0.openomada_airtime_mode='1'" in batch
    # Off with nothing set by the agent: no change.
    assert not any("radio1" in line and "airtime" in line for line in batch)


def test_airtime_fairness_off_removes_only_what_the_agent_set():
    state = parse_uci_show(
        "wireless.radio0=wifi-device\n"
        "wireless.radio0.airtime_mode='1'\n"
        "wireless.radio0.openomada_airtime_mode='1'\n"
        "wireless.radio1=wifi-device\n"
        "wireless.radio1.airtime_mode='2'\n"
    )
    update = parse_config_body(
        {
            "wirelessAdv_2G": {"radioId": 0, "airtimeFairness": False},
            "wirelessAdv_5G": {"radioId": 1, "airtimeFairness": False},
        }
    )

    batch = build_uci_batch(update, _caps(), wireless_state=state)

    assert "delete wireless.radio0.airtime_mode" in batch
    assert "delete wireless.radio0.openomada_airtime_mode" in batch
    # A mode set by hand on 5 GHz is not the agent's to remove.
    assert not any("radio1" in line for line in batch)


def test_custom_probe_response_threshold_sets_rssi_ignore_probe_request():
    update = parse_config_body(
        {
            "wirelessAdv_2G": {"radioId": 0, "probeRespMode": 2, "probeRespThres": -80},
            "wirelessAdv_5G": {"radioId": 1, "probeRespMode": 0, "probeRespThres": -95},
        }
    )

    by_band = {advanced.band: advanced for advanced in update.radio_advanced}
    assert by_band[RadioBand.TWO_G].probe_response_threshold == ClientLimit(enabled=True, value=-80)
    assert by_band[RadioBand.FIVE_G].probe_response_threshold == ClientLimit(enabled=False, value=-95)

    batch = build_uci_batch(update, _caps(), wireless_state=parse_uci_show(UCI_SHOW))

    assert "set wireless.radio0.rssi_ignore_probe_request='-80'" in batch
    assert "set wireless.radio0.openomada_rssi_ignore_probe_request='1'" in batch
    assert not any("radio1" in line and "probe" in line for line in batch)


def test_auto_probe_response_threshold_removes_only_what_the_agent_set():
    state = parse_uci_show(
        "wireless.radio0=wifi-device\n"
        "wireless.radio0.rssi_ignore_probe_request='-80'\n"
        "wireless.radio0.openomada_rssi_ignore_probe_request='1'\n"
        "wireless.radio1=wifi-device\n"
        "wireless.radio1.rssi_ignore_probe_request='-70'\n"
    )
    update = parse_config_body(
        {
            "wirelessAdv_2G": {"radioId": 0, "probeRespMode": 1, "probeRespThres": -95},
            "wirelessAdv_5G": {"radioId": 1, "probeRespMode": 0, "probeRespThres": -95},
        }
    )

    batch = build_uci_batch(update, _caps(), wireless_state=state)

    assert "delete wireless.radio0.rssi_ignore_probe_request" in batch
    assert "delete wireless.radio0.openomada_rssi_ignore_probe_request" in batch
    # A value set by hand on 5 GHz is not the agent's to remove.
    assert not any("radio1" in line for line in batch)


def test_probe_response_threshold_outside_the_controller_range_is_ignored():
    update = parse_config_body(
        {"wirelessAdv_2G": {"radioId": 0, "probeRespMode": 2, "probeRespThres": -120}}
    )

    batch = build_uci_batch(update, _caps(), wireless_state=parse_uci_show(UCI_SHOW))

    assert not any("rssi_ignore_probe_request" in line for line in batch)
