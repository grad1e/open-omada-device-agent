"""Prohibit Wi-Fi Sharing (SSID item ``prohibitWifiShare``)."""
import json

from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.adapters.outbound.openwrt.uci import build_uci_batch, validate_update
from open_omada_device_agent.adapters.outbound.openwrt.wifi_sharing import (
    TABLE,
    WifiSharingBlock,
    build_no_share_table,
    no_share_sections,
)
from open_omada_device_agent.application.contracts import PlatformCapabilities
from open_omada_device_agent.contexts.wireless.domain import RadioBand


def _caps(**extra):
    return PlatformCapabilities(
        platform="openwrt",
        radio_bands=(RadioBand.TWO_G, RadioBand.FIVE_G),
        max_ssids=4,
        supports_wlan_config=True,
        supports_wpa2_psk=True,
        **extra,
    )


def _body(**item_extra):
    item = {"id": 1001, "index": 1, "ssidName": "lab", "pskKey": "network-passphrase", "pskVer": 2, **item_extra}
    return {"ssid_2G": {"radioId": 0, "ssid": [item]}}


def test_refused_only_without_the_capability():
    on = parse_config_body(_body(prohibitWifiShare=True))
    assert any("Prohibit Wi-Fi Sharing is off" in e for e in validate_update(on, _caps()))
    assert validate_update(on, _caps(supports_prohibit_wifi_share=True)) == ()
    assert validate_update(parse_config_body(_body(prohibitWifiShare=False)), _caps()) == ()


def test_the_ssid_section_is_marked_only_when_on():
    caps = _caps(supports_prohibit_wifi_share=True)
    on = build_uci_batch(parse_config_body(_body(prohibitWifiShare=True)), caps)
    assert "set wireless.openomada_2g_1.openomada_no_share='1'" in on
    off = build_uci_batch(parse_config_body(_body(prohibitWifiShare=False)), caps)
    assert "openomada_no_share" not in off


def test_marked_sections_are_read_back():
    show = "\n".join(
        [
            "wireless.openomada_2g_1=wifi-iface",
            "wireless.openomada_2g_1.openomada_no_share='1'",
            "wireless.openomada_5g_1.openomada_no_share='0'",
            "wireless.default_radio0.ssid='other'",
        ]
    )
    assert no_share_sections(show) == {"openomada_2g_1"}


def test_the_table_sets_ttl_1_on_ipv4_only():
    table = build_no_share_table(["phy1-ap1", "phy0-ap1", "bad name;"])
    assert table is not None
    assert table.startswith(f"table netdev {TABLE} {{")
    assert 'hook egress device "phy0-ap1"' in table and 'hook egress device "phy1-ap1"' in table
    assert "bad name" not in table
    assert table.count("meta protocol ip ip ttl set 1") == 2
    assert "ip6" not in table
    assert build_no_share_table([]) is None


class _Runner:
    def __init__(self, uci: str, status: dict, nft_rc: int = 0):
        self.uci = uci
        self.status = json.dumps(status)
        self.nft_rc = nft_rc
        self.scripts: list[str] = []

    def run(self, args, input_text=None, **_):
        if args[:2] == ["uci", "-q"]:
            return CommandResult(0, self.uci)
        if args[:2] == ["ubus", "call"]:
            return CommandResult(0, self.status)
        if args[0] == "nft":
            self.scripts.append(input_text)
            return CommandResult(self.nft_rc, "", "error" if self.nft_rc else "")
        raise AssertionError(args)


def _status(*pairs):
    return {"radio0": {"interfaces": [{"section": section, "ifname": ifname} for section, ifname in pairs]}}


def _sys_net(tmp_path, *names):
    for index, name in enumerate(names, start=10):
        (tmp_path / name).mkdir()
        (tmp_path / name / "phy80211").mkdir()
        (tmp_path / name / "ifindex").write_text(str(index))
    return tmp_path


def test_sync_loads_the_table_once_and_removes_it_when_turned_off(tmp_path):
    runner = _Runner("wireless.openomada_2g_1.openomada_no_share='1'", _status(("openomada_2g_1", "phy0-ap1")))
    block = WifiSharingBlock(runner=runner, sys_net=_sys_net(tmp_path, "phy0-ap1"))
    assert block.sync() is True
    assert 'device "phy0-ap1"' in runner.scripts[-1]
    assert block.sync() is False
    assert len(runner.scripts) == 1

    runner.uci = ""
    assert block.sync() is True
    assert runner.scripts[-1] == f"table netdev {TABLE} {{}}\ndelete table netdev {TABLE}\n"


def test_sync_removes_a_table_left_by_an_earlier_run(tmp_path):
    runner = _Runner("", _status(("openomada_2g_1", "phy0-ap1")))
    block = WifiSharingBlock(runner=runner, sys_net=_sys_net(tmp_path, "phy0-ap1"))
    assert block.sync() is True
    assert runner.scripts == [f"table netdev {TABLE} {{}}\ndelete table netdev {TABLE}\n"]
    assert block.sync() is False


def test_a_failed_load_is_retried_after_a_wifi_reload(tmp_path):
    runner = _Runner(
        "wireless.openomada_2g_1.openomada_no_share='1'", _status(("openomada_2g_1", "phy0-ap1")), nft_rc=1
    )
    sys_net = _sys_net(tmp_path, "phy0-ap1")
    block = WifiSharingBlock(runner=runner, sys_net=sys_net)
    assert block.sync() is False
    assert block.sync() is False
    assert len(runner.scripts) == 1
    (sys_net / "phy0-ap1" / "ifindex").write_text("99")
    runner.nft_rc = 0
    assert block.sync() is True
    assert len(runner.scripts) == 2
