"""Incremental SETs (configVersionInc) carry only the SSIDs that changed.

Observed (lab, Controller 6.3.0.112): add, edit and delete of one WLAN each
send only that SSID per band, with operation 1, 3 and 2. Radio-wide settings
that depend on every SSID (802.11 Rate Control, the per-radio SSID limit)
must still count the agent SSIDs the SET does not carry.
"""
from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.adapters.outbound.openwrt.uci import build_uci_batch
from open_omada_device_agent.adapters.outbound.openwrt.uci_syntax import parse_uci_show
from open_omada_device_agent.application.contracts import PlatformCapabilities
from open_omada_device_agent.contexts.wireless.domain import RadioBand, RateControl

MIN_24_REQUIRE = 0x30F00  # 24 Mbps minimum, CCK off, require clients (Observed)
MIN_36 = 0x10E00  # 36 Mbps minimum (Observed)
STORED_24 = f"{MIN_24_REQUIRE},0"

CAPS = PlatformCapabilities(
    platform="openwrt",
    has_uci=True,
    radio_bands=(RadioBand.TWO_G, RadioBand.FIVE_G),
    max_ssids=4,
    supports_wlan_config=True,
    supports_wpa2_psk=True,
)


def _state(*ssids, rates_owned=True):
    """radio0 (2.4 GHz) with agent SSIDs given as (index, stored rate_ctl or None, owe twin)."""
    lines = [
        "wireless.radio0=wifi-device",
        "wireless.radio0.band='2g'",
        "wireless.radio1=wifi-device",
        "wireless.radio1.band='5g'",
    ]
    if rates_owned:
        lines += ["wireless.radio0.openomada_rates='1'", "wireless.radio0.supported_rates='24000'"]
    for index, stored, twin in ssids:
        section = f"openomada_2g_{index}"
        lines += [
            f"wireless.{section}=wifi-iface",
            f"wireless.{section}.device='radio0'",
            f"wireless.{section}.openomada_managed='1'",
        ]
        if stored is not None:
            lines.append(f"wireless.{section}.openomada_rate_ctl='{stored}'")
        if twin:
            lines.append(f"wireless.{section}.owe_transition='1'")
    return parse_uci_show("\n".join(lines) + "\n")


def _item(index, operation, rate_ctl=0):
    return {"index": index, "id": 100 + index, "ssidName": f"lab{index}", "securityMode": 0,
            "operation": operation, "rateCtl": rate_ctl, "manageRateCtl": 0}


def _inc(*items):
    return parse_config_body({"configVersionInc": 1, "ssid_2G": {"radioId": 0, "ssid": list(items)}})


def _radio_rate_lines(batch):
    return [line for line in batch if ".radio0." in line]


def test_rate_codes_round_trip():
    for codes in ((MIN_24_REQUIRE, 0), (0x50F00, 0x10080), (MIN_36, 0)):
        assert RateControl.from_codes(*codes).to_codes() == codes


def test_each_ssid_stores_its_rate_control():
    batch = build_uci_batch(_inc(_item(1, 1, MIN_24_REQUIRE), _item(2, 1)), CAPS, wireless_state=_state())

    assert f"set wireless.openomada_2g_1.openomada_rate_ctl='{STORED_24}'" in batch
    assert "set wireless.openomada_2g_2.openomada_rate_ctl='0,0'" in batch


def test_deleting_one_ssid_keeps_the_rates_the_other_still_wants():
    state = _state((1, STORED_24, False), (2, STORED_24, False))

    batch = build_uci_batch(_inc(_item(2, 2)), CAPS, wireless_state=state)

    assert "delete wireless.openomada_2g_2" in batch
    assert "delete wireless.radio0.openomada_rates" not in batch
    assert "add_list wireless.radio0.supported_rates='24000'" in batch
    assert "set wireless.radio0.openomada_rates='1'" in batch


def test_deleting_the_last_rate_ssid_clears_the_rates():
    state = _state((1, "0,0", False), (2, STORED_24, False))

    batch = build_uci_batch(_inc(_item(2, 2)), CAPS, wireless_state=state)

    assert "delete wireless.radio0.openomada_rates" in batch
    assert not any(line.startswith("add_list wireless.radio0.") for line in batch)


def test_adding_an_ssid_that_disagrees_leaves_the_radio_on_defaults(caplog):
    state = _state((1, STORED_24, False))

    with caplog.at_level("WARNING"):
        batch = build_uci_batch(_inc(_item(2, 1, MIN_36)), CAPS, wireless_state=state)

    assert "different 802.11 Rate Control" in caplog.text
    assert "delete wireless.radio0.openomada_rates" in batch
    assert not any(line.startswith("add_list wireless.radio0.") for line in batch)


def test_ssid_without_a_stored_value_leaves_the_radio_rates_alone():
    # Built by an older agent version: its Rate Control is Unknown.
    state = _state((1, None, False))

    batch = build_uci_batch(_inc(_item(2, 1)), CAPS, wireless_state=state)

    assert _radio_rate_lines(batch) == []


def test_full_sync_ignores_stored_values():
    state = _state((1, STORED_24, False), (2, STORED_24, False))
    update = parse_config_body({"configVersion": 9, "ssid_2G": {"radioId": 0, "ssid": [_item(1, 1)]}})

    batch = build_uci_batch(update, CAPS, wireless_state=state)

    # The full list says SSID 1 has Rate Control off and SSID 2 is gone.
    assert "delete wireless.openomada_2g_2" in batch
    assert "delete wireless.radio0.openomada_rates" in batch


def test_incremental_add_over_the_limit_is_left_out(caplog):
    state = _state(*((index, "0,0", False) for index in range(1, 5)))

    with caplog.at_level("WARNING"):
        batch = build_uci_batch(_inc(_item(5, 1)), CAPS, wireless_state=state)

    assert "set wireless.openomada_2g_5=wifi-iface" not in batch
    assert "SSID limit is 4 per radio" in caplog.text
    assert not any(f"delete wireless.openomada_2g_{index}" == line for index in range(1, 5) for line in batch)


def test_owe_twin_takes_two_slots_in_the_limit():
    state = _state((1, "0,0", True), (2, "0,0", False), (3, "0,0", False))

    batch = build_uci_batch(_inc(_item(4, 1)), CAPS, wireless_state=state)

    assert "set wireless.openomada_2g_4=wifi-iface" not in batch


def test_incremental_add_within_the_limit_is_built():
    state = _state((1, "0,0", False), (2, "0,0", False), (3, "0,0", False))

    batch = build_uci_batch(_inc(_item(4, 1)), CAPS, wireless_state=state)

    assert "set wireless.openomada_2g_4=wifi-iface" in batch


def test_edit_of_an_existing_ssid_does_not_count_it_twice():
    state = _state(*((index, "0,0", False) for index in range(1, 5)))

    batch = build_uci_batch(_inc(_item(4, 3)), CAPS, wireless_state=state)

    assert "set wireless.openomada_2g_4=wifi-iface" in batch


def test_same_ssid_sent_off_and_on_is_kept():
    state = _state((1, "0,0", False), (2, "0,0", False))

    batch = build_uci_batch(_inc(_item(2, 2), _item(2, 3)), CAPS, wireless_state=state)

    assert "set wireless.openomada_2g_2=wifi-iface" in batch
    # Rebuilding deletes the section once, right before setting it again.
    assert batch.count("delete wireless.openomada_2g_2") == 1


def test_older_ssid_blocks_a_rate_change_on_its_radio_with_a_warning(caplog):
    state = _state((1, None, False))

    with caplog.at_level("WARNING"):
        batch = build_uci_batch(_inc(_item(2, 1, MIN_24_REQUIRE)), CAPS, wireless_state=state)

    assert "no stored 802.11 Rate Control" in caplog.text
    assert _radio_rate_lines(batch) == []
    # The SSID itself is still built and stores its value for next time.
    assert f"set wireless.openomada_2g_2.openomada_rate_ctl='{STORED_24}'" in batch


def test_5g2_sections_count_on_5g2_not_5g():
    caps = PlatformCapabilities(
        platform="openwrt",
        has_uci=True,
        radio_bands=(RadioBand.TWO_G, RadioBand.FIVE_G, RadioBand.FIVE_G2),
        max_ssids=1,
        supports_wlan_config=True,
        supports_wpa2_psk=True,
    )
    state = parse_uci_show(
        "wireless.radio1=wifi-device\nwireless.radio1.band='5g'\n"
        "wireless.radio2=wifi-device\nwireless.radio2.band='5g'\n"
        "wireless.openomada_5g2_1=wifi-iface\nwireless.openomada_5g2_1.device='radio2'\n"
        "wireless.openomada_5g2_1.openomada_managed='1'\nwireless.openomada_5g2_1.openomada_rate_ctl='0,0'\n"
    )
    update = parse_config_body({"configVersionInc": 1, "ssid_5G": {"radioId": 1, "ssid": [_item(1, 1)]}})

    batch = build_uci_batch(update, caps, wireless_state=state)

    # The 5 GHz-2 SSID does not take the only 5 GHz slot.
    assert "set wireless.openomada_5g_1=wifi-iface" in batch


def test_edit_that_no_longer_fits_keeps_the_ssid_as_it_was(caplog):
    # An OWE edit needs two slots; the radio has room for one.
    state = _state(*((index, "0,0", False) for index in range(1, 5)))
    owe = {**_item(4, 3), "securityMode": 9, "oweEnable": 1}
    caps = PlatformCapabilities(
        platform="openwrt",
        has_uci=True,
        radio_bands=(RadioBand.TWO_G, RadioBand.FIVE_G),
        max_ssids=4,
        supports_wlan_config=True,
        supports_wpa2_psk=True,
        supports_owe=True,
    )

    with caplog.at_level("WARNING"):
        batch = build_uci_batch(_inc(owe), caps, wireless_state=state)

    assert "delete wireless.openomada_2g_4" not in batch
    assert "set wireless.openomada_2g_4=wifi-iface" not in batch
    assert "other agent SSIDs already take 3 slots on 2g" in caplog.text
    assert "left out openomada_2g_4 (kept as they were)" in caplog.text


def test_new_ssid_over_the_limit_is_not_built():
    state = _state(*((index, "0,0", False) for index in range(1, 5)))

    batch = build_uci_batch(_inc(_item(5, 1)), CAPS, wireless_state=state)

    # A delete of the missing section is harmless (uci batch returns 0).
    assert not any(line.startswith("set wireless.openomada_2g_5") for line in batch)


def test_older_ssid_without_rates_in_use_logs_no_warning(caplog):
    # Upgraded AP that never used Rate Control: nothing can change, so no warning.
    state = _state((1, None, False), rates_owned=False)

    with caplog.at_level("WARNING"):
        batch = build_uci_batch(_inc(_item(2, 1)), CAPS, wireless_state=state)

    assert "no stored 802.11 Rate Control" not in caplog.text
    assert _radio_rate_lines(batch) == []


def test_untouched_ssid_without_a_device_uses_the_band_radio():
    state = _state((1, STORED_24, False), (2, STORED_24, False))
    del state["openomada_2g_1"]["device"]

    batch = build_uci_batch(_inc(_item(2, 3, MIN_24_REQUIRE)), CAPS, wireless_state=state)

    # Both SSIDs land on radio0 and agree, so the radio gets their rates.
    assert "add_list wireless.radio0.supported_rates='24000'" in batch
