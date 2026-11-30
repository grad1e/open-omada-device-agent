"""Components that make the controller send ``roaming`` and ``bandSteering``."""
from open_omada_device_agent.application.contracts import PlatformCapabilities
from open_omada_device_agent.capabilities import ap_components_v2
from open_omada_device_agent.contexts.wireless.domain import RadioBand


def _caps(**overrides):
    values = {"platform": "openwrt", "supports_wlan_config": True,
              "supports_roaming": True, "has_usteer": True, "supports_80211v": True, "has_ubus": True,
              "radio_bands": (RadioBand.TWO_G, RadioBand.FIVE_G)}
    values.update(overrides)
    return PlatformCapabilities(**values)


def test_band_steer_follows_usteer_80211v_and_both_bands():
    full = ap_components_v2(_caps())
    basic = ap_components_v2(_caps(supports_80211v=False))
    no_usteer = ap_components_v2(_caps(has_usteer=False))
    off = ap_components_v2(_caps(supports_roaming=False))
    single_band = ap_components_v2(_caps(radio_bands=(RadioBand.TWO_G,)))

    assert full["bandSteer"] == "1.1"
    for components in (basic, no_usteer, off, single_band):
        assert "bandSteer" not in components


def test_roaming_follows_80211v_with_or_without_usteer():
    full = ap_components_v2(_caps())
    no_usteer = ap_components_v2(_caps(has_usteer=False))
    basic = ap_components_v2(_caps(supports_80211v=False))
    off = ap_components_v2(_caps(supports_roaming=False))

    assert full["roaming"] == "1.3" and no_usteer["roaming"] == "1.3"
    assert "roaming" not in basic and "roaming" not in off
