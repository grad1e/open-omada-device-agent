import json

from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.adapters.outbound.openwrt.lan_multicast import (
    LanMulticastStats,
    build_lan_multicast_table,
)


class _Runner:
    def __init__(self, *, load_ok: bool = True, counters: dict[str, int] | None = None) -> None:
        self.calls: list[tuple[tuple[str, ...], str | None]] = []
        self.load_ok = load_ok
        self.counters = counters or {}

    def run(self, args, *, input_text=None):
        args = tuple(args)
        self.calls.append((args, input_text))
        if args == ("nft", "-f", "-"):
            return CommandResult(0 if self.load_ok else 1, "", "" if self.load_ok else "Error: no such device")
        if args[:3] == ("nft", "-j", "list"):
            items = [{"metainfo": {"version": "1.1.6"}}] + [
                {"counter": {"family": "netdev", "name": name, "packets": packets, "bytes": packets * 60}}
                for name, packets in self.counters.items()
            ]
            return CommandResult(0, json.dumps({"nftables": items}), "")
        return CommandResult(1, "", "")

    def loads(self) -> list[str]:
        return [text or "" for args, text in self.calls if args == ("nft", "-f", "-")]


def test_table_counts_only_and_hooks_the_uplink_port() -> None:
    table = build_lan_multicast_table("lan1")

    assert 'hook ingress device "lan1"' in table
    assert "drop" not in table
    assert "meta pkttype != { broadcast, multicast } accept" in table
    assert "ether type arp counter name m_arp accept" in table


def test_link_local_frames_are_not_counted() -> None:
    table = build_lan_multicast_table("lan1")

    skip = table.index("ether daddr 01:80:c2:00:00:00-01:80:c2:00:00:0f accept")
    assert skip < table.index("counter name m_arp")
    assert "counter" not in table.splitlines()[table[:skip].count("\n")]


def test_reports_the_counts_in_the_eap_layout() -> None:
    runner = _Runner(counters={"m_arp": 25, "m_v4_igmp": 16, "m_v6_nsna": 27, "m_other_bcast": 335})

    item = LanMulticastStats(lambda: "lan1", runner).inform_item()

    assert item == {
        "ARP": 25,
        "IPV4": {"IGMP": 16, "MDNS": 0, "SSDP": 0, "DHCP": 0},
        "IPV6": {"MLD": 0, "MDNS": 0, "SSDP": 0, "NS/NA": 27, "RS/RA": 0, "REDIRECT": 0, "DHCPv6": 0},
        "other_bcast": 335,
        "other_mcast": 0,
    }


def test_loads_the_table_once_and_again_when_the_uplink_moves() -> None:
    runner = _Runner()
    port = ["lan1"]
    stats = LanMulticastStats(lambda: port[0], runner)

    stats.inform_item()
    stats.inform_item()
    assert len(runner.loads()) == 1

    port[0] = "lan2"
    stats.inform_item()
    assert len(runner.loads()) == 2
    assert 'device "lan2"' in runner.loads()[1]


def test_a_failed_load_is_not_retried_every_inform() -> None:
    runner = _Runner(load_ok=False)
    stats = LanMulticastStats(lambda: "lan1", runner)

    assert stats.inform_item() is None
    assert stats.inform_item() is None
    assert len(runner.loads()) == 1


def test_no_uplink_or_an_odd_port_name_loads_nothing() -> None:
    runner = _Runner()

    assert LanMulticastStats(lambda: None, runner).inform_item() is None
    assert LanMulticastStats(lambda: 'lan1"; flush ruleset', runner).inform_item() is None
    assert runner.calls == []
