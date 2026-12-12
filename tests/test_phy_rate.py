"""INFORM ``wSettings_*.txR``: the radio's top PHY rate as text."""
import json

from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.adapters.outbound.openwrt.phy_rate import top_phy_rate
from open_omada_device_agent.adapters.outbound.openwrt.telemetry import OpenWrtWirelessTelemetry
from open_omada_device_agent.contexts.wireless.domain import RadioBand


def test_matches_what_an_eap225_sends():
    # Observed: lab EAP225, two streams, Controller 6.3.0.112.
    assert top_phy_rate("HT20", "20MHz", 2) == "144.4Mbps"
    assert top_phy_rate("VHT80", "40MHz", 2) == "400.0Mbps"
    assert top_phy_rate("VHT80", "80MHz", 2) == "866.7Mbps"


def test_other_modes_and_widths():
    assert top_phy_rate("HT40", "40MHz", 1) == "150.0Mbps"
    assert top_phy_rate("VHT20", "20MHz", 2) == "173.3Mbps"  # MCS 8 at 20 MHz
    assert top_phy_rate("HE80", "80MHz", 2) == "1201.0Mbps"
    assert top_phy_rate("HE20", "20MHz", 2) == "286.8Mbps"
    assert top_phy_rate("EHT320", "320MHz", 2) == "5764.7Mbps"


def test_vht_on_2ghz_is_rated_as_ht():
    assert top_phy_rate("VHT20", "20MHz", 2, two_g=True) == "144.4Mbps"


def test_unknown_input_gives_none():
    assert top_phy_rate("", "80MHz", 2) is None
    assert top_phy_rate("NOHT", "20MHz", 2) is None
    assert top_phy_rate("HT80", "80MHz", 2) is None
    assert top_phy_rate("HE80", "80MHz", 0) is None


STATUS = {
    "radio0": {
        "config": {"band": "5g", "channel": 36, "htmode": "VHT80"},
        "interfaces": [{"ifname": "phy0-ap0", "config": {"ssid": "lab5"}}],
    },
    "radio1": {
        "config": {"band": "2g", "channel": 6, "htmode": "HT20"},
        "interfaces": [{"ifname": "phy1-ap0", "config": {"ssid": "lab2"}}],
    },
}


class _Runner:
    def run(self, args, *, input_text=None):
        args = tuple(args)
        if args == ("ubus", "call", "network.wireless", "status"):
            return CommandResult(0, json.dumps(STATUS), "")
        if args == ("iw", "dev", "phy0-ap0", "info"):
            return CommandResult(0, "Interface phy0-ap0\n\tchannel 36 (5180 MHz), width: 40 MHz\n", "")
        return CommandResult(1, "", "")


def test_telemetry_uses_the_live_width_and_the_band_streams():
    telemetry = OpenWrtWirelessTelemetry(_Runner(), streams={RadioBand.FIVE_G: 2, RadioBand.TWO_G: 2})
    payload = telemetry.collect()
    assert payload["wSettings_5G"]["txR"] == "400.0Mbps"
    assert payload["wSettings_2G"]["txR"] == "144.4Mbps"


def test_no_txr_without_stream_counts():
    payload = OpenWrtWirelessTelemetry(_Runner()).collect()
    assert "txR" not in payload["wSettings_5G"]


def test_wsettings_carry_the_region_code():
    payload = OpenWrtWirelessTelemetry(_Runner(), region=841).collect()
    assert payload["wSettings_5G"]["region"] == 841
    assert payload["wSettings_2G"]["region"] == 841
    assert "region" not in OpenWrtWirelessTelemetry(_Runner()).collect()["wSettings_5G"]


def test_mode_and_width_survive_a_wifi_reload_gap():
    # During ``wifi reload`` the status briefly has no htmode. The controller
    # then showed "802.11undefined" (Observed: home Jio, 2026-12-12).
    runner = _Runner()
    telemetry = OpenWrtWirelessTelemetry(runner)
    before = telemetry.collect()["wSettings_2G"]
    assert before["rdMode"] == "b/g/n mixed" and before["bw"] == "HT20"

    reloading = json.loads(json.dumps(STATUS))
    del reloading["radio1"]["config"]["htmode"]
    runner.run = lambda args, *, input_text=None: (
        CommandResult(0, json.dumps(reloading), "")
        if tuple(args) == ("ubus", "call", "network.wireless", "status")
        else CommandResult(1, "", "")
    )
    during = telemetry.collect()["wSettings_2G"]
    assert during["rdMode"] == "b/g/n mixed" and during["bw"] == "HT20"


def test_a_legacy_radio_gets_no_old_mode():
    runner = _Runner()
    telemetry = OpenWrtWirelessTelemetry(runner)
    telemetry.collect()
    legacy = json.loads(json.dumps(STATUS))
    legacy["radio1"]["config"]["htmode"] = "NOHT"
    runner.run = lambda args, *, input_text=None: (
        CommandResult(0, json.dumps(legacy), "")
        if tuple(args) == ("ubus", "call", "network.wireless", "status")
        else CommandResult(1, "", "")
    )
    info = telemetry.collect()["wSettings_2G"]
    assert info["bw"] == "NOHT" and "rdMode" not in info


def test_mode_is_kept_when_the_width_comes_back_before_htmode():
    runner = _Runner()
    telemetry = OpenWrtWirelessTelemetry(runner)
    telemetry.collect()
    reloading = json.loads(json.dumps(STATUS))
    del reloading["radio0"]["config"]["htmode"]

    def run(args, *, input_text=None):
        args = tuple(args)
        if args == ("ubus", "call", "network.wireless", "status"):
            return CommandResult(0, json.dumps(reloading), "")
        if args == ("iw", "dev", "phy0-ap0", "info"):
            return CommandResult(0, "Interface phy0-ap0\n\tchannel 36 (5180 MHz), width: 40 MHz\n", "")
        return CommandResult(1, "", "")

    runner.run = run
    info = telemetry.collect()["wSettings_5G"]
    assert info["bw"] == "40MHz"  # the live width from iw
    assert info["rdMode"] == "a/n/ac mixed"  # kept from before the reload
