"""Components that make the controller send ``roaming`` and ``bandSteering``."""
from open_omada_device_agent.application.contracts import PlatformCapabilities
from open_omada_device_agent.capabilities import ap_components_v2
from open_omada_device_agent.contexts.wireless.domain import RadioBand


def _caps(**overrides):
    values = {"platform": "openwrt", "supports_wlan_config": True,
              "supports_roaming": True, "supports_80211v": True,
              "radio_bands": (RadioBand.TWO_G, RadioBand.FIVE_G)}
    values.update(overrides)
    return PlatformCapabilities(**values)


def test_components_follow_usteer_and_80211v():
    full = ap_components_v2(_caps())
    basic = ap_components_v2(_caps(supports_80211v=False))
    none = ap_components_v2(_caps(supports_roaming=False))
    single_band = ap_components_v2(_caps(radio_bands=(RadioBand.TWO_G,)))

    assert full["roaming"] == "1.3" and full["bandSteer"] == "1.1"
    assert basic["roaming"] == "1.3" and "bandSteer" not in basic
    assert "roaming" not in none and "bandSteer" not in none
    assert single_band["roaming"] == "1.3" and "bandSteer" not in single_band
