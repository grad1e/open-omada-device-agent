"""Guest Network SSIDs (ssidIsolation) keep their clients off the LAN."""
from dataclasses import replace

from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.adapters.outbound.openwrt.client_observations import client_stats_payload
from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.adapters.outbound.openwrt.guest_network import (
    GuestNetworkFilter,
    build_guest_table,
    guest_ifname,
    is_guest_ifname,
)
from open_omada_device_agent.adapters.outbound.openwrt.uci import build_uci_batch
from open_omada_device_agent.application.contracts import PlatformCapabilities
from open_omada_device_agent.contexts.clients.domain import WirelessClientState
from open_omada_device_agent.contexts.wireless.domain import RadioBand


def _caps(guest=True):
    return PlatformCapabilities(
        platform="openwrt",
        radio_bands=(RadioBand.TWO_G, RadioBand.FIVE_G),
        max_ssids=4,
        supports_wlan_config=True,
        supports_guest_network=guest,
    )


def _update(isolation):
    item = {"index": 1, "ssidName": "lab-guest", "securityMode": 0, "ssidIsolation": isolation}
    return parse_config_body(
        {
            "ssid_2G": {"radioId": 0, "ssid": [dict(item)]},
            "ssid_5G": {"radioId": 1, "ssid": [dict(item)]},
        }
    )


def test_guest_ifname():
    assert guest_ifname("openomada_5g_1") == "omguest5g1"
    assert guest_ifname("openomada_5g2_12") == "omguest5g212"
    assert guest_ifname("openomada_") is None
    assert guest_ifname("openomada_5g2_123456") is None  # over 15 characters
    assert is_guest_ifname("omguest2g1") and not is_guest_ifname("phy0-ap0") and not is_guest_ifname(None)


def test_guest_ssid_gets_fixed_ifname_and_isolation():
    batch = build_uci_batch(_update(True), _caps())
    assert "set wireless.openomada_2g_1.ifname='omguest2g1'" in batch
    assert "set wireless.openomada_5g_1.ifname='omguest5g1'" in batch
    assert "set wireless.openomada_5g_1.isolate='1'" in batch


def test_no_ifname_without_guest_or_capability():
    assert not [line for line in build_uci_batch(_update(False), _caps()) if ".ifname=" in line]
    batch = build_uci_batch(_update(True), _caps(guest=False))
    assert not [line for line in batch if ".ifname=" in line]
    assert "set wireless.openomada_5g_1.isolate='1'" in batch


def test_table_drops_private_but_allows_dns_and_dhcp():
    table = build_guest_table(["omguest2g1", "omguest5g1"])
    assert 'devices = { "omguest2g1", "omguest5g1" }' in table
    assert table.index("udp dport { 53, 67, 547 } accept") < table.index("ip daddr")
    assert "ip daddr { 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 169.254.0.0/16 } drop" in table
    assert "ip6 daddr fc00::/7 drop" in table


def test_table_blocks_link_local_tcp_and_udp_but_not_icmpv6():
    # A guest on the LAN bridge could reach the AP's LuCI or SSH, or LAN hosts,
    # at their fe80:: addresses. ICMPv6 must pass for neighbour discovery.
    table = build_guest_table(["omguest5g1"])
    assert "meta l4proto { tcp, udp } ip6 daddr fe80::/10 drop" in table
    assert "icmpv6" not in table


class _Runner:
    def __init__(self, rc=0):
        self.rc = rc
        self.scripts = []

    def run(self, args, *, input_text=None):
        self.scripts.append(input_text)
        return CommandResult(self.rc, "", "err" if self.rc else "")


def _iface(root, name, index):
    (root / name).mkdir(exist_ok=True)
    (root / name / "ifindex").write_text(f"{index}\n")


def test_filter_follows_interfaces(tmp_path):
    _iface(tmp_path, "phy0-ap0", 5)
    runner = _Runner()
    guest = GuestNetworkFilter(runner=runner, sys_net=tmp_path)

    assert guest.sync()  # first run clears any old table
    assert "delete table netdev openomada_guest" in runner.scripts[-1]
    assert not guest.sync()

    _iface(tmp_path, "omguest5g1", 9)
    assert guest.sync()
    assert '"omguest5g1"' in runner.scripts[-1]
    assert not guest.sync()

    # A Wi-Fi reload recreates the interface with a new ifindex.
    _iface(tmp_path, "omguest5g1", 12)
    assert guest.sync()


def test_filter_retries_after_failed_load(tmp_path):
    _iface(tmp_path, "omguest2g1", 7)
    runner = _Runner(rc=1)
    guest = GuestNetworkFilter(runner=runner, sys_net=tmp_path)
    assert not guest.sync()
    runner.rc = 0
    assert guest.sync()


def test_client_guest_flag():
    client = WirelessClientState(mac="02:aa:bb:cc:dd:01", ssid="lab-guest")
    assert "guest" not in client_stats_payload((client,))[0]
    assert client_stats_payload((replace(client, guest=True),))[0]["guest"] == 1
    assert client_stats_payload((replace(client, guest=False),))[0]["guest"] == 0
