"""The parsed SET keeps its raw body out of repr, so keys never reach logs."""
from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body

KEY = "made-up-wifi-key"  # not a real key


def test_raw_body_is_not_in_repr():
    update = parse_config_body(
        {"ssid_2G": {"radioId": 0, "ssid": [{"index": 1, "ssidName": "lab", "securityMode": 3, "psk": KEY}]}}
    )

    assert update.raw_body
    assert KEY not in repr(update)
