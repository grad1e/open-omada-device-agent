"""Agent SSIDs drop a silent client after 30 s, not hostapd's default 300 s."""
from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.adapters.outbound.openwrt.uci import CLIENT_INACTIVITY_SECONDS, build_uci_batch
from open_omada_device_agent.application.contracts import PlatformCapabilities
from open_omada_device_agent.contexts.wireless.domain import RadioBand


def _caps():
    return PlatformCapabilities(
        platform="openwrt",
        radio_bands=(RadioBand.TWO_G, RadioBand.FIVE_G),
        max_ssids=4,
        supports_wlan_config=True,
    )


def test_every_agent_ssid_sets_max_inactivity():
    update = parse_config_body(
        {
            "ssid_2G": {"radioId": 0, "ssid": [{"index": 1, "ssidName": "lab", "securityMode": 0}]},
            "ssid_5G": {"radioId": 1, "ssid": [{"index": 1, "ssidName": "lab", "securityMode": 0}]},
        }
    )

    batch = build_uci_batch(update, _caps())

    assert CLIENT_INACTIVITY_SECONDS == 30
    lines = [line for line in batch if ".max_inactivity=" in line]
    assert lines == [
        "set wireless.openomada_2g_1.max_inactivity='30'",
        "set wireless.openomada_5g_1.max_inactivity='30'",
    ]
