import json
import time
from pathlib import Path

import pytest

from open_omada_device_agent.adapters.outbound.openwrt import ip_settings
from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import (
    parse_config_body,
)
from open_omada_device_agent.adapters.outbound.openwrt.capabilities import (
    detect_platform_capabilities,
)
from open_omada_device_agent.adapters.outbound.openwrt.ip_settings import (
    OpenWrtIpSettings,
    _durable_copy,
    _watchdog_running,
    build_ip_batch,
    current_lan_setting,
    interface_is_live,
    lan_setting_report,
    parse_interface_show,
    static_cidr,
    validate_lan_setting,
)
from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.application.contracts import PlatformCapabilities
from open_omada_device_agent.contexts.networking.domain import LanIpSetting

STATIC_SHOW = """\
network.lan=interface
network.lan.device='br-lan'
network.lan.proto='static'
network.lan.ipaddr='192.0.2.2/24'
network.lan.gateway='192.0.2.1'
network.lan.dns='192.0.2.1'
"""

DHCP_SHOW = """\
network.lan=interface
network.lan.device='br-lan'
network.lan.proto='dhcp'
"""


def _static(**fields):
    body = {
        "connType": 0,
        "ipAddr": "192.0.2.20",
        "netMask": "255.255.255.0",
        "gateway": "192.0.2.1",
        "preferredDNS": "192.0.2.1",
        "alternateDNS": "",
    }
    body.update(fields)
    return parse_config_body({"lanSetting": body})


def _caps(**overrides):
    values = {"platform": "openwrt", "supports_ip_settings": True}
    values.update(overrides)
    return PlatformCapabilities(**values)


def test_mapper_reads_static_and_dhcp_modes():
    static = _static().lan_ip
    assert static == LanIpSetting(
        mode="static",
        ip_address="192.0.2.20",
        netmask="255.255.255.0",
        gateway="192.0.2.1",
        dns=("192.0.2.1",),
    )
    dhcp = parse_config_body(
        {"lanSetting": {"connType": 1, "useFallBack": True, "fallBackIp": "192.0.2.254"}}
    ).lan_ip
    assert dhcp.mode == "dhcp" and dhcp.fallback_enabled and dhcp.fallback_ip == "192.0.2.254"


def test_unknown_conn_type_leaves_the_address_alone():
    update = parse_config_body({"lanSetting": {"connType": 7}})
    assert update.lan_ip is None and update.unhandled_keys == ()


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"ipAddr": ""}, "need an IP address"),
        ({"netMask": "255.0.255.0"}, "invalid"),
        ({"ipAddr": "192.0.2.0"}, "network or broadcast"),
        ({"gateway": "198.51.100.1"}, "not another address"),
        ({"gateway": "192.0.2.20"}, "not another address"),
        ({"preferredDNS": "dns.example"}, "invalid DNS"),
    ],
)
def test_bad_static_settings_are_rejected(fields, message):
    assert message in validate_lan_setting(_static(**fields).lan_ip)


def test_static_batch_uses_cidr_and_replaces_dns():
    options = parse_interface_show(STATIC_SHOW, "lan")
    lines = build_ip_batch(_static(alternateDNS="192.0.2.53").lan_ip, options, "lan")

    assert lines == [
        "set network.lan.proto='static'",
        "set network.lan.ipaddr='192.0.2.20/24'",
        "set network.lan.gateway='192.0.2.1'",
        "delete network.lan.dns",
        "add_list network.lan.dns='192.0.2.1'",
        "add_list network.lan.dns='192.0.2.53'",
    ]


def test_matching_static_config_needs_no_change():
    options = parse_interface_show(STATIC_SHOW, "lan")
    assert build_ip_batch(_static(ipAddr="192.0.2.2").lan_ip, options, "lan") == []


def test_dhcp_batch_drops_static_options():
    options = parse_interface_show(STATIC_SHOW, "lan")
    lines = build_ip_batch(LanIpSetting(mode="dhcp"), options, "lan")

    assert lines == [
        "set network.lan.proto='dhcp'",
        "delete network.lan.ipaddr",
        "delete network.lan.gateway",
        "delete network.lan.dns",
    ]
    assert build_ip_batch(LanIpSetting(mode="dhcp"), parse_interface_show(DHCP_SHOW, "lan"), "lan") == []


def test_report_matches_the_running_address():
    static = current_lan_setting(parse_interface_show(STATIC_SHOW, "lan"))
    assert lan_setting_report(static) == {
        "connType": 0,
        "ipAddr": "192.0.2.2",
        "netMask": "255.255.255.0",
        "gateway": "192.0.2.1",
        "preferredDNS": "192.0.2.1",
    }
    dhcp = current_lan_setting(parse_interface_show(DHCP_SHOW, "lan"))
    assert lan_setting_report(dhcp) == {"connType": 1, "useFallBack": False}
    legacy = current_lan_setting({"proto": "static", "ipaddr": "192.0.2.2", "netmask": "255.255.0.0"})
    assert legacy.netmask == "255.255.0.0"


class _Runner:
    def __init__(self, show=STATIC_SHOW, batch_rc=0):
        self.show = show
        self.batch_rc = batch_rc
        self.calls = []
        self.batch = None

    def run(self, args, *, input_text=None):
        self.calls.append(list(args))
        if args[:3] == ["uci", "-q", "show"]:
            return CommandResult(0, self.show)
        if args[:2] == ["uci", "-q"] and args[-1] == "batch":
            self.batch = Path(args[3]).read_text()
            return CommandResult(self.batch_rc)
        if args[:2] == ["ubus", "call"]:  # netifd runs what UCI has
            live = current_lan_setting(parse_interface_show(self.show, "lan"))
            status = {"proto": live.mode, "device": "br-lan"}
            if live.mode == "static":
                address, mask = static_cidr(live).split("/")
                status["ipv4-address"] = [{"address": address, "mask": int(mask)}]
            return CommandResult(0, json.dumps(status))
        return CommandResult(0)


class _Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class _Watchdogs:
    """Runs each watchdog script for real once its time on the fake clock is up."""

    def __init__(self, clock, timeout=60):
        self.clock, self.timeout = clock, timeout
        self.running = {}
        self.extra = 0  # how much longer the restore and reload take
        self.reload = "true"

    def start(self, script, at=None):
        token = script.split("confirmed.")[1].split("'")[0]
        self.running[token] = [script, (self.clock() if at is None else at) + self.timeout, None]
        self.rolling = {**getattr(self, "rolling", {}), token: Path(script.split("[ ! -f '")[1].split("'")[0])}

    def alive(self, token):
        for name, entry in list(self.running.items()):
            script, acts, done = entry
            if done is None and (self.clock() >= acts or self.rolling[name].exists()):
                _run_script(script, self.reload)
                entry[2] = min(acts, self.clock()) + self.extra
            if entry[2] is not None and self.clock() >= entry[2]:
                del self.running[name]
        return token in self.running


def _adapter(tmp_path: Path, runner, *, reachable, scheduled):
    network = tmp_path / "network"
    network.write_text("config interface 'lan'\n")
    clock = _Clock()
    spawned = []
    resets = []
    watchdogs = _Watchdogs(clock)
    adapter = OpenWrtIpSettings(
        runner=runner,
        controller_endpoint=lambda: ("192.0.2.10", 29814),
        connect=lambda host, port: reachable,
        schedule=scheduled.append,
        spawn=lambda script: (spawned.append(script), watchdogs.start(script)),
        sleep=clock.sleep,
        clock=clock,
        network_config=network,
        state_dir=tmp_path / "state",
        runtime_dir=tmp_path / "run",
        boot_id=lambda: "boot-1",
        watchdog_alive=watchdogs.alive,
        confirm_timeout=60,
        on_address_changed=lambda: resets.append(clock.now),
    )
    adapter.resets = resets
    adapter.watchdogs = watchdogs
    return adapter, spawned


def test_change_is_answered_first_then_applied_and_confirmed(tmp_path):
    runner = _Runner()
    scheduled = []
    adapter, spawned = _adapter(tmp_path, runner, reachable=True, scheduled=scheduled)

    result = adapter.reconcile(_static(), _caps())

    assert result.applied and result.changed
    assert runner.batch is None  # nothing touched until after SET_RESPONSE
    (apply,) = scheduled
    apply()

    assert runner.batch.rstrip().endswith("commit network")
    assert ["/etc/init.d/network", "reload"] in runner.calls
    (script,) = spawned
    assert "-lt 60 ]" in script and "/etc/init.d/network reload" in script
    confirmed = list((tmp_path / "state").glob("confirmed.*"))
    rollbacks = list((tmp_path / "state").glob("network.*"))
    assert len(confirmed) == 1 and len(rollbacks) == 1
    assert rollbacks[0].read_text() == "config interface 'lan'\n"
    assert confirmed[0].name.split(".")[1] in script
    assert adapter.resets == [0.0]  # session reconnects from the new address


def test_unreachable_controller_leaves_rollback_to_the_watchdog(tmp_path):
    scheduled = []
    adapter, spawned = _adapter(tmp_path, _Runner(), reachable=False, scheduled=scheduled)

    adapter.reconcile(_static(), _caps())
    scheduled[0]()

    assert spawned and not list((tmp_path / "state").glob("confirmed.*"))
    # Once right after the change, once after the watchdog put the old address back.
    assert len(adapter.resets) == 2 and adapter.resets[1] >= 60


def _run_script(script, reload="true"):
    """Run a watchdog script for real, with ``reload`` in place of the reload commands."""
    import re
    import subprocess

    script = re.sub(r"^n=0; while \[ \$n -lt \d+ \]", "n=0; while [ $n -lt 0 ]", script).replace("sleep 5", "sleep 0").replace("sleep 1;", "sleep 0.02;")
    script = script.replace("/etc/init.d/network reload", reload).replace("wifi reload", "true")
    subprocess.run(["/bin/sh", "-c", script], check=False, capture_output=True)


def test_failed_batch_reverts_without_reload(tmp_path):
    runner = _Runner(batch_rc=1)
    scheduled = []
    adapter, spawned = _adapter(tmp_path, runner, reachable=True, scheduled=scheduled)

    adapter.reconcile(_static(), _caps())
    scheduled[0]()

    assert ["/etc/init.d/network", "reload"] not in runner.calls
    assert not adapter._busy.locked()  # nothing to wait for
    # The watchdog already runs, but finds no note and leaves the config alone.
    network = tmp_path / "network"
    network.write_text("config interface 'lan'  # later\n")
    _run_script(spawned[0])
    assert network.read_text().endswith("# later\n")
    assert not (tmp_path / "run" / "rolled-back").exists()


class _SavedThenFailedRunner(_Runner):
    """The batch writes the network file, then a commit in it fails (uci exits 0)."""

    def __init__(self, network: Path):
        super().__init__()
        self.network = network

    def run(self, args, *, input_text=None):
        if args[-1] == "batch":
            self.calls.append(list(args))
            self.batch = Path(args[3]).read_text()
            self.network.write_text("config interface 'lan'\n\toption proto 'static'\n")
            return CommandResult(0, "", "uci: I/O error")
        if args[:2] == ["uci", "changes"]:
            self.calls.append(list(args))
            return CommandResult(0, "network.lan.proto='static'\n")
        return super().run(args, input_text=input_text)


def test_a_failed_batch_puts_back_a_config_it_already_saved(tmp_path):
    scheduled = []
    runner = _SavedThenFailedRunner(tmp_path / "network")
    adapter, spawned = _adapter(tmp_path, runner, reachable=True, scheduled=scheduled)

    adapter.reconcile(_static(), _caps())
    scheduled[0]()

    assert (tmp_path / "network").read_text() == "config interface 'lan'\n"
    assert ["/etc/init.d/network", "reload"] not in runner.calls
    # The watchdog already runs, but finds no note and leaves the config alone.
    network = tmp_path / "network"
    network.write_text("config interface 'lan'  # later\n")
    _run_script(spawned[0])
    assert network.read_text().endswith("# later\n")
    assert not (tmp_path / "run" / "rolled-back").exists()
    assert not list((tmp_path / "state").glob("pending.*"))


def test_off_unchanged_and_invalid_cases(tmp_path):
    scheduled = []
    runner = _Runner()
    adapter, _ = _adapter(tmp_path, runner, reachable=True, scheduled=scheduled)

    off = adapter.reconcile(_static(), _caps(supports_ip_settings=False))
    same = adapter.reconcile(_static(ipAddr="192.0.2.2"), _caps())
    bad = adapter.reconcile(_static(gateway="198.51.100.1"), _caps())

    assert off.applied and not off.changed
    assert same.applied and not same.changed
    assert not bad.applied and "gateway" in bad.error
    assert scheduled == []


def test_capability_is_on_by_default_with_uci():
    which = lambda name: f"/usr/bin/{name}" if name in {"uci", "ubus"} else None  # noqa: E731
    no_uci = lambda name: None  # noqa: E731
    assert detect_platform_capabilities(env={}, command_exists=which).supports_ip_settings
    assert not detect_platform_capabilities(
        env={"OMADA_CAP_IP_SETTINGS": "false"}, command_exists=which
    ).supports_ip_settings
    assert not detect_platform_capabilities(env={}, command_exists=no_uci).supports_ip_settings


def test_dns_only_change_keeps_the_session(tmp_path):
    scheduled = []
    adapter, _ = _adapter(tmp_path, _Runner(), reachable=True, scheduled=scheduled)

    adapter.reconcile(_static(ipAddr="192.0.2.2", preferredDNS="192.0.2.53"), _caps())
    scheduled[0]()

    assert adapter.resets == []


def test_rolled_back_change_is_not_retried(tmp_path):
    scheduled = []
    adapter, spawned = _adapter(tmp_path, _Runner(), reachable=False, scheduled=scheduled)

    adapter.reconcile(_static(), _caps())
    scheduled[0]()
    (script,) = spawned

    again = adapter.reconcile(_static(), _caps())
    other = adapter.reconcile(_static(ipAddr="192.0.2.30"), _caps())

    assert again.applied and not again.changed
    assert other.changed and len(scheduled) == 2
    assert "rolled-back" in script and "> '" in script


def test_second_change_waits_for_the_pending_one(tmp_path):
    scheduled = []
    adapter, spawned = _adapter(tmp_path, _Runner(), reachable=False, scheduled=scheduled)

    first = adapter.reconcile(_static(), _caps())
    # Same SET again (retransmit or resync) before the first one ran.
    second = adapter.reconcile(_static(), _caps())

    assert first.changed and not second.changed
    assert len(scheduled) == 1  # only one watchdog, so its rollback cannot be undone
    scheduled[0]()  # apply, controller unreachable, watchdog takes over
    assert len(spawned) == 1

    later = adapter.reconcile(_static(ipAddr="192.0.2.30"), _caps())
    assert later.changed and len(scheduled) == 2


def test_failed_schedule_does_not_block_later_changes(tmp_path):
    def broken(job):
        raise RuntimeError("no threads")

    runner = _Runner()
    network = tmp_path / "network"
    network.write_text("config interface 'lan'\n")
    adapter = OpenWrtIpSettings(
        runner=runner,
        schedule=broken,
        network_config=network,
        state_dir=tmp_path / "state",
        runtime_dir=tmp_path / "run",
        boot_id=lambda: "boot-1",
    )
    with pytest.raises(RuntimeError):
        adapter.reconcile(_static(), _caps())
    scheduled = []
    adapter._schedule = scheduled.append
    assert adapter.reconcile(_static(), _caps()).changed and len(scheduled) == 1


def _run_watchdog(tmp_path, network_config, reload="true"):
    from open_omada_device_agent.adapters.outbound.openwrt.ip_settings import _watchdog_script

    rollback = tmp_path / "network.backup"
    rollback.write_text("config interface 'lan'  # old\n")
    rejected = tmp_path / "rolled-back"
    script = _watchdog_script(
        rollback=rollback,
        confirm=tmp_path / "confirmed",
        network_config=network_config,
        timeout=0,
        rejected=rejected,
        fingerprint="abc123",
        note=tmp_path / "pending",
        rolling=tmp_path / "rolling",
    )
    (tmp_path / "pending").write_text("fingerprint=abc123\n")
    _run_script(script, reload)
    return rollback, rejected


def test_watchdog_records_a_rollback_that_worked(tmp_path):
    network = tmp_path / "network"
    network.write_text("config interface 'lan'  # new\n")

    rollback, rejected = _run_watchdog(tmp_path, network)

    assert network.read_text().endswith("# old\n")
    assert rejected.read_text().strip() == "abc123"
    assert not rollback.exists() and not (tmp_path / "pending").exists()


def test_watchdog_keeps_the_copy_when_the_restore_fails(tmp_path):
    rollback, rejected = _run_watchdog(tmp_path, tmp_path / "missing-dir" / "network")

    assert not rejected.exists()  # the agent may retry; nothing was rolled back
    assert rollback.exists()  # kept for a manual restore
    assert (tmp_path / "rolling").exists()  # the decision to undo stays


def test_change_leaves_a_pending_note_on_flash(tmp_path):
    scheduled = []
    adapter, spawned = _adapter(tmp_path, _Runner(), reachable=False, scheduled=scheduled)

    adapter._confirm = lambda *args, **kwargs: True  # look at it before the timer is up
    adapter.reconcile(_static(), _caps())
    scheduled[0]()

    (note,) = (tmp_path / "state").glob("pending.*")
    fields = dict(line.split("=", 1) for line in note.read_text().splitlines())
    assert fields["boot"] == "boot-1" and fields["moved"] == "1" and fields["wireless"] == "0"
    (script,) = spawned
    assert fields["fingerprint"] in script
    assert str(note) in script  # the watchdog removes it with the copy


def test_failed_batch_leaves_no_pending_note(tmp_path):
    scheduled = []
    adapter, spawned = _adapter(tmp_path, _Runner(batch_rc=1), reachable=True, scheduled=scheduled)

    adapter.reconcile(_static(), _caps())
    scheduled[0]()

    assert not list((tmp_path / "state").glob("pending.*"))
    _run_script(spawned[0])
    assert list((tmp_path / "state").iterdir()) == []


def _left_by_reboot(tmp_path, *, reachable, boot="boot-1", confirmed=False, copy=True):
    """An unconfirmed change from an earlier boot, as the next agent start finds it."""
    scheduled = []
    adapter, spawned = _adapter(tmp_path, _Runner(), reachable=reachable, scheduled=scheduled)
    state = tmp_path / "state"
    state.mkdir()
    (state / "pending.abc").write_text("fingerprint=f00d\nboot=boot-0\nwireless=0\nmoved=1\n")
    if copy:
        (state / "network.abc").write_text("config interface 'lan'  # old\n")
    if confirmed:
        (state / "confirmed.abc").touch()
    adapter._boot_id = lambda: boot
    return adapter, spawned, scheduled


def test_reboot_before_confirm_guards_the_change_again(tmp_path):
    adapter, spawned, scheduled = _left_by_reboot(tmp_path, reachable=False, boot="boot-2")
    runner = adapter._runner

    assert adapter.recover_after_reboot() == 1
    scheduled[0]()

    (script,) = spawned
    assert "network.abc" in script and "pending.abc" in script and "echo f00d" in script
    assert list((tmp_path / "state").iterdir()) == []
    assert (tmp_path / "network").read_text().endswith("# old\n")
    assert ["/etc/init.d/network", "reload"] not in runner.calls  # booted with it already
    # Unreachable: reconnect once the watchdog has put the old address back.
    assert len(adapter.resets) == 1 and adapter.resets[0] >= 60


def test_reboot_then_reachable_controller_keeps_the_change(tmp_path):
    adapter, spawned, scheduled = _left_by_reboot(tmp_path, reachable=True, boot="boot-2")

    adapter.recover_after_reboot()
    scheduled[0]()

    assert spawned and (tmp_path / "state" / "confirmed.abc").exists()
    assert adapter.resets == []


def test_recovery_removes_a_confirmed_change(tmp_path):
    adapter, spawned, scheduled = _left_by_reboot(tmp_path, reachable=False, boot="boot-0", confirmed=True)
    assert adapter.recover_after_reboot() == 0
    assert list((tmp_path / "state").iterdir()) == []
    assert spawned == [] and scheduled == []


def _running_watchdog(tmp_path, *, reachable, started="started=0.0\ntimeout=60\n"):
    """The agent restarted; the watchdog of its change still runs."""
    adapter, spawned, scheduled = _left_by_reboot(tmp_path, reachable=reachable, boot="boot-0")
    note = tmp_path / "state" / "pending.abc"
    note.write_text(note.read_text() + started)
    script = ip_settings._watchdog_script(
        rollback=tmp_path / "state" / "network.abc", confirm=tmp_path / "state" / "confirmed.abc",
        network_config=tmp_path / "network", timeout=60, rejected=tmp_path / "run" / "rolled-back",
        fingerprint="f00d", note=note, rolling=tmp_path / "state" / "rolling.abc",
    )
    (tmp_path / "run").mkdir(mode=0o700)
    adapter.watchdogs.start(script, at=0.0)
    return adapter, spawned, scheduled


def test_a_running_watchdog_blocks_another_change_until_it_is_done(tmp_path):
    adapter, spawned, scheduled = _running_watchdog(tmp_path, reachable=False)
    assert adapter.recover_after_reboot() == 1
    assert not adapter.reconcile(_static(ipAddr="192.0.2.30"), _caps()).applied

    scheduled[0]()
    assert spawned == []  # the one that runs is enough
    assert adapter._clock() >= 60  # free only after the old config is back
    assert adapter.reconcile(_static(ipAddr="192.0.2.30"), _caps()).changed


def test_a_good_change_is_kept_after_an_agent_restart(tmp_path):
    adapter, spawned, scheduled = _running_watchdog(tmp_path, reachable=True)
    adapter.recover_after_reboot()
    scheduled[0]()
    assert (tmp_path / "state" / "confirmed.abc").exists()


def test_a_shorter_timer_of_the_running_watchdog_is_respected(tmp_path):
    adapter, spawned, scheduled = _running_watchdog(tmp_path, reachable=True, started="started=0.0\ntimeout=30\n")
    adapter._clock.now = 26.0  # its watchdog acts at 30
    adapter.watchdogs.running["abc"][1] = 30
    adapter.recover_after_reboot()
    scheduled[0]()
    assert not (tmp_path / "state" / "confirmed.abc").exists()


def test_an_answer_after_the_deadline_does_not_keep_the_change(tmp_path):
    scheduled = []
    adapter, _ = _adapter(tmp_path, _Runner(), reachable=True, scheduled=scheduled)

    def slow(host, port):
        adapter._clock.now += 58
        return True

    adapter._connect = slow
    adapter.reconcile(_static(), _caps())
    scheduled[0]()
    assert not list((tmp_path / "state").glob("confirmed.*"))


@pytest.mark.parametrize("started", ["started=0.0\ntimeout=60\n", ""])
def test_the_lock_is_held_until_a_slow_watchdog_ended(tmp_path, started):
    adapter, _, scheduled = _running_watchdog(tmp_path, reachable=False, started=started)
    adapter.watchdogs.extra = 400  # a slow restore or reload
    asked = []

    def sleep(seconds):
        adapter._clock.now += seconds
        if adapter.watchdogs.running:
            asked.append(adapter.reconcile(_static(ipAddr="192.0.2.30"), _caps()).applied)

    adapter._sleep = sleep
    adapter.recover_after_reboot()
    scheduled[0]()
    assert adapter._clock() >= 460 and asked and not any(asked)
    assert adapter.reconcile(_static(ipAddr="192.0.2.30"), _caps()).changed


def test_a_change_the_watchdog_took_is_not_reported_as_kept(tmp_path, caplog):
    scheduled = []
    adapter, spawned = _adapter(tmp_path, _Runner(), reachable=True, scheduled=scheduled)

    def watchdog_acts_first(host, port):  # the agent was paused after its time check
        for entry in adapter.watchdogs.running.values():
            entry[1] = adapter._clock()
        adapter.watchdogs.alive("")
        return True

    adapter._connect = watchdog_acts_first
    with caplog.at_level("INFO"):
        adapter.reconcile(_static(), _caps())
        scheduled[0]()
    assert "change kept" not in caplog.text
    assert list((tmp_path / "state").iterdir()) == []
    assert (tmp_path / "run" / "rolled-back").exists()


def test_a_kept_change_is_not_undone_by_its_watchdog(tmp_path):
    scheduled = []
    adapter, _ = _adapter(tmp_path, _Runner(), reachable=True, scheduled=scheduled)
    adapter.reconcile(_static(), _caps())
    scheduled[0]()
    (tmp_path / "network").write_text("config interface 'lan'  # new\n")
    adapter._clock.now = 100
    adapter.watchdogs.alive("")
    assert (tmp_path / "network").read_text().endswith("# new\n")
    assert list((tmp_path / "state").iterdir()) == []


def test_nothing_is_reloaded_when_the_old_timer_is_already_up(tmp_path):
    adapter, _, scheduled = _running_watchdog(tmp_path, reachable=True)
    adapter._clock.now = 58.0
    adapter.recover_after_reboot()
    scheduled[0]()
    assert ["/etc/init.d/network", "reload"] not in adapter._runner.calls


def test_a_watchdog_that_was_stopped_is_started_again(tmp_path):
    scheduled = []
    adapter, spawned = _adapter(tmp_path, _Runner(), reachable=False, scheduled=scheduled)
    adapter.reconcile(_static(), _caps())

    def sleep(seconds):
        adapter._clock.now += seconds
        if len(spawned) == 1:
            adapter.watchdogs.running.clear()
            for note in (tmp_path / "state").glob("pending.*"):  # in the middle of its work
                note.rename(note.with_name(note.name.replace("pending", "rolling")))

    adapter._sleep = sleep
    scheduled[0]()
    assert len(spawned) == 2
    assert list((tmp_path / "state").iterdir()) == []


def test_a_rollback_whose_reload_failed_is_reloaded_until_it_works(tmp_path):
    class Runner(_Runner):
        def run(self, args, *, input_text=None):
            if args == ["/etc/init.d/network", "reload"] and adapter._clock() < 200:
                self.calls.append(list(args))
                return CommandResult(1, "", "no ubus")
            return super().run(args, input_text=input_text)

    scheduled = []
    adapter, spawned = _adapter(tmp_path, Runner(), reachable=True, scheduled=scheduled)
    adapter.watchdogs.reload = "false"
    adapter.reconcile(_static(), _caps())
    scheduled[0]()
    assert len(spawned) == 1 and adapter._clock() < 200
    assert list((tmp_path / "state").iterdir()) == []
    assert (tmp_path / "run" / "rolled-back").exists()  # still refused
    # The old config is back on flash, so a better setting is taken meanwhile.
    assert not adapter._busy.locked()

    resets = len(adapter.resets)
    restarted, _ = _adapter(tmp_path, Runner(), reachable=True, scheduled=(later := []))
    restarted.recover_after_reboot()
    assert len(later) == 1  # the agent restarted: the reload is still due

    scheduled[1]()
    assert adapter._clock() >= 200 and len(adapter.resets) == resets + 1
    assert not (tmp_path / "run" / "reload.json").exists()


def test_a_new_change_does_the_reload_that_was_due(tmp_path):
    scheduled = []
    adapter, _ = _adapter(tmp_path, _Runner(), reachable=True, scheduled=scheduled)
    adapter._owe_reload({"network": True, "wifi": False, "moved": False})
    assert adapter.reconcile(_static(), _caps()).changed
    scheduled[1]()
    reloads = adapter._runner.calls.count(["/etc/init.d/network", "reload"])
    scheduled[0]()
    assert adapter._runner.calls.count(["/etc/init.d/network", "reload"]) == reloads == 1


def test_recovery_goes_on_with_a_rollback_that_was_cut_off(tmp_path):
    adapter, spawned, scheduled = _left_by_reboot(tmp_path, reachable=False, boot="boot-2")
    (tmp_path / "state" / "pending.abc").rename(tmp_path / "state" / "rolling.abc")
    assert adapter.recover_after_reboot() == 1
    scheduled[0]()
    assert (tmp_path / "network").read_text().endswith("# old\n")
    assert list((tmp_path / "state").iterdir()) == []


def test_a_note_without_a_start_time_is_only_waited_for(tmp_path):
    adapter, spawned, scheduled = _running_watchdog(tmp_path, reachable=True, started="")
    adapter.recover_after_reboot()
    scheduled[0]()
    assert not (tmp_path / "state" / "confirmed.abc").exists()
    assert adapter._clock() >= 60


def test_startup_makes_old_copies_private(tmp_path):
    adapter, _, _ = _left_by_reboot(tmp_path, reachable=False)
    copy = tmp_path / "state" / "network.abc"
    copy.chmod(0o644)
    (tmp_path / "state").chmod(0o755)
    adapter.recover_after_reboot()
    assert copy.stat().st_mode & 0o777 == 0o600
    assert (tmp_path / "state").stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize("status", [CommandResult(0, ""), CommandResult(4, "", "Not found"), CommandResult(0, "{}")])
def test_an_unknown_network_status_is_not_confirmed(tmp_path, status):
    class Runner(_Runner):
        def run(self, args, *, input_text=None):
            return status if args[:2] == ["ubus", "call"] else super().run(args, input_text=input_text)

    scheduled = []
    adapter, _ = _adapter(tmp_path, Runner(), reachable=True, scheduled=scheduled)
    adapter.reconcile(_static(), _caps())
    scheduled[0]()
    assert not list((tmp_path / "state").glob("confirmed.*"))


def test_a_failed_restore_keeps_the_copy_for_the_watchdog(tmp_path, monkeypatch):
    network = tmp_path / "network"

    class Runner(_Runner):
        def run(self, args, *, input_text=None):
            if args[-1] == "batch":
                network.write_text("partly written\n")
                monkeypatch.setattr(ip_settings, "_durable_copy", full)
            return super().run(args, input_text=input_text)

    def full(source, target):
        raise OSError("No space left on device")

    scheduled = []
    adapter, spawned = _adapter(tmp_path, Runner(batch_rc=1), reachable=True, scheduled=scheduled)
    adapter.reconcile(_static(), _caps())
    scheduled[0]()
    assert len(spawned) == 1 and adapter._clock() < 60
    assert network.read_text() == "config interface 'lan'\n"


def test_watchdog_puts_back_a_missing_config(tmp_path):
    network = tmp_path / "network"
    _run_watchdog(tmp_path, network)
    assert network.read_text().endswith("# old\n")
    assert network.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("boot", ["boot-0", ""])
def test_recovery_in_the_same_boot_guards_a_change_without_a_watchdog(tmp_path, boot):
    adapter, spawned, scheduled = _left_by_reboot(tmp_path, reachable=True, boot=boot)

    assert adapter.recover_after_reboot() == 1
    scheduled[0]()

    assert len(spawned) == 1
    # The agent may have stopped before the reload, so it runs now.
    assert ["/etc/init.d/network", "reload"] in adapter._runner.calls
    assert (tmp_path / "state" / "confirmed.abc").exists()


def test_watchdog_starts_before_the_change_is_committed(tmp_path):
    order = []

    class Runner(_Runner):
        def run(self, args, *, input_text=None):
            if args[-1] == "batch":
                order.append("commit")
                raise SystemExit  # the agent dies here
            return super().run(args, input_text=input_text)

    scheduled = []
    adapter, spawned = _adapter(tmp_path, Runner(), reachable=True, scheduled=scheduled)
    adapter._spawn = lambda script: (order.append("watchdog"), spawned.append(script))
    adapter.reconcile(_static(), _caps())
    with pytest.raises(SystemExit):
        scheduled[0]()
    assert order == ["watchdog", "commit"]

    network = tmp_path / "network"
    network.write_text("config interface 'lan'  # new\n")
    _run_script(spawned[0])
    assert network.read_text() == "config interface 'lan'\n"


def test_watchdog_that_does_not_start_leaves_the_config_alone(tmp_path):
    def broken(script):
        raise OSError("no memory")

    runner, scheduled = _Runner(), []
    adapter, _ = _adapter(tmp_path, runner, reachable=True, scheduled=scheduled)
    adapter._spawn = broken
    adapter.reconcile(_static(), _caps())
    with pytest.raises(OSError):
        scheduled[0]()
    assert runner.batch is None
    assert list((tmp_path / "state").iterdir()) == []


def test_watchdog_keeps_the_copy_when_the_reload_fails(tmp_path):
    network = tmp_path / "network"
    network.write_text("config interface 'lan'  # new\n")
    rollback, rejected = _run_watchdog(tmp_path, network, reload="false")
    assert network.read_text().endswith("# old\n")
    assert rejected.exists()
    assert rollback.exists() and (tmp_path / "rolling").exists()


def test_failed_reload_is_run_again_before_the_change_is_confirmed(tmp_path):
    class Runner(_Runner):
        failures = 2

        def run(self, args, *, input_text=None):
            if args == ["/etc/init.d/network", "reload"] and self.failures:
                self.failures -= 1
                self.calls.append(list(args))
                return CommandResult(1, "", "no ubus")
            return super().run(args, input_text=input_text)

    runner, scheduled = Runner(), []
    adapter, _ = _adapter(tmp_path, runner, reachable=True, scheduled=scheduled)
    adapter.reconcile(_static(), _caps())
    scheduled[0]()
    assert runner.calls.count(["/etc/init.d/network", "reload"]) == 3
    assert list((tmp_path / "state").glob("confirmed.*"))

    runner.failures = 1000
    adapter.reconcile(_static(ipAddr="192.0.2.30"), _caps())
    for old in (tmp_path / "state").iterdir():
        old.unlink()
    scheduled[1]()
    assert list((tmp_path / "state").iterdir()) == []


def test_change_that_is_not_live_is_not_confirmed(tmp_path):
    class Runner(_Runner):
        def run(self, args, *, input_text=None):
            if args[:2] == ["ubus", "call"]:
                return CommandResult(0, '{"proto": "static", "ipv4-address": [{"address": "192.0.2.99", "mask": 24}]}')
            return super().run(args, input_text=input_text)

    scheduled = []
    adapter, _ = _adapter(tmp_path, Runner(), reachable=True, scheduled=scheduled)
    adapter.reconcile(_static(), _caps())
    scheduled[0]()
    assert not list((tmp_path / "state").glob("confirmed.*"))


def test_interface_is_live():
    static = {"proto": "static", "device": "br-lan", "ipaddr": "192.0.2.2", "netmask": "255.255.255.0"}
    address = {"ipv4-address": [{"address": "192.0.2.2", "mask": 24}]}
    assert interface_is_live(static, {"proto": "static", "device": "br-lan", **address})
    assert not interface_is_live(static, {"proto": "dhcp", "device": "br-lan", **address})
    assert not interface_is_live(static, {"proto": "static", "device": "br-ovlan30", **address})
    assert not interface_is_live(static, {"proto": "static", "device": "br-lan"})
    wrong_mask = {"ipv4-address": [{"address": "192.0.2.2", "mask": 16}]}
    assert not interface_is_live(static, {"proto": "static", "device": "br-lan", **wrong_mask})
    assert not interface_is_live(static, {})
    # On the fallback address DHCP has no lease, but the controller can answer.
    assert interface_is_live({"proto": "dhcp", "device": "br-lan"}, {"up": False, "proto": "dhcp"})


def test_another_change_while_one_is_pending_fails_the_set(tmp_path):
    scheduled = []
    adapter, _ = _adapter(tmp_path, _Runner(), reachable=True, scheduled=scheduled)
    adapter.reconcile(_static(), _caps())
    other = adapter.reconcile(_static(ipAddr="192.0.2.30"), _caps())
    assert not other.applied and "still being checked" in other.error
    assert len(scheduled) == 1


def test_copies_are_for_root_only_and_the_live_file_keeps_its_mode(tmp_path):
    source = tmp_path / "wireless"
    source.write_text("new\n")
    source.chmod(0o644)
    copy = tmp_path / "copy"
    _durable_copy(source, copy)
    assert copy.stat().st_mode & 0o777 == 0o600
    source.write_text("later\n")
    _durable_copy(copy, source)
    assert source.read_text() == "new\n"
    assert source.stat().st_mode & 0o777 == 0o644

    scheduled = []
    adapter, _ = _adapter(tmp_path, _Runner(), reachable=False, scheduled=scheduled)
    adapter.reconcile(_static(), _caps())
    scheduled[0]()
    assert (tmp_path / "state").stat().st_mode & 0o777 == 0o700


def test_watchdog_running_reads_the_process_list(tmp_path):
    (tmp_path / "12").mkdir()
    (tmp_path / "12" / "cmdline").write_bytes(b"/bin/sh\0-c\0sleep 60; if [ -f '/x/confirmed.abc' ]; then\0")
    assert _watchdog_running("abc", tmp_path)
    assert not _watchdog_running("def", tmp_path)


def test_recovery_without_the_copy_keeps_the_config(tmp_path):
    adapter, spawned, scheduled = _left_by_reboot(
        tmp_path, reachable=False, boot="boot-2", copy=False
    )

    assert adapter.recover_after_reboot() == 0
    assert list((tmp_path / "state").iterdir()) == []
    assert spawned == [] and scheduled == []


def test_recovery_blocks_a_new_change_until_it_ends(tmp_path):
    adapter, _, scheduled = _left_by_reboot(tmp_path, reachable=False, boot="boot-2")

    adapter.recover_after_reboot()
    assert not adapter.reconcile(_static(ipAddr="192.0.2.30"), _caps()).changed
    scheduled[0]()
    assert adapter.reconcile(_static(ipAddr="192.0.2.30"), _caps()).changed


def _vlan_left_by_reboot(tmp_path, *, wireless_copy=True):
    """A Management VLAN change (network and wireless) left unconfirmed by a reboot."""
    adapter, spawned, scheduled = _left_by_reboot(tmp_path, reachable=False, boot="boot-2")
    state = tmp_path / "state"
    (state / "pending.abc").write_text("fingerprint=f00d\nboot=boot-0\nwireless=1\nmoved=1\n")
    if wireless_copy:
        (state / "wireless.abc").write_text("config wifi-iface 'old'\n")
    wireless = tmp_path / "wireless"
    wireless.write_text("config wifi-iface 'new'\n")
    adapter._wireless_config = wireless
    adapter._confirm_timeout = 0
    return adapter, spawned, scheduled


def test_reboot_puts_back_the_management_vlan_wireless_copy(tmp_path):
    adapter, spawned, scheduled = _vlan_left_by_reboot(tmp_path)
    network = tmp_path / "network"
    network.write_text("config interface 'lan'  # new\n")

    assert adapter.recover_after_reboot() == 1
    scheduled[0]()
    (script,) = spawned
    assert "wireless.abc" in script and "wifi reload" in script

    # Run the watchdog for real: both files go back and every note is removed.
    _run_script(script)
    state = tmp_path / "state"
    assert network.read_text().endswith("# old\n")
    assert (tmp_path / "wireless").read_text() == "config wifi-iface 'old'\n"
    assert list(state.iterdir()) == []
    assert (tmp_path / "run" / "rolled-back").read_text().strip() == "f00d"


def test_reboot_without_the_wireless_copy_keeps_the_config(tmp_path):
    adapter, spawned, scheduled = _vlan_left_by_reboot(tmp_path, wireless_copy=False)

    assert adapter.recover_after_reboot() == 0
    assert list((tmp_path / "state").iterdir()) == []
    assert spawned == [] and scheduled == []
    assert (tmp_path / "wireless").read_text() == "config wifi-iface 'new'\n"


def _dhcp(**fields):
    body = {
        "connType": 1,
        "useFallBack": True,
        "fallBackIp": "192.0.2.254",
        "fallBackMask": "255.255.255.0",
        "fallbackGateway": "192.0.2.1",
    }
    body.update(fields)
    return parse_config_body({"lanSetting": body}).lan_ip


DHCP_FALLBACK_SHOW = DHCP_SHOW + (
    "network.lan.openomada_fallback='192.0.2.254/24'\n"
    "network.lan.openomada_fallback_gateway='192.0.2.1'\n"
)


def test_dhcp_fallback_is_stored_with_the_interface():
    lines = build_ip_batch(_dhcp(), parse_interface_show(STATIC_SHOW, "lan"), "lan")
    assert lines[-2:] == [
        "set network.lan.openomada_fallback='192.0.2.254/24'",
        "set network.lan.openomada_fallback_gateway='192.0.2.1'",
    ]
    stored = parse_interface_show(DHCP_FALLBACK_SHOW, "lan")
    assert build_ip_batch(_dhcp(), stored, "lan") == []
    assert build_ip_batch(_dhcp(useFallBack=False), stored, "lan") == [
        "set network.lan.proto='dhcp'",
        "delete network.lan.openomada_fallback",
        "delete network.lan.openomada_fallback_gateway",
    ]
    static = build_ip_batch(_static().lan_ip, stored, "lan")
    assert "delete network.lan.openomada_fallback" in static


def test_dhcp_fallback_is_reported_and_validated():
    current = current_lan_setting(parse_interface_show(DHCP_FALLBACK_SHOW, "lan"))
    assert lan_setting_report(current) == {
        "connType": 1,
        "useFallBack": True,
        "fallBackIp": "192.0.2.254",
        "fallBackMask": "255.255.255.0",
        "fallbackGateway": "192.0.2.1",
    }
    assert validate_lan_setting(_dhcp()) is None
    assert "fallback gateway" in validate_lan_setting(_dhcp(fallbackGateway="198.51.100.1"))
    assert "fallback" in validate_lan_setting(_dhcp(fallBackIp=""))
    assert validate_lan_setting(_dhcp(useFallBack=False, fallBackIp="")) is None


def test_lan_component_is_listed_only_with_ip_settings():
    # An EAP225 lists lan 1.0 and gets lanSetting from the IP Settings page.
    from open_omada_device_agent.capabilities import ap_components_v2

    assert "lan" not in ap_components_v2(PlatformCapabilities("openwrt"))
    on = PlatformCapabilities("openwrt", supports_ip_settings=True)
    assert ap_components_v2(on)["lan"] == "1.0"


def _wireless_left_by_reboot(tmp_path, *, reachable, note, network="new", wireless="new", extra=""):
    """A change of network and wireless that an earlier run did not finish."""
    adapter, spawned, scheduled = _left_by_reboot(tmp_path, reachable=reachable, boot="boot-2")
    state = tmp_path / "state"
    (state / "pending.abc").unlink()
    (state / f"{note}.abc").write_text("fingerprint=f00d\nboot=boot-0\nwireless=1\nmoved=1\n" + extra)
    (state / "wireless.abc").write_text("old wireless\n")
    (tmp_path / "wireless").write_text(f"{wireless} wireless\n")
    (tmp_path / "network").write_text(f"{network} network\n")
    adapter._wireless_config = tmp_path / "wireless"
    return adapter, spawned, scheduled


@pytest.mark.parametrize(("note", "network", "wireless", "extra"), [
    ("rolling", "new", "old", ""),  # the undo put back one of two files
    ("pending", "new", "old", "steps=1\n"),  # power went between the two commits
])
def test_a_half_written_config_is_undone_also_when_the_controller_answers(tmp_path, note, network, wireless, extra):
    adapter, spawned, scheduled = _wireless_left_by_reboot(
        tmp_path, reachable=True, note=note, network=network, wireless=wireless, extra=extra
    )
    assert adapter.recover_after_reboot() == 1
    scheduled[0]()
    assert (tmp_path / "network").read_text() == "config interface 'lan'  # old\n"
    assert (tmp_path / "wireless").read_text() == "old wireless\n"
    assert list((tmp_path / "state").iterdir()) == []
    (script,) = spawned
    assert script.startswith("n=0; while [ $n -lt 0 ]")  # nothing to wait for


def test_a_complete_change_is_still_kept_after_a_reboot(tmp_path):
    adapter, _, scheduled = _wireless_left_by_reboot(tmp_path, reachable=True, note="pending", extra="steps=1\n")
    (tmp_path / "state" / "committed.abc").touch()
    adapter.recover_after_reboot()
    scheduled[0]()
    assert (tmp_path / "network").read_text() == "new network\n"
    assert (tmp_path / "state" / "confirmed.abc").exists()


def test_an_undo_that_fails_is_tried_again_and_never_kept(tmp_path):
    adapter, spawned, scheduled = _wireless_left_by_reboot(tmp_path, reachable=True, note="rolling", wireless="old")
    real, adapter._wireless_config = adapter._wireless_config, tmp_path / "missing" / "wireless"

    def sleep(seconds):
        adapter._clock.now += seconds
        if len(spawned) == 3:
            adapter._wireless_config = real

    adapter._sleep = sleep
    adapter.recover_after_reboot()
    scheduled[0]()
    assert len(spawned) == 4 and adapter._clock() >= 60  # with a pause between them
    assert (tmp_path / "network").read_text() == "config interface 'lan'  # old\n"
    assert list((tmp_path / "state").iterdir()) == []


def test_a_uci_that_is_late_writes_nothing(tmp_path):
    """uci starts only after the watchdog put the old config back."""
    network = tmp_path / "network"

    class Runner(_Runner):
        def run(self, args, *, input_text=None):
            if args[-1] == "batch":
                adapter._clock.now = 100.0
                adapter.watchdogs.alive("")
                if not Path(args[3]).exists():
                    return CommandResult(1, "", "uci: I/O error")
                network.write_text("late\n")
            return super().run(args, input_text=input_text)

    scheduled = []
    adapter, spawned = _adapter(tmp_path, Runner(), reachable=True, scheduled=scheduled)
    adapter.reconcile(_static(), _caps())
    scheduled[0]()
    assert network.read_text() == "config interface 'lan'\n"
    assert list((tmp_path / "state").iterdir()) == []
    assert len(spawned) == 1


def test_the_watchdog_stops_a_uci_that_still_runs(tmp_path):
    """The process list is made up: macOS has no /proc."""
    import subprocess

    writer = subprocess.Popen(["/bin/sh", "-c", "sleep 30; :", "uci", "-f", "/x/commit.abc"])
    proc = tmp_path / "proc" / str(writer.pid)
    proc.mkdir(parents=True)
    (proc / "cmdline").write_bytes(b"uci\0-q\0-f\0/x/commit.abc\0batch\0")
    script = ip_settings._watchdog_script(
        rollback=tmp_path / "network.abc", confirm=tmp_path / "confirmed.abc", network_config=tmp_path / "network",
        timeout=0, rejected=tmp_path / "rolled-back", fingerprint="f00d", note=tmp_path / "pending.abc",
        rolling=tmp_path / "rolling.abc",
    )
    assert "commit.abc" not in script  # or the watchdog would find itself
    (tmp_path / "network.abc").write_text("old\n")
    (tmp_path / "pending.abc").touch()
    (tmp_path / "network").write_text("new\n")
    script = script.replace("/proc/", f"{tmp_path}/proc/").replace("n=$((n+1)); sleep 1; done;", f"rm -rf '{proc}'; done;")
    _run_script(script)
    assert writer.wait(5) == -9
    assert (tmp_path / "network").read_text() == "old\n"


def test_the_watchdog_does_not_wait_for_a_reload_that_hangs(tmp_path, monkeypatch):
    monkeypatch.setattr(ip_settings, "RELOAD_TIMEOUT", 3)
    network = tmp_path / "network"
    network.write_text("new\n")
    started = time.monotonic()
    rollback, rejected = _run_watchdog(tmp_path, network, reload="sleep 30")
    assert time.monotonic() - started < 20
    assert network.read_text().endswith("# old\n") and rejected.exists()
    assert rollback.exists() and (tmp_path / "rolling").exists()  # the agent goes on


def test_a_rejected_change_in_a_directory_of_another_user_is_not_believed(tmp_path):
    scheduled = []
    adapter, _ = _adapter(tmp_path, _Runner(), reachable=True, scheduled=scheduled)
    assert adapter.reconcile(_static(), _caps()).changed
    (tmp_path / "victim").mkdir()
    (tmp_path / "victim" / "rolled-back").write_text(adapter._pending)
    (tmp_path / "run").symlink_to(tmp_path / "victim")
    adapter._busy.release()
    assert adapter.reconcile(_static(), _caps()).changed


def test_files_without_a_note_are_removed_at_startup(tmp_path):
    adapter, _, scheduled = _left_by_reboot(tmp_path, reachable=True)
    (tmp_path / "state" / "pending.abc").unlink()
    (tmp_path / "state" / "commit.def").touch()
    assert adapter.recover_after_reboot() == 0 and scheduled == []
    assert list((tmp_path / "state").iterdir()) == []


def test_only_the_watchdog_puts_files_back_after_a_failed_batch(tmp_path):
    """Two of them at once could undo a later change."""
    network = tmp_path / "network"
    scheduled = []
    adapter, spawned = _adapter(tmp_path, _SavedThenFailedRunner(network), reachable=True, scheduled=scheduled)
    seen = []
    alive = adapter._watchdog_alive

    def watch(token):
        seen.append((adapter._busy.locked(), network.read_text(), alive(token)))
        return seen[-1][2]

    adapter._watchdog_alive = watch
    adapter.reconcile(_static(), _caps())
    scheduled[0]()
    assert all(locked for locked, _, _ in seen)  # no other change until the watchdog is done
    assert "static" in seen[0][1]  # the agent itself put nothing back
    assert adapter._clock() < 60  # at once, not when the timer is up: a Wi-Fi SET meanwhile would be lost
    assert network.read_text() == "config interface 'lan'\n" and len(spawned) == 1
    # The setting was never tried, so it is not refused the next time.
    assert adapter.reconcile(_static(), _caps()).changed


def test_a_network_change_keeps_a_wifi_reload_that_is_due(tmp_path):
    class Runner(_Runner):
        wifi = 1

        def run(self, args, *, input_text=None):
            result = super().run(args, input_text=input_text)
            return CommandResult(self.wifi) if args == ["wifi", "reload"] else result

    scheduled = []
    adapter, _ = _adapter(tmp_path, Runner(), reachable=True, scheduled=scheduled)
    adapter._owe_reload({"network": True, "wifi": True, "moved": False})
    assert adapter.reconcile(_static(), _caps()).changed
    scheduled[1]()
    assert adapter._reload_due == {"network": False, "wifi": True, "moved": False}
    assert (tmp_path / "run" / "reload.json").exists()

    adapter._owe_reload({"network": True, "wifi": False, "moved": False})  # a later rollback
    assert len(scheduled) == 2  # one retry at a time
    adapter._runner.wifi = 0
    scheduled[0]()
    assert adapter._runner.calls.count(["wifi", "reload"]) == 1
    assert not adapter._reload_due and not (tmp_path / "run" / "reload.json").exists()


def test_the_watchdog_undoes_at_once_when_the_agent_asks(tmp_path):
    import subprocess
    import time

    from open_omada_device_agent.adapters.outbound.openwrt.ip_settings import _watchdog_script

    (tmp_path / "network.t1").write_text("old\n")
    (tmp_path / "rolling.t1").write_text("")
    live = tmp_path / "live"
    live.write_text("new\n")
    script = _watchdog_script(
        rollback=tmp_path / "network.t1", confirm=tmp_path / "confirmed.t1", network_config=live,
        timeout=60, rejected=tmp_path / "rejected", fingerprint="f", note=tmp_path / "pending.t1",
        rolling=tmp_path / "rolling.t1",
    ).replace("/etc/init.d/network reload", "true")
    begin = time.monotonic()
    subprocess.run(["/bin/sh", "-c", script], check=False, capture_output=True, timeout=30)
    assert time.monotonic() - begin < 20
    assert live.read_text() == "old\n"


def test_a_failed_batch_that_left_something_staged_is_not_kept(tmp_path):
    """The next commit would save it, and the watchdog would be gone."""

    class Runner(_Runner):
        def run(self, args, *, input_text=None):
            if args == ["uci", "changes", "network"]:
                self.calls.append(list(args))
                return CommandResult(0, "network.lan.proto='static'\n")  # the revert failed
            return super().run(args, input_text=input_text)

    scheduled = []
    adapter, _ = _adapter(tmp_path, Runner(batch_rc=1), reachable=True, scheduled=scheduled)
    adapter.reconcile(_static(), _caps())
    scheduled[0]()
    assert not list((tmp_path / "state").glob("confirmed.*"))


def test_a_reload_added_during_the_last_retry_is_run(tmp_path):
    class Runner(_Runner):
        def run(self, args, *, input_text=None):
            if args == ["/etc/init.d/network", "reload"] and not adapter._reload_due.get("wifi"):
                adapter._owe_reload({"network": False, "wifi": True, "moved": False})
            return super().run(args, input_text=input_text)

    scheduled = []
    adapter, _ = _adapter(tmp_path, Runner(), reachable=True, scheduled=scheduled)
    adapter._owe_reload({"network": True, "wifi": False, "moved": False})
    scheduled[-1]()
    assert ["wifi", "reload"] in adapter._runner.calls
    assert not adapter._reload_due


def test_a_note_with_no_reload_left_ends_the_retry(tmp_path):
    scheduled = []
    adapter, _ = _adapter(tmp_path, _Runner(), reachable=True, scheduled=scheduled)
    adapter._reload_due = {"network": False, "wifi": False, "moved": True}
    adapter._retry_reload()  # returns, no busy loop
