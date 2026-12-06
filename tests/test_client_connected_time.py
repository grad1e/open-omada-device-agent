"""The agent reports how long each client has been connected (Omada ``time``).

The controller takes a client's connection start as the INFORM time minus
``time``. Without it every INFORM looks like a fresh connection.
"""
import json

from open_omada_device_agent.adapters.outbound.openwrt.client_observations import (
    client_stats_payload,
    merge_associated_wireless_client_states,
    omada_connected_time,
)
from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.adapters.outbound.openwrt.telemetry import (
    OpenWrtHostapdClientTelemetry,
    parse_station_connected_seconds,
)
from open_omada_device_agent.contexts.clients.domain import WirelessClientState

MAC = "02:aa:bb:cc:dd:01"
OTHER = "02:aa:bb:cc:dd:02"

STATION_DUMP = f"""Station {MAC} (on phy1-ap0)
\tinactive time:\t4090 ms
\trx bytes:\t433694
\tconnected time:\t1760 seconds
\tassociated at [boottime]:\t1234.567s
Station {OTHER.upper()} (on phy1-ap0)
\tinactive time:\t10 ms
\tconnected time:\t5 seconds
"""


def test_time_uses_the_format_the_controller_parses():
    # Checked against the controller's own parser: "0 days 00:29:20" -> 1760 s.
    assert omada_connected_time(1760) == "0 days 00:29:20"
    assert omada_connected_time(93784) == "1 days 02:03:04"
    assert omada_connected_time(0) == "0 days 00:00:00"
    assert omada_connected_time(-3) == "0 days 00:00:00"


def test_parses_connected_time_per_station():
    assert parse_station_connected_seconds(STATION_DUMP) == {MAC: 1760, OTHER: 5}
    assert parse_station_connected_seconds("") == {}
    assert parse_station_connected_seconds("\tconnected time:\t9 seconds\n") == {}


def test_payload_has_time_only_when_known():
    with_time = client_stats_payload((WirelessClientState(mac=MAC, connected_seconds=65),))
    without = client_stats_payload((WirelessClientState(mac=MAC),))

    assert with_time[0]["time"] == "0 days 00:01:05"
    assert "time" not in without[0]


def test_metadata_merge_keeps_connected_time():
    merged = merge_associated_wireless_client_states(
        (WirelessClientState(mac=MAC, connected_seconds=30),),
        (WirelessClientState(mac=MAC, hostname="phone"),),
    )

    assert merged[0].connected_seconds == 30
    assert merged[0].hostname == "phone"


class _Runner:
    def __init__(self, iw_rc=0):
        self.iw_rc = iw_rc

    def run(self, args, *, input_text=None):
        if args[:3] == ["ubus", "call", "network.wireless"]:
            status = {"radio1": {"config": {"band": "5g"}, "interfaces": [
                {"ifname": "phy1-ap0", "config": {"ssid": "lab-ssid"}}]}}
            return CommandResult(0, json.dumps(status))
        if args[:2] == ["ubus", "list"]:
            return CommandResult(0, "hostapd.phy1-ap0\n")
        if args[-1] == "get_status":
            return CommandResult(0, json.dumps({"ssid": "lab-ssid"}))
        if args[-1] == "get_clients":
            clients = {MAC: {"assoc": True, "signal": -60}, OTHER: {"assoc": True}}
            return CommandResult(0, json.dumps({"clients": clients}))
        if args[:2] == ["iw", "dev"]:
            return CommandResult(self.iw_rc, STATION_DUMP if self.iw_rc == 0 else "")
        return CommandResult(1, "")


def test_hostapd_clients_get_connected_time_from_iw():
    clients = {c.mac: c for c in OpenWrtHostapdClientTelemetry(_Runner()).collect()}

    assert clients[MAC].connected_seconds == 1760
    assert clients[OTHER].connected_seconds == 5


def test_iw_failure_leaves_time_out():
    clients = OpenWrtHostapdClientTelemetry(_Runner(iw_rc=1)).collect()

    assert clients and all(c.connected_seconds is None for c in clients)
