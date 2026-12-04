"""Settings nothing applies are refused, whatever their capability switch says.

RADIUS is applied only with WPA-Enterprise (tests/test_wpa_enterprise.py).
"""
import pytest

from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.adapters.outbound.openwrt.uci import validate_update
from open_omada_device_agent.application.contracts import PlatformCapabilities
from open_omada_device_agent.contexts.wireless.domain import RadioBand


def _errors(switches_on, **ssid):
    item = {"index": 1, "ssidName": "lab", **ssid}
    update = parse_config_body({"ssid_2G": {"radioId": 0, "ssid": [item]}})
    caps = PlatformCapabilities(
        platform="openwrt",
        radio_bands=(RadioBand.TWO_G,),
        max_ssids=4,
        supports_wlan_config=True,
        supports_wpa2_psk=True,
        supports_ssid_vlan=True,
        supports_radius=switches_on,
        supports_dynamic_vlan=switches_on,
        supports_option82=switches_on,
    )
    return validate_update(update, caps)


@pytest.mark.parametrize("switches_on", [False, True])
@pytest.mark.parametrize(
    ("ssid", "message"),
    [
        # No securityMode and no key: this was written as an open network.
        ({"radiusAuth": {"servers": [{"ip": "192.0.2.5"}]}}, "RADIUS for an SSID is only supported with WPA-Enterprise"),
        ({"pskKey": "network-passphrase", "radiusAccounting": {"enable": True}}, "RADIUS for an SSID is only supported with WPA-Enterprise"),
        ({"pskKey": "network-passphrase", "dyVlanMode": 1}, "dynamic VLAN is not implemented"),
    ],
)
def test_setting_is_refused_with_the_switch_on_or_off(switches_on, ssid, message):
    assert message in _errors(switches_on, **ssid)


def test_plain_psk_ssid_is_still_accepted():
    assert _errors(True, pskKey="network-passphrase", dyVlanMode=0) == ()
