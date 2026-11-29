"""Block, Unblock and Lock to AP from the controller ban the MAC on every hostapd interface.

hostapd keeps its ban list in memory per interface and drops it on wifi
reload, and each ban ends after ban_time. The agent keeps its own list in a
state file and puts it back from a background sync.
"""
import json

from open_omada_device_agent.adapters.outbound.openwrt.client_block import (
    BAN_TIME_MS,
    HostapdClientBlocklist,
    is_unicast_mac,
)
from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.adapters.outbound.openwrt.device_commands import (
    OpenWrtClientControlAdapter,
)
from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.application.contracts import PlatformCapabilities

MAC = "02:aa:bb:cc:dd:01"
OTHER = "02:aa:bb:cc:dd:02"
IFACES = ("phy0-ap0", "phy0-ap1", "phy1-ap0")


class _Hostapd:
    """Fake hostapd ubus objects with a ban list each, like OpenWrt's."""

    def __init__(self, ifaces=IFACES, *, failing=()):
        self.bans = {name: set() for name in ifaces}
        self.failing = set(failing)
        self.calls = []

    def run(self, args, *, input_text=None):
        args = tuple(args)
        if args[1:3] == ("-t", "5"):
            args = args[:1] + args[3:]  # the call timeout does not matter here
        self.calls.append(args)
        if args == ("ubus", "list", "hostapd.*"):
            if not self.bans:
                return CommandResult(4, "", "Command failed: Not found")
            return CommandResult(0, "".join(f"hostapd.{n}\n" for n in self.bans), "")
        if args[:2] == ("ubus", "call"):
            name = args[2].removeprefix("hostapd.")
            if name in self.failing or name not in self.bans:
                return CommandResult(4, "", "Command failed: Not found")
            if args[3] == "list_bans":
                return CommandResult(0, json.dumps({"clients": sorted(self.bans[name])}), "")
            if args[3] == "del_client":
                payload = json.loads(args[4])
                if payload.get("ban_time"):
                    self.bans[name].add(payload["addr"])
                elif "ban_time" in payload:
                    self.bans[name].discard(payload["addr"])
                return CommandResult(0, "", "")
        return CommandResult(0, "", "")

    def del_clients(self):
        return [c for c in self.calls if c[:2] == ("ubus", "call") and c[3] == "del_client"]

    def wifi_reload(self):
        self.bans = {name: set() for name in self.bans}


def _caps(**overrides):
    values = {
        "platform": "openwrt",
        "has_ubus": True,
        "has_nft": True,
        "supports_client_operations": True,
    }
    values.update(overrides)
    return PlatformCapabilities(**values)


def _op(code, mac=MAC):
    return parse_config_body(
        {"clientOperation": [{"clientMac": mac.upper().replace(":", "-"), "operation": code}]}
    )


def _adapter(hostapd, tmp_path, **kwargs):
    kwargs.setdefault("block_interface", "")
    blocklist = HostapdClientBlocklist(tmp_path / "blocks.json", hostapd)
    return OpenWrtClientControlAdapter(hostapd, blocklist=blocklist, **kwargs), blocklist


def test_block_bans_mac_on_every_interface_without_any_setting(tmp_path):
    hostapd = _Hostapd()
    adapter, _ = _adapter(hostapd, tmp_path)

    result = adapter.reconcile(_op(0), _caps())

    assert result.applied is True
    assert result.changed is True
    assert all(MAC in bans for bans in hostapd.bans.values())
    payload = json.loads(hostapd.del_clients()[0][4])
    assert payload == {"addr": MAC, "reason": 5, "deauth": True, "ban_time": BAN_TIME_MS}


def test_ban_time_stays_below_hostapd_overflow():
    # hostapd computes ban_time * 1000 as an int.
    assert BAN_TIME_MS * 1000 < 2**31 - 1_000_000


def test_block_ignores_pinned_hostapd_iface(tmp_path):
    hostapd = _Hostapd()
    adapter, _ = _adapter(hostapd, tmp_path, hostapd_iface="phy0-ap0")

    adapter.reconcile(_op(0), _caps())

    assert all(MAC in bans for bans in hostapd.bans.values())


def test_block_is_saved_and_loaded_after_restart(tmp_path):
    hostapd = _Hostapd()
    adapter, _ = _adapter(hostapd, tmp_path)
    adapter.reconcile(_op(0), _caps())

    saved = json.loads((tmp_path / "blocks.json").read_text())
    assert saved == {"version": 2, "blocked": [MAC], "locked": []}
    restarted = HostapdClientBlocklist(tmp_path / "blocks.json", _Hostapd())
    assert restarted.blocked == {MAC}


def test_first_sync_re_arms_every_ban_even_if_hostapd_still_has_it(tmp_path):
    (tmp_path / "blocks.json").write_text(json.dumps({"version": 1, "blocked": [MAC]}))
    hostapd = _Hostapd()
    for bans in hostapd.bans.values():
        bans.add(MAC)  # left from before the restart, with unknown time left
    blocklist = HostapdClientBlocklist(tmp_path / "blocks.json", hostapd)

    blocklist.sync()

    assert len(hostapd.del_clients()) == len(IFACES)
    assert not any(c[3] == "list_bans" for c in hostapd.calls if c[:2] == ("ubus", "call"))


def test_sync_puts_bans_back_after_wifi_reload(tmp_path):
    now = [0.0]
    hostapd = _Hostapd()
    blocklist = HostapdClientBlocklist(tmp_path / "blocks.json", hostapd, clock=lambda: now[0])
    blocklist.block(MAC)
    blocklist.sync()  # first full refresh
    hostapd.calls.clear()

    now[0] = 30.0
    blocklist.sync()
    assert hostapd.del_clients() == []  # bans still there, nothing to do

    hostapd.wifi_reload()
    hostapd.bans["phy1-ap1"] = set()  # a new SSID came up too
    now[0] = 60.0
    blocklist.sync()
    assert all(MAC in bans for bans in hostapd.bans.values())


def test_sync_refreshes_all_bans_before_they_time_out(tmp_path):
    now = [0.0]
    hostapd = _Hostapd()
    blocklist = HostapdClientBlocklist(
        tmp_path / "blocks.json", hostapd, clock=lambda: now[0], refresh_seconds=600
    )
    blocklist.block(MAC)
    blocklist.sync()
    hostapd.calls.clear()

    now[0] = 600.0
    blocklist.sync()

    assert len(hostapd.del_clients()) == len(IFACES)


def test_sync_never_raises(tmp_path):
    class Broken:
        def run(self, args, *, input_text=None):
            raise OSError("ubus missing")

    (tmp_path / "blocks.json").write_text(json.dumps({"version": 1, "blocked": [MAC]}))
    HostapdClientBlocklist(tmp_path / "blocks.json", Broken()).sync()


def test_unblock_lifts_ban_only_where_it_is_set(tmp_path):
    hostapd = _Hostapd()
    adapter, blocklist = _adapter(hostapd, tmp_path)
    adapter.reconcile(_op(0), _caps())
    hostapd.bans["phy1-ap0"].discard(MAC)  # e.g. that SSID was reloaded
    hostapd.calls.clear()

    result = adapter.reconcile(_op(1), _caps())

    assert result.applied is True
    assert result.changed is True
    assert not any(MAC in bans for bans in hostapd.bans.values())
    lifted = {c[2] for c in hostapd.del_clients()}
    assert lifted == {"hostapd.phy0-ap0", "hostapd.phy0-ap1"}
    assert json.loads(hostapd.del_clients()[0][4])["ban_time"] == 0
    assert blocklist.blocked == frozenset()


def test_unblock_leaves_other_bans_alone(tmp_path):
    hostapd = _Hostapd()
    hostapd.bans["phy0-ap0"].add(OTHER)  # set by another tool
    adapter, _ = _adapter(hostapd, tmp_path)

    result = adapter.reconcile(_op(1), _caps())

    assert result.applied is True
    assert result.changed is False
    assert hostapd.del_clients() == []
    assert OTHER in hostapd.bans["phy0-ap0"]


def test_block_works_with_no_hostapd_running_and_applies_later(tmp_path):
    hostapd = _Hostapd(ifaces=())
    adapter, blocklist = _adapter(hostapd, tmp_path)

    result = adapter.reconcile(_op(0), _caps())

    assert result.applied is True
    assert result.changed is True
    hostapd.bans["phy0-ap0"] = set()
    blocklist.sync()
    assert MAC in hostapd.bans["phy0-ap0"]


def test_failing_interface_is_a_warning_and_sync_repairs_it(tmp_path):
    hostapd = _Hostapd(failing={"phy0-ap1"})
    adapter, blocklist = _adapter(hostapd, tmp_path)

    result = adapter.reconcile(_op(0), _caps())

    assert result.applied is True
    hostapd.failing.clear()
    blocklist.sync()
    assert MAC in hostapd.bans["phy0-ap1"]


def test_block_fails_when_list_cannot_be_saved(tmp_path):
    hostapd = _Hostapd()
    (tmp_path / "dir").mkdir()
    blocklist = HostapdClientBlocklist(tmp_path / "dir", hostapd)  # a directory
    adapter = OpenWrtClientControlAdapter(hostapd, block_interface="", blocklist=blocklist)

    result = adapter.reconcile(_op(0), _caps())

    assert result.applied is False
    assert "could not save client block list" in result.error
    assert hostapd.del_clients() == []


def test_block_refuses_broadcast_and_multicast(tmp_path):
    hostapd = _Hostapd()
    adapter, _ = _adapter(hostapd, tmp_path)

    for mac in ("ff:ff:ff:ff:ff:ff", "01:00:5e:00:00:01"):
        result = adapter.reconcile(_op(0, mac), _caps())
        assert result.applied is False
        assert "broadcast or multicast" in result.error
    assert hostapd.del_clients() == []
    assert is_unicast_mac(MAC)


def test_block_needs_ubus_but_not_nft_or_interface(tmp_path):
    adapter, _ = _adapter(_Hostapd(), tmp_path)

    assert adapter.validate_update(_op(0), _caps(has_nft=False)) == ()
    assert "client block/unblock requires ubus" in adapter.validate_update(
        _op(0), _caps(has_ubus=False)
    )


def test_block_interface_still_adds_nftables_rule(tmp_path):
    hostapd = _Hostapd()
    adapter, _ = _adapter(hostapd, tmp_path, block_interface="br-lan")

    result = adapter.reconcile(_op(0), _caps())

    assert result.applied is True
    assert all(MAC in bans for bans in hostapd.bans.values())
    assert ("nft", "add", "element", "bridge", "openomada_clients", "blocked_macs", "{", MAC, "}") in hostapd.calls


def test_unreadable_state_file_starts_empty(tmp_path):
    (tmp_path / "blocks.json").write_text("not json")
    assert HostapdClientBlocklist(tmp_path / "blocks.json", _Hostapd()).blocked == frozenset()


def test_reconnect_does_not_lift_a_block(tmp_path):
    hostapd = _Hostapd()
    adapter, _ = _adapter(hostapd, tmp_path, hostapd_iface="phy0-ap0")
    adapter.reconcile(_op(0), _caps())

    adapter.reconcile(_op(2), _caps())

    assert MAC in hostapd.bans["phy0-ap0"]


def test_unreadable_state_file_is_kept_aside(tmp_path):
    (tmp_path / "blocks.json").write_text("not json")
    HostapdClientBlocklist(tmp_path / "blocks.json", _Hostapd())
    assert (tmp_path / "blocks.json.bad").read_text() == "not json"


def test_state_file_broadcast_mac_is_ignored(tmp_path):
    (tmp_path / "blocks.json").write_text(
        json.dumps({"version": 1, "blocked": ["ff:ff:ff:ff:ff:ff", MAC]})
    )
    assert HostapdClientBlocklist(tmp_path / "blocks.json", _Hostapd()).blocked == {MAC}


def test_unblock_lifts_ban_when_list_bans_fails(tmp_path):
    class NoListBans(_Hostapd):
        def run(self, args, *, input_text=None):
            if tuple(args[3:4]) == ("list_bans",):
                self.calls.append(tuple(args))
                return CommandResult(4, "", "Command failed: Unknown error")
            return super().run(args, input_text=input_text)

    hostapd = NoListBans()
    blocklist = HostapdClientBlocklist(tmp_path / "blocks.json", hostapd)
    blocklist.block(MAC)

    blocklist.unblock(MAC)

    assert not any(MAC in bans for bans in hostapd.bans.values())


def test_block_reports_no_change_when_every_ban_fails_for_known_mac(tmp_path):
    hostapd = _Hostapd()
    blocklist = HostapdClientBlocklist(tmp_path / "blocks.json", hostapd)
    blocklist.block(MAC)
    hostapd.failing = set(IFACES)

    assert blocklist.block(MAC) == (False, "")


def test_adapter_reads_no_block_file_until_used(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    OpenWrtClientControlAdapter(_Hostapd(), block_interface="")
    assert list(tmp_path.iterdir()) == []


def _object_add(path):
    # The line format `ubus listen` prints (ubus cli.c print_event).
    return '{ "ubus.object.add": {"id":1234,"path":"%s"} }\n' % path


def test_new_hostapd_interface_gets_bans_at_once(tmp_path):
    hostapd = _Hostapd()
    blocklist = HostapdClientBlocklist(tmp_path / "blocks.json", hostapd)
    blocklist.block(MAC)
    blocklist.block(OTHER)
    hostapd.wifi_reload()
    hostapd.calls.clear()

    blocklist.on_ubus_event(_object_add("hostapd.phy1-ap0"))

    assert hostapd.bans["phy1-ap0"] == {MAC, OTHER}
    assert hostapd.bans["phy0-ap0"] == set()  # the others come with their own events
    assert ("ubus", "list", "hostapd.*") not in hostapd.calls


def test_other_new_objects_are_ignored(tmp_path):
    hostapd = _Hostapd()
    blocklist = HostapdClientBlocklist(tmp_path / "blocks.json", hostapd)
    blocklist.block(MAC)
    hostapd.calls.clear()

    for line in (
        _object_add("network.interface.lan"),
        _object_add("wpa_supplicant.phy0-sta0"),
        _object_add("hostapd"),
        _object_add('hostapd.bad name'),
        "not json at all\n",
    ):
        blocklist.on_ubus_event(line)

    assert hostapd.del_clients() == []


def test_new_interface_with_empty_list_does_nothing(tmp_path):
    hostapd = _Hostapd()
    blocklist = HostapdClientBlocklist(tmp_path / "blocks.json", hostapd)

    blocklist.on_ubus_event(_object_add("hostapd.phy0-ap0"))

    assert hostapd.calls == []


def test_watch_restarts_listener_and_never_raises(tmp_path):
    hostapd = _Hostapd()
    blocklist = HostapdClientBlocklist(tmp_path / "blocks.json", hostapd)
    blocklist.block(MAC)
    hostapd.wifi_reload()
    runs = []
    sleeps = []

    def lines():
        runs.append(1)
        if len(runs) == 1:
            raise OSError("ubus not found")
        return iter([_object_add("hostapd.phy0-ap1")])

    blocklist.watch(lines, retry_seconds=10, sleep=sleeps.append, rounds=2)

    assert len(runs) == 2
    assert sleeps == [10, 10]
    assert hostapd.bans["phy0-ap1"] == {MAC}


def test_object_path_regex_accepts_spaced_json(tmp_path):
    hostapd = _Hostapd()
    blocklist = HostapdClientBlocklist(tmp_path / "blocks.json", hostapd)
    blocklist.block(MAC)
    hostapd.wifi_reload()

    blocklist.on_ubus_event('{ "ubus.object.add": { "id": 5, "path": "hostapd.phy0-ap1" } }')

    assert hostapd.bans["phy0-ap1"] == {MAC}


def test_watch_restarts_at_once_after_a_normal_time_limit_end(tmp_path):
    now = [0.0]
    blocklist = HostapdClientBlocklist(tmp_path / "blocks.json", _Hostapd(), clock=lambda: now[0])
    sleeps = []

    def lines():
        now[0] += 300  # ran for the whole time limit
        return iter(())

    blocklist.watch(lines, retry_seconds=10, sleep=sleeps.append, rounds=3)

    assert sleeps == []


def test_watch_waits_when_listener_exits_at_once(tmp_path):
    blocklist = HostapdClientBlocklist(tmp_path / "blocks.json", _Hostapd(), clock=lambda: 0.0)
    sleeps = []

    blocklist.watch(lambda: iter(()), retry_seconds=10, sleep=sleeps.append, rounds=2)

    assert sleeps == [10, 10]


def test_ubus_listen_lines_runs_ubus_with_a_time_limit(tmp_path, monkeypatch):
    from open_omada_device_agent.adapters.outbound.openwrt import client_block

    fake = tmp_path / "ubus"
    fake.write_text('#!/bin/sh\necho "$@"\necho \'{ "ubus.object.add": {"id":1,"path":"hostapd.phy0-ap0"} }\'\n')
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")

    lines = list(client_block._ubus_object_add_lines())

    assert lines[0].split() == ["-t", str(client_block.LISTEN_SECONDS), "listen", "ubus.object.add"]
    assert '"path":"hostapd.phy0-ap0"' in lines[1]


def test_ubus_calls_have_a_short_timeout(tmp_path):
    seen = []

    class Recorder(_Hostapd):
        def run(self, args, *, input_text=None):
            seen.append(tuple(args))
            return super().run(args, input_text=input_text)

    blocklist = HostapdClientBlocklist(tmp_path / "blocks.json", Recorder())
    blocklist.block(MAC)
    blocklist.unblock(MAC)

    calls = [args for args in seen if "call" in args]
    assert calls and all(args[:4] == ("ubus", "-t", "5", "call") for args in calls)


def test_ubus_listen_is_killed_when_the_reader_stops_early(tmp_path, monkeypatch):
    import subprocess

    from open_omada_device_agent.adapters.outbound.openwrt import client_block

    fake = tmp_path / "ubus"
    fake.write_text("#!/bin/sh\necho first\nexec sleep 60\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    started = []
    real_popen = subprocess.Popen

    def recording_popen(*args, **kwargs):
        process = real_popen(*args, **kwargs)
        started.append(process)
        return process

    monkeypatch.setattr(client_block.subprocess, "Popen", recording_popen)

    lines = client_block._ubus_object_add_lines()
    assert next(lines) == "first\n"
    lines.close()

    assert started[0].poll() is not None  # killed and reaped


# Lock to AP: the controller sends LOCK_TO_AP_BLOCK (6) to every AP the client
# is not locked to, and LOCK_TO_AP_UNBLOCK (7) when the lock ends.


def test_lock_to_ap_bans_the_client_on_every_interface(tmp_path):
    hostapd = _Hostapd()
    adapter, blocklist = _adapter(hostapd, tmp_path)

    result = adapter.reconcile(_op(6), _caps())

    assert result.applied and result.changed
    assert all(MAC in bans for bans in hostapd.bans.values())
    assert blocklist.locked == {MAC}
    assert blocklist.blocked == frozenset()


def test_lock_release_lifts_the_ban(tmp_path):
    hostapd = _Hostapd()
    adapter, blocklist = _adapter(hostapd, tmp_path)
    adapter.reconcile(_op(6), _caps())

    result = adapter.reconcile(_op(7), _caps())

    assert result.applied and result.changed
    assert not any(hostapd.bans.values())
    assert blocklist.locked == frozenset()


def test_lock_release_keeps_a_blocked_client_banned(tmp_path):
    hostapd = _Hostapd()
    adapter, blocklist = _adapter(hostapd, tmp_path)
    adapter.reconcile(_op(0), _caps())
    adapter.reconcile(_op(6), _caps())

    adapter.reconcile(_op(7), _caps())

    assert all(MAC in bans for bans in hostapd.bans.values())
    assert blocklist.blocked == {MAC}


def test_unblock_keeps_a_locked_client_banned(tmp_path):
    hostapd = _Hostapd()
    adapter, blocklist = _adapter(hostapd, tmp_path)
    adapter.reconcile(_op(6), _caps())
    adapter.reconcile(_op(0), _caps())

    adapter.reconcile(_op(1), _caps())

    assert all(MAC in bans for bans in hostapd.bans.values())
    assert blocklist.locked == {MAC}


def test_lock_release_of_an_unknown_client_is_not_a_change(tmp_path):
    hostapd = _Hostapd()
    adapter, _ = _adapter(hostapd, tmp_path)

    result = adapter.reconcile(_op(7), _caps())

    assert result.applied and not result.changed


def test_lock_is_saved_and_loaded_after_restart(tmp_path):
    hostapd = _Hostapd()
    adapter, _ = _adapter(hostapd, tmp_path)
    adapter.reconcile(_op(6), _caps())

    saved = json.loads((tmp_path / "blocks.json").read_text())
    assert saved == {"version": 2, "blocked": [], "locked": [MAC]}
    restarted = HostapdClientBlocklist(tmp_path / "blocks.json", _Hostapd())
    assert restarted.locked == {MAC}


def test_sync_puts_locked_clients_back_after_wifi_reload(tmp_path):
    hostapd = _Hostapd()
    adapter, blocklist = _adapter(hostapd, tmp_path)
    adapter.reconcile(_op(6), _caps())
    hostapd.wifi_reload()

    blocklist.sync()

    assert all(MAC in bans for bans in hostapd.bans.values())


def test_new_interface_gets_locked_clients_too(tmp_path):
    hostapd = _Hostapd()
    adapter, blocklist = _adapter(hostapd, tmp_path)
    adapter.reconcile(_op(6), _caps())
    hostapd.bans["phy1-ap1"] = set()

    blocklist.on_ubus_event('{ "ubus.object.add": {"id":1,"path":"hostapd.phy1-ap1"} }')

    assert MAC in hostapd.bans["phy1-ap1"]


def test_lock_does_not_touch_the_nftables_block_rule(tmp_path):
    hostapd = _Hostapd()
    adapter, _ = _adapter(hostapd, tmp_path, block_interface="br-guest")

    result = adapter.reconcile(_op(6), _caps())

    assert result.applied
    assert not any(args[0] == "nft" for args in hostapd.calls)


def test_lock_allow_lifts_a_lock_ban_here(tmp_path):
    # LOCK_ALLOW (10) goes to the AP the client is locked to.
    hostapd = _Hostapd()
    adapter, blocklist = _adapter(hostapd, tmp_path)
    adapter.reconcile(_op(6), _caps())

    assert adapter.validate_update(_op(10), _caps()) == ()
    result = adapter.reconcile(_op(10), _caps())

    assert result.applied and result.changed
    assert blocklist.locked == frozenset()
    assert not any(hostapd.bans.values())


# A full sync (configVersion) lists every current lock for this AP as
# operation 6 and never sends 7. With no lock it has no clientOperation key.


def _full_sync(*ops):
    body = {"configVersion": 42}
    if ops:
        body["clientOperation"] = [
            {"clientMac": mac.upper().replace(":", "-"), "operation": code} for code, mac in ops
        ]
    return parse_config_body(body)


def test_full_sync_without_client_operation_drops_every_lock(tmp_path):
    hostapd = _Hostapd()
    adapter, blocklist = _adapter(hostapd, tmp_path)
    adapter.reconcile(_op(6), _caps())
    adapter.reconcile(_op(0, mac=OTHER), _caps())

    update = _full_sync()
    assert update.client_operations_complete
    result = adapter.reconcile(update, _caps())

    assert result.applied and result.changed
    assert blocklist.locked == frozenset()
    assert blocklist.blocked == {OTHER}
    assert all(bans == {OTHER} for bans in hostapd.bans.values())


def test_full_sync_keeps_listed_locks_and_drops_the_rest(tmp_path):
    hostapd = _Hostapd()
    adapter, blocklist = _adapter(hostapd, tmp_path)
    adapter.reconcile(_op(6), _caps())
    adapter.reconcile(_op(6, mac=OTHER), _caps())

    result = adapter.reconcile(_full_sync((6, MAC)), _caps())

    assert result.applied and result.changed
    assert blocklist.locked == {MAC}
    assert all(bans == {MAC} for bans in hostapd.bans.values())


def test_full_sync_keeps_a_blocked_client_banned_when_its_lock_ends(tmp_path):
    hostapd = _Hostapd()
    adapter, blocklist = _adapter(hostapd, tmp_path)
    adapter.reconcile(_op(0), _caps())
    adapter.reconcile(_op(6), _caps())

    adapter.reconcile(_full_sync((0, MAC)), _caps())

    assert blocklist.locked == frozenset()
    assert blocklist.blocked == {MAC}
    assert all(MAC in bans for bans in hostapd.bans.values())


def test_full_sync_with_lock_allow_for_this_ap_drops_the_lock(tmp_path):
    hostapd = _Hostapd()
    adapter, blocklist = _adapter(hostapd, tmp_path)
    adapter.reconcile(_op(6), _caps())

    result = adapter.reconcile(_full_sync((10, MAC)), _caps())

    assert result.applied
    assert blocklist.locked == frozenset()


def test_incremental_set_drops_no_lock(tmp_path):
    hostapd = _Hostapd()
    adapter, blocklist = _adapter(hostapd, tmp_path)
    adapter.reconcile(_op(6), _caps())

    update = parse_config_body(
        {
            "configVersionInc": 1,
            "clientOperation": [{"clientMac": OTHER.upper().replace(":", "-"), "operation": 6}],
        }
    )
    assert not update.client_operations_complete
    adapter.reconcile(update, _caps())

    assert blocklist.locked == {MAC, OTHER}


def test_full_sync_without_client_actions_or_ubus_drops_nothing(tmp_path):
    hostapd = _Hostapd()
    adapter, blocklist = _adapter(hostapd, tmp_path)
    adapter.reconcile(_op(6), _caps())

    for caps in (_caps(supports_client_operations=False), _caps(has_ubus=False)):
        result = adapter.reconcile(_full_sync(), caps)
        assert result.applied and not result.changed
    assert blocklist.locked == {MAC}


def test_full_sync_with_nothing_locked_is_not_a_change(tmp_path):
    hostapd = _Hostapd()
    adapter, _ = _adapter(hostapd, tmp_path)

    result = adapter.reconcile(_full_sync(), _caps())

    assert result.applied and not result.changed
    assert hostapd.del_clients() == []


def test_lock_of_a_broadcast_mac_is_refused(tmp_path):
    adapter, _ = _adapter(_Hostapd(), tmp_path)

    errors = adapter.validate_update(_op(6, mac="ff:ff:ff:ff:ff:ff"), _caps())

    assert any("broadcast" in error for error in errors)


def test_lock_works_without_nft_even_with_a_block_interface_set(tmp_path):
    hostapd = _Hostapd()
    adapter, _ = _adapter(hostapd, tmp_path, block_interface="br-guest")

    result = adapter.reconcile(_op(6), _caps(has_nft=False))

    assert result.applied
    assert all(MAC in bans for bans in hostapd.bans.values())
