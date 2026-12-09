from __future__ import annotations

import json

from open_omada_device_agent.adapters.outbound.openwrt.client_observations import (
    client_stats_payload,
)
from open_omada_device_agent.adapters.outbound.openwrt.station_details import (
    ClientActivity,
    wifi_mode,
)
from open_omada_device_agent.adapters.outbound.openwrt.telemetry import (
    OpenWrtHostapdClientTelemetry,
)
from open_omada_device_agent.contexts.clients.domain import ClientRadioBand, WirelessClientState

from fakes import drop_ubus_timeout

MAC = "02:aa:bb:cc:dd:01"
OTHER = "02:aa:bb:cc:dd:02"

STATION_DUMP = f"""Station {MAC} (on phy1-ap0)
\tinactive time:\t10 ms
\ttx packets:\t1200
\ttx retries:\t35
\ttx failed:\t2
\tconnected time:\t600 seconds
Station {OTHER} (on phy1-ap0)
\ttx packets:\t5
\tconnected time:\t3 seconds
"""


def test_wifi_mode_follows_band_and_hostapd_flags() -> None:
    five, two = ClientRadioBand.FIVE_G, ClientRadioBand.TWO_G
    # Numbers from the controller's enum: 0 11a ... 9 11bea.
    assert wifi_mode({"ht": True, "vht": True, "he": True}, five) == 6
    assert wifi_mode({"ht": True, "vht": True, "he": False}, five) == 5
    assert wifi_mode({"ht": True}, five) == 3
    assert wifi_mode({}, five) == 0
    assert wifi_mode({"ht": True, "vht": True, "he": True, "eht": True}, five) == 9
    assert wifi_mode({"ht": True, "he": True}, two) == 7
    assert wifi_mode({"ht": True, "vht": True}, two) == 4
    assert wifi_mode({}, two) == 2
    assert wifi_mode({"ht": True, "he": True, "eht": True}, two) == 8
    assert wifi_mode({"he": "yes"}, five) == 0
    assert wifi_mode({"he": True}, None) is None


def test_activity_is_bytes_per_second_between_reads() -> None:
    now = [100.0]
    activity = ClientActivity(clock=lambda: now[0])
    first = activity.apply([WirelessClientState(mac=MAC, rx_bytes=1_000)])
    now[0] += 30.0
    second = activity.apply([WirelessClientState(mac=MAC, rx_bytes=31_000)])

    assert first[0].activity is None
    assert second[0].activity == 1_000


def test_activity_skips_a_counter_that_went_down() -> None:
    now = [100.0]
    activity = ClientActivity(clock=lambda: now[0])
    activity.apply([WirelessClientState(mac=MAC, rx_bytes=5_000)])
    now[0] += 30.0
    # The client left and joined again: hostapd started counting from 0.
    (client,) = activity.apply([WirelessClientState(mac=MAC, rx_bytes=100)])
    now[0] += 10.0
    (later,) = activity.apply([WirelessClientState(mac=MAC, rx_bytes=1_100)])

    assert client.activity is None
    assert later.activity == 100


def test_activity_forgets_clients_only_after_a_complete_read() -> None:
    now = [100.0]
    activity = ClientActivity(clock=lambda: now[0])
    activity.apply([WirelessClientState(mac=MAC, rx_bytes=1_000)])
    now[0] += 10.0
    activity.apply([], complete=False)
    now[0] += 10.0
    (kept,) = activity.apply([WirelessClientState(mac=MAC, rx_bytes=3_000)])
    activity.apply([])
    now[0] += 10.0
    (fresh,) = activity.apply([WirelessClientState(mac=MAC, rx_bytes=4_000)])

    assert kept.activity == 100
    assert fresh.activity is None


class _Runner:
    def __init__(self) -> None:
        self.sent = 10_000

    def run(self, args, **_kwargs):
        args = drop_ubus_timeout(args)
        class Result:
            returncode = 0
            stdout = ""

        result = Result()
        if args[:3] == ["ubus", "call", "network.wireless"]:
            result.stdout = json.dumps(
                {
                    "radio1": {
                        "config": {"band": "5g", "channel": "36"},
                        "interfaces": [
                            {"ifname": "phy1-ap0", "config": {"ssid": "ExampleNet", "mode": "ap"}}
                        ],
                    }
                }
            )
        elif args[:2] == ["ubus", "call"] and args[3] == "get_clients":
            client = {
                "assoc": True,
                "signal": -50,
                "ht": True,
                "vht": True,
                "he": True,
                "bytes": {"tx": self.sent, "rx": 500},
            }
            result.stdout = json.dumps({"freq": 5180, "clients": {MAC: client}})
        elif args[:3] == ["iw", "dev", "phy1-ap0"] and args[3:] == ["station", "dump"]:
            result.stdout = STATION_DUMP
        else:
            result.returncode = 1
        return result


def test_collector_sends_mode_counters_and_activity() -> None:
    runner = _Runner()
    now = [0.0]
    activity = ClientActivity(clock=lambda: now[0])
    OpenWrtHostapdClientTelemetry(runner, activity=activity).collect()
    runner.sent += 60_000
    now[0] += 30.0

    clients = OpenWrtHostapdClientTelemetry(runner, activity=activity).collect()
    item = client_stats_payload(clients)[0]

    assert (item["pm"], item["txT"]) == (6, 2_000)
    # Failed and retried frames are not sent: the lab Jio's driver gave the
    # same number for both.
    assert {"txFP", "txRP"}.isdisjoint(item)
    assert item["time"] == "0 days 00:10:00"


def test_payload_leaves_out_unknown_mode_and_activity() -> None:
    (item,) = client_stats_payload((WirelessClientState(mac=MAC),))

    assert {"pm", "txT"}.isdisjoint(item)
