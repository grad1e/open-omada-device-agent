import json
from pathlib import Path

from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.adapters.outbound.openwrt.acl import (
    TABLE, OpenWrtAcl, build_acl_table, parse_ssid_interfaces,
)
from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.adoption_messages import _set_response_body
from open_omada_device_agent.application.contracts import PlatformCapabilities
from open_omada_device_agent.contexts.networking.acl import AclState

SSID = 180126366
CAPS_ON = PlatformCapabilities(platform="openwrt", supports_acl=True)
CAPS_OFF = PlatformCapabilities(platform="openwrt")

# The rule the lab controller sent to an EAP225 (Observed, ids kept).
LAB_RULE = {
    "id": 241878850,
    "priority": 1,
    "operation": 1,
    "policy": 1,
    "service": [256],
    "srcType": 4,
    "source": [{"ssidId": SSID, "radioId": 0}, {"ssidId": SSID, "radioId": 1}],
    "dstType": 1,
    "destination": [300330309],
}
ANY_GROUP = {"ipGroup": {"ipGroups": [{"id": 300330309, "operation": 1, "ipSubnets": ["0.0.0.0/0"]}]}}
INTERFACES = {(SSID, 0): ("phy0-ap0",), (SSID, 1): ("phy1-ap0",)}


def state_for(body, start=None):
    update = parse_config_body(body)
    return (start or AclState()).apply(update.acl)


def test_full_sync_parses_rules_and_groups():
    state = state_for({"configVersion": 3, "acl": {"acls": [LAB_RULE]}, **ANY_GROUP})
    rule = state.rules[241878850]
    assert rule.policy == 1 and rule.src_type == 4 and rule.dst_type == 1
    assert [(ref.ssid_id, ref.radio_id) for ref in rule.ssids] == [(SSID, 0), (SSID, 1)]
    assert state.group(1, 300330309).subnets == ("0.0.0.0/0",)


def test_full_sync_without_acl_clears_rules():
    state = state_for({"configVersion": 3, "acl": {"acls": [LAB_RULE]}, **ANY_GROUP})
    assert state_for({"configVersion": 4}, state).rules == {}


def test_incremental_edit_and_delete():
    state = state_for({"configVersion": 3, "acl": {"acls": [LAB_RULE]}, **ANY_GROUP})
    edited = state_for({"configVersionInc": 1, "acl": {"acls": [{**LAB_RULE, "operation": 3, "policy": 0}]}}, state)
    assert edited.rules[241878850].policy == 0
    assert edited.groups == state.groups
    deleted = state_for({"configVersionInc": 1, "acl": {"acls": [{"id": 241878850, "operation": 2}]}}, edited)
    assert deleted.rules == {}


def test_ssid_permit_rule_table():
    state = state_for({"configVersion": 3, "acl": {"acls": [LAB_RULE]}, **ANY_GROUP})
    table = build_acl_table(state, INTERFACES)
    assert f"table netdev {TABLE}" in table
    assert 'devices = { "phy0-ap0", "phy1-ap0" }' in table
    # Any IPv4 address: no address match, IPv4 only (the group is IPv4).
    assert 'iifname { "phy0-ap0", "phy1-ap0" } meta protocol ip accept' in table
    assert "ip6" not in table


def test_port_group_deny_rule():
    body = {
        "configVersion": 3,
        "acl": {
            "acls": [
                {
                    **LAB_RULE,
                    "policy": 0,
                    "service": [6],
                    "dstType": 2,
                    "destination": [7],
                }
            ]
        },
        "ipPortGroup": {
            "ipPortGroups": [
                {"id": 7, "operation": 1, "ipSubnets": ["198.51.100.0/24"], "portRanges": [[80, 80], [8000, 8080]]}
            ]
        },
    }
    table = build_acl_table(state_for(body), INTERFACES)
    assert (
        'meta protocol ip ip daddr 198.51.100.0/24 meta l4proto 6 th dport { 80, 8000-8080 } drop'
    ) in table


def test_network_and_ipv6_sources_apply_to_every_ssid():
    rule = {
        "id": 1,
        "operation": 1,
        "priority": 2,
        "policy": 0,
        "service": [256],
        "srcType": 0,
        "source": ["192.0.2.0/24"],
        "sourceIpv6": ["2001:db8::/64"],
        "dstType": 6,
        "destination": [9],
    }
    body = {
        "configVersion": 3,
        "acl": {"acls": [rule]},
        "ipv6Group": {"ipv6Groups": [{"id": 9, "operation": 1, "ipv6Subnets": ["2001:db8:1::/48"]}]},
    }
    table = build_acl_table(state_for(body), INTERFACES)
    assert (
        'iifname { "phy0-ap0", "phy1-ap0" } meta protocol ip6 ip6 saddr 2001:db8::/64 '
        "ip6 daddr 2001:db8:1::/48 drop"
    ) in table
    # The IPv4 source has no IPv4 destination: no IPv4 line.
    assert "meta protocol ip " not in table


def test_rules_keep_priority_order():
    first = {**LAB_RULE, "id": 2, "priority": 1, "policy": 0}
    second = {**LAB_RULE, "id": 1, "priority": 2, "policy": 1}
    table = build_acl_table(state_for({"configVersion": 3, "acl": {"acls": [second, first]}, **ANY_GROUP}), INTERFACES)
    assert table.index(" drop\n") < table.index(" accept\n")


def test_rule_for_ssid_not_on_this_ap_gives_no_table():
    state = state_for({"configVersion": 3, "acl": {"acls": [LAB_RULE]}, **ANY_GROUP})
    assert build_acl_table(state, {(999, 0): ("phy0-ap0",)}) is None


def test_parse_ssid_interfaces():
    status = json.dumps(
        {
            "radio0": {"interfaces": [{"section": "openomada_2g_1", "ifname": "phy0-ap0"}]},
            "radio1": {
                "interfaces": [
                    {"section": "openomada_5g_1", "ifname": "phy1-ap0"},
                    {"section": "default_radio1", "ifname": "phy1-ap1"},
                ]
            },
        }
    )
    uci = (
        f"wireless.openomada_2g_1.openomada_ssid_id='{SSID}'\n"
        f"wireless.openomada_5g_1.openomada_ssid_id='{SSID}'\n"
    )
    assert parse_ssid_interfaces(status, uci) == INTERFACES


class FakeRunner:
    def __init__(self):
        self.calls = []

    def run(self, args, input_text=None):
        self.calls.append((args, input_text))
        if args[:3] == ["ubus", "call", "network.wireless"]:
            return CommandResult(
                0,
                json.dumps(
                    {
                        "radio0": {"interfaces": [{"section": "openomada_2g_1", "ifname": "phy0-ap0"}]},
                        "radio1": {"interfaces": [{"section": "openomada_5g_1", "ifname": "phy1-ap0"}]},
                    }
                ),
                "",
            )
        if args[:3] == ["uci", "-q", "show"]:
            return CommandResult(
                0,
                f"wireless.openomada_2g_1.openomada_ssid_id='{SSID}'\n"
                f"wireless.openomada_5g_1.openomada_ssid_id='{SSID}'\n",
                "",
            )
        return CommandResult(0, "", "")

    def nft_scripts(self):
        return [text for args, text in self.calls if args[0] == "nft"]


def sys_net(tmp_path: Path) -> Path:
    for index, name in enumerate(("phy0-ap0", "phy1-ap0", "eth0"), start=10):
        entry = tmp_path / name
        entry.mkdir(parents=True)
        (entry / "ifindex").write_text(f"{index}\n")
        if name.startswith("phy"):
            (entry / "phy80211").mkdir()
    return tmp_path


def test_adapter_loads_saves_and_restores(tmp_path):
    runner = FakeRunner()
    state_file = tmp_path / "acl.json"
    adapter = OpenWrtAcl(state_file, runner=runner, sys_net=sys_net(tmp_path / "net"))
    update = parse_config_body({"configVersion": 3, "acl": {"acls": [LAB_RULE]}, **ANY_GROUP})
    result = adapter.reconcile(update, CAPS_ON)
    assert result.applied and result.changed
    assert "accept" in runner.nft_scripts()[-1]
    # Same SET again: nothing to load.
    assert not adapter.reconcile(update, CAPS_ON).changed
    # A new agent loads the saved rules at start.
    runner2 = FakeRunner()
    restored = OpenWrtAcl(state_file, runner=runner2, sys_net=sys_net(tmp_path / "net2"))
    restored._enabled = True
    assert restored.sync()
    assert "accept" in runner2.nft_scripts()[-1]


def test_same_table_is_loaded_again_after_a_wifi_reload(tmp_path):
    # The kernel drops a netdev hook when its interface goes away, and a
    # reload makes a new interface with the same name and a new ifindex.
    runner = FakeRunner()
    net = sys_net(tmp_path / "net")
    adapter = OpenWrtAcl(None, runner=runner, sys_net=net)
    update = parse_config_body({"configVersion": 3, "acl": {"acls": [LAB_RULE]}, **ANY_GROUP})
    assert adapter.reconcile(update, CAPS_ON).applied
    loads = len(runner.nft_scripts())
    (net / "phy0-ap0" / "ifindex").write_text("99\n")
    assert adapter.sync()
    assert len(runner.nft_scripts()) == loads + 1
    assert not adapter.sync()


def test_adapter_refuses_rules_when_switched_off(tmp_path):
    adapter = OpenWrtAcl(None, runner=FakeRunner(), sys_net=sys_net(tmp_path))
    update = parse_config_body({"configVersion": 3, "acl": {"acls": [LAB_RULE]}, **ANY_GROUP})
    result = adapter.reconcile(update, CAPS_OFF)
    assert not result.applied and "not supported" in result.error


def test_groups_without_rules_are_fine_when_switched_off(tmp_path):
    runner = FakeRunner()
    adapter = OpenWrtAcl(None, runner=runner, sys_net=sys_net(tmp_path))
    result = adapter.reconcile(parse_config_body({"configVersion": 3, **ANY_GROUP}), CAPS_OFF)
    assert result.applied and not result.changed
    assert runner.nft_scripts() == []


def test_unknown_group_is_refused(tmp_path):
    adapter = OpenWrtAcl(None, runner=FakeRunner(), sys_net=sys_net(tmp_path))
    update = parse_config_body({"configVersion": 3, "acl": {"acls": [LAB_RULE]}})
    result = adapter.reconcile(update, CAPS_ON)
    assert not result.applied and "unknown" in result.error


def test_port_mask_group_is_refused_only_when_used(tmp_path):
    adapter = OpenWrtAcl(None, runner=FakeRunner(), sys_net=sys_net(tmp_path))
    masked = {
        "ipv6PortGroup": {
            "ipv6PortGroups": [
                {"id": 5, "operation": 1, "ipv6Subnets": ["2001:db8::/32"], "portMasks": [{"port": 80, "mask": "0xfff0"}]}
            ]
        }
    }
    unused = parse_config_body({"configVersion": 3, **masked})
    assert adapter.reconcile(unused, CAPS_ON).applied
    rule = {**LAB_RULE, "dstType": 7, "destination": [5]}
    used = parse_config_body({"configVersion": 3, "acl": {"acls": [rule]}, **masked})
    result = adapter.reconcile(used, CAPS_ON)
    assert not result.applied and "port masks" in result.error


def test_port_type_zero_is_a_range_and_other_types_are_refused(tmp_path):
    adapter = OpenWrtAcl(None, runner=FakeRunner(), sys_net=sys_net(tmp_path))
    rule = {**LAB_RULE, "dstType": 7, "destination": [5]}

    def group(port_type):
        return {
            "ipv6PortGroup": {
                "ipv6PortGroups": [
                    {"id": 5, "operation": 1, "ipv6Subnets": ["2001:db8:1::/48"], "portType": port_type,
                     "portRanges": [[8443, 8443], [9000, 9001]]}
                ]
            }
        }

    ranged = parse_config_body({"configVersion": 3, "acl": {"acls": [rule]}, **group(0)})
    assert adapter.reconcile(ranged, CAPS_ON).applied
    masked = parse_config_body({"configVersion": 4, "acl": {"acls": [rule]}, **group(1)})
    result = adapter.reconcile(masked, CAPS_ON)
    assert not result.applied and "port masks" in result.error


def test_bad_subnet_is_refused(tmp_path):
    adapter = OpenWrtAcl(None, runner=FakeRunner(), sys_net=sys_net(tmp_path))
    bad = {"ipGroup": {"ipGroups": [{"id": 300330309, "operation": 1, "ipSubnets": ['192.0.2.4/24" ; flush ruleset']}]}}
    update = parse_config_body({"configVersion": 3, "acl": {"acls": [LAB_RULE]}, **bad})
    result = adapter.reconcile(update, CAPS_ON)
    assert not result.applied and "bad subnet" in result.error


def test_set_reply_lists_rule_ids():
    request = {"body": {"sequenceId": 89, "configVersionInc": 1, "acl": {"acls": [LAB_RULE]}}}
    body = _set_response_body(request, current_config_version=34)
    assert body["acl"] == {"errCode": 0, "acls": [{"id": 241878850, "errCode": 0}]}
    assert body["configVersion"] == 35


def test_overlapping_subnets_and_ports_are_merged():
    body = {
        "configVersion": 3,
        "acl": {"acls": [{**LAB_RULE, "policy": 0, "dstType": 2, "destination": [7]}]},
        "ipPortGroup": {
            "ipPortGroups": [
                {
                    "id": 7,
                    "operation": 1,
                    "ipSubnets": ["192.0.2.0/24", "192.0.2.5/32"],
                    "portRanges": [[80, 90], [85, 100], [101, 101]],
                },
            ]
        },
    }
    table = build_acl_table(state_for(body), INTERFACES)
    assert "ip daddr 192.0.2.0/24 meta l4proto { 6, 17 } th dport 80-101 drop" in table


def test_each_port_group_keeps_its_own_ports():
    body = {
        "configVersion": 3,
        "acl": {"acls": [{**LAB_RULE, "policy": 0, "dstType": 2, "destination": [7, 8]}]},
        "ipPortGroup": {
            "ipPortGroups": [
                {"id": 7, "operation": 1, "ipSubnets": ["198.51.100.1/32"], "portRanges": [[80, 80]]},
                {"id": 8, "operation": 1, "ipSubnets": ["198.51.100.2/32"], "portRanges": [[443, 443]]},
            ]
        },
    }
    table = build_acl_table(state_for(body), INTERFACES)
    assert "ip daddr 198.51.100.1/32 meta l4proto { 6, 17 } th dport 80 drop" in table
    assert "ip daddr 198.51.100.2/32 meta l4proto { 6, 17 } th dport 443 drop" in table
    assert "{ 80, 443 }" not in table


class FailingNft(FakeRunner):
    def run(self, args, input_text=None):
        if args[0] == "nft":
            self.calls.append((args, input_text))
            return CommandResult(1, "", "Error: Could not process rule")
        return super().run(args, input_text)


def test_refused_table_is_not_retried_every_second(tmp_path):
    runner = FailingNft()
    clock = [0.0]
    adapter = OpenWrtAcl(None, runner=runner, sys_net=sys_net(tmp_path), clock=lambda: clock[0])
    update = parse_config_body({"configVersion": 3, "acl": {"acls": [LAB_RULE]}, **ANY_GROUP})
    assert not adapter.reconcile(update, CAPS_ON).applied
    clock[0] += 1
    adapter.sync()
    assert len(runner.nft_scripts()) == 1
    # Tried again after 30 s, then 60 s, so a passing fault heals.
    clock[0] += 30
    adapter.sync()
    assert len(runner.nft_scripts()) == 2
    clock[0] += 31
    adapter.sync()
    assert len(runner.nft_scripts()) == 2
    clock[0] += 31
    adapter.sync()
    assert len(runner.nft_scripts()) == 3


def test_same_rules_sent_again_are_tried_at_once(tmp_path):
    runner = FailingNft()
    adapter = OpenWrtAcl(None, runner=runner, sys_net=sys_net(tmp_path), clock=lambda: 0.0)
    update = parse_config_body({"configVersion": 3, "acl": {"acls": [LAB_RULE]}, **ANY_GROUP})
    adapter.reconcile(update, CAPS_ON)
    adapter.reconcile(update, CAPS_ON)
    assert len(runner.nft_scripts()) == 2


class UbusDown(FakeRunner):
    down = True

    def run(self, args, input_text=None):
        if args[0] == "ubus" and self.down:
            return CommandResult(1, "", "Not found")
        return super().run(args, input_text)


def test_ubus_failure_is_retried_on_the_next_check(tmp_path):
    runner = UbusDown()
    adapter = OpenWrtAcl(None, runner=runner, sys_net=sys_net(tmp_path))
    update = parse_config_body({"configVersion": 3, "acl": {"acls": [LAB_RULE]}, **ANY_GROUP})
    assert not adapter.reconcile(update, CAPS_ON).applied
    assert runner.nft_scripts() == []
    runner.down = False
    assert adapter.sync()
    assert "accept" in runner.nft_scripts()[-1]


def test_interface_map_is_read_again_after_30_seconds(tmp_path):
    runner = FakeRunner()
    clock = [0.0]
    adapter = OpenWrtAcl(None, runner=runner, sys_net=sys_net(tmp_path), clock=lambda: clock[0])
    adapter.reconcile(parse_config_body({"configVersion": 3, "acl": {"acls": [LAB_RULE]}, **ANY_GROUP}), CAPS_ON)
    ubus_calls = lambda: sum(1 for args, _ in runner.calls if args[0] == "ubus")  # noqa: E731
    before = ubus_calls()
    clock[0] += 5
    adapter.sync()
    assert ubus_calls() == before
    clock[0] += 30
    adapter.sync()
    assert ubus_calls() == before + 1


def test_group_change_is_fine_with_saved_rules_when_switched_off(tmp_path):
    adapter = OpenWrtAcl(None, runner=FakeRunner(), sys_net=sys_net(tmp_path))
    adapter.reconcile(parse_config_body({"configVersion": 3, "acl": {"acls": [LAB_RULE]}, **ANY_GROUP}), CAPS_ON)
    groups_only = parse_config_body({"configVersionInc": 1, **ANY_GROUP})
    assert adapter.reconcile(groups_only, CAPS_OFF).applied


def test_malformed_group_key_does_not_fail_the_set():
    update = parse_config_body({"configVersion": 3, "ipGroup": {"ipGroups": "bad"}, "ipv6Group": []})
    assert update.acl is not None and update.acl.groups == ()


def test_clients_on_their_own_vlan_are_filtered_too(tmp_path):
    runner = FakeRunner()
    net = sys_net(tmp_path)
    adapter = OpenWrtAcl(None, runner=runner, sys_net=net)
    update = parse_config_body({"configVersion": 3, "acl": {"acls": [LAB_RULE]}, **ANY_GROUP})
    assert adapter.reconcile(update, CAPS_ON).applied
    assert "phy0-ap0.20" not in runner.nft_scripts()[-1]

    # hostapd adds it when the first client with a VLAN joins.
    vlan = net / "phy0-ap0.20"
    (vlan / "phy80211").mkdir(parents=True)
    (vlan / "ifindex").write_text("30\n")

    assert adapter.sync() is True
    assert '"phy0-ap0.20"' in runner.nft_scripts()[-1]
