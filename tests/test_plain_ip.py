"""Scoped IPv6 addresses ("%zone") must not reach a uci batch or openNDS rule."""
from open_omada_device_agent.adapters.outbound.openwrt.addresses import is_plain_ip
from open_omada_device_agent.adapters.outbound.openwrt.ipv6_settings import (
    build_batch,
    validate_ipv6_setting,
)
from open_omada_device_agent.adapters.outbound.openwrt.uci_security import _valid_radius_host
from open_omada_device_agent.contexts.networking.domain import LanIpv6Setting

INJECTION = "fe80::1%x'\nset network.lan.proto='none"


def test_is_plain_ip_refuses_a_zone_and_checks_the_version():
    assert is_plain_ip("192.0.2.1")
    assert is_plain_ip("2001:db8::1", 6)
    assert not is_plain_ip("192.0.2.1", 6)
    assert not is_plain_ip("fe80::1%br-lan")
    assert not is_plain_ip(INJECTION)
    assert not is_plain_ip("not-an-ip")


def _static(**overrides):
    values = dict(
        enabled=True,
        mode="static",
        address="2001:db8::2",
        prefix_len=64,
        gateway="2001:db8::1",
        dns=(),
    )
    values.update(overrides)
    return LanIpv6Setting(**values)


def test_ipv6_setting_with_a_zone_in_any_address_is_refused():
    assert validate_ipv6_setting(_static()) is None
    assert validate_ipv6_setting(_static(gateway=INJECTION))
    assert validate_ipv6_setting(_static(address=INJECTION))
    assert validate_ipv6_setting(_static(dns=(INJECTION,)))


def test_ipv6_batch_quotes_values():
    lines = build_batch({"ip6gw": "a'b", "dns": ("c'd",)}, exists=False)

    assert "set network.omada_lan6.ip6gw='a'\\''b'" in lines
    assert "add_list network.omada_lan6.dns='c'\\''d'" in lines


def test_radius_host_with_a_zone_is_refused():
    assert _valid_radius_host("192.0.2.10")
    assert _valid_radius_host("radius.example.com")
    assert not _valid_radius_host("fe80::1%x\nset wireless.x=y")


def test_portal_host_with_a_zone_is_not_allowed_before_login():
    from open_omada_device_agent.adapters.outbound.openwrt.opennds import _allow_portal_host

    fqdns, rules = _allow_portal_host("https://[fe80::1%x;reboot]/login", (), ())

    assert rules == ()
    assert fqdns == ()
