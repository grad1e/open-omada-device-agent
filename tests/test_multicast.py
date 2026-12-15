"""SSID Multicast/Broadcast Management (SSID item ``multiCast``)."""
from types import SimpleNamespace

import pytest

from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.adapters.outbound.openwrt.device_profile import GenericOpenWrtAccessPointProfile
from open_omada_device_agent.adapters.outbound.openwrt.multicast_filter import (
    MulticastFilter,
    build_multicast_table,
    parse_multicast_sections,
)
from open_omada_device_agent.adapters.outbound.openwrt.uci import build_uci_batch
from open_omada_device_agent.application.contracts import PlatformCapabilities
from open_omada_device_agent.capabilities import ap_components_v2
from open_omada_device_agent.contexts.wireless.domain import MacFilterState, MulticastSettings, RadioBand

SSID_ID = 1001
LIST_ID = 2002
MAC1 = "02-AA-BB-CC-DD-01"
# The values a lab SET carried (Observed: 6.3.0.112).
SEEN = {"multiCastEn": True, "chUtil": 70, "arpCastEn": True, "ipv6CastEn": False, "mode": 8}


def _caps(**extra):
    return PlatformCapabilities(
        platform="openwrt",
        radio_bands=(RadioBand.TWO_G, RadioBand.FIVE_G),
        max_ssids=4,
        supports_wlan_config=True,
        supports_wpa2_psk=True,
        **extra,
    )


def _body(multicast=None, **extra):
    item = {"id": SSID_ID, "index": 1, "ssidName": "lab", "pskKey": "network-passphrase", "pskVer": 2}
    if multicast is not None:
        item["multiCast"] = multicast
    return {"ssid_2G": {"radioId": 0, "ssid": [item]}, **extra}


def _section_lines(batch, section="openomada_2g_1"):
    return [line for line in batch if line.startswith(f"set wireless.{section}.") or f".{section}." in line]


def test_parse_seen_values():
    wlan = parse_config_body(_body(SEEN)).wlans[0]
    assert wlan.multicast == MulticastSettings(
        ipv4_to_unicast=True, ipv6_to_unicast=False, channel_limit=70, arp_to_unicast=True, filter_mode=8
    )


def test_parse_defaults_and_absent():
    assert parse_config_body(_body()).wlans[0].multicast is None
    defaults = {"multiCastEn": True, "chUtil": 100, "arpCastEn": False, "ipv6CastEn": True, "mode": 0}
    assert parse_config_body(_body(defaults)).wlans[0].multicast == MulticastSettings()


@pytest.mark.parametrize("bad", [{"chUtil": 101}, {"chUtil": -1}, {"mode": 16}])
def test_parse_refuses_bad_values(bad):
    with pytest.raises(ValueError):
        parse_config_body(_body({**SEEN, **bad}))


def test_nothing_written_without_the_capability():
    batch = build_uci_batch(parse_config_body(_body(SEEN)), _caps())
    text = "\n".join(batch)
    assert "proxy_arp" not in text and "openomada_mcast" not in text


def test_uci_lines_with_the_capability():
    batch = build_uci_batch(parse_config_body(_body(SEEN)), _caps(supports_mcast_mgmt=True))
    lines = _section_lines(batch)
    assert "set wireless.openomada_2g_1.proxy_arp='1'" in lines
    assert "set wireless.openomada_2g_1.openomada_mcast_limit='70'" in lines
    assert "set wireless.openomada_2g_1.openomada_mcast_filter='8'" in lines
    assert not any("multicast_to_unicast" in line for line in lines)


def test_defaults_write_nothing():
    defaults = {"multiCastEn": True, "chUtil": 100, "arpCastEn": False, "ipv6CastEn": True, "mode": 0}
    batch = build_uci_batch(parse_config_body(_body(defaults)), _caps(supports_mcast_mgmt=True))
    assert not any("proxy_arp" in line or "openomada_mcast" in line or "multicast_to_unicast" in line for line in batch)


def test_both_families_off_turns_conversion_off():
    body = _body({**SEEN, "multiCastEn": False, "ipv6CastEn": False})
    batch = build_uci_batch(parse_config_body(body), _caps(supports_mcast_mgmt=True))
    assert "set wireless.openomada_2g_1.multicast_to_unicast='0'" in batch
    assert not any("openomada_mcast_limit" in line for line in batch)


def test_exception_group_reaches_the_ssid():
    body = _body(
        SEEN,
        macFilterList={"rule": [{"operation": 1, "listId": LIST_ID},
                                {"operation": 1, "listId": LIST_ID, "ruleId": 1, "mac": MAC1}]},
        macFilterAssoc={"rule": [{"operation": 1, "ssidId": SSID_ID, "band": 0, "listId": LIST_ID, "type": 1}]},
    )
    update = parse_config_body(body)
    state = MacFilterState().apply(update.mac_filter, full_sync=True)
    assert state.multicast_exceptions(SSID_ID, 0) == (MAC1,)
    # The client MAC filter stays off: a type 1 link is not a Deny List.
    assert state.policy(SSID_ID, 0) is None
    batch = build_uci_batch(update, _caps(supports_mcast_mgmt=True), mac_filter=state, mac_filter_changed=True)
    assert "add_list wireless.openomada_2g_1.openomada_mcast_allow='02:aa:bb:cc:dd:01'" in batch
    assert not any(".macfilter=" in line for line in batch)


def test_exception_link_survives_a_save_and_delete():
    change = parse_config_body(
        {"macFilterAssoc": {"rule": [{"operation": 1, "ssidId": SSID_ID, "band": 1, "listId": LIST_ID, "type": 1}]}}
    ).mac_filter
    state = MacFilterState().apply(change, full_sync=False)
    assert MacFilterState.from_dict(state.to_dict()) == state
    delete = parse_config_body(
        {"macFilterAssoc": {"rule": [{"operation": 2, "ssidId": SSID_ID, "band": 1, "listId": LIST_ID, "type": 1}]}}
    ).mac_filter
    assert state.apply(delete, full_sync=False).mcast == {}


def test_capability_reports_devcap_and_component():
    caps = _caps(supports_mcast_mgmt=True)
    assert ap_components_v2(caps).get("multicastFilter") == "1.0"
    assert "multicastFilter" not in ap_components_v2(_caps())


@pytest.mark.parametrize("supported", [True, False])
def test_devcap_flag(supported):
    # Without supportMcastMgmt the controller sends its defaults, not the SSID's values.
    profile = GenericOpenWrtAccessPointProfile.__new__(GenericOpenWrtAccessPointProfile)
    profile._capabilities = _caps(supports_mcast_mgmt=supported)
    profile._settings = SimpleNamespace()
    assert profile.dev_cap().get("supportMcastMgmt") == (1 if supported else None)


def test_parse_sections_from_uci_show():
    show = "\n".join([
        "wireless.openomada_2g_1=wifi-iface",
        "wireless.openomada_2g_1.openomada_mcast_filter='7'",
        "wireless.openomada_2g_1.openomada_mcast_limit='70'",
        "wireless.openomada_2g_1.openomada_mcast_allow='02:aa:bb:cc:dd:01' '02:aa:bb:cc:dd:02' 'bad'",
        "wireless.openomada_5g_1.openomada_mcast_limit='100'",
    ])
    found = parse_multicast_sections(show)
    ssid = found["openomada_2g_1"]
    assert (ssid.filter_mode, ssid.channel_limit) == (7, 70)
    assert ssid.exceptions == ("02:aa:bb:cc:dd:01", "02:aa:bb:cc:dd:02")
    assert found["openomada_5g_1"].channel_limit is None


def test_table_rules():
    table = build_multicast_table({"phy0-ap1": (8, ()), "phy1-ap1": (7, ("02:aa:bb:cc:dd:01",)), "phy1-ap2": (0, ())})
    assert table is not None
    assert 'hook egress device "phy0-ap1"' in table and "phy1-ap2" not in table
    nd_only, others = table.split("chain ssid_1")
    assert "nd-neighbor-solicit" in nd_only and "224.0.0.0/4" not in nd_only
    assert others.index("ether saddr { 02:aa:bb:cc:dd:01 } accept") < others.index("ip protocol igmp drop")
    # ND is not chosen, so "Others" must not catch it.
    assert others.index("nd-neighbor-advert, nd-redirect } accept") < others.index("ip6 daddr ff00::/8 drop")
    assert build_multicast_table({"phy0-ap1": (0, ())}) is None
    assert build_multicast_table({'bad"name': (8, ())}) is None


class _Runner:
    def __init__(self, uci, status, survey=""):
        self.calls = []
        self._out = {"uci": uci, "ubus": status, "iw": survey, "nft": ""}

    def run(self, args, input_text=None, **_):
        self.calls.append((tuple(args), input_text))
        return CommandResult(0, self._out.get(args[0], ""), "")


STATUS = '{"radio0": {"interfaces": [{"section": "openomada_2g_1", "ifname": "phy0-ap1"}]}}'
SURVEY = "Survey data from phy0-ap1\n\tfrequency:\t\t\t2412 MHz [in use]\n\tchannel active time:\t\t1000 ms\n\tchannel busy time:\t\t900 ms\n"


def _sys_net(tmp_path):
    port = tmp_path / "phy0-ap1"
    (port / "brport").mkdir(parents=True)
    (port / "phy80211").mkdir()
    (port / "ifindex").write_text("9\n")
    (port / "brport" / "multicast_to_unicast").write_text("1\n")
    return tmp_path


def test_filter_loads_and_removes_the_table(tmp_path):
    runner = _Runner("wireless.openomada_2g_1.openomada_mcast_filter='8'", STATUS)
    mcast = MulticastFilter(runner=runner, sys_net=_sys_net(tmp_path))
    assert mcast.sync() is True
    script = [text for args, text in runner.calls if args[0] == "nft"][-1]
    assert 'hook egress device "phy0-ap1"' in script
    assert mcast.sync() is False  # unchanged
    runner._out["uci"] = ""
    assert mcast.sync() is True
    assert [text for args, text in runner.calls if args[0] == "nft"][-1].endswith("delete table netdev openomada_mcast\n")


def test_busy_channel_stops_conversion(tmp_path):
    sys_net = _sys_net(tmp_path)
    runner = _Runner("wireless.openomada_2g_1.openomada_mcast_limit='70'", STATUS, SURVEY)
    MulticastFilter(runner=runner, sys_net=sys_net).sync()
    assert (sys_net / "phy0-ap1" / "brport" / "multicast_to_unicast").read_text() == "0"
    runner2 = _Runner("wireless.openomada_2g_1.openomada_mcast_limit='70'", STATUS, SURVEY.replace("900 ms", "100 ms"))
    MulticastFilter(runner=runner2, sys_net=sys_net).sync()
    assert (sys_net / "phy0-ap1" / "brport" / "multicast_to_unicast").read_text() == "1"


def test_failed_load_is_retried_after_the_interfaces_change(tmp_path):
    sys_net = _sys_net(tmp_path)
    runner = _Runner("wireless.openomada_2g_1.openomada_mcast_filter='8'", STATUS)
    runner.run_nft_fails = True
    original = runner.run

    def run(args, input_text=None, **kwargs):
        if args[0] == "nft" and runner.run_nft_fails:
            runner.calls.append((tuple(args), input_text))
            return CommandResult(1, "", "No such file or directory")
        return original(args, input_text, **kwargs)

    runner.run = run
    mcast = MulticastFilter(runner=runner, sys_net=sys_net)
    assert mcast.sync() is False
    assert mcast.sync() is False  # same table, same interfaces: no retry
    nft_calls = sum(1 for args, _ in runner.calls if args[0] == "nft")
    assert nft_calls == 1
    runner.run_nft_fails = False
    (sys_net / "phy0-ap1" / "ifindex").write_text("10\n")  # recreated by a Wi-Fi reload
    assert mcast.sync() is True


@pytest.mark.parametrize(("env", "kernel", "on"), [
    ({"OMADA_CAP_MCAST_MGMT": "true"}, "6.12.112", True),
    # The filter table needs the netdev egress hook (Linux 5.16).
    ({"OMADA_CAP_MCAST_MGMT": "true"}, "5.15.167", False),
    ({}, "6.12.112", False),
])
def test_capability_needs_the_switch_and_egress(env, kernel, on):
    from open_omada_device_agent.adapters.outbound.openwrt.capabilities import detect_platform_capabilities

    caps = detect_platform_capabilities(
        env={"OMADA_PLATFORM": "openwrt", **env},
        command_exists=lambda name: f"/usr/bin/{name}",
        command_output=lambda *args, **kwargs: "",
        command_succeeds=lambda *args, **kwargs: False,
        status_led=lambda: None,
        kernel_release=lambda: kernel,
    )
    assert caps.supports_mcast_mgmt is on


def test_filter_covers_clients_on_their_own_vlan(tmp_path):
    sys_net = _sys_net(tmp_path)
    (sys_net / "phy0-ap1.20" / "phy80211").mkdir(parents=True)
    (sys_net / "phy0-ap1.20" / "ifindex").write_text("12\n")
    runner = _Runner("wireless.openomada_2g_1.openomada_mcast_filter='8'", STATUS)
    MulticastFilter(runner=runner, sys_net=sys_net).sync()

    script = [text for args, text in runner.calls if args[0] == "nft"][-1]
    assert 'hook egress device "phy0-ap1.20"' in script
