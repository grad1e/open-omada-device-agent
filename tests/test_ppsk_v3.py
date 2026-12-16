"""PPSK v3 (SET ``ppskV3``): profiles, expiry and per-profile rate limits.

Bodies follow the shape Observed in the lab (Controller 6.3.0.112,
2026-12-10). Ids are shortened and the keys are made up.
"""
import json
import os
import stat
import threading
from datetime import datetime
from pathlib import Path

import pytest

from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.adapters.outbound.openwrt.ppsk_profiles import (
    NO_KEY_ACTIVE, RATE_TABLE, PpskProfileStore, PpskRateLimits, build_rate_table, disconnect_clients,
    profile_interfaces,
)
from open_omada_device_agent.adapters.outbound.openwrt.capabilities import (
    detect_platform_capabilities, kernel_at_least,
)
from open_omada_device_agent.adapters.outbound.openwrt.uci import (
    OpenWrtUciAdapter, build_uci_batch, validate_update,
)
from open_omada_device_agent.adoption_messages import _set_response_body
from open_omada_device_agent.application.contracts import PlatformCapabilities
from open_omada_device_agent.capabilities import ap_components_v2
from open_omada_device_agent.contexts.wireless.domain import RadioBand
from open_omada_device_agent.contexts.wireless.ppsk import PpskExpiry

KEY_A = "made-up-key-one"
KEY_B = "made-up-key-two"
PROFILE = 8665
SSID = 5123
SECTION = "openomada_2g_3"
MORNING = datetime(2026, 12, 10, 6, 0)   # inside 05:07-07:04
EVENING = datetime(2026, 12, 10, 20, 0)  # outside it
DAILY = {"type": 3, "dayStart": 18420, "dayEnd": 25440}


def _caps(**overrides):
    values = {
        "platform": "openwrt",
        "radio_bands": (RadioBand.TWO_G, RadioBand.FIVE_G),
        "max_ssids": 4,
        "supports_wlan_config": True,
        "supports_wpa2_psk": True,
        "supports_ppsk": True,
        "supports_ppsk_v3": True,
        "supports_dynamic_vlan": True,
    }
    values.update(overrides)
    return PlatformCapabilities(**values)


def _psk(key, expiration=None, down=0, up=0, **extra):
    return {"pmk": "0" * 64, "psk": key, "downLimit": down, "upLimit": up,
            "expiration": expiration or {"type": 0}, **extra}


def _profile(psks, operation=1, profile_id=PROFILE):
    return {"id": profile_id, "operation": operation, "ssidId": SSID, "psks": psks}


def _ssid(profile_id=PROFILE):
    return {"ssid_2G": {"radioId": 0, "ssid": [{
        "index": 3, "id": SSID, "ssidName": "ppsk-lab", "operation": 1, "securityMode": 4,
        "dyVlanMode": 1, "pskVer": 2, "pskCipher": 3, "pmfMode": 2, "vlanId": 0,
        "ppsk": {"psksProfileId": profile_id}, "fastTransition": {"enable11r": False},
    }]}}


def _body(psks=None, full=True, **extra):
    body = {"ppskV3": {"ppsks": [_profile(psks if psks is not None else [_psk(KEY_A), _psk(KEY_B, vlan=20)])]},
            **_ssid(), **extra}
    if full:
        body["configVersion"] = 50
    else:
        body["configVersionInc"] = 1
    return body


# --- parsing ----------------------------------------------------------------

def test_profiles_and_the_ssid_profile_id_are_parsed():
    update = parse_config_body(_body([_psk(KEY_A, DAILY, down=2000, up=3072), _psk(KEY_B, vlan=20)]))
    change = update.ppsk_profiles
    assert change.complete
    (profile,) = change.profiles
    assert (profile.profile_id, profile.ssid_id, profile.operation) == (PROFILE, SSID, 1)
    first, second = profile.keys
    assert first.key.reveal() == KEY_A and first.vlan is None
    assert (first.down_kbps, first.up_kbps) == (2000, 3072)
    assert first.expiry == PpskExpiry(kind=3, day_start=18420, day_end=25440)
    assert second.vlan == 20
    assert update.wlans[0].security.ppsk_profile_id == PROFILE
    assert update.wlans[0].security.ppsk_keys == ()
    assert "ppskV3" not in update.unhandled_keys and "ppskV3" not in update.passive_keys


def test_keys_never_show_in_repr():
    update = parse_config_body(_body())
    assert KEY_A not in repr(update.ppsk_profiles)


def test_a_full_sync_without_ppskv3_clears_the_profiles():
    assert parse_config_body({"configVersion": 3}).ppsk_profiles.profiles == ()
    assert parse_config_body({"configVersion": 3}).ppsk_profiles.complete
    assert parse_config_body({"configVersionInc": 1}).ppsk_profiles is None


def test_set_reply_lists_profile_ids():
    request = {"body": {"sequenceId": 9, "configVersionInc": 1, **_body(full=False)}}
    body = _set_response_body(request, current_config_version=34)
    assert body["ppskV3"] == {"errCode": 0, "ppsks": [{"id": PROFILE, "errCode": 0}]}


# --- expiry -----------------------------------------------------------------

@pytest.mark.parametrize(
    ("expiry", "now", "active"),
    [
        (PpskExpiry(), EVENING, True),
        (PpskExpiry(kind=3, day_start=18420, day_end=25440), MORNING, True),
        (PpskExpiry(kind=3, day_start=18420, day_end=25440), EVENING, False),
        (PpskExpiry(kind=3, day_start=18420, day_end=25440), datetime(2026, 12, 10, 7, 4), False),
        # A window past midnight: 22:00-02:00.
        (PpskExpiry(kind=3, day_start=79200, day_end=7200), datetime(2026, 12, 10, 23, 0), True),
        (PpskExpiry(kind=3, day_start=79200, day_end=7200), MORNING, False),
        (PpskExpiry(kind=2, start=int(MORNING.timestamp()) - 60, end=int(MORNING.timestamp()) + 60), MORNING, True),
        (PpskExpiry(kind=2, start=int(MORNING.timestamp()) - 60, end=int(MORNING.timestamp())), MORNING, False),
        (PpskExpiry(kind=1, start=int(EVENING.timestamp()), end=int(EVENING.timestamp()) + 60), MORNING, False),
        # An unknown type never locks clients out.
        (PpskExpiry(kind=9), EVENING, True),
    ],
)
def test_expiry(expiry, now, active):
    assert expiry.active(now) is active


# --- profile store ------------------------------------------------------------

def test_store_fills_the_ssid_keys(tmp_path):
    store = PpskProfileStore(tmp_path / "ppsk.json", clock=lambda: EVENING)
    update = store.resolve(parse_config_body(_body()))
    security = update.wlans[0].security
    assert [key.key.reveal() for key in security.ppsk_keys] == [KEY_A, KEY_B]
    assert [key.vlan for key in security.ppsk_keys] == [None, 20]
    assert security.ppsk_active_keys == "0,1"
    assert validate_update(update, _caps()) == ()


def test_store_writes_only_active_keys(tmp_path):
    store = PpskProfileStore(tmp_path / "ppsk.json", clock=lambda: EVENING)
    update = store.resolve(parse_config_body(_body([_psk(KEY_A, DAILY), _psk(KEY_B)])))
    security = update.wlans[0].security
    assert [key.key.reveal() for key in security.ppsk_keys] == [KEY_B]
    assert security.ppsk_active_keys == "1"


def test_ssid_with_no_active_key_stays_up_with_a_key_nobody_knows(tmp_path):
    store = PpskProfileStore(tmp_path / "ppsk.json", clock=lambda: EVENING)
    update = store.resolve(parse_config_body(_body([_psk(KEY_A, DAILY), _psk(KEY_B, DAILY)])))
    security = update.wlans[0].security
    (closed,) = security.ppsk_keys
    assert closed.key.reveal() not in (KEY_A, KEY_B) and len(closed.key.reveal()) == 63
    assert security.ppsk_active_keys == NO_KEY_ACTIVE
    assert validate_update(update, _caps()) == ()
    # The same key after a restart, so a restart does not reload Wi-Fi.
    again = PpskProfileStore(tmp_path / "ppsk.json", clock=lambda: EVENING).resolve(parse_config_body(_body(
        [_psk(KEY_A, DAILY), _psk(KEY_B, DAILY)])))
    assert again.wlans[0].security.ppsk_keys[0].key.reveal() == closed.key.reveal()


def test_ssid_edit_without_the_profile_uses_the_saved_one(tmp_path):
    state = tmp_path / "ppsk.json"
    PpskProfileStore(state).resolve(parse_config_body(_body()))
    assert stat.S_IMODE(os.stat(state).st_mode) == 0o600
    restarted = PpskProfileStore(state)
    update = restarted.resolve(parse_config_body({"configVersionInc": 1, **_ssid()}))
    assert [key.key.reveal() for key in update.wlans[0].security.ppsk_keys] == [KEY_A, KEY_B]


def test_unknown_profile_is_refused_not_opened(tmp_path):
    store = PpskProfileStore(tmp_path / "ppsk.json")
    update = store.resolve(parse_config_body({"configVersionInc": 1, **_ssid(profile_id=99)}))
    assert any("without any key" in error for error in validate_update(update, _caps()))


def test_profile_edit_delete_and_full_sync(tmp_path):
    store = PpskProfileStore(tmp_path / "ppsk.json")
    store.resolve(parse_config_body(_body()))
    store.resolve(parse_config_body({"configVersionInc": 1, "ppskV3": {"ppsks": [
        _profile([_psk(KEY_B)], operation=3), _profile([_psk(KEY_A)], profile_id=77)]}}))
    assert [k.key.reveal() for k in store.get(PROFILE).keys] == [KEY_B]
    assert store.get(77) is not None
    store.resolve(parse_config_body({"configVersionInc": 1, "ppskV3": {"ppsks": [
        {"id": 77, "operation": 2, "ssidId": SSID, "psks": []}]}}))
    assert store.get(77) is None
    store.resolve(parse_config_body({"configVersion": 51}))
    assert store.profiles == {}


def test_profile_limit_is_the_lowest_set_one(tmp_path):
    store = PpskProfileStore(tmp_path / "ppsk.json")
    store.resolve(parse_config_body(_body([_psk(KEY_A, down=2000, up=3072), _psk(KEY_B, down=1000, up=0)])))
    assert store.limits() == {PROFILE: (1000, 3072)}


# --- UCI ----------------------------------------------------------------------

def test_uci_lines_name_the_profile_and_active_keys(tmp_path):
    store = PpskProfileStore(tmp_path / "ppsk.json", clock=lambda: EVENING)
    batch = build_uci_batch(store.resolve(parse_config_body(_body())), _caps())
    assert f"set wireless.{SECTION}.openomada_ppsk_profile='{PROFILE}'" in batch
    assert f"set wireless.{SECTION}.openomada_ppsk_active='0,1'" in batch
    assert f"set wireless.openomada_ppsk_2g_3_0.key='{KEY_A}'" in batch
    assert "set wireless.openomada_ppsk_2g_3_1.vid='20'" in batch


class _Runner:
    def __init__(self, show="", status="{}", clients=None):
        self.calls = []
        self.show = show
        self.status = status
        self.clients = clients or {}

    def run(self, args, *, input_text=None):
        self.calls.append((tuple(args), input_text))
        if args[:3] == ["uci", "-q", "show"]:
            return CommandResult(0, self.show, "")
        if args[:3] == ["ubus", "call", "network.wireless"]:
            return CommandResult(0, self.status, "")
        if args[:2] == ["ubus", "call"] and args[3] == "get_clients":
            return CommandResult(0, json.dumps({"clients": self.clients}), "")
        return CommandResult(0, "", "")


def _section_show(active):
    return (f"wireless.{SECTION}=wifi-iface\nwireless.{SECTION}.openomada_managed='1'\n"
            f"wireless.{SECTION}.openomada_ssid_id='{SSID}'\n"
            f"wireless.{SECTION}.openomada_ppsk_profile='{PROFILE}'\n"
            f"wireless.{SECTION}.openomada_ppsk_active='{active}'\n"
            "wireless.openomada_ppsk_2g_3_0=wifi-station\n"
            "wireless.openomada_ppsk_2g_3_0.openomada_managed='1'\n"
            f"wireless.openomada_ppsk_2g_3_0.openomada_iface='{SECTION}'\n")


def _wait_for_disconnect():
    for thread in threading.enumerate():
        if thread.name == "ppsk-expiry":
            thread.join(5)


def test_tick_removes_an_expired_key_and_disconnects_its_ssid(tmp_path):
    clock = [MORNING]
    store = PpskProfileStore(tmp_path / "ppsk.json", clock=lambda: clock[0])
    store.apply(parse_config_body(_body([_psk(KEY_A, DAILY), _psk(KEY_B)])).ppsk_profiles)
    status = json.dumps({"radio0": {"interfaces": [{"section": SECTION, "ifname": "phy0-ap1"}]}})
    runner = _Runner(show=_section_show("0,1"), status=status, clients={"02:aa:bb:cc:dd:01": {}})
    adapter = OpenWrtUciAdapter(runner, clock=lambda: clock[0], ppsk_profiles=store, sleep=lambda _: None)

    assert adapter.tick() is None  # both keys still active

    clock[0] = EVENING
    result = adapter.tick()
    assert result is not None and result.applied
    batch = [text for args, text in runner.calls if args == ("uci", "-q", "batch")][-1]
    assert "delete wireless.openomada_ppsk_2g_3_0" in batch
    assert f"set wireless.openomada_ppsk_2g_3_0.key='{KEY_B}'" in batch
    assert KEY_A not in batch
    assert f"set wireless.{SECTION}.openomada_ppsk_active='1'" in batch
    _wait_for_disconnect()
    kicks = [args for args, _ in runner.calls if args[:2] == ("ubus", "call") and args[3] == "del_client"]
    assert kicks and kicks[0][2] == "hostapd.phy0-ap1"
    assert json.loads(kicks[0][4])["addr"] == "02:aa:bb:cc:dd:01"


def test_tick_adding_a_key_back_disconnects_nobody(tmp_path):
    store = PpskProfileStore(tmp_path / "ppsk.json", clock=lambda: MORNING)
    store.apply(parse_config_body(_body([_psk(KEY_A, DAILY), _psk(KEY_B)])).ppsk_profiles)
    runner = _Runner(show=_section_show("1"), clients={"02:aa:bb:cc:dd:01": {}})
    adapter = OpenWrtUciAdapter(runner, clock=lambda: MORNING, ppsk_profiles=store, sleep=lambda _: None)
    assert adapter.tick().applied
    _wait_for_disconnect()
    assert not [args for args, _ in runner.calls if "del_client" in args]


# --- rate limits ------------------------------------------------------------------

def _sys_net(tmp_path, *names):
    root = tmp_path / "net"
    for index, name in enumerate(names, start=10):
        (root / name / "phy80211").mkdir(parents=True)
        (root / name / "ifindex").write_text(f"{index}\n")
    return root


def test_rate_table_limits_each_client_of_the_ssid():
    table = build_rate_table({PROFILE: (2000, 3072)}, {PROFILE: ("phy0-ap1", "phy1-ap1")})
    assert f"table netdev {RATE_TABLE} {{" in table
    assert 'type filter hook ingress devices = { "phy0-ap1", "phy1-ap1" }' in table
    assert "update @up_8665 { ether saddr limit rate over 384000 bytes/second } drop" in table
    assert "update @down_8665 { ether daddr limit rate over 250000 bytes/second } drop" in table
    assert "ether daddr & 01:00:00:00:00:00 == 00:00:00:00:00:00" in table
    assert build_rate_table({PROFILE: (2000, 0)}, {}) is None
    assert "up_" not in build_rate_table({PROFILE: (2000, 0)}, {PROFILE: ("phy0-ap1",)})


STATUS = json.dumps({"radio0": {"interfaces": [{"section": SECTION, "ifname": "phy0-ap1"}]}})
PROFILE_SHOW = f"wireless.{SECTION}.openomada_ppsk_profile='{PROFILE}'\n"


def test_vlan_interfaces_of_the_ssid_are_limited_too():
    found = profile_interfaces(STATUS, PROFILE_SHOW, ["phy0-ap0", "phy0-ap1", "phy0-ap1.20", "phy0-ap10", "br-lan"])
    assert found == {PROFILE: ("phy0-ap1", "phy0-ap1.20")}


def test_only_sections_written_with_the_profile_are_limited():
    show = f"wireless.{SECTION}.openomada_ssid_id='{SSID}'\n"  # no PPSK profile any more
    assert profile_interfaces(STATUS, show, ["phy0-ap1"]) == {}


def test_rate_table_follows_the_profile(tmp_path):
    runner = _Runner(show=PROFILE_SHOW, status=STATUS)
    sys_net = _sys_net(tmp_path, "phy0-ap1")
    rates = PpskRateLimits(runner=runner, sys_net=sys_net)
    rates._enabled = True
    store = PpskProfileStore(None, rates=rates)
    store.apply(parse_config_body(_body([_psk(KEY_A, down=2000, up=3072)])).ppsk_profiles)
    assert rates.sync()
    loaded = [text for args, text in runner.calls if args == ("nft", "-f", "-")]
    assert "limit rate over 250000 bytes/second" in loaded[-1]
    assert not rates.sync()  # nothing changed

    # A client joins with a VLAN key: hostapd adds phy0-ap1.20.
    (sys_net / "phy0-ap1.20").mkdir()
    (sys_net / "phy0-ap1.20" / "ifindex").write_text("30\n")
    assert rates.sync()
    loaded = [text for args, text in runner.calls if args == ("nft", "-f", "-")]
    assert '"phy0-ap1", "phy0-ap1.20"' in loaded[-1]

    store.apply(parse_config_body({"configVersion": 51}).ppsk_profiles)
    assert rates.sync()
    loaded = [text for args, text in runner.calls if args == ("nft", "-f", "-")]
    assert f"delete table netdev {RATE_TABLE}" in loaded[-1]


def test_same_rate_table_is_loaded_again_after_a_wifi_reload(tmp_path):
    runner = _Runner(show=PROFILE_SHOW, status=STATUS)
    sys_net = _sys_net(tmp_path, "phy0-ap1")
    rates = PpskRateLimits(runner=runner, sys_net=sys_net)
    rates._enabled = True
    rates.set_limits({PROFILE: (2000, 0)})
    assert rates.sync()
    (sys_net / "phy0-ap1" / "ifindex").write_text("99\n")
    assert rates.sync()
    loads = [text for args, text in runner.calls if args == ("nft", "-f", "-")]
    assert len(loads) == 2 and loads[0] == loads[1]


def test_a_full_sync_of_the_saved_profiles_changes_nothing(tmp_path):
    state = tmp_path / "ppsk.json"
    PpskProfileStore(state).apply(parse_config_body(_body()).ppsk_profiles)
    assert not PpskProfileStore(state).apply(parse_config_body(_body()).ppsk_profiles)


def test_keys_that_become_active_later_are_checked_now(tmp_path):
    later = {"type": 1, "start": int(EVENING.timestamp()) + 3600, "end": int(EVENING.timestamp()) + 7200}
    store = PpskProfileStore(tmp_path / "ppsk.json", clock=lambda: EVENING)
    runner = _Runner()
    adapter = OpenWrtUciAdapter(runner, clock=lambda: EVENING, ppsk_profiles=store)
    update = parse_config_body(_body([_psk(KEY_A, later, vlan=20)]))
    result = adapter.reconcile(update, _caps(supports_dynamic_vlan=False))
    assert not result.applied and "dynamic VLAN" in result.error
    assert KEY_A not in result.error


def test_disconnect_skips_an_interface_ubus_cannot_list():
    class Failing(_Runner):
        def run(self, args, *, input_text=None):
            self.calls.append((tuple(args), input_text))
            return CommandResult(1, "", "not found")

    assert disconnect_clients(Failing(), ["phy0-ap1"]) is None


# --- capability -------------------------------------------------------------------

@pytest.mark.parametrize(("ppsk", "v3", "listed"), [(True, True, True), (True, False, False), (False, True, False)])
def test_component_only_when_ppsk_v3_works(ppsk, v3, listed):
    components = ap_components_v2(_caps(supports_ppsk=ppsk, supports_ppsk_v3=v3))
    assert ("ppskV3" in components) is listed


def test_state_file_does_not_exist_until_needed(tmp_path):
    PpskProfileStore(tmp_path / "ppsk.json")
    assert not Path(tmp_path / "ppsk.json").exists()


@pytest.mark.parametrize(("release", "ok"), [("6.12.112", True), ("5.16.0", True), ("5.15.167", False), ("", False)])
def test_kernel_check(release, ok):
    assert kernel_at_least(release, (5, 16)) is ok


@pytest.mark.parametrize(("env", "kernel", "on"), [
    ({}, "6.12.112", True),
    ({}, "5.15.167", False),
    ({"OMADA_CAP_PPSK_V3": "false"}, "6.12.112", False),
    ({"OMADA_CAP_PPSK": "false"}, "6.12.112", False),
])
def test_capability_detection(env, kernel, on):
    caps = detect_platform_capabilities(
        env={"OMADA_PLATFORM": "openwrt", **env},
        command_exists=lambda name: f"/usr/bin/{name}",
        command_output=lambda *args, **kwargs: "",
        command_succeeds=lambda *args, **kwargs: False,
        status_led=lambda: None,
        kernel_release=lambda: kernel,
    )
    assert caps.supports_ppsk_v3 is on
