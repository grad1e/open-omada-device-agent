"""The VLAN of each client in INFORM (``vlan``), as an EAP sends it."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from open_omada_device_agent.adapters.outbound.openwrt.client_observations import client_stats_payload
from open_omada_device_agent.adapters.outbound.openwrt.telemetry import (
    OpenWrtHostapdClientTelemetry,
    OpenWrtWirelessTelemetry,
)
from open_omada_device_agent.adapters.outbound.openwrt.vlan_bridge import (
    network_vlan_id,
    release_vlan_bridges,
    vlan_bridge_lines,
)

from fakes import drop_ubus_timeout

PLAIN = "02:aa:bb:cc:dd:01"
TAGGED = "02:aa:bb:cc:dd:02"


def _dump(mac: str, seconds: int, retries: int) -> str:
    return f"Station {mac} (on phy1-ap1)\n\ttx retries:\t{retries}\n\tconnected time:\t{seconds} seconds\n"


class _Runner:
    """PLAIN is on the SSID's interface, TAGGED on VLAN 20's, as the kernel lists them."""

    def __init__(self, network: object = ("lan",), vlan_gone: bool = False) -> None:
        self.network = network
        self.vlan_gone = vlan_gone

    def run(self, args, **_kwargs):
        args = drop_ubus_timeout(args)

        class Result:
            returncode = 0
            stdout = ""

        result = Result()
        if args[:3] == ["ubus", "call", "network.wireless"]:
            config = {"ssid": "ExampleNet", "mode": "ap", "network": self.network}
            radio = {
                "config": {"band": "5g", "channel": "36"},
                "interfaces": [{"ifname": "phy1-ap1", "config": config}],
            }
            result.stdout = json.dumps({"radio1": radio})
        elif args[:2] == ["ubus", "call"] and args[3] == "get_clients":
            clients = {mac: {"assoc": True, "signal": -50} for mac in (PLAIN, TAGGED)}
            result.stdout = json.dumps({"freq": 5180, "clients": clients})
        elif args == ["iw", "dev", "phy1-ap1", "station", "dump"]:
            result.stdout = _dump(PLAIN, 100, 5)
        elif args == ["iw", "dev", "phy1-ap1.20", "station", "dump"] and not self.vlan_gone:
            result.stdout = _dump(TAGGED, 40, 7)
        else:
            result.returncode = 1
        return result


@pytest.fixture
def sys_net(tmp_path: Path) -> Path:
    for name in ("phy1-ap1", "phy1-ap1.20", "phy1-ap1.sta1", "phy1-ap10.30"):
        (tmp_path / name).mkdir()
    return tmp_path


def _items(runner: _Runner, sys_net: Path) -> dict[object, dict]:
    clients = OpenWrtHostapdClientTelemetry(runner, sys_net=sys_net).collect()
    return {item["mac"]: item for item in client_stats_payload(clients)}


def test_client_on_its_own_vlan_is_sent_with_vlan_and_time(sys_net: Path) -> None:
    items = _items(_Runner(), sys_net)

    assert items["02-AA-BB-CC-DD-01"]["vlan"] == 0
    assert items["02-AA-BB-CC-DD-02"]["vlan"] == 20
    assert "time" in items["02-AA-BB-CC-DD-01"]
    assert "time" in items["02-AA-BB-CC-DD-02"]


def test_clients_of_an_ssid_on_a_vlan_get_the_ssid_vlan(sys_net: Path) -> None:
    items = _items(_Runner(network=["openomada_vlan30"]), sys_net)

    assert items["02-AA-BB-CC-DD-01"]["vlan"] == 30
    # A key's or RADIUS VLAN wins over the SSID's.
    assert items["02-AA-BB-CC-DD-02"]["vlan"] == 20


def test_vlan_interface_that_went_away_is_skipped(sys_net: Path) -> None:
    items = _items(_Runner(vlan_gone=True), sys_net)

    assert items["02-AA-BB-CC-DD-02"]["vlan"] == 0


def test_radio_totals_include_clients_on_a_vlan(sys_net: Path) -> None:
    telemetry = OpenWrtWirelessTelemetry(_Runner(), sys_net=sys_net)
    radio = {"interfaces": [{"ifname": "phy1-ap1"}]}

    assert telemetry._station_totals("radio1", radio)["txRP"] == 12


@pytest.mark.parametrize(
    ("networks", "vlan_id"),
    [
        (["openomada_vlan20"], 20),
        ("openomada_vlan20", 20),
        (["lan"], 0),
        (["openomada_untagged"], 0),
        (["openomada_vlan20_dev"], 0),
        (None, 0),
    ],
)
def test_network_vlan_id(networks: object, vlan_id: int) -> None:
    assert network_vlan_id(networks) == vlan_id


def test_hostapds_vlan_device_goes_before_netifd_adds_its_own(tmp_path: Path) -> None:
    class Runner:
        calls: list[list[str]] = []

        def run(self, args, **_):
            self.calls.append(args)

    (tmp_path / "br-ovlan31" / "brif" / "vlan31").mkdir(parents=True)
    # Not in the agent's bridge: the user's own device.
    (tmp_path / "vlan32").mkdir()
    runner = Runner()

    release_vlan_bridges(runner, (*vlan_bridge_lines(31), *vlan_bridge_lines(32), "commit network"), tmp_path)

    assert runner.calls == [["ip", "link", "del", "vlan31"]]
