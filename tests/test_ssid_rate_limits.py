"""SSID rate limits (SET ``limits_2G``/``limits_5G``)."""
from __future__ import annotations

import json

import pytest

from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.adapters.outbound.openwrt.ssid_rates import (
    OpenWrtSsidRateLimits,
    build_ssid_rate_table,
    ssid_interfaces,
)
from open_omada_device_agent.application.contracts import PlatformCapabilities
from open_omada_device_agent.capabilities import ap_components_v2
from open_omada_device_agent.contexts.wireless.domain import RadioBand
from open_omada_device_agent.contexts.wireless.ssid_rate_limit import PER_CLIENT, WHOLE_SSID

SSID = 512319922
OTHER = 180126366


def _entries(ssid, client=(0, 0), whole=(0, 0)):
    return [
        {"id": ssid, "enable": client != (0, 0), "downLimit": client[0], "upLimit": client[1], "limitType": 0},
        {"id": ssid, "enable": whole != (0, 0), "downLimit": whole[0], "upLimit": whole[1], "limitType": 1},
    ]


def _edit(**bands):
    # An SSID edit (Observed: lab): configVersionInc, only that SSID's entries.
    return {"sequenceId": 12, "configVersionInc": 1, **bands}


def _full(**bands):
    return {"sequenceId": 11, "configVersion": 75, **bands}


def _caps(on=True):
    return PlatformCapabilities(platform="openwrt", supports_ssid_rate_limits=on)


def test_parse_an_ssid_edit():
    body = _edit(limits_2G=_entries(SSID, (3000, 1500), (20000, 0)))
    change = parse_config_body(body).ssid_rate_limits
    assert change is not None and not change.full
    items = change.bands[RadioBand.TWO_G]
    assert [(i.ssid_id, i.limit_type, i.enabled, i.down_kbps, i.up_kbps) for i in items] == [
        (SSID, PER_CLIENT, True, 3000, 1500),
        (SSID, WHOLE_SSID, True, 20000, 0),
    ]
    assert not parse_config_body(body).unhandled_keys


def test_a_full_sync_without_the_keys_clears_the_limits():
    change = parse_config_body(_full()).ssid_rate_limits
    assert change is not None and change.full and not change.bands
    assert parse_config_body(_edit()).ssid_rate_limits is None


def test_an_unknown_limit_type_is_refused():
    body = _edit(limits_2G=[{"id": SSID, "enable": True, "downLimit": 1, "upLimit": 1, "limitType": 2}])
    with pytest.raises(ValueError):
        parse_config_body(body)


def test_component_only_with_the_capability():
    assert "ssidRateLimit" not in ap_components_v2(_caps(False))
    assert ap_components_v2(_caps(True))["ssidRateLimit"] == "2.1"


def test_table_has_a_meter_per_client_and_one_limit_per_ssid():
    limits = {("2g", SSID, PER_CLIENT): (3000, 1500), ("2g", SSID, WHOLE_SSID): (20000, 0)}
    table = build_ssid_rate_table(limits, {("2g", SSID): ("phy0-ap1", "phy0-ap1.20")})
    assert table is not None
    # 3000 Kbps = 375000 bytes/s, as the per-client limits (Validated).
    assert "set client_down_2g_512319922 { type ether_addr; flags dynamic; timeout 5m; }" in table
    assert "update @client_down_2g_512319922 { ether daddr limit rate over 375000 bytes/second } drop" in table
    assert "update @client_up_2g_512319922 { ether saddr limit rate over 187500 bytes/second } drop" in table
    assert 'hook egress devices = { "phy0-ap1", "phy0-ap1.20" }' in table
    # The whole-SSID limit has no meter: one shared limit.
    assert "chain ssid_down_2g_512319922 {" in table
    assert "ether daddr & 01:00:00:00:00:00 == 00:00:00:00:00:00 limit rate over 2500000 bytes/second drop" in table
    assert "ssid_up_2g_512319922" not in table


def test_no_table_without_interfaces():
    assert build_ssid_rate_table({("5g", SSID, PER_CLIENT): (1, 1)}, {}) is None


def test_interfaces_come_from_the_ssid_sections():
    show = (
        f"wireless.openomada_2g_3.openomada_ssid_id='{SSID}'\n"
        f"wireless.openomada_5g_3.openomada_ssid_id='{SSID}'\n"
        "wireless.default_radio0.ssid='OpenWrt'\n"
    )
    status = json.dumps({
        "radio0": {"interfaces": [{"section": "openomada_2g_3", "ifname": "phy0-ap1"}]},
        "radio1": {"interfaces": [{"section": "openomada_5g_3", "ifname": "phy1-ap1"}]},
    })
    found = ssid_interfaces(status, show, ["phy0-ap1", "phy0-ap1.20", "phy1-ap1", "phy0-ap10"])
    assert found == {("2g", SSID): ("phy0-ap1", "phy0-ap1.20"), ("5g", SSID): ("phy1-ap1",)}


class _Runner:
    def __init__(self, returncode=0):
        self.calls = []
        self.returncode = returncode
        self.show = f"wireless.openomada_2g_3.openomada_ssid_id='{SSID}'\n"
        self.status = json.dumps({"radio0": {"interfaces": [{"section": "openomada_2g_3", "ifname": "phy0-ap1"}]}})

    def run(self, args, *, input_text=None):
        self.calls.append((tuple(args), input_text))
        if args[:3] == ["uci", "-q", "show"]:
            return CommandResult(0, self.show, "")
        if args[:3] == ["ubus", "call", "network.wireless"]:
            return CommandResult(0, self.status, "")
        if args[0] == "nft":
            return CommandResult(self.returncode, "", "nft: error" if self.returncode else "")
        return CommandResult(0, "", "")

    def scripts(self):
        return [text for args, text in self.calls if args[0] == "nft"]


def _sys_net(tmp_path, *names):
    root = tmp_path / "net"
    for index, name in enumerate(names, start=10):
        (root / name).mkdir(parents=True, exist_ok=True)
        (root / name / "ifindex").write_text(f"{index}\n")
    return root


def _adapter(tmp_path, runner):
    return OpenWrtSsidRateLimits(tmp_path / "rates.json", runner=runner, sys_net=_sys_net(tmp_path, "phy0-ap1"))


def test_an_edit_loads_the_table_and_saves_the_limits(tmp_path):
    runner = _Runner()
    adapter = _adapter(tmp_path, runner)
    result = adapter.reconcile(parse_config_body(_edit(limits_2G=_entries(SSID, (3000, 1500)))), _caps())
    assert result.applied and result.changed
    assert "client_down_2g_512319922" in runner.scripts()[-1]
    saved = json.loads((tmp_path / "rates.json").read_text())
    assert saved == [["2g", SSID, 0, 3000, 1500]]
    # A restart reads them back.
    again = _adapter(tmp_path, _Runner())
    assert again.limits == {("2g", SSID, 0): (3000, 1500)}


def test_an_edit_of_another_ssid_keeps_this_one(tmp_path):
    runner = _Runner()
    adapter = _adapter(tmp_path, runner)
    adapter.reconcile(parse_config_body(_edit(limits_2G=_entries(SSID, (3000, 1500)))), _caps())
    adapter.reconcile(parse_config_body(_edit(limits_2G=_entries(OTHER, (100, 0)))), _caps())
    assert adapter.limits == {("2g", SSID, 0): (3000, 1500), ("2g", OTHER, 0): (100, 0)}
    # Turning a limit off in an edit removes it.
    adapter.reconcile(parse_config_body(_edit(limits_2G=_entries(SSID))), _caps())
    assert adapter.limits == {("2g", OTHER, 0): (100, 0)}
    # A full sync replaces everything.
    adapter.reconcile(parse_config_body(_full(limits_5G=_entries(SSID, whole=(500, 500)))), _caps())
    assert adapter.limits == {("5g", SSID, 1): (500, 500)}


def test_removing_the_last_limit_deletes_the_table(tmp_path):
    runner = _Runner()
    adapter = _adapter(tmp_path, runner)
    adapter.reconcile(parse_config_body(_edit(limits_2G=_entries(SSID, (3000, 0)))), _caps())
    result = adapter.reconcile(parse_config_body(_full()), _caps())
    assert result.applied and result.changed
    assert runner.scripts()[-1].endswith("delete table netdev openomada_ssid_rates\n")


def test_a_full_sync_with_no_limits_runs_nothing(tmp_path):
    runner = _Runner()
    result = _adapter(tmp_path, runner).reconcile(parse_config_body(_full(limits_2G=_entries(SSID))), _caps())
    assert result.applied and not result.changed
    assert runner.scripts() == []


def test_limits_are_refused_without_the_capability(tmp_path):
    runner = _Runner()
    result = _adapter(tmp_path, runner).reconcile(
        parse_config_body(_edit(limits_2G=_entries(SSID, (3000, 0)))), _caps(False)
    )
    assert not result.applied and "not supported" in result.error
    assert runner.scripts() == []


def test_an_nft_error_fails_the_set(tmp_path):
    result = _adapter(tmp_path, _Runner(returncode=1)).reconcile(
        parse_config_body(_edit(limits_2G=_entries(SSID, (3000, 0)))), _caps()
    )
    assert not result.applied and "nft: error" in result.error


def test_sync_reloads_after_the_interface_comes_back(tmp_path):
    runner = _Runner()
    sys_net = _sys_net(tmp_path, "phy0-ap1")
    clock = [0.0]
    adapter = OpenWrtSsidRateLimits(tmp_path / "rates.json", runner=runner, sys_net=sys_net, clock=lambda: clock[0])
    adapter.reconcile(parse_config_body(_edit(limits_2G=_entries(SSID, (3000, 0)))), _caps())
    loads = len(runner.scripts())
    assert adapter.sync() is False  # nothing changed
    (sys_net / "phy0-ap1" / "ifindex").write_text("99\n")  # a Wi-Fi reload made it again
    assert adapter.sync() is True
    assert len(runner.scripts()) == loads + 1
