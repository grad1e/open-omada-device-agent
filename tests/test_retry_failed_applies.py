"""A reload or an nft load that failed once is run again later."""

import threading

import pytest

from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.adapters.outbound.openwrt.ipv6_settings import OpenWrtIpv6Settings
from open_omada_device_agent.adapters.outbound.openwrt.nftables import FailedLoad
from open_omada_device_agent.adapters.outbound.openwrt.owed_reload import OwedReloadNote
from open_omada_device_agent.adapters.outbound.openwrt.ppsk_profiles import PpskProfileStore
from open_omada_device_agent.adapters.outbound.openwrt.uci import OpenWrtUciAdapter
from open_omada_device_agent.application.contracts import PlatformCapabilities
from open_omada_device_agent.contexts.networking.domain import LanIpv6Setting
from test_ppsk_v3 import (
    DAILY, EVENING, KEY_A, KEY_B, MORNING, PROFILE, SECTION, SSID, _body, _caps, _psk, _Runner, _section_show,
    _wait_for_disconnect,
)

NETWORK_RELOAD = ("ubus", "call", "network", "reload")
WHO = f"{SSID}/{PROFILE}"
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


def _profile_alone(*keys):
    body = _body(list(keys), full=False)
    return parse_config_body({key: value for key, value in body.items() if not key.startswith("ssid_")})


def test_a_profile_alone_cannot_put_a_portal_ssid_on_a_vlan(tmp_path):
    store = PpskProfileStore(tmp_path / "ppsk.json", clock=lambda: MORNING)
    show = _section_show("0") + f"wireless.{SECTION}.network='guest'\n"
    adapter = OpenWrtUciAdapter(_Runner(show), clock=lambda: MORNING, ppsk_profiles=store, portal_network="guest")
    result = adapter.reconcile(_profile_alone(_psk(KEY_A, vlan=20)), _caps())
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


def test_a_profile_alone_is_refused_when_the_ssids_cannot_be_read(tmp_path):
    store = PpskProfileStore(tmp_path / "ppsk.json", clock=lambda: MORNING)
    show = ("uci", "-q", "show", "wireless")
    adapter = OpenWrtUciAdapter(FlakyRunner(fail=[show]), clock=lambda: MORNING, ppsk_profiles=store)
    result = adapter.reconcile(_profile_alone(_psk(KEY_A, vlan=20)), _caps())
    assert not result.applied and "cannot read the wireless config" in result.error
    assert store.profiles == {}


def test_a_profile_alone_gets_the_key_checks_of_its_ssid(tmp_path):
    store = PpskProfileStore(tmp_path / "ppsk.json", clock=lambda: MORNING)
    adapter = OpenWrtUciAdapter(_Runner(_section_show("0")), clock=lambda: MORNING, ppsk_profiles=store)
    result = adapter.reconcile(_profile_alone(_psk(KEY_A, vlan=20)), _caps(supports_dynamic_vlan=False))
    assert not result.applied and "dynamic VLAN" in result.error
    assert store.profiles == {}


class HalfCommitted(FlakyRunner):
    """``commit wireless`` fails after ``commit network`` worked."""

    failing = "wireless"

    def run(self, args, *, input_text=None):
        if tuple(args) == ("uci", "changes", self.failing):
            self.calls.append((tuple(args), input_text))
            return CommandResult(0, f"{self.failing}.x='1'\n", "")
        return super().run(args, input_text=input_text)


def test_a_half_committed_batch_still_owes_the_network_reload(tmp_path):
    note = tmp_path / "run" / "wireless.json"
    runner = HalfCommitted("wireless.radio0=wifi-device\nwireless.radio0.band='2g'\n")
    result = OpenWrtUciAdapter(runner, reload_note=note).reconcile(_vlan_ssid(), _caps(supports_ssid_vlan=True))
    assert not result.applied and result.changed
    assert runner.count(NETWORK_RELOAD) == 0

    later = FlakyRunner()
    OpenWrtUciAdapter(later, reload_note=note).tick()  # after an agent restart
    assert later.count(NETWORK_RELOAD) == 1


def test_profiles_are_kept_when_only_the_network_commit_failed(tmp_path):
    runner = HalfCommitted("wireless.radio0=wifi-device\nwireless.radio0.band='2g'\n")
    runner.failing = "network"
    store = PpskProfileStore(tmp_path / "ppsk.json", clock=lambda: MORNING)
    adapter = OpenWrtUciAdapter(runner, clock=lambda: MORNING, ppsk_profiles=store)
    update = parse_config_body(_body([_psk(KEY_A)], **{"ssid_5G": {"radioId": 1, "ssid": []}}))
    from dataclasses import replace
    update = replace(update, wlans=(*update.wlans, *_vlan_ssid().wlans))
    assert not adapter.reconcile(update, _caps(supports_ssid_vlan=True)).applied
    assert list(store.profiles) != []  # the SSID has its keys


def test_a_client_hostapd_does_not_drop_is_tried_again(tmp_path):
    class Refuses(FlakyRunner):
        refuse = True

        def run(self, args, *, input_text=None):
            result = super().run(args, input_text=input_text)
            return CommandResult(1, "", "busy") if self.refuse and "del_client" in args else result

    runner = Refuses(_section_show("0"), STATUS, {"02:aa:bb:cc:dd:01": {}})
    adapter = OpenWrtUciAdapter(runner, sleep=lambda _: None)
    adapter._kick = {SECTION: (1, 0, WHO)}
    adapter.tick()
    _wait_for_disconnect()
    assert adapter._kick == {SECTION: (1, 1, WHO)}
    runner.refuse = False
    adapter.tick()
    _wait_for_disconnect()
    assert adapter._kick == {}


def test_one_disconnect_runs_at_a_time_and_newer_work_stays(tmp_path):
    started, go_on = threading.Event(), threading.Event()
    rounds = []

    def sleep(_):
        rounds.append(dict(adapter._kick))
        started.set()
        if len(rounds) == 1:
            assert go_on.wait(5)

    runner = FlakyRunner(_section_show("0"), STATUS, {"02:aa:bb:cc:dd:01": {}})
    adapter = OpenWrtUciAdapter(runner, sleep=sleep)
    adapter._kick = {SECTION: (1, 0, WHO)}
    adapter.tick()
    assert started.wait(5)
    adapter.tick()
    assert sum(thread.name == "ppsk-expiry" for thread in threading.enumerate()) == 1
    adapter._kick[SECTION] = (2, 0, WHO)  # another key expired meanwhile
    go_on.set()
    _wait_for_disconnect()
    _wait_for_disconnect()
    assert len(rounds) == 2  # the newer one got its own round
    assert adapter._kick == {}


class _Uci(FlakyRunner):
    """Keeps the batch lines as the config, as far as these tests need."""

    def __init__(self):
        super().__init__("wireless.radio0=wifi-device\nwireless.radio0.band='2g'\n")
        self.saved, self.staged = self.show, []

    def run(self, args, *, input_text=None):
        args = list(args)
        if args[:3] == ["uci", "-q", "batch"]:
            for line in input_text.splitlines():
                if line == "commit wireless":
                    self.saved, self.staged = self.saved + "\n" + "\n".join(self.staged), []
                elif line.startswith("set wireless."):
                    self.staged.append(line.removeprefix("set "))
        elif args == ["uci", "revert", "wireless"]:
            self.staged = []
        elif args == ["uci", "changes", "wireless"]:
            return CommandResult(0, "\n".join(self.staged), "")
        self.show = "\n".join(
            f"{key}={value}" for key, value in
            dict(line.split("=", 1) for line in [*self.saved.splitlines(), *self.staged] if line).items()
        )
        return super().run(args, input_text=input_text)


def test_a_note_directory_of_another_user_is_not_trusted(tmp_path):
    (tmp_path / "victim").mkdir()
    (tmp_path / "victim" / "wireless.json").write_text('{"network": true}')
    (tmp_path / "run").symlink_to(tmp_path / "victim")
    note = OwedReloadNote(tmp_path / "run" / "wireless.json")
    assert note.load() == {}
    note.save({"wifi": True})
    assert note.load() == {"wifi": True}
    assert (tmp_path / "victim" / "wireless.json").read_text() == '{"network": true}'


def _first_key(store):
    return store.profiles[PROFILE].keys[0].key.reveal()


def test_a_vlan_device_stays_when_the_network_commit_is_not_known(monkeypatch):
    from open_omada_device_agent.adapters.outbound.openwrt import uci

    class Cut(FlakyRunner):
        blind = False

        def run(self, args, *, input_text=None):
            if args[:3] == ["uci", "-q", "batch"]:
                self.blind = True
                return CommandResult(124, "", "timed out")
            if self.blind and args[:3] == ["uci", "-q", "show"]:
                return CommandResult(1, "", "")
            return super().run(args, input_text=input_text)

    released = []
    monkeypatch.setattr(uci, "release_vlan_bridges", lambda runner, batch: released.append(batch))
    runner = Cut("wireless.radio0=wifi-device\nwireless.radio0.band='2g'\n")
    adapter = OpenWrtUciAdapter(runner)
    assert not adapter.reconcile(_vlan_ssid(), _caps(supports_ssid_vlan=True)).applied
    assert released == [] and adapter._network_reload_owed


@pytest.mark.parametrize("who", ["77/", f"{SSID}/1"])  # another SSID, or the same one with another profile
def test_clients_of_an_ssid_that_took_the_place_stay(who):
    runner = FlakyRunner(_section_show("0"), STATUS, {"02:aa:bb:cc:dd:01": {}})
    adapter = OpenWrtUciAdapter(runner, sleep=lambda _: None)
    adapter._kick = {SECTION: (1, 0, who)}
    adapter.tick()
    _wait_for_disconnect()
    assert adapter._kick == {}
    assert not any("del_client" in args for args, _ in runner.calls)


def _installed(key):
    station = "wireless.openomada_ppsk_2g_3_0"
    return _section_show("0") + f"{station}.key='{key}'\n{station}.mac='00:00:00:00:00:00'\n"


def _alone_after(tmp_path, change, runner):
    store = PpskProfileStore(tmp_path / "ppsk.json", clock=lambda: MORNING)
    store.apply(parse_config_body(_body([_psk(KEY_A)])).ppsk_profiles)
    adapter = OpenWrtUciAdapter(runner, clock=lambda: MORNING, ppsk_profiles=store, sleep=lambda _: None)
    result = adapter.reconcile(change, _caps())
    _wait_for_disconnect()
    batches = [text for args, text in runner.calls if args == ("uci", "-q", "batch")]
    return store, result, batches


def test_a_profile_alone_replaces_the_key_on_its_ssid(tmp_path):
    runner = FlakyRunner(_installed(KEY_A), STATUS, {"02:aa:bb:cc:dd:01": {}})
    store, result, (batch,) = _alone_after(tmp_path, _profile_alone(_psk(KEY_B)), runner)
    assert result.applied and result.changed and _first_key(store) == KEY_B
    assert "delete wireless.openomada_ppsk_2g_3_0" in batch
    assert KEY_B in batch and KEY_A not in batch and batch.rstrip().endswith("commit wireless")
    assert runner.count(WIFI_RELOAD) == 1
    assert any("del_client" in args for args, _ in runner.calls)  # its clients used the old key


def test_a_deleted_profile_leaves_its_ssid_with_no_known_key(tmp_path):
    runner = FlakyRunner(_installed(KEY_A), STATUS)
    change = parse_config_body({"configVersionInc": 1, "ppskV3": {"ppsks": [{"id": PROFILE, "operation": 2}]}})
    store, result, (batch,) = _alone_after(tmp_path, change, runner)
    assert result.applied and store.profiles == {}
    assert "openomada_ppsk_active='none'" in batch and ".key='" in batch and KEY_A not in batch


def test_rate_limits_alone_write_nothing_to_the_ssid(tmp_path):
    runner = FlakyRunner(_installed(KEY_A), STATUS)
    store, result, batches = _alone_after(tmp_path, _profile_alone(_psk(KEY_A, down=2000, up=2000)), runner)
    assert result.applied and not result.changed and batches == []
    assert store.limits() == {PROFILE: (2000, 2000)}


def test_a_profile_alone_with_a_vlan_needs_an_ssid_that_takes_one(tmp_path):
    runner = FlakyRunner(_installed(KEY_A), STATUS)
    store, result, batches = _alone_after(tmp_path, _profile_alone(_psk(KEY_B, vlan=20)), runner)
    assert not result.applied and "in the same change" in result.error
    assert batches == [] and _first_key(store) == KEY_A


def test_a_profile_alone_with_no_active_key_writes_nothing_again(tmp_path):
    show = _section_show("none") + (
        "wireless.openomada_ppsk_2g_3_0.key='made-up-random'\nwireless.openomada_ppsk_2g_3_0.mac='00:00:00:00:00:00'\n"
    )
    runner = FlakyRunner(show, STATUS)
    store = PpskProfileStore(tmp_path / "ppsk.json", clock=lambda: EVENING)
    store.apply(parse_config_body(_body([_psk(KEY_A, DAILY)])).ppsk_profiles)
    adapter = OpenWrtUciAdapter(runner, clock=lambda: EVENING, ppsk_profiles=store)
    result = adapter.reconcile(_profile_alone(_psk(KEY_A, DAILY, down=2000, up=2000)), _caps())
    assert result.applied and not result.changed
    assert runner.count(WIFI_RELOAD) == 0


def test_the_config_is_read_once_for_a_profile_alone(tmp_path):
    class Once(FlakyRunner):
        shows = 0

        def run(self, args, *, input_text=None):
            if tuple(args) == ("uci", "-q", "show", "wireless"):
                self.shows += 1
                if self.shows == 2:
                    return CommandResult(1, "", "")
            return super().run(args, input_text=input_text)

    store, result, (batch,) = _alone_after(tmp_path, _profile_alone(_psk(KEY_B)), Once(_installed(KEY_A), STATUS))
    assert result.applied and KEY_B in batch


def test_a_slow_hostapd_does_not_hold_up_the_session():
    lock_free = []

    def take_lock():
        lock_free.append(adapter._lock.acquire(timeout=1))
        if lock_free[-1]:
            adapter._lock.release()

    class Slow(FlakyRunner):
        def run(self, args, *, input_text=None):
            if args[0] == "ubus" and "hostapd" in args[2]:
                thread = threading.Thread(target=take_lock)
                thread.start()
                thread.join()
            return super().run(args, input_text=input_text)

    adapter = OpenWrtUciAdapter(Slow(_section_show("0"), STATUS, {"02:aa:bb:cc:dd:01": {}}), sleep=lambda _: None)
    adapter._kick = {SECTION: (1, 0, WHO)}
    adapter._disconnect(dict(adapter._kick))
    assert lock_free[0] is True


# --- PPSK profiles that may not match the wireless config ---------------------

def test_a_saved_profile_change_owes_nothing(tmp_path):
    store = PpskProfileStore(tmp_path / "ppsk.json", clock=lambda: MORNING)
    adapter = OpenWrtUciAdapter(_Uci(), clock=lambda: MORNING, ppsk_profiles=store)
    assert adapter.reconcile(parse_config_body(_body([_psk(KEY_A)])), _caps()).applied
    assert adapter.reconcile(parse_config_body(_body([_psk(KEY_B)], full=False)), _caps()).applied
    assert not store.needs_full_sync and _first_key(PpskProfileStore(tmp_path / "ppsk.json")) == KEY_B


def test_an_agent_stopped_in_the_commit_asks_for_a_full_sync(tmp_path):
    class Killed(_Runner):
        def run(self, args, *, input_text=None):
            if args[:3] == ["uci", "-q", "batch"]:
                raise SystemExit  # no clean-up runs when the agent is killed
            return super().run(args, input_text=input_text)

    state = tmp_path / "ppsk.json"
    store = PpskProfileStore(state, clock=lambda: MORNING)
    store.restore = lambda profiles, **_: None  # a kill runs no clean-up
    adapter = OpenWrtUciAdapter(
        Killed("wireless.radio0=wifi-device\nwireless.radio0.band='2g'\n"), clock=lambda: MORNING, ppsk_profiles=store
    )
    with pytest.raises(SystemExit):
        adapter.reconcile(parse_config_body(_body([_psk(KEY_A)])), _caps())
    assert PpskProfileStore(state).needs_full_sync


# uci exits 0 after a commit that failed, and leaves the changes staged; one
# that was stopped may have saved or not.
@pytest.mark.parametrize(("code", "owed"), [(0, False), (124, True)])
def test_a_save_that_may_have_happened_asks_for_a_full_sync(tmp_path, code, owed):
    class Failing(_Uci):
        broken = False

        def run(self, args, *, input_text=None):
            if self.broken and "commit wireless" in (input_text or ""):
                lines = [line.removeprefix("set ") for line in input_text.splitlines() if line.startswith("set ")]
                self.staged = lines if code == 0 else []  # stopped: saved or not, nothing tells
                return CommandResult(code, "", "uci failed")
            return super().run(args, input_text=input_text)

    runner = Failing()
    store = PpskProfileStore(tmp_path / "ppsk.json", clock=lambda: MORNING)
    adapter = OpenWrtUciAdapter(runner, clock=lambda: MORNING, ppsk_profiles=store)
    assert adapter.reconcile(parse_config_body(_body([_psk(KEY_A)])), _caps()).applied
    runner.broken = True
    assert not adapter.reconcile(parse_config_body(_body([_psk(KEY_B)], full=False)), _caps()).applied
    assert _first_key(store) == KEY_A  # the expiry check writes no keys of a failed SET
    assert store.needs_full_sync is owed


def test_profiles_that_could_not_be_saved_ask_for_a_full_sync(tmp_path, monkeypatch):
    state = tmp_path / "ppsk.json"
    store = PpskProfileStore(state, clock=lambda: MORNING)
    adapter = OpenWrtUciAdapter(_Uci(), clock=lambda: MORNING, ppsk_profiles=store)
    monkeypatch.setattr(PpskProfileStore, "_save", lambda self, path: False)
    assert adapter.reconcile(parse_config_body(_body([_psk(KEY_A)])), _caps()).applied
    assert store.needs_full_sync and _first_key(store) == KEY_A


def test_only_a_full_sync_settles_what_is_owed(tmp_path):
    state = tmp_path / "ppsk.json"
    (tmp_path / "ppsk.json.staged").write_text("{}")  # the journal of an older agent
    store = PpskProfileStore(state, clock=lambda: MORNING)
    assert store.needs_full_sync and not (tmp_path / "ppsk.json.staged").exists()
    adapter = OpenWrtUciAdapter(_Uci(), clock=lambda: MORNING, ppsk_profiles=store)
    assert adapter.reconcile(parse_config_body(_body([_psk(KEY_A)], full=False)), _caps()).applied
    assert store.needs_full_sync  # an increment holds only its own change
    assert adapter.reconcile(parse_config_body(_body([_psk(KEY_A)])), _caps()).applied
    assert not store.needs_full_sync  # also when nothing in it changed


def test_rate_limits_alone_reload_nothing(tmp_path):
    runner = _Uci()
    store = PpskProfileStore(tmp_path / "ppsk.json", clock=lambda: MORNING)
    adapter = OpenWrtUciAdapter(runner, clock=lambda: MORNING, ppsk_profiles=store, skip_unchanged_reload=True)
    assert adapter.reconcile(parse_config_body(_body([_psk(KEY_A)])), _caps()).changed
    saved, reloads = runner.saved, runner.count(WIFI_RELOAD)
    result = adapter.reconcile(parse_config_body(_body([_psk(KEY_A, down=2000, up=2000)])), _caps())
    assert result.applied and not result.changed
    assert (runner.saved, runner.count(WIFI_RELOAD)) == (saved, reloads)
    assert store.limits() == {PROFILE: (2000, 2000)} and not store.needs_full_sync


def test_a_profile_that_could_not_be_saved_alone_asks_for_a_full_sync(tmp_path, monkeypatch):
    """No SSID uses it, so nothing was written to UCI before."""
    store = PpskProfileStore(tmp_path / "ppsk.json", clock=lambda: MORNING)
    monkeypatch.setattr(PpskProfileStore, "_save", lambda self, path: False)
    store.apply(parse_config_body(_body([_psk(KEY_A)])).ppsk_profiles)
    assert store.needs_full_sync
