"""PPSK without RADIUS: one OpenWrt wifi-station per key.

The SSID item is shaped like the one Observed in the lab (Controller
6.3.0.112): ``securityMode`` 4, ``dyVlanMode`` 1, ``pskVer`` 2 and
``ppsk.psks`` with ``pwd`` and optional ``mac`` and ``vlan``. Keys are made up.
"""
from types import SimpleNamespace

import pytest

from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.adapters.outbound.openwrt.device_profile import GenericOpenWrtAccessPointProfile
from open_omada_device_agent.adapters.outbound.openwrt.uci import build_uci_batch, validate_update
from open_omada_device_agent.application.contracts import PlatformCapabilities
from open_omada_device_agent.contexts.wireless.domain import RadioBand

KEY_A = "made-up-key-one"
KEY_B = "made-up-key-two"
SECTION = "openomada_2g_3"


def _caps(**overrides):
    values = {
        "platform": "openwrt",
        "radio_bands": (RadioBand.TWO_G, RadioBand.FIVE_G),
        "max_ssids": 4,
        "supports_wlan_config": True,
        "supports_wpa2_psk": True,
        "supports_ppsk": True,
        "supports_dynamic_vlan": True,
    }
    values.update(overrides)
    return PlatformCapabilities(**values)


def _update(psks=None, **overrides):
    item = {
        "index": 3,
        "id": 512,
        "ssidName": "ppsk-lab",
        "operation": 1,
        "securityMode": 4,
        "dyVlanMode": 1,
        "pskVer": 2,
        "pskCipher": 3,
        "pmfMode": 2,
        "vlanId": 0,
        "ppsk": {"psks": psks if psks is not None else [{"pwd": KEY_A}, {"pwd": KEY_B}]},
        "fastTransition": {"enable11r": False},
    }
    item.update(overrides)
    return parse_config_body({"ssid_2G": {"radioId": 0, "ssid": [item]}})


def _batch(update, caps=None, wireless_state=None):
    return build_uci_batch(update, caps or _caps(), wireless_state=wireless_state)


def test_each_key_becomes_a_station_on_the_ssid():
    update = _update()
    assert validate_update(update, _caps()) == ()
    batch = _batch(update)

    assert f"set wireless.{SECTION}.encryption='psk2+ccmp'" in batch
    assert not any(line.startswith(f"set wireless.{SECTION}.key=") for line in batch)
    for number, key in enumerate((KEY_A, KEY_B)):
        station = f"openomada_ppsk_2g_3_{number}"
        assert f"set wireless.{station}=wifi-station" in batch
        assert f"add_list wireless.{station}.iface='{SECTION}'" in batch
        assert f"set wireless.{station}.key='{key}'" in batch
        assert f"add_list wireless.{station}.mac='00:00:00:00:00:00'" in batch
        assert not any(line.startswith(f"set wireless.{station}.vid=") for line in batch)
    # dyVlanMode 1 comes with PPSK: hostapd may place keys on VLANs.
    assert f"set wireless.{SECTION}.dynamic_vlan='1'" in batch


def test_a_key_can_carry_a_mac_and_a_vlan():
    update = _update([{"pwd": KEY_A, "mac": "02-AA-BB-CC-DD-01", "vlan": 20}])
    assert validate_update(update, _caps()) == ()
    batch = _batch(update)

    assert "add_list wireless.openomada_ppsk_2g_3_0.mac='02:aa:bb:cc:dd:01'" in batch
    assert "set wireless.openomada_ppsk_2g_3_0.vid='20'" in batch


def test_old_stations_of_the_ssid_are_replaced():
    state = {
        SECTION: {".type": "wifi-iface", "openomada_managed": "1"},
        "openomada_ppsk_2g_3_0": {".type": "wifi-station", "openomada_managed": "1", "openomada_iface": SECTION},
        "openomada_ppsk_2g_3_5": {".type": "wifi-station", "openomada_managed": "1", "openomada_iface": SECTION},
        "user_station": {".type": "wifi-station", "openomada_iface": SECTION},
    }
    batch = _batch(_update(), wireless_state=state)

    assert "delete wireless.openomada_ppsk_2g_3_5" in batch
    assert batch.index("delete wireless.openomada_ppsk_2g_3_0") < batch.index(
        "set wireless.openomada_ppsk_2g_3_0=wifi-station"
    )
    assert "delete wireless.user_station" not in batch


def test_a_removed_ppsk_ssid_takes_its_stations_along():
    state = {
        SECTION: {".type": "wifi-iface", "openomada_managed": "1"},
        "openomada_ppsk_2g_3_0": {".type": "wifi-station", "openomada_managed": "1", "openomada_iface": SECTION},
    }
    update = parse_config_body({"ssid_2G": {"radioId": 0, "ssid": [{"index": 3, "ssidName": "ppsk-lab", "operation": 2}]}})
    batch = _batch(update, wireless_state=state)

    assert f"delete wireless.{SECTION}" in batch
    assert "delete wireless.openomada_ppsk_2g_3_0" in batch


@pytest.mark.parametrize(
    ("psks", "overrides", "caps", "message"),
    [
        (None, {}, {"supports_ppsk": False}, "PPSK is not supported"),
        (None, {"securityMode": 5}, {}, "PPSK with RADIUS is not supported"),
        ([], {}, {}, "PPSK without any key; not creating it as an open network"),
        ([{"pwd": "short"}], {}, {}, "PPSK key 1: Wi-Fi key must be 8 to 63 bytes, or 64 hex digits"),
        ([{"pwd": KEY_A, "vlan": 5000}], {}, {}, "PPSK key 1: VLAN 5000 is not 1-4094"),
        ([{"pwd": KEY_A, "mac": "not-a-mac"}], {}, {}, "PPSK key 1: invalid MAC address"),
        (None, {"pskVer": 4}, {}, "PPSK with WPA3 is not supported"),
        (None, {"fastTransition": {"enable11r": True, "mobilityDomain": "a1b2"}}, {}, "802.11r with PPSK is not supported"),
        ([{"pwd": KEY_A}] * 129, {}, {}, "PPSK has 129 keys; at most 128 are supported"),
        ([{"pwd": KEY_A, "vlan": 20}], {}, {"supports_dynamic_vlan": False}, "PPSK keys with a VLAN need the dynamic VLAN capability"),
    ],
)
def test_ppsk_is_refused_when_it_cannot_apply(psks, overrides, caps, message):
    errors = validate_update(_update(psks, **overrides), _caps(**caps))

    assert f"SSID 'ppsk-lab': {message}" in errors


def test_errors_never_show_a_key():
    errors = validate_update(_update([{"pwd": "short"}, {"pwd": KEY_A, "vlan": 5000}]), _caps())

    assert errors
    assert not any("short" in error or KEY_A in error for error in errors)



@pytest.mark.parametrize("supported", [True, False])
def test_dev_cap_reports_ppsk_only_when_the_capability_is_on(supported):
    # Without supportPPSK the controller leaves PPSK SSIDs out of the SET.
    profile = GenericOpenWrtAccessPointProfile.__new__(GenericOpenWrtAccessPointProfile)
    profile._capabilities = _caps(supports_ppsk=supported, radio_bands=())
    profile._settings = SimpleNamespace()
    cap = profile.dev_cap()

    assert cap.get("supportPPSK") == (1 if supported else None)
    assert cap.get("ppskNum") == (128 if supported else None)


def test_ppsk_without_vlans_works_without_dynamic_vlan():
    # dyVlanMode 1 comes with every PPSK SSID, even with no key on a VLAN.
    update = _update()
    caps = _caps(supports_dynamic_vlan=False)

    assert validate_update(update, caps) == ()
    batch = _batch(update, caps)
    assert "set wireless.openomada_ppsk_2g_3_0=wifi-station" in batch
    assert not any(".dynamic_vlan=" in line for line in batch)


def test_ppsk_is_refused_on_6ghz():
    item = {
        "index": 3, "id": 512, "ssidName": "ppsk-lab", "operation": 1, "securityMode": 4,
        "dyVlanMode": 1, "pskVer": 2, "ppsk": {"psks": [{"pwd": KEY_A}]},
    }
    update = parse_config_body({"ssid_6G": {"radioId": 2, "ssid": [item]}})
    caps = _caps(radio_bands=(RadioBand.TWO_G, RadioBand.FIVE_G, RadioBand.SIX_G))

    assert "SSID 'ppsk-lab': PPSK is not supported on 6 GHz" in validate_update(update, caps)
