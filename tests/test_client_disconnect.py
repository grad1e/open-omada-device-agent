"""Reconnect and portal logout find the client's hostapd interface.

Each SSID on each band is its own hostapd ubus object (hostapd.phy1-ap0 and
so on), and the open SSID of an OWE pair is one too, so the agent looks for
the client on all of them unless OMADA_HOSTAPD_UBUS_IFACE names one.
"""
import json

import pytest

from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.adapters.outbound.openwrt.device_commands import (
    OpenWrtClientControlAdapter,
)
from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.application.contracts import PlatformCapabilities

MAC = "02:aa:bb:cc:dd:01"
OTHER = "02:aa:bb:cc:dd:02"
DEL_PAYLOAD = json.dumps(
    {"addr": MAC, "reason": 5, "deauth": True}, separators=(",", ":")
)


def _caps(**overrides):
    values = {
        "platform": "openwrt",
        "has_ubus": True,
        "has_nft": True,
        "supports_client_operations": True,
    }
    values.update(overrides)
    return PlatformCapabilities(**values)


def _reconnect(mac=MAC, operation=2):
    return parse_config_body(
        {"clientOperation_cmd": [{"clientMac": mac.upper().replace(":", "-"), "operation": operation}]}
    )


class _Hostapd:
    """Fake ubus with hostapd objects and the clients on each."""

    def __init__(self, clients, *, list_fails=False, list_error="Command failed: Permission denied", broken=()):
        self.clients = clients
        self.list_fails = list_fails
        self.list_error = list_error
        self.broken = set(broken)
        self.calls = []

    def run(self, args, *, input_text=None):
        args = tuple(args)
        self.calls.append(args)
        if args == ("ubus", "list", "hostapd.*"):
            if self.list_fails:
                return CommandResult(4, "", self.list_error)
            return CommandResult(0, "".join(f"hostapd.{name}\n" for name in self.clients), "")
        if args[:2] == ("ubus", "call") and args[3] == "get_clients":
            name = args[2].removeprefix("hostapd.")
            if name in self.broken:
                return CommandResult(4, "", "Command failed: Not found")
            stations = {mac: {"authorized": True} for mac in self.clients[name]}
            return CommandResult(0, json.dumps({"freq": 5745, "clients": stations}), "")
        return CommandResult(0, "", "")

    def deleted_from(self):
        return [args[2] for args in self.calls if args[:2] == ("ubus", "call") and args[3] == "del_client"]


def test_reconnect_finds_the_client_on_the_open_twin():
    runner = _Hostapd({"phy0-ap0": [OTHER], "phy1-ap1": [], "phy1-ap2": [MAC]})

    result = OpenWrtClientControlAdapter(runner, hostapd_iface="").reconcile(_reconnect(), _caps())

    assert result.applied and result.changed
    assert runner.deleted_from() == ["hostapd.phy1-ap2"]
    assert ("ubus", "call", "hostapd.phy1-ap2", "del_client", DEL_PAYLOAD) in runner.calls


def test_portal_logout_finds_the_client_too():
    runner = _Hostapd({"phy0-ap1": [MAC], "phy1-ap0": []})

    result = OpenWrtClientControlAdapter(runner, hostapd_iface="").reconcile(
        _reconnect(operation=3), _caps()
    )

    assert result.applied
    assert runner.deleted_from() == ["hostapd.phy0-ap1"]


def test_no_setting_is_needed_any_more():
    adapter = OpenWrtClientControlAdapter(_Hostapd({}), hostapd_iface="")

    assert adapter.validate_update(_reconnect(), _caps()) == ()


def test_client_already_gone_is_done_without_a_change():
    runner = _Hostapd({"phy0-ap0": [OTHER], "phy1-ap0": []})

    result = OpenWrtClientControlAdapter(runner, hostapd_iface="").reconcile(_reconnect(), _caps())

    assert result.applied and not result.changed
    assert runner.deleted_from() == []


def test_interface_that_fails_to_answer_is_skipped():
    runner = _Hostapd({"phy0-ap0": [], "phy1-ap0": [MAC]}, broken={"phy0-ap0"})

    result = OpenWrtClientControlAdapter(runner, hostapd_iface="").reconcile(_reconnect(), _caps())

    assert result.applied
    assert runner.deleted_from() == ["hostapd.phy1-ap0"]


def test_ubus_list_failure_refuses_the_reconnect():
    runner = _Hostapd({}, list_fails=True)

    result = OpenWrtClientControlAdapter(runner, hostapd_iface="").reconcile(_reconnect(), _caps())

    assert not result.applied
    assert "Permission denied" in result.error


def test_no_hostapd_running_means_the_client_is_gone():
    # ubus list exits 4 with "Not found" when no object matches (Observed: OpenWrt 25.12).
    runner = _Hostapd({}, list_fails=True, list_error="Command failed: Not found")

    result = OpenWrtClientControlAdapter(runner, hostapd_iface="").reconcile(_reconnect(), _caps())

    assert result.applied and not result.changed


@pytest.mark.parametrize("name", ["phy0-ap0;reboot", "phy0 ap0", ""])
def test_odd_object_names_are_not_called(name):
    runner = _Hostapd({name: [MAC], "phy1-ap0": [MAC]})

    OpenWrtClientControlAdapter(runner, hostapd_iface="").reconcile(_reconnect(), _caps())

    assert all(args[2] in {"hostapd.*", "hostapd.phy1-ap0"} for args in runner.calls)


def test_setting_still_overrides_the_lookup():
    runner = _Hostapd({"phy1-ap2": [MAC]})

    result = OpenWrtClientControlAdapter(runner, hostapd_iface="phy0-ap0").reconcile(
        _reconnect(), _caps()
    )

    assert result.applied
    assert runner.calls == [("ubus", "call", "hostapd.phy0-ap0", "del_client", DEL_PAYLOAD)]


def test_without_ubus_it_is_still_refused():
    adapter = OpenWrtClientControlAdapter(_Hostapd({}), hostapd_iface="")

    assert "client reconnect requires ubus" in adapter.validate_update(_reconnect(), _caps(has_ubus=False))


def test_client_actions_component_is_reported_only_when_on():
    from open_omada_device_agent.capabilities import ap_components_v2

    assert ap_components_v2(_caps())["clientAct"] == "1.1"
    assert "clientAct" not in ap_components_v2(_caps(supports_client_operations=False))


class _FailingDelete(_Hostapd):
    def __init__(self, clients, fail_on):
        super().__init__(clients)
        self.fail_on = fail_on

    def run(self, args, *, input_text=None):
        args = tuple(args)
        if args[:3] == ("ubus", "call", f"hostapd.{self.fail_on}") and args[3] == "del_client":
            self.calls.append(args)
            return CommandResult(4, "", "Command failed: Not found")
        return super().run(args, input_text=input_text)


def test_client_on_two_interfaces_is_dropped_from_both():
    runner = _Hostapd({"phy0-ap2": [MAC], "phy1-ap2": [MAC]})

    result = OpenWrtClientControlAdapter(runner, hostapd_iface="").reconcile(_reconnect(), _caps())

    assert result.applied and result.changed
    assert runner.deleted_from() == ["hostapd.phy0-ap2", "hostapd.phy1-ap2"]


def test_failure_after_one_drop_still_reports_the_change():
    runner = _FailingDelete({"phy0-ap2": [MAC], "phy1-ap2": [MAC]}, fail_on="phy1-ap2")

    result = OpenWrtClientControlAdapter(runner, hostapd_iface="").reconcile(_reconnect(), _caps())

    assert not result.applied
    assert result.changed
    assert "Not found" in result.error


def test_failure_on_the_only_interface_reports_no_change():
    runner = _FailingDelete({"phy1-ap2": [MAC]}, fail_on="phy1-ap2")

    result = OpenWrtClientControlAdapter(runner, hostapd_iface="").reconcile(_reconnect(), _caps())

    assert not result.applied and not result.changed


class _HostapdWithOpenNds(_Hostapd):
    """Adds an openNDS that knows one client and its state."""

    def __init__(self, clients, *, nds_state="Authenticated", deauth_fails=False):
        super().__init__(clients)
        self.nds_state = nds_state
        self.deauth_fails = deauth_fails

    def run(self, args, *, input_text=None):
        args = tuple(args)
        if args == ("ndsctl", "json", MAC):
            self.calls.append(args)
            if self.nds_state is None:
                return CommandResult(1, "", "")
            return CommandResult(
                0, json.dumps({"mac": MAC, "ip": "198.51.100.7", "state": self.nds_state}), ""
            )
        if args == ("ndsctl", "deauth", MAC):
            self.calls.append(args)
            if self.deauth_fails:
                return CommandResult(1, "", "ndsctl thread is busy")
            self.nds_state = "Preauthenticated"
            return CommandResult(0, "", "")
        return super().run(args, input_text=input_text)


def _unauthorize_repeated():
    """What Unauthorize sent in the lab: operation 3 per SSID and band, then 2."""
    item = MAC.upper().replace(":", "-")
    return parse_config_body(
        {"clientOperation": [{"clientMac": item, "operation": code} for code in (3, 3, 3, 3, 2)]}
    )


def test_unauthorize_logs_the_client_out_of_opennds_once():
    runner = _HostapdWithOpenNds({"phy0-ap1": [MAC]})

    result = OpenWrtClientControlAdapter(runner, hostapd_iface="").reconcile(
        _unauthorize_repeated(), _caps(has_opennds=True)
    )

    assert result.applied and result.changed
    assert runner.calls.count(("ndsctl", "deauth", MAC)) == 1
    assert ("conntrack", "-D", "-s", "198.51.100.7") in runner.calls
    assert "hostapd.phy0-ap1" in runner.deleted_from()


def test_unauthorize_leaves_a_client_that_is_not_logged_in():
    runner = _HostapdWithOpenNds({"phy0-ap1": [MAC]}, nds_state="Preauthenticated")

    OpenWrtClientControlAdapter(runner, hostapd_iface="").reconcile(
        _reconnect(operation=3), _caps(has_opennds=True)
    )

    assert ("ndsctl", "deauth", MAC) not in runner.calls
    assert runner.deleted_from() == ["hostapd.phy0-ap1"]


def test_unauthorize_without_opennds_only_disconnects():
    runner = _HostapdWithOpenNds({"phy0-ap1": [MAC]})

    OpenWrtClientControlAdapter(runner, hostapd_iface="").reconcile(
        _reconnect(operation=3), _caps(has_opennds=False)
    )

    assert not any(args[0] == "ndsctl" for args in runner.calls)
    assert runner.deleted_from() == ["hostapd.phy0-ap1"]


def test_reconnect_does_not_log_the_client_out():
    runner = _HostapdWithOpenNds({"phy0-ap1": [MAC]})

    OpenWrtClientControlAdapter(runner, hostapd_iface="").reconcile(
        _reconnect(operation=2), _caps(has_opennds=True)
    )

    assert ("ndsctl", "deauth", MAC) not in runner.calls


def test_failed_opennds_logout_still_drops_the_client(caplog):
    runner = _HostapdWithOpenNds({"phy0-ap1": [MAC]}, deauth_fails=True)

    result = OpenWrtClientControlAdapter(runner, hostapd_iface="").reconcile(
        _reconnect(operation=3), _caps(has_opennds=True)
    )

    assert result.applied
    assert runner.deleted_from() == ["hostapd.phy0-ap1"]
    assert "openNDS logout of" in caplog.text and "busy" in caplog.text


def _guest_log_out():
    """What a guest's Log Out sent at home: operation 3 per SSID and band,
    then operation 2 in a SET of its own about 1 s later."""
    item = MAC.upper().replace(":", "-")
    first = parse_config_body(
        {"clientOperation": [{"clientMac": item, "operation": 3} for _ in range(4)]}
    )
    second = parse_config_body({"clientOperation": [{"clientMac": item, "operation": 2}]})
    return first, second


def test_guest_log_out_keeps_the_client_until_the_reconnect():
    runner = _HostapdWithOpenNds({"phy0-ap1": [MAC]})
    adapter = OpenWrtClientControlAdapter(runner, hostapd_iface="")
    first, second = _guest_log_out()

    result = adapter.reconcile(first, _caps(has_opennds=True))

    # Logged out of openNDS, but still on Wi-Fi with its connections, so the
    # controller's answer to the Log Out page still reaches the phone.
    assert result.applied and result.changed
    assert runner.calls.count(("ndsctl", "deauth", MAC)) == 1
    assert not any(args[0] == "conntrack" for args in runner.calls)
    assert runner.deleted_from() == []

    adapter.reconcile(second, _caps(has_opennds=True))

    assert ("conntrack", "-D", "-s", "198.51.100.7") in runner.calls
    assert runner.deleted_from() == ["hostapd.phy0-ap1"]
