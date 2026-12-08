"""Client fields the controller's client health score reads.

The controller scores SNR only when it is above 0 and reads rxR and txR in
kbit/s. hostapd gives no SNR and its rates are in units of 10 bit/s.
"""
import json

from open_omada_device_agent.adapters.outbound.openwrt.client_observations import (
    client_stats_payload,
)
from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.adapters.outbound.openwrt.telemetry import (
    OpenWrtHostapdClientTelemetry,
    parse_in_use_noise,
    with_snr,
)
from open_omada_device_agent.contexts.clients.domain import WirelessClientState

MAC = "02:aa:bb:cc:dd:01"
OTHER = "02:aa:bb:cc:dd:02"

# Shape of `iw dev phy1-ap0 survey dump` on the lab Jio, trimmed.
SURVEY_DUMP = """Survey data from phy1-ap0
\tfrequency:\t\t\t5170 MHz
\tnoise:\t\t\t\t-95 dBm
Survey data from phy1-ap0
\tfrequency:\t\t\t5180 MHz [in use]
\tnoise:\t\t\t\t-91 dBm
\tchannel active time:\t\t2144372 ms
Survey data from phy1-ap0
\tfrequency:\t\t\t5200 MHz
\tnoise:\t\t\t\t-96 dBm
"""


def test_noise_comes_from_the_channel_in_use():
    assert parse_in_use_noise(SURVEY_DUMP) == -91


def test_no_channel_in_use_means_no_noise():
    assert parse_in_use_noise(SURVEY_DUMP.replace(" [in use]", "")) is None
    assert parse_in_use_noise("") is None


def test_snr_is_signal_minus_noise():
    clients = (
        WirelessClientState(mac=MAC, rssi=-56),
        WirelessClientState(mac=OTHER, rssi=-60, snr=20),
    )

    result = {c.mac: c for c in with_snr(clients, -91)}

    assert result[MAC].snr == 35
    # A value the driver already gave is kept.
    assert result[OTHER].snr == 20


def test_snr_is_left_out_when_not_positive_or_unknown():
    clients = (WirelessClientState(mac=MAC, rssi=-95), WirelessClientState(mac=OTHER))

    assert all(c.snr is None for c in with_snr(clients, -91))
    assert with_snr(clients, None) == clients


class _Runner:
    def __init__(self, survey_rc=0):
        self.survey_rc = survey_rc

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
            clients = {MAC: {"assoc": True, "signal": -56, "rate": {"rx": 1800000, "tx": 72000000}}}
            return CommandResult(0, json.dumps({"clients": clients}))
        if args[-2:] == ["survey", "dump"]:
            return CommandResult(self.survey_rc, SURVEY_DUMP if self.survey_rc == 0 else "")
        if args[:2] == ["iw", "dev"]:
            return CommandResult(0, "")
        return CommandResult(1, "")


def test_inform_client_gets_snr_and_kbps_rates():
    clients = OpenWrtHostapdClientTelemetry(_Runner()).collect()

    item = client_stats_payload(clients)[0]

    assert item["snr"] == 35
    assert item["rxR"] == 18000
    assert item["txR"] == 720000
    assert "aTime" not in item


def test_survey_failure_leaves_snr_out():
    clients = OpenWrtHostapdClientTelemetry(_Runner(survey_rc=1)).collect()

    assert "snr" not in client_stats_payload(clients)[0]


def test_payload_sends_client_vlan_as_vlan() -> None:
    # Controller 6.3.0.112 maps the JSON key ``vlan`` to the client VLAN.
    (item,) = client_stats_payload((WirelessClientState(mac="02:aa:bb:cc:dd:01", vlan_id=30),))

    assert item["vlan"] == 30
    assert "vid" not in item
