"""EAP URL filtering by DNS (SET ``urlFiltering``)."""
import json

import pytest

from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.adapters.outbound.openwrt.capabilities import detect_platform_capabilities
from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.adapters.outbound.openwrt import url_filter as url_filter_module
from open_omada_device_agent.adapters.outbound.openwrt.url_filter import (
    OpenWrtUrlFilter,
    build_url_filter_tables,
    dnsmasq_command,
)
from open_omada_device_agent.adapters.outbound.openwrt.url_filter_rules import (
    dnsmasq_options,
    domain_policies,
    interface_groups,
    url_host,
)
from open_omada_device_agent.application.contracts import PlatformCapabilities
from open_omada_device_agent.capabilities import ap_components_v2
from open_omada_device_agent.contexts.networking.url_filter import UrlFilterRule, UrlFilterState

SSID = 180126366
# The lab rule (Observed: 6.3.0.112, EAP225), with a made-up id.
LAB = {"id": 1001, "index": 1, "operation": 1, "policy": 0,
       "sources": [{"ssidId": SSID, "radioId": 0}, {"ssidId": SSID, "radioId": 1}],
       "urls": ["blocked.example.com", "*.example.net"]}
CAPS_ON = PlatformCapabilities(platform="openwrt", supports_url_filter=True)
CAPS_OFF = PlatformCapabilities(platform="openwrt")


@pytest.fixture(autouse=True)
def _upstream(tmp_path, monkeypatch):
    resolv = tmp_path / "resolv.conf.auto"
    resolv.write_text("# Interface lan\nnameserver 192.0.2.53\n")
    monkeypatch.setattr(url_filter_module, "RESOLV_FILE", str(resolv))
    return resolv


def _rule(rule_id, index, policy, urls, sources=((SSID, 0),)):
    return UrlFilterRule(rule_id, index, policy, tuple(sources), tuple(urls))


@pytest.mark.parametrize("url,host", [
    ("blocked.example.com", "blocked.example.com"),
    ("*.Example.NET", "*.example.net"),
    ("https://a.example.com:8443/path?q=1", "a.example.com"),
    ("example.com.", "example.com"),
    ("/just/a/path", None),
    ("bad host.example.com", None),
    ("", None),
])
def test_url_host(url, host):
    assert url_host(url) == host


def test_parse_and_state():
    change = parse_config_body({"urlFiltering": {"rules": [LAB]}, "configVersionInc": 1}).url_filter
    state = UrlFilterState().apply(change)
    assert state.rules[1001].sources == ((SSID, 0), (SSID, 1))
    assert UrlFilterState.from_dict(json.loads(json.dumps(state.to_dict()))) == state
    delete = parse_config_body({"urlFiltering": {"rules": [{"id": 1001, "operation": 2}]}, "configVersionInc": 2})
    assert state.apply(delete.url_filter).rules == {}
    # A full sync without the key clears the rules.
    full = parse_config_body({"configVersion": 9}).url_filter
    assert full is not None and state.apply(full).rules == {}
    assert parse_config_body({"configVersionInc": 3}).url_filter is None


def test_lower_index_wins_for_the_same_domain():
    rules = [_rule(1, 2, 0, ["example.com"]), _rule(2, 1, 1, ["example.com", "ok.example.com"])]
    assert domain_policies(rules, (SSID, 0)) == (("example.com", 1), ("ok.example.com", 1))
    assert domain_policies(rules, (SSID, 1)) == ()


def test_dnsmasq_options():
    assert dnsmasq_options((("a.example.com", 1), ("example.com", 0))) == (
        "--server=/a.example.com/#",
        "--address=/example.com/0.0.0.0",
        "--address=/example.com/::",
    )
    command = dnsmasq_command(5354, ("--address=/example.com/0.0.0.0",))
    assert "--port=5354" in command and "--conf-file=/dev/null" in command


def test_groups_share_an_instance_and_skip_permit_only():
    rules = [_rule(1, 1, 0, ["example.com"], [(SSID, 0), (SSID, 1)]), _rule(2, 2, 1, ["ok.example.org"], [(7, 0)])]
    groups = interface_groups(rules, {"phy0-ap0": (SSID, 0), "phy1-ap0": (SSID, 1), "phy0-ap1": (7, 0)})
    assert list(groups.values()) == [("phy0-ap0", "phy1-ap0")]


def test_tables():
    table = build_url_filter_tables({"phy0-ap0": (0x4F550000, 5354)}, "02:aa:bb:cc:dd:01")
    assert 'hook ingress device "phy0-ap0"' in table
    assert "ether daddr set 02:aa:bb:cc:dd:01 meta pkttype set host meta mark set 0x4f550000" in table
    assert 'iifname "br-lan" meta mark 0x4f550000 meta l4proto { tcp, udp } th dport 53 redirect to :5354' in table
    assert "meta l4proto { tcp, udp } th dport 853 drop" in table
    assert build_url_filter_tables({}, "02:aa:bb:cc:dd:01") is None


def test_component_only_with_the_capability():
    assert ap_components_v2(CAPS_ON)["urlFiltering"] == "1.0"
    assert "urlFiltering" not in ap_components_v2(CAPS_OFF)


def test_on_by_default_when_the_tools_are_there():
    tools = {"uci", "ubus", "nft", "dnsmasq"}

    def detect(env, missing=""):
        have = tools - {missing}
        return detect_platform_capabilities(
            env=env, command_exists=lambda name: name if name in have else None
        ).supports_url_filter

    assert detect({})
    assert not detect({"OMADA_CAP_URL_FILTER": "false"})
    assert not detect({}, missing="nft")
    assert not detect({}, missing="dnsmasq")


STATUS = json.dumps({"radio0": {"interfaces": [{"section": "openomada_2g_1", "ifname": "phy0-ap0"}]}})
UCI = "wireless.openomada_2g_1=wifi-iface\nwireless.openomada_2g_1.openomada_ssid_id='%d'\n" % SSID


class _Runner:
    def __init__(self):
        self.calls = []

    def run(self, args, input_text=None, **_):
        self.calls.append((tuple(args), input_text))
        if args[0] == "ubus":
            return CommandResult(0, STATUS)
        if args[0] == "uci":
            return CommandResult(0, UCI)
        return CommandResult(0)

    def scripts(self):
        return [text for args, text in self.calls if args[0] == "nft"]


class _Process:
    def __init__(self, command, alive=True):
        self.command = command
        self.alive = alive
        self.terminated = False

    def poll(self):
        return None if self.alive else 1

    def terminate(self):
        self.terminated = True
        self.alive = False

    def wait(self, timeout=None):
        return 0


def _sys_net(tmp_path):
    (tmp_path / "br-lan").mkdir()
    (tmp_path / "br-lan" / "address").write_text("02:aa:bb:cc:dd:01\n")
    port = tmp_path / "phy0-ap0"
    (port / "phy80211").mkdir(parents=True)
    (port / "ifindex").write_text("9\n")
    (port / "master").symlink_to(tmp_path / "br-lan")
    return tmp_path


def _update(rules, inc=1):
    return parse_config_body({"urlFiltering": {"rules": rules}, "configVersionInc": inc})


def test_reconcile_starts_dnsmasq_and_loads_tables(tmp_path):
    runner, spawned = _Runner(), []
    adapter = OpenWrtUrlFilter(tmp_path / "state.json", runner=runner, sys_net=_sys_net(tmp_path),
                               spawn=lambda cmd: spawned.append(_Process(cmd)) or spawned[-1], proc=tmp_path / "proc")
    result = adapter.reconcile(_update([LAB]), CAPS_ON)
    assert result.applied and result.changed
    assert "--address=/blocked.example.com/0.0.0.0" in spawned[0].command
    assert "redirect to :5354" in runner.scripts()[-1]
    assert json.loads((tmp_path / "state.json").read_text())["rules"][0]["id"] == 1001
    # Rule deleted: instance stopped, tables removed.
    result = adapter.reconcile(_update([{"id": 1001, "operation": 2}], 2), CAPS_ON)
    assert result.applied and spawned[0].terminated
    assert runner.scripts()[-1].endswith("delete table inet openomada_urlf\n")


def test_refused_without_the_capability(tmp_path):
    adapter = OpenWrtUrlFilter(None, runner=_Runner(), sys_net=_sys_net(tmp_path), spawn=_Process, proc=tmp_path / "proc")
    result = adapter.reconcile(_update([LAB]), CAPS_OFF)
    assert not result.applied and "not supported" in result.error


def test_a_dead_instance_leaves_dns_alone(tmp_path):
    runner = _Runner()
    adapter = OpenWrtUrlFilter(None, runner=runner, sys_net=_sys_net(tmp_path),
                               spawn=lambda cmd: _Process(cmd, alive=False), proc=tmp_path / "proc")
    result = adapter.reconcile(_update([LAB]), CAPS_ON)
    assert not result.applied and "did not start" in result.error
    assert all("redirect" not in script for script in runner.scripts())


def test_an_ssid_off_the_lan_bridge_is_not_filtered(tmp_path):
    sys_net = _sys_net(tmp_path)
    (sys_net / "phy0-ap0" / "master").unlink()
    runner = _Runner()
    adapter = OpenWrtUrlFilter(None, runner=runner, sys_net=sys_net, spawn=_Process, proc=tmp_path / "proc")
    assert adapter.reconcile(_update([LAB]), CAPS_ON).applied
    assert all("redirect" not in script for script in runner.scripts())


def test_stale_instances_are_found_by_command_line(tmp_path, monkeypatch):
    from open_omada_device_agent.adapters.outbound.openwrt import url_filter

    for pid, argv in (("100", dnsmasq_command(5354, ())), ("101", ("dnsmasq", "-C", "/var/etc/dnsmasq.conf"))):
        (tmp_path / pid).mkdir()
        (tmp_path / pid / "cmdline").write_bytes(b"\0".join(a.encode() for a in argv) + b"\0")
    killed = []
    def kill(pid, sig):
        killed.append(pid)
        (tmp_path / str(pid) / "cmdline").unlink()
        (tmp_path / str(pid)).rmdir()

    monkeypatch.setattr(url_filter.os, "kill", kill)
    assert url_filter.stale_instances(tmp_path) == {100: (5354, "")}
    assert url_filter.stop_stale_instances({100: (5354, "")}, tmp_path) == 1
    assert killed == [100]


@pytest.mark.parametrize("reused_by", ["another program", "a newer instance"])
def test_a_reused_pid_is_not_stopped(tmp_path, monkeypatch, reused_by):
    from open_omada_device_agent.adapters.outbound.openwrt import url_filter

    killed = _left_by_an_earlier_run(tmp_path, monkeypatch)
    entry = tmp_path / "proc" / "100"
    stat = "100 (dns masq) S 1 1 1 0 -1 0 0 0 0 0 0 0 0 0 20 0 1 0 {} 1 1"
    (entry / "stat").write_text(stat.format(500))
    stale = url_filter.stale_instances(tmp_path / "proc")
    assert stale == {100: (5354, "500")}
    (entry / "stat").write_text(stat.format(900))
    if reused_by == "another program":
        (entry / "cmdline").write_bytes(b"/usr/sbin/dropbear\0-F\0")
    assert url_filter.stop_stale_instances(stale, tmp_path / "proc") == 0
    assert killed == []


def _left_by_an_earlier_run(tmp_path, monkeypatch):
    from open_omada_device_agent.adapters.outbound.openwrt import url_filter

    entry = tmp_path / "proc" / "100"
    entry.mkdir(parents=True)
    (entry / "cmdline").write_bytes(b"\0".join(a.encode() for a in dnsmasq_command(5354, ())) + b"\0")
    killed = []

    def kill(pid, sig):
        killed.append(pid)
        (entry / "cmdline").unlink()
        entry.rmdir()

    monkeypatch.setattr(url_filter.os, "kill", kill)
    return killed


@pytest.mark.parametrize("rules", [[LAB], []])
def test_listeners_of_an_earlier_run_stay_until_the_new_table_is_in(tmp_path, monkeypatch, rules):
    killed = _left_by_an_earlier_run(tmp_path, monkeypatch)
    now, spawned, runner = [100.0], [], _FailingNft()
    adapter = OpenWrtUrlFilter(None, runner=runner, sys_net=_sys_net(tmp_path), clock=lambda: now[0],
                               spawn=lambda cmd: spawned.append(_Process(cmd)) or spawned[-1], proc=tmp_path / "proc")
    adapter.reconcile(_update(rules), CAPS_ON)
    assert killed == []  # clients are still redirected to it
    assert all("--port=5355" in process.command for process in spawned)  # its port is taken

    adapter._runner = _Runner()
    now[0] = 131.0
    adapter.sync()
    assert killed == [100]


def test_permit_inside_a_denied_domain():
    # dnsmasq picks the most specific domain, so ok.example.com resolves
    # while the rest of example.com is blocked.
    rules = [_rule(1, 1, 0, ["example.com"]), _rule(2, 2, 1, ["ok.example.com"])]
    options = dnsmasq_options(domain_policies(rules, (SSID, 0)))
    assert options == (
        "--address=/example.com/0.0.0.0",
        "--address=/example.com/::",
        "--server=/ok.example.com/#",
    )


def test_ipv6_queries_are_redirected_too():
    table = build_url_filter_tables({"phy0-ap0": (0x4F550000, 5354)}, "02:aa:bb:cc:dd:01")
    # The netdev rule matches by L4 port, so it takes IPv4 and IPv6 queries,
    # and the redirect sits in the inet family, which covers both.
    assert "meta l4proto { tcp, udp } th dport 53" in table
    assert "ip " not in table and "ip6 " not in table
    assert "table inet openomada_urlf" in table


def test_ssids_with_different_rules_get_their_own_instance(tmp_path):
    sys_net = _sys_net(tmp_path)
    port = sys_net / "phy1-ap0"
    (port / "phy80211").mkdir(parents=True)
    (port / "ifindex").write_text("10\n")
    (port / "master").symlink_to(sys_net / "br-lan")
    status = json.dumps({"radio0": {"interfaces": [
        {"section": "openomada_2g_1", "ifname": "phy0-ap0"},
        {"section": "openomada_2g_2", "ifname": "phy1-ap0"},
    ]}})
    uci = UCI + "wireless.openomada_2g_2=wifi-iface\nwireless.openomada_2g_2.openomada_ssid_id='7'\n"

    class Runner(_Runner):
        def run(self, args, input_text=None, **_):
            if args[0] == "ubus":
                self.calls.append((tuple(args), input_text))
                return CommandResult(0, status)
            if args[0] == "uci":
                self.calls.append((tuple(args), input_text))
                return CommandResult(0, uci)
            return super().run(args, input_text)

    runner, spawned = Runner(), []
    adapter = OpenWrtUrlFilter(None, runner=runner, sys_net=sys_net,
                               spawn=lambda cmd: spawned.append(_Process(cmd)) or spawned[-1], proc=tmp_path / "proc")
    other = {**LAB, "id": 1002, "index": 2, "sources": [{"ssidId": 7, "radioId": 0}], "urls": ["other.example.org"]}
    assert adapter.reconcile(_update([LAB, other]), CAPS_ON).applied
    assert len(spawned) == 2
    script = runner.scripts()[-1]
    assert "redirect to :5354" in script and "redirect to :5355" in script
    assert "mark set 0x4f550000" in script and "mark set 0x4f550001" in script


def test_sync_reloads_only_when_the_interfaces_change(tmp_path):
    runner = _Runner()
    sys_net = _sys_net(tmp_path)
    adapter = OpenWrtUrlFilter(None, runner=runner, sys_net=sys_net, spawn=_Process, proc=tmp_path / "proc")
    assert adapter.reconcile(_update([LAB]), CAPS_ON).applied
    loads = len(runner.scripts())
    assert adapter.sync() is False
    assert len(runner.scripts()) == loads
    # A Wi-Fi reload gives the interface a new ifindex: the netdev chain
    # must be loaded again.
    (sys_net / "phy0-ap0" / "ifindex").write_text("12\n")
    assert adapter.sync() is True
    assert len(runner.scripts()) == loads + 1


def test_a_stopped_instance_is_started_again(tmp_path):
    spawned = []
    adapter = OpenWrtUrlFilter(None, runner=_Runner(), sys_net=_sys_net(tmp_path),
                               spawn=lambda cmd: spawned.append(_Process(cmd)) or spawned[-1], proc=tmp_path / "proc")
    assert adapter.reconcile(_update([LAB]), CAPS_ON).applied
    spawned[0].alive = False
    assert adapter.sync() is True
    assert len(spawned) == 2 and spawned[1].alive


def test_saved_rules_come_back_after_a_restart(tmp_path):
    state = tmp_path / "state.json"
    first = OpenWrtUrlFilter(state, runner=_Runner(), sys_net=_sys_net(tmp_path), spawn=_Process, proc=tmp_path / "proc")
    assert first.reconcile(_update([LAB]), CAPS_ON).applied
    runner, spawned = _Runner(), []
    second = OpenWrtUrlFilter(state, runner=runner, sys_net=tmp_path,
                              spawn=lambda cmd: spawned.append(_Process(cmd)) or spawned[-1], proc=tmp_path / "proc")
    assert 1001 in second.state.rules
    second._enabled = True
    second.sync()
    assert spawned and "redirect to :5354" in runner.scripts()[-1]


def test_a_quiet_round_reads_neither_ubus_nor_uci(tmp_path):
    now = [0.0]
    runner, spawned = _Runner(), []
    adapter = OpenWrtUrlFilter(None, runner=runner, sys_net=_sys_net(tmp_path),
                               spawn=lambda cmd: spawned.append(_Process(cmd)) or spawned[-1],
                               proc=tmp_path / "proc", clock=lambda: now[0])
    assert adapter.reconcile(_update([LAB]), CAPS_ON).applied

    def reads():
        return sum(1 for args, _ in runner.calls if args[0] in ("ubus", "uci"))

    before = reads()
    now[0] = 10.0
    assert adapter.sync() is False
    assert reads() == before
    # The slow recheck reads them again.
    now[0] = 31.0
    adapter.sync()
    assert reads() == before + 2
    # So does a stopped instance, at once.
    now[0] = 35.0
    spawned[-1].alive = False
    assert adapter.sync() is True
    assert reads() == before + 4


def test_an_interface_ubus_lists_early_waits_for_sysfs(tmp_path):
    sys_net = _sys_net(tmp_path)
    (sys_net / "phy0-ap0" / "phy80211").rmdir()
    runner = _Runner()
    adapter = OpenWrtUrlFilter(None, runner=runner, sys_net=sys_net, spawn=_Process, proc=tmp_path / "proc")
    result = adapter.reconcile(_update([LAB]), CAPS_ON)
    assert not result.applied and "changing" in result.error
    assert runner.scripts() == []


class _FailingNft(_Runner):
    def run(self, args, input_text=None, **_):
        if args[0] == "nft":
            self.calls.append((tuple(args), input_text))
            return CommandResult(1, "", "nft: not found")
        return super().run(args, input_text)


def test_switched_off_a_failing_cleanup_does_not_fail_the_set(tmp_path):
    runner = _FailingNft()
    adapter = OpenWrtUrlFilter(None, runner=runner, sys_net=_sys_net(tmp_path), spawn=_Process, proc=tmp_path / "proc")
    full = parse_config_body({"configVersion": 9})
    assert adapter.reconcile(full, CAPS_OFF).applied
    assert adapter.reconcile(full, CAPS_OFF).applied
    assert len(runner.scripts()) == 1  # not tried again


def test_listeners_stay_until_their_redirects_are_gone(tmp_path):
    class Flaky(_Runner):
        broken = False

        def run(self, args, input_text=None, **kwargs):
            result = super().run(args, input_text, **kwargs)
            return CommandResult(1, "", "busy") if self.broken and args[0] == "nft" else result

    now, spawned, runner = [0.0], [], Flaky()
    adapter = OpenWrtUrlFilter(None, runner=runner, sys_net=_sys_net(tmp_path), clock=lambda: now[0],
                               spawn=lambda cmd: spawned.append(_Process(cmd)) or spawned[-1], proc=tmp_path / "proc")
    assert adapter.reconcile(_update([LAB]), CAPS_ON).applied

    runner.broken = True
    assert not adapter.reconcile(parse_config_body({"configVersion": 9}), CAPS_ON).applied
    assert not spawned[0].terminated  # clients still have DNS

    runner.broken = False
    now[0] = 31.0
    adapter.sync()
    assert spawned[0].terminated
    assert runner.scripts()[-1].count("delete table") == 2


def test_no_upstream_dns_leaves_dns_alone(tmp_path, _upstream):
    _upstream.write_text("# Interface lan\n")
    runner, spawned = _Runner(), []
    adapter = OpenWrtUrlFilter(None, runner=runner, sys_net=_sys_net(tmp_path),
                               spawn=lambda cmd: spawned.append(_Process(cmd)) or spawned[-1], proc=tmp_path / "proc")
    result = adapter.reconcile(_update([LAB]), CAPS_ON)
    assert not result.applied and "upstream" in result.error
    assert spawned == []
    assert all("redirect" not in script for script in runner.scripts())


def test_another_lan_bridge(tmp_path):
    sys_net = _sys_net(tmp_path)
    (sys_net / "br-home").mkdir()
    (sys_net / "br-home" / "address").write_text("02:aa:bb:cc:dd:02\n")
    (sys_net / "phy0-ap0" / "master").unlink()
    (sys_net / "phy0-ap0" / "master").symlink_to(sys_net / "br-home")
    runner, spawned = _Runner(), []
    adapter = OpenWrtUrlFilter(None, runner=runner, sys_net=sys_net, bridge="br-home",
                               spawn=lambda cmd: spawned.append(_Process(cmd)) or spawned[-1], proc=tmp_path / "proc")
    assert adapter.reconcile(_update([LAB]), CAPS_ON).applied
    assert "--interface=br-home" in spawned[0].command
    script = runner.scripts()[-1]
    assert 'iifname "br-home"' in script and "ether daddr set 02:aa:bb:cc:dd:02" in script


def test_a_replaced_instance_is_waited_for(tmp_path):
    spawned = []
    adapter = OpenWrtUrlFilter(None, runner=_Runner(), sys_net=_sys_net(tmp_path),
                               spawn=lambda cmd: spawned.append(_Process(cmd)) or spawned[-1], proc=tmp_path / "proc")
    assert adapter.reconcile(_update([LAB]), CAPS_ON).applied
    waited = []
    spawned[0].wait = lambda timeout=None: waited.append(timeout)
    changed = {**LAB, "urls": ["other.example.com"]}
    assert adapter.reconcile(_update([changed], 2), CAPS_ON).applied
    assert spawned[0].terminated and waited == [2]
    assert "--port=5355" in spawned[1].command  # the old one runs until the new table is in
