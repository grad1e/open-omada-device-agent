"""SNMP strings that would break snmpd.conf are refused."""
import pytest

from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.adapters.outbound.openwrt.snmp import validate_snmp


def _snmp(**fields):
    body = {
        "location": "Lab rack",
        "contact": "ops@example.com",
        "v1v2cEnable": True,
        "community": "example",
        "v3Enable": False,
        "v3Username": "",
        "v3Password": "",
        "v3SecurityLevel": 1,
        "v3AuthMode": 1,
        "v3PrivacyMode": 1,
        "v3PrivacyPassword": "",
    }
    body.update(fields)
    return parse_config_body({"snmp": body}).snmp


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"location": "rack\nset system.@system[0].hostname=x"}, "location contains a line break"),
        ({"contact": "ops\r\nrocommunity open"}, "contact contains a line break"),
        ({"community": "one\ntwo"}, "community contains a line break"),
        ({"community": "one two"}, "community contains a space"),
        ({"v3Enable": True, "v3Username": "mon itor", "v3Password": "long-enough"}, "username contains a space"),
        ({"v3Enable": True, "v3Username": "mon", "v3Password": "long\nenough"}, "password contains a line break"),
    ],
)
def test_snmp_strings_that_would_break_snmpd_conf_are_refused(fields, message):
    error = validate_snmp(_snmp(**fields))

    assert message in error
    assert "one" not in error and "enough" not in error  # never echo a secret


def test_snmp_location_and_contact_may_contain_spaces():
    assert validate_snmp(_snmp(location="Room 2, rack 4", contact="Ops Team")) is None


def test_strings_of_a_part_that_is_off_are_not_checked():
    off = _snmp(
        v1v2cEnable=False, community="one two",
        v3Enable=False, v3Username="mon itor", v3Password="long\nenough",
    )

    assert validate_snmp(off) is None
