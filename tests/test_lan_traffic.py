from pathlib import Path

from open_omada_device_agent.adapters.outbound.openwrt.lan_traffic import LanTraffic

_FILES = ("rx_packets", "tx_packets", "rx_bytes", "tx_bytes", "rx_dropped", "tx_dropped", "rx_errors", "tx_errors")


def _port(sys_net: Path, name: str, *, up: bool = True, rx_bytes: int = 0, base: int = 0) -> None:
    statistics = sys_net / name / "statistics"
    statistics.mkdir(parents=True)
    (sys_net / name / "operstate").write_text("up\n" if up else "down\n")
    for offset, file in enumerate(_FILES):
        value = rx_bytes if file == "rx_bytes" else base + offset
        (statistics / file).write_text(f"{value}\n")


def _traffic(sys_net: Path, ports: tuple[str, ...], proc_net: Path | None = None) -> LanTraffic:
    return LanTraffic(
        "br-lan",
        sys_net=sys_net,
        proc_net=proc_net or sys_net / "no-proc",
        ports=lambda bridge, path: ports,
    )


def _gateway(
    sys_net: Path, proc_net: Path, *, port_numbers: dict[str, int], gateway_port: int, iface: str = "br-lan"
) -> None:
    """192.0.2.1 is the default gateway, 02:aa:bb:cc:dd:01, learned on ``gateway_port``."""
    proc_net.mkdir()
    (proc_net / "route").write_text(
        "Iface\tDestination\tGateway \tFlags\n"
        f"{iface}\t00000000\t010200C0\t0003\n"
        "br-lan\t000200C0\t00000000\t0001\n"
    )
    (proc_net / "arp").write_text(
        "IP address       HW type     Flags       HW address            Mask     Device\n"
        "192.0.2.9        0x1         0x2         02:aa:bb:cc:dd:09     *        br-lan\n"
        f"192.0.2.1        0x1         0x2         02:aa:bb:cc:dd:01     *        {iface}\n"
    )
    for name, number in port_numbers.items():
        brif = sys_net / "br-lan" / "brif" / name
        brif.mkdir(parents=True)
        (brif / "port_no").write_text(f"{number:#x}\n")

    def entry(mac: str, port: int, local: int = 0) -> bytes:
        return bytes.fromhex(mac.replace(":", "")) + bytes([port & 0xFF, local]) + bytes(4) + bytes([port >> 8]) + bytes(3)

    (sys_net / "br-lan" / "brforward").write_bytes(
        entry("02:aa:bb:cc:dd:09", 2) + entry("02:aa:bb:cc:dd:01", gateway_port)
    )


def test_reports_the_busiest_wired_port_that_is_up(tmp_path: Path) -> None:
    _port(tmp_path, "lan1", rx_bytes=5000, base=10)
    _port(tmp_path, "lan2", rx_bytes=90000, up=False)
    _port(tmp_path, "lan3", rx_bytes=20)

    item = _traffic(tmp_path, ("lan1", "lan2", "lan3")).inform_item()

    assert item == {
        "rxP": 10, "txP": 11, "rx": 5000, "tx": 13,
        "rxDP": 14, "txDP": 15, "rxEP": 16, "txEP": 17, "rxRP": 0, "txRP": 0, "uti": 0,
    }


def test_keeps_the_same_port_while_it_stays_up(tmp_path: Path) -> None:
    _port(tmp_path, "lan1", rx_bytes=5000)
    _port(tmp_path, "lan2", rx_bytes=10)
    traffic = _traffic(tmp_path, ("lan1", "lan2"))
    assert traffic.inform_item()["rx"] == 5000

    (tmp_path / "lan2" / "statistics" / "rx_bytes").write_text("99999\n")
    assert traffic.inform_item()["rx"] == 5000

    (tmp_path / "lan1" / "operstate").write_text("down\n")
    assert traffic.inform_item()["rx"] == 99999


def test_nothing_without_an_uplink_or_readable_counters(tmp_path: Path) -> None:
    assert _traffic(tmp_path, ()).inform_item() is None

    _port(tmp_path, "lan1", up=False)
    assert _traffic(tmp_path, ("lan1",)).inform_item() is None

    _port(tmp_path, "lan2")
    (tmp_path / "lan2" / "statistics" / "tx_errors").unlink()
    assert _traffic(tmp_path, ("lan2",)).inform_item() is None


def test_the_port_with_the_gateway_is_the_uplink_even_when_another_is_busier(tmp_path: Path) -> None:
    sys_net = tmp_path / "sys"
    _port(sys_net, "lan1", rx_bytes=100)
    _port(sys_net, "lan2", rx_bytes=90000)
    _gateway(sys_net, tmp_path / "proc", port_numbers={"lan1": 1, "lan2": 2}, gateway_port=1)

    traffic = _traffic(sys_net, ("lan1", "lan2"), tmp_path / "proc")

    assert traffic.uplink_port() == "lan1"
    assert traffic.inform_item()["rx"] == 100


def test_follows_the_gateway_to_another_port(tmp_path: Path) -> None:
    sys_net = tmp_path / "sys"
    _port(sys_net, "lan1", rx_bytes=100)
    _port(sys_net, "lan2", rx_bytes=5)
    _gateway(sys_net, tmp_path / "proc", port_numbers={"lan1": 1, "lan2": 2}, gateway_port=1)
    traffic = _traffic(sys_net, ("lan1", "lan2"), tmp_path / "proc")
    assert traffic.uplink_port() == "lan1"

    (sys_net / "lan1" / "operstate").write_text("down\n")
    assert traffic.uplink_port() == "lan2"


def test_a_gateway_on_a_wifi_port_falls_back_to_the_busiest_wired_port(tmp_path: Path) -> None:
    sys_net = tmp_path / "sys"
    _port(sys_net, "lan1", rx_bytes=100)
    _port(sys_net, "lan2", rx_bytes=500)
    _gateway(sys_net, tmp_path / "proc", port_numbers={"lan1": 1, "lan2": 2, "phy1-ap0": 3}, gateway_port=3)

    assert _traffic(sys_net, ("lan1", "lan2"), tmp_path / "proc").uplink_port() == "lan2"


def test_finds_the_gateway_when_management_vlan_moved_the_route(tmp_path: Path) -> None:
    sys_net = tmp_path / "sys"
    _port(sys_net, "lan1", rx_bytes=100)
    _port(sys_net, "lan2", rx_bytes=90000)
    _gateway(
        sys_net, tmp_path / "proc", port_numbers={"lan1": 1, "lan2": 2}, gateway_port=1, iface="br-ovlan30"
    )

    assert _traffic(sys_net, ("lan1", "lan2"), tmp_path / "proc").uplink_port() == "lan1"
