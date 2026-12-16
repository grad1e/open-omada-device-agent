"""A reload or an nft load that failed once is run again later."""

import pytest

from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.adapters.outbound.openwrt.ipv6_settings import OpenWrtIpv6Settings
from open_omada_device_agent.adapters.outbound.openwrt.nftables import FailedLoad
from open_omada_device_agent.adapters.outbound.openwrt.ppsk_profiles import PpskProfileStore
from open_omada_device_agent.adapters.outbound.openwrt.uci import OpenWrtUciAdapter
from open_omada_device_agent.application.contracts import PlatformCapabilities
from open_omada_device_agent.contexts.networking.domain import LanIpv6Setting
from test_ppsk_v3 import (
    DAILY, EVENING, KEY_A, KEY_B, MORNING, SECTION, _body, _caps, _psk, _Runner, _section_show, _wait_for_disconnect,
)

NETWORK_RELOAD = ("ubus", "call", "network", "reload")
WIFI_RELOAD = ("wifi", "reload")
STATUS = '{"radio0": {"interfaces": [{"section": "%s", "ifname": "phy0-ap1"}]}}' % SECTION


class FlakyRunner(_Runner):
    def __init__(self, *args, fail=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.fail = set(fail)

    def run(self, args, *, input_text=None):
        if tuple(args) in self.fail:
            self.calls.append((tuple(args), input_text))
            return CommandResult(1, "", "not now")
        return super().run(args, input_text=input_text)

    def count(self, command):
        return sum(1 for args, _ in self.calls if args == command)


def _vlan_ssid():
    ssid = {"index": 1, "id": 1, "ssidName": "lab", "securityMode": 0, "operation": 1, "vlanId": 30}
    return parse_config_body({"configVersionInc": 1, "ssid_2G": {"radioId": 0, "ssid": [ssid]}})


def test_failed_network_reload_fails_the_set_and_is_run_again_by_the_tick():
    runner = FlakyRunner("wireless.radio0=wifi-device\nwireless.radio0.band='2g'\n", fail=[NETWORK_RELOAD])
    adapter = OpenWrtUciAdapter(runner)

    result = adapter.reconcile(_vlan_ssid(), _caps(supports_ssid_vlan=True))
    assert not result.applied and result.changed
    assert "network reload failed" in result.error

    runner.fail.clear()
    adapter.tick()
    assert (runner.count(NETWORK_RELOAD), runner.count(WIFI_RELOAD)) == (2, 2)
    adapter.tick()
    assert (runner.count(NETWORK_RELOAD), runner.count(WIFI_RELOAD)) == (2, 2)


def test_expired_key_clients_are_disconnected_once_the_reload_works(tmp_path):
    clock = [MORNING]
    store = PpskProfileStore(tmp_path / "ppsk.json", clock=lambda: clock[0])
    store.apply(parse_config_body(_body([_psk(KEY_A, DAILY), _psk(KEY_B)])).ppsk_profiles)
    runner = FlakyRunner(_section_show("0,1"), STATUS, {"02:aa:bb:cc:dd:01": {}}, fail=[WIFI_RELOAD])
    adapter = OpenWrtUciAdapter(runner, clock=lambda: clock[0], ppsk_profiles=store, sleep=lambda _: None)
    clock[0] = EVENING

    assert not adapter.tick().applied
    _wait_for_disconnect()
    assert not any("del_client" in args for args, _ in runner.calls)

    runner.fail.clear()
    runner.show = _section_show("1")  # UCI already has the new keys
    assert adapter.tick() is None
    _wait_for_disconnect()
    assert any("del_client" in args for args, _ in runner.calls)


def test_profiles_of_a_refused_set_are_not_kept(tmp_path):
    store = PpskProfileStore(tmp_path / "ppsk.json", clock=lambda: MORNING)
    store.apply(parse_config_body(_body([_psk(KEY_A)])).ppsk_profiles)
    before = store.profiles
    adapter = OpenWrtUciAdapter(_Runner(), clock=lambda: MORNING, ppsk_profiles=store)

    result = adapter.reconcile(parse_config_body(_body([_psk(KEY_B)])), PlatformCapabilities("openwrt"))

    assert not result.applied
    assert store.profiles == before
    assert PpskProfileStore(tmp_path / "ppsk.json", clock=lambda: MORNING).profiles == before


def test_failed_ipv6_reload_fails_the_set_and_is_run_again():
    runner = FlakyRunner(fail=[NETWORK_RELOAD])
    adapter = OpenWrtIpv6Settings(device="br-lan", runner=runner)
    command = parse_config_body({}).__class__(None, None, None, lan_ipv6=LanIpv6Setting(True, "dynamic"))

    result = adapter.reconcile(command, PlatformCapabilities("openwrt", supports_ipv6_settings=True))
    assert not result.applied and "network reload failed" in result.error

    runner.fail.clear()
    adapter.tick()
    adapter.tick()
    assert runner.count(NETWORK_RELOAD) == 2


def test_failed_load_waits_longer_each_time_but_not_for_a_new_table():
    now = [0.0]
    failed = FailedLoad(lambda: now[0])
    waits = []
    for _ in range(7):
        failed.record("no", "table", "devices")
        start = now[0]
        while failed.holds_back("table", "devices"):
            now[0] += 1
        waits.append(now[0] - start)
    assert waits == [30, 60, 120, 240, 480, 600, 600]
    failed.record("no", "table", "devices")
    assert not failed.holds_back("other table", "devices")
    assert not failed.holds_back("table", "new devices")


def test_a_reload_that_is_due_survives_an_agent_restart(tmp_path):
    note = tmp_path / "run" / "wireless.json"
    show = "wireless.radio0=wifi-device\nwireless.radio0.band='2g'\n"
    runner = FlakyRunner(show, fail=[NETWORK_RELOAD, WIFI_RELOAD])
    OpenWrtUciAdapter(runner, reload_note=note).reconcile(_vlan_ssid(), _caps(supports_ssid_vlan=True))

    runner = FlakyRunner(show)
    adapter = OpenWrtUciAdapter(runner, reload_note=note)
    adapter.tick()
    adapter.tick()
    assert (runner.count(NETWORK_RELOAD), runner.count(WIFI_RELOAD)) == (1, 1)
    assert not note.exists()


def test_an_agent_that_stops_after_the_commit_still_owes_the_reload(tmp_path):
    class Stops(_Runner):
        def run(self, args, *, input_text=None):
            if tuple(args) == WIFI_RELOAD:
                raise SystemExit
            return super().run(args, input_text=input_text)

    note = tmp_path / "wireless.json"
    ssid = {"index": 1, "id": 1, "ssidName": "lab", "securityMode": 0, "operation": 1}
    update = parse_config_body({"configVersionInc": 1, "ssid_2G": {"radioId": 0, "ssid": [ssid]}})
    with pytest.raises(SystemExit):
        OpenWrtUciAdapter(Stops(), reload_note=note).reconcile(update, _caps())
    runner = FlakyRunner()
    OpenWrtUciAdapter(runner, reload_note=note).tick()
    assert runner.count(WIFI_RELOAD) == 1


def test_wifi_is_not_reloaded_again_while_only_the_network_fails():
    runner = FlakyRunner("wireless.radio0=wifi-device\nwireless.radio0.band='2g'\n", fail=[NETWORK_RELOAD])
    adapter = OpenWrtUciAdapter(runner)
    adapter.reconcile(_vlan_ssid(), _caps(supports_ssid_vlan=True))
    adapter.tick()
    adapter.tick()
    assert (runner.count(NETWORK_RELOAD), runner.count(WIFI_RELOAD)) == (3, 1)


def test_expired_clients_are_disconnected_later_when_hostapd_does_not_answer(tmp_path):
    clock = [MORNING]
    store = PpskProfileStore(tmp_path / "ppsk.json", clock=lambda: clock[0])
    store.apply(parse_config_body(_body([_psk(KEY_A, DAILY), _psk(KEY_B)])).ppsk_profiles)
    clients = ("ubus", "call", "hostapd.phy0-ap1", "get_clients")
    runner = FlakyRunner(_section_show("0,1"), STATUS, {"02:aa:bb:cc:dd:01": {}}, fail=[clients])
    adapter = OpenWrtUciAdapter(runner, clock=lambda: clock[0], ppsk_profiles=store, sleep=lambda _: None)
    clock[0] = EVENING
    adapter.tick()
    _wait_for_disconnect()
    runner.show = _section_show("1")
    runner.fail.clear()
    adapter.tick()
    _wait_for_disconnect()
    adapter.tick()
    _wait_for_disconnect()
    assert sum("del_client" in args for args, _ in runner.calls) == 1


def test_profiles_are_not_saved_before_the_set_is_checked(tmp_path):
    state = tmp_path / "ppsk.json"
    store = PpskProfileStore(state, clock=lambda: MORNING)
    store.apply(parse_config_body(_body([_psk(KEY_A)])).ppsk_profiles)
    before = state.read_text()

    class Breaks(_Runner):
        def run(self, args, *, input_text=None):
            assert state.read_text() == before
            raise RuntimeError("broken")

    adapter = OpenWrtUciAdapter(Breaks(), clock=lambda: MORNING, ppsk_profiles=store)
    with pytest.raises(RuntimeError):
        adapter.reconcile(parse_config_body(_body([_psk(KEY_B)])), _caps())
    assert state.read_text() == before
    assert store.profiles == PpskProfileStore(state, clock=lambda: MORNING).profiles


def test_a_profile_alone_cannot_put_a_portal_ssid_on_a_vlan(tmp_path):
    store = PpskProfileStore(tmp_path / "ppsk.json", clock=lambda: MORNING)
    show = _section_show("0") + f"wireless.{SECTION}.network='guest'\n"
    adapter = OpenWrtUciAdapter(_Runner(show), clock=lambda: MORNING, ppsk_profiles=store, portal_network="guest")
    body = {key: value for key, value in _body([_psk(KEY_A, vlan=20)]).items() if not key.startswith("ssid_")}
    result = adapter.reconcile(parse_config_body(body), _caps())
    assert not result.applied and "together with a portal" in result.error
    assert store.profiles == {}


def test_failed_ipv6_reload_survives_an_agent_restart(tmp_path):
    note = tmp_path / "ipv6.json"
    command = parse_config_body({}).__class__(None, None, None, lan_ipv6=LanIpv6Setting(True, "dynamic"))
    OpenWrtIpv6Settings(device="br-lan", runner=FlakyRunner(fail=[NETWORK_RELOAD]), reload_note=note).reconcile(
        command, PlatformCapabilities("openwrt", supports_ipv6_settings=True)
    )
    runner = FlakyRunner()
    adapter = OpenWrtIpv6Settings(device="br-lan", runner=runner, reload_note=note)
    adapter.tick()
    adapter.tick()
    assert runner.count(NETWORK_RELOAD) == 1
