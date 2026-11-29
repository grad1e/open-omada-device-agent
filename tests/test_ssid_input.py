"""SSID names and 802.11r fields cannot carry control characters."""
import pytest

from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.adapters.outbound.openwrt.uci import validate_update
from open_omada_device_agent.application.contracts import PlatformCapabilities
from open_omada_device_agent.contexts.wireless.domain import InvalidSsid, RadioBand

FT_KEY = "00112233445566778899aabbccddeeff"  # made up


def _ssid(**fields):
    item = {"index": 1, "ssidName": "lab", "pskKey": "network-passphrase", **fields}
    return parse_config_body({"ssid_2G": {"radioId": 0, "ssid": [item]}})


def _wifi_caps():
    return PlatformCapabilities(
        platform="openwrt",
        radio_bands=(RadioBand.TWO_G, RadioBand.FIVE_G),
        max_ssids=4,
        supports_wlan_config=True,
        supports_wpa2_psk=True,
        supports_wpa3_psk=True,
        supports_80211r=True,
    )


@pytest.mark.parametrize("name", ["a\ndelete network.lan", "lab\r", "lab\t5g", "lab\x7f"])
def test_ssid_with_a_control_character_is_refused(name):
    with pytest.raises(InvalidSsid):
        _ssid(ssidName=name)


def test_ssid_with_spaces_quotes_and_non_ascii_is_still_accepted():
    update = _ssid(ssidName="Café 'lab' \"5G\"")

    assert validate_update(update, _wifi_caps()) == ()


@pytest.mark.parametrize(
    "fast_transition",
    [
        {"enable11r": True, "mobilityDomain": "abc\n"},
        {"enable11r": True, "mobilityDomain": "A4CB", "keyRrb": FT_KEY[:-1] + "\n"},
    ],
)
def test_80211r_fields_with_a_trailing_line_break_are_refused(fast_transition):
    update = _ssid(pskVer=2, fastTransition=fast_transition)

    assert any("802.11r" in error for error in validate_update(update, _wifi_caps()))
