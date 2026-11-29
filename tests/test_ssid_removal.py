from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.adapters.outbound.openwrt.uci import build_uci_batch
from open_omada_device_agent.adapters.outbound.openwrt.uci_syntax import parse_uci_show
from open_omada_device_agent.application.contracts import PlatformCapabilities
from open_omada_device_agent.contexts.wireless.domain import RadioBand

# Two agent SSIDs per band, plus one SSID the user made by hand.
STATE = parse_uci_show("""wireless.openomada_2g_1=wifi-iface
wireless.openomada_2g_1.device='radio0'
wireless.openomada_2g_1.openomada_managed='1'
wireless.openomada_2g_2=wifi-iface
wireless.openomada_2g_2.device='radio0'
wireless.openomada_2g_2.openomada_managed='1'
wireless.openomada_5g_1=wifi-iface
wireless.openomada_5g_1.device='radio1'
wireless.openomada_5g_1.openomada_managed='1'
wireless.openomada_5g_2=wifi-iface
wireless.openomada_5g_2.device='radio1'
wireless.openomada_5g_2.openomada_managed='1'
wireless.my_own=wifi-iface
wireless.my_own.device='radio0'
""")

CAPS = PlatformCapabilities(
    platform="openwrt",
    has_uci=True,
    radio_bands=(RadioBand.TWO_G, RadioBand.FIVE_G),
    max_ssids=4,
    supports_wlan_config=True,
    supports_wpa2_psk=True,
)


def _ssid(index):
    return {"ssidName": "lab", "index": index, "securityMode": 0}


def test_full_sync_deletes_agent_ssids_it_does_not_list():
    update = parse_config_body({"configVersion": 9, "ssid_2G": {"radioId": 0, "ssid": [_ssid(1)]}})

    lines = build_uci_batch(update, CAPS, wireless_state=STATE)

    assert "delete wireless.openomada_2g_2" in lines
    # The kept SSID is rebuilt as usual: deleted once and set again.
    assert lines.count("delete wireless.openomada_2g_1") == 1
    assert "set wireless.openomada_2g_1=wifi-iface" in lines
    # A full sync without ssid_5G means no SSID is on there for this AP.
    assert "delete wireless.openomada_5g_1" in lines
    assert not any("my_own" in line for line in lines)  # not created by the agent


def test_full_sync_with_an_empty_list_removes_every_agent_ssid_on_the_band():
    update = parse_config_body({"configVersion": 9, "ssid_5G": {"radioId": 1, "ssid": []}})

    lines = build_uci_batch(update, CAPS, wireless_state=STATE)

    assert "delete wireless.openomada_5g_1" in lines
    assert "delete wireless.openomada_5g_2" in lines
    assert update.wlan_lists_complete


def test_set_without_ssid_keys_removes_nothing():
    update = parse_config_body({"led": {"enable": 1}})
    assert update.wlan_bands == ()
    assert not any("delete wireless.openomada" in line for line in build_uci_batch(update, CAPS, wireless_state=STATE))


def test_incremental_set_adding_one_ssid_keeps_the_others():
    # Observed (lab, Controller 6.3.0.112): adding a WLAN to the AP's group
    # sent configVersionInc=1 with only the new SSID on each band.
    update = parse_config_body({
        "configVersionInc": 1,
        "ssid_2G": {"radioId": 0, "ssid": [_ssid(3)]},
        "ssid_5G": {"radioId": 1, "ssid": [_ssid(3)]},
    })

    lines = build_uci_batch(update, CAPS, wireless_state=STATE)

    assert "set wireless.openomada_2g_3=wifi-iface" in lines
    assert "set wireless.openomada_5g_3=wifi-iface" in lines
    for kept in ("openomada_2g_1", "openomada_2g_2", "openomada_5g_1", "openomada_5g_2"):
        assert f"delete wireless.{kept}" not in lines


def test_incremental_set_with_an_empty_list_removes_nothing():
    update = parse_config_body({"configVersionInc": 1, "ssid_5G": {"radioId": 1, "ssid": []}})

    lines = build_uci_batch(update, CAPS, wireless_state=STATE)

    assert not any(line.startswith("delete wireless.openomada") for line in lines)


def test_incremental_set_removes_an_ssid_sent_with_operation_2():
    off = {**_ssid(2), "operation": 2}
    update = parse_config_body({"configVersionInc": 1, "ssid_2G": {"radioId": 0, "ssid": [off]}})

    lines = build_uci_batch(update, CAPS, wireless_state=STATE)

    assert "delete wireless.openomada_2g_2" in lines
    assert "delete wireless.openomada_2g_1" not in lines
    assert not any("my_own" in line for line in lines)


def test_ssid_log_line_never_holds_the_key(caplog):
    item = {**_ssid(1), "psk": "not-logged-secret", "operation": 1}
    with caplog.at_level("INFO", logger="open_omada.ecsp.config"):
        parse_config_body({"configVersionInc": 1, "ssid_2G": {"radioId": 0, "ssid": [item]}})

    assert "index=1" in caplog.text and "operation=1" in caplog.text
    assert "psk" in caplog.text  # the field name only
    assert "not-logged-secret" not in caplog.text
