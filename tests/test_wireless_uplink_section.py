"""A default_<radio> section that is the AP's own uplink is never disabled."""
import pytest

from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.adapters.outbound.openwrt.uci import build_uci_batch
from open_omada_device_agent.adapters.outbound.openwrt.uci_syntax import parse_uci_show
from open_omada_device_agent.application.contracts import PlatformCapabilities
from open_omada_device_agent.contexts.wireless.domain import RadioBand


def _state(mode_line):
    return parse_uci_show(
        "wireless.radio0=wifi-device\n"
        "wireless.radio0.band='2g'\n"
        "wireless.default_radio0=wifi-iface\n"
        "wireless.default_radio0.device='radio0'\n"
        "wireless.default_radio0.network='wwan'\n" + mode_line
    )


def _batch(mode_line):
    update = parse_config_body(
        {"ssid_2G": {"radioId": 0, "ssid": [{"index": 1, "ssidName": "lab", "pskKey": "network-passphrase"}]}}
    )
    caps = PlatformCapabilities(
        platform="openwrt",
        radio_bands=(RadioBand.TWO_G,),
        max_ssids=4,
        supports_wlan_config=True,
        supports_wpa2_psk=True,
    )
    return build_uci_batch(update, caps, wireless_state=_state(mode_line))


@pytest.mark.parametrize("mode", ["sta", "mesh", "adhoc"])
def test_uplink_interface_in_the_default_section_stays_enabled(mode):
    batch = _batch(f"wireless.default_radio0.mode='{mode}'\n")

    assert not any("default_radio0" in line for line in batch)
    assert "set wireless.openomada_2g_1.ssid='lab'" in batch


@pytest.mark.parametrize("mode_line", ["wireless.default_radio0.mode='ap'\n", ""])
def test_stock_access_point_ssid_is_still_disabled(mode_line):
    assert "set wireless.default_radio0.disabled='1'" in _batch(mode_line)
