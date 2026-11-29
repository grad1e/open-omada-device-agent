"""IP Settings values are checked and quoted before they reach uci."""
import pytest

from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.adapters.outbound.openwrt.ip_settings import (
    build_ip_batch,
    validate_lan_setting,
)
from open_omada_device_agent.contexts.networking.domain import LanIpSetting


def _lan(dns):
    body = {
        "connType": 0,
        "ipAddr": "192.0.2.20",
        "netMask": "255.255.255.0",
        "gateway": "192.0.2.1",
        "preferredDNS": dns,
    }
    return parse_config_body({"lanSetting": body}).lan_ip


@pytest.mark.parametrize(
    "dns",
    [
        "fe80::1%x'\nset network.lan.proto='dhcp",  # zone id that closes the quote
        "fe80::1%eth0",
        "192.0.2.1\n192.0.2.2",
    ],
)
def test_dns_server_must_be_a_plain_address(dns):
    assert "invalid DNS server" in validate_lan_setting(_lan(dns))


def test_plain_ipv4_and_ipv6_dns_servers_are_accepted():
    assert validate_lan_setting(_lan("192.0.2.1")) is None
    assert validate_lan_setting(_lan("2001:db8::53")) is None


def test_ip_batch_quotes_every_value():
    # Not reachable through validate_lan_setting; the batch must be safe anyway.
    setting = LanIpSetting(
        mode="static", ip_address="192.0.2.20", netmask="255.255.255.0",
        gateway="192.0.2.1", dns=("x'\nset a.b.c='d",),
    )

    batch = build_ip_batch(setting, {}, "lan")

    assert "add_list network.lan.dns='x'\\''\nset a.b.c='\\''d'" in batch
