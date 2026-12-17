"""The 802.1X user name of each client in INFORM (``radiusUsername``)."""
from __future__ import annotations

import os
import socket
import tempfile
import threading
from pathlib import Path

from open_omada_device_agent.adapters.outbound.openwrt.client_observations import (
    client_stats_payload,
    merge_wireless_client_states,
)
from open_omada_device_agent.adapters.outbound.openwrt.hostapd_ctrl import (
    parse_user_name,
    radius_user_names,
)
from open_omada_device_agent.adapters.outbound.openwrt.telemetry import (
    OpenWrtHostapdClientTelemetry,
)
from open_omada_device_agent.contexts.clients.domain import WirelessClientState

from test_client_vlan import PLAIN, TAGGED, _Runner

STA_REPLY = (
    "02:aa:bb:cc:dd:01\nflags=[AUTH][ASSOC][AUTHORIZED]\n"
    "dot1xAuthSessionUserName=exampleuser\nlast_eap_type_as=25 (PEAP)\n"
)


def test_parse_user_name() -> None:
    assert parse_user_name(STA_REPLY) == "exampleuser"
    assert parse_user_name("02:aa:bb:cc:dd:01\nflags=[AUTH]\n") is None
    assert parse_user_name("dot1xAuthSessionUserName=\n") is None


def test_user_name_is_sent_for_the_client_that_has_one(tmp_path: Path) -> None:
    asked = []

    def names(ifname, macs):
        asked.append((ifname, sorted(macs)))
        return {PLAIN: "exampleuser"}

    clients = OpenWrtHostapdClientTelemetry(
        _Runner(), sys_net=tmp_path, user_names=names
    ).collect()
    items = {item["mac"]: item for item in client_stats_payload(clients)}

    assert asked == [("phy1-ap1", sorted([PLAIN, TAGGED]))]
    assert items["02-AA-BB-CC-DD-01"]["radiusUsername"] == "exampleuser"
    assert "radiusUsername" not in items["02-AA-BB-CC-DD-02"]


def test_merge_keeps_the_user_name() -> None:
    base = WirelessClientState(mac=PLAIN, radius_username="exampleuser")
    lease = WirelessClientState(mac=PLAIN, ipv4="192.0.2.10")
    (merged,) = merge_wireless_client_states((base,), (lease,))
    assert merged.radius_username == "exampleuser"
    assert merged.ipv4 == "192.0.2.10"


def test_reads_the_control_socket() -> None:
    with tempfile.TemporaryDirectory(dir="/tmp") as ctrl:
        path = os.path.join(ctrl, "phy1-ap1")
        server = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        server.bind(path)

        def answer() -> None:
            for _ in range(2):
                data, peer = server.recvfrom(256)
                mac = data.decode().split()[1]
                reply = STA_REPLY if mac == PLAIN else f"{mac}\nflags=[AUTH]\n"
                server.sendto(reply.encode(), peer)

        thread = threading.Thread(target=answer)
        thread.start()
        try:
            names = radius_user_names("phy1-ap1", [PLAIN, TAGGED], ctrl_dir=Path(ctrl))
        finally:
            thread.join(timeout=5)
            server.close()

    assert names == {PLAIN: "exampleuser"}


def test_missing_socket_gives_nothing(tmp_path: Path) -> None:
    assert radius_user_names("phy1-ap1", [PLAIN], ctrl_dir=tmp_path) == {}
