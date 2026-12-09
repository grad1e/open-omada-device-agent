from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.adapters.outbound.openwrt.ipv6_settings import (
    OpenWrtIpv6Settings,
    parse_uci_show,
    read_ipv6_addresses,
    validate_ipv6_setting,
    wanted_options,
)
from open_omada_device_agent.application.contracts import PlatformCapabilities
from open_omada_device_agent.capabilities import ap_components_v2
from open_omada_device_agent.contexts.networking.domain import LanIpv6Setting

ON = PlatformCapabilities("openwrt", supports_ipv6_settings=True)


def _parse(raw):
    return parse_config_body({"lanv6Setting": raw}).lan_ipv6


def test_parse_dynamic_off_and_static():
    assert _parse({"ipv6DialEnable": True, "connType": 1, "dnsMode": 0}) == LanIpv6Setting(True, "dynamic")
    assert _parse({"ipv6DialEnable": False, "connType": 1, "dnsMode": 0}) == LanIpv6Setting(False)
    assert _parse(
        {"ipv6DialEnable": True, "connType": 1, "dnsMode": 1, "preferredDNS": "2001:db8::53", "alternateDNS": ""}
    ) == LanIpv6Setting(True, "dynamic", ("2001:db8::53",))
    assert _parse(
        {
            "ipv6DialEnable": True,
            "connType": 0,
            "ipv6Addr": "2001:db8::10",
            "prefixLen": 64,
            "gateway": "2001:db8::1",
            "preferredDNS": "2001:db8::53",
        }
    ) == LanIpv6Setting(True, "static", ("2001:db8::53",), "2001:db8::10", 64, "2001:db8::1")


def test_parse_unknown_mode_keeps_ipv6():
    assert _parse({"ipv6DialEnable": True, "connType": 7}) is None
    assert _parse({"connType": 1}) is None
    assert parse_config_body({"lanv6Setting": {"ipv6DialEnable": False}}).unhandled_keys == ()


def test_validate_rejects_bad_static_values():
    assert validate_ipv6_setting(LanIpv6Setting(True, "static", (), "2001:db8::10", 64)) is None
    assert "address" in validate_ipv6_setting(LanIpv6Setting(True, "static", (), "192.0.2.1", 24))
    assert "prefix" in validate_ipv6_setting(LanIpv6Setting(True, "static", (), "2001:db8::10", 0))
    assert "gateway" in validate_ipv6_setting(LanIpv6Setting(True, "static", (), "2001:db8::10", 64, "x'; reboot"))
    assert "DNS" in validate_ipv6_setting(LanIpv6Setting(True, "dynamic", ("192.0.2.53",)))


def test_wanted_options_round_trip_through_uci_show():
    options = wanted_options(LanIpv6Setting(True, "dynamic", ("2001:db8::53", "2001:db8::54")), "br-lan")
    assert options == {
        "device": "br-lan",
        "proto": "dhcpv6",
        "reqaddress": "try",
        "reqprefix": "no",
        "peerdns": "0",
        "dns": ("2001:db8::53", "2001:db8::54"),
    }
    shown = "\n".join(
        [
            "network.omada_lan6=interface",
            "network.omada_lan6.device='br-lan'",
            "network.omada_lan6.proto='dhcpv6'",
            "network.omada_lan6.reqaddress='try'",
            "network.omada_lan6.reqprefix='no'",
            "network.omada_lan6.peerdns='0'",
            "network.omada_lan6.dns='2001:db8::53' '2001:db8::54'",
        ]
    )
    assert parse_uci_show(shown) == options
    assert wanted_options(LanIpv6Setting(False), "br-lan") == {}


IF_INET6 = "\n".join(
    [
        "fe800000000000000000000000000001 0c 40 20 80   br-lan",
        "20010db8000000000000000000000010 0c 40 00 00   br-lan",
        "20010db8000000000000000000000011 0c 40 00 40   br-lan",
        "fe800000000000000000000000000002 0d 40 20 80     wan",
        "00000000000000000000000000000001 01 80 10 80       lo",
    ]
)


def test_read_addresses_link_local_first_and_skips_tentative(tmp_path):
    path = tmp_path / "if_inet6"
    path.write_text(IF_INET6)
    assert read_ipv6_addresses("br-lan", path) == ["fe80::1", "2001:db8::10"]
    assert read_ipv6_addresses("br-lan", tmp_path / "missing") == []


class _Runner:
    def __init__(self, shown=""):
        self.shown = shown
        self.calls = []
        self.batch = None

    def run(self, args, *, input_text=None):
        self.calls.append(list(args))
        if args[:3] == ["uci", "-q", "show"]:
            return CommandResult(0, self.shown) if self.shown else CommandResult(1)
        if args[:3] == ["uci", "-q", "batch"]:
            self.batch = input_text
            return CommandResult(0)
        if args[:2] == ["uci", "changes"]:
            return CommandResult(0, "")
        return CommandResult(0)


def _command(setting):
    return parse_config_body({}).__class__(None, None, None, lan_ipv6=setting)


def test_reconcile_adds_and_removes_the_interface(tmp_path):
    path = tmp_path / "if_inet6"
    path.write_text(IF_INET6)
    runner = _Runner()
    adapter = OpenWrtIpv6Settings(device="br-lan", runner=runner, if_inet6=path)
    assert adapter.ipv6_list() == []

    result = adapter.reconcile(_command(LanIpv6Setting(True, "dynamic")), ON)
    assert result.applied and result.changed
    assert "set network.omada_lan6.proto='dhcpv6'" in runner.batch
    assert "delete network.omada_lan6" not in runner.batch
    assert ["ubus", "call", "network", "reload"] in runner.calls
    assert adapter.ipv6_list() == ["fe80::1", "2001:db8::10"]

    runner.shown = "network.omada_lan6=interface\nnetwork.omada_lan6.proto='dhcpv6'\n"
    result = adapter.reconcile(_command(LanIpv6Setting(False)), ON)
    assert result.applied and result.changed
    assert runner.batch.splitlines() == ["delete network.omada_lan6", "commit network"]
    assert adapter.ipv6_list() == []


def test_reconcile_same_setting_changes_nothing():
    shown = "\n".join(
        [
            "network.omada_lan6=interface",
            "network.omada_lan6.device='br-lan'",
            "network.omada_lan6.proto='dhcpv6'",
            "network.omada_lan6.reqaddress='try'",
            "network.omada_lan6.reqprefix='no'",
        ]
    )
    runner = _Runner(shown)
    adapter = OpenWrtIpv6Settings(device="br-lan", runner=runner)
    result = adapter.reconcile(_command(LanIpv6Setting(True, "dynamic")), ON)
    assert result.applied and not result.changed
    assert runner.batch is None
    assert adapter.reconcile(_command(LanIpv6Setting(False)), PlatformCapabilities("openwrt")).changed is False


def test_reconcile_refuses_bad_static_setting():
    runner = _Runner()
    adapter = OpenWrtIpv6Settings(device="br-lan", runner=runner)
    result = adapter.reconcile(_command(LanIpv6Setting(True, "static", (), "not-an-address", 64)), ON)
    assert not result.applied and "address" in result.error
    assert runner.batch is None


def test_lanv6_component_only_when_supported():
    assert "lanv6" not in ap_components_v2(PlatformCapabilities("openwrt"))
    assert ap_components_v2(ON)["lanv6"] == "1.0"
