"""DHCP Option 82 on SSIDs: settings, the frame change and the relay loop."""
import json
import struct

from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.adapters.outbound.openwrt.command_runner import CommandResult
from open_omada_device_agent.adapters.outbound.openwrt.dhcp_option82 import (
    DhcpOption82Relay,
    Option82Spec,
    _checksum,
    alive_script,
    build_drop_table,
    build_option82,
    insert_option82,
    parse_option82_sections,
)
from open_omada_device_agent.adapters.outbound.openwrt.uci import validate_update
from open_omada_device_agent.application.contracts import PlatformCapabilities
from open_omada_device_agent.contexts.wireless.domain import RadioBand

CLIENT = bytes.fromhex("02aabbccdd01")
RADIO = "02:aa:bb:cc:dd:10"
ETHERNET = "02-AA-BB-CC-DD-20"
CAPTURED = {"option82En": True, "option82Format": 0, "delimiter": ":", "circuitId": [4], "remoteId": [2], "siteName": "Default"}


def _caps(on=True):
    return PlatformCapabilities(
        platform="openwrt",
        radio_bands=(RadioBand.TWO_G,),
        max_ssids=4,
        supports_wlan_config=True,
        supports_wpa2_psk=True,
        supports_ssid_vlan=True,
        supports_option82=on,
    )


def _errors(on, option82):
    item = {"index": 1, "ssidName": "lab", "pskKey": "network-passphrase", "dhcpOp82": option82}
    return validate_update(parse_config_body({"ssid_2G": {"radioId": 0, "ssid": [item]}}), _caps(on))


def test_captured_settings_are_accepted_with_the_switch_on():
    assert _errors(True, CAPTURED) == ()


def test_refused_while_the_switch_is_off():
    assert "DHCP Option 82 is off on this AP (OMADA_CAP_OPTION82=false)" in _errors(False, CAPTURED)


def test_option_off_is_accepted_with_the_switch_off():
    assert _errors(False, {**CAPTURED, "option82En": False}) == ()


def test_binary_format_and_ssid_type_are_refused():
    assert "DHCP Option 82 binary format is not implemented" in _errors(True, {**CAPTURED, "option82Format": 1})
    assert "DHCP Option 82 field SSID Type is not implemented" in _errors(True, {**CAPTURED, "circuitId": [3]})
    assert any("not known" in error for error in _errors(True, {**CAPTURED, "remoteId": [9]}))


def test_option_carries_the_fields_in_order():
    spec = Option82Spec(circuit=(4, 6), remote=(2,), delimiter=":", site="Default", ssid="lab-ssid")
    option = build_option82(spec, radio_mac=RADIO, ethernet_mac=ETHERNET)
    assert option == bytes((82, 2 + 16 + 2 + 17)) + b"\x01\x10lab-ssid:Default" + b"\x02\x1102-AA-BB-CC-DD-10"


def test_vlan_and_ethernet_mac_fields():
    spec = Option82Spec(circuit=(1, 5), delimiter="|", vlan=20)
    assert build_option82(spec, radio_mac=RADIO, ethernet_mac=ETHERNET) == bytes((82, 22, 1, 20)) + b"20|02-AA-BB-CC-DD-20"


def test_no_fields_gives_no_option():
    assert build_option82(Option82Spec(), radio_mac=RADIO, ethernet_mac=ETHERNET) is None


def _discover(extra_options=b""):
    bootp = bytearray(236)
    bootp[0] = 1  # BOOTREQUEST
    bootp[1], bootp[2] = 1, 6
    bootp[28:34] = CLIENT
    options = b"\x35\x01\x01" + extra_options + b"\x37\x03\x01\x03\x06\xff"
    payload = bytes(bootp) + b"\x63\x82\x53\x63" + options + b"\x00" * 20
    udp = struct.pack("!HHHH", 68, 67, 8 + len(payload), 0) + payload
    ip = bytearray(struct.pack("!BBHHHBBH4s4s", 0x45, 0, 20 + len(udp), 1, 0, 64, 17, 0, bytes(4), b"\xff" * 4))
    struct.pack_into("!H", ip, 10, _checksum(bytes(ip)))
    return b"\xff" * 6 + CLIENT + b"\x08\x00" + bytes(ip) + udp


def _options(frame):
    ihl = (frame[14] & 0x0F) * 4
    return frame[14 + ihl + 8 + 240 :]


def test_insert_adds_option_82_last_and_fixes_lengths_and_checksums():
    option = bytes((82, 5, 1, 3)) + b"lab"
    frame = insert_option82(_discover(), option)
    assert frame is not None
    options = _options(frame)
    assert options.startswith(b"\x35\x01\x01\x37\x03\x01\x03\x06" + option + b"\xff")
    ip = frame[14:34]
    assert _checksum(ip) == 0
    assert struct.unpack("!H", ip[2:4])[0] == len(frame) - 14
    udp = frame[34:]
    assert struct.unpack("!H", udp[4:6])[0] == len(udp)
    pseudo = ip[12:20] + struct.pack("!BBH", 0, 17, len(udp))
    assert _checksum(pseudo + udp) == 0
    assert len(udp) - 8 >= 300


def test_insert_replaces_an_option_82_the_client_sent():
    frame = insert_option82(_discover(b"\x52\x03\x01\x01x"), bytes((82, 3, 1, 1)) + b"y")
    options = _options(frame)
    assert options.count(b"\x52") == 1
    assert b"\x52\x03\x01\x01y\xff" in options


def test_insert_leaves_other_frames_alone():
    discover = _discover()
    not_dhcp = discover[:36] + b"\x00\x44" + discover[38:]  # UDP to port 68
    assert insert_option82(not_dhcp, b"\x52\x00") is None
    assert insert_option82(discover[:100], b"\x52\x00") is None


def test_sections_are_read_back_from_uci():
    show = "\n".join(
        [
            "wireless.openomada_2g_1=wifi-iface",
            "wireless.openomada_2g_1.ssid='lab'",
            "wireless.openomada_2g_1.openomada_opt82_circuit='4'",
            "wireless.openomada_2g_1.openomada_opt82_remote='2'",
            "wireless.openomada_2g_1.openomada_opt82_delim=':'",
            "wireless.openomada_2g_1.openomada_opt82_site='Default'",
            "wireless.openomada_2g_1.openomada_opt82_vlan='1'",
            "wireless.openomada_2g_2=wifi-iface",
            "wireless.openomada_2g_2.ssid='off'",
            "wireless.openomada_2g_2.disabled='1'",
            "wireless.openomada_2g_2.openomada_opt82_circuit='4'",
        ]
    )
    assert parse_option82_sections(show) == {
        "openomada_2g_1": Option82Spec(circuit=(4,), remote=(2,), delimiter=":", site="Default", vlan=1, ssid="lab")
    }


def test_drop_table_and_alive_set():
    table = build_drop_table(("phy0-ap1", "bad name"))
    assert 'hook ingress device "phy0-ap1"' in table
    assert "iifname @alive ip protocol udp udp dport 67 drop" in table
    assert "bad name" not in table
    assert build_drop_table(()) is None
    assert alive_script(("phy0-ap1",)) == (
        "flush set netdev openomada_opt82 alive\n"
        'add element netdev openomada_opt82 alive { "phy0-ap1" timeout 30s }\n'
    )


class FakeRunner:
    def __init__(self, uci):
        self.uci = uci
        self.scripts = []

    def run(self, args, input_text=None, **_):
        if args[:2] == ["uci", "-q"]:
            return CommandResult(0, self.uci)
        if args[0] == "ubus":
            status = {"radio0": {"interfaces": [{"section": "openomada_2g_1", "ifname": "phy0-ap1"}]}}
            return CommandResult(0, json.dumps(status))
        if args[0] == "nft":
            self.scripts.append(input_text)
            return CommandResult(0)
        return CommandResult(1)


class FakeSocket:
    def __init__(self):
        self.sent = []

    def send(self, data):
        self.sent.append(data)

    def close(self):
        pass


def _sys_net(tmp_path):
    (tmp_path / "br-lan").mkdir()
    iface = tmp_path / "phy0-ap1"
    iface.mkdir()
    (iface / "address").write_text(RADIO + "\n")
    (iface / "master").symlink_to(tmp_path / "br-lan")
    return tmp_path


def test_relay_follows_settings_and_sends_through_the_bridge(tmp_path):
    uci = "\n".join(
        [
            "wireless.openomada_2g_1.ssid='lab'",
            "wireless.openomada_2g_1.openomada_opt82_circuit='4'",
            "wireless.openomada_2g_1.openomada_opt82_remote='2'",
            "wireless.openomada_2g_1.openomada_opt82_delim=':'",
        ]
    )
    runner = FakeRunner(uci)
    opened = {}
    sender = FakeSocket()
    relay = DhcpOption82Relay(
        ETHERNET,
        runner=runner,
        sys_net=_sys_net(tmp_path),
        open_socket=lambda name: opened.setdefault(name, FakeSocket()),
        open_sender=lambda name: sender if name == "br-lan" else None,
    )
    relay.sync()
    assert list(opened) == ["phy0-ap1"]
    assert 'device "phy0-ap1"' in runner.scripts[0]
    assert '"phy0-ap1" timeout 30s' in runner.scripts[1]

    relay.sync()
    assert len(runner.scripts) == 3  # table unchanged: only the alive set again

    tap = relay._taps["phy0-ap1"]
    assert relay.relay(tap, _discover()) == 1
    options = _options(sender.sent[0])
    assert b"\x52\x18\x01\x03lab\x02\x1102-AA-BB-CC-DD-10\xff" in options


def test_relay_removes_the_table_when_option_82_goes_away(tmp_path):
    runner = FakeRunner("wireless.openomada_2g_1.openomada_opt82_circuit='4'\nwireless.openomada_2g_1.ssid='lab'")
    relay = DhcpOption82Relay(ETHERNET, runner=runner, sys_net=_sys_net(tmp_path), open_socket=lambda name: FakeSocket())
    relay.sync()
    runner.uci = "wireless.openomada_2g_1.ssid='lab'"
    relay.sync()
    assert relay._taps == {}
    assert runner.scripts[-1].endswith("delete table netdev openomada_opt82\n")


def test_portal_ssid_with_option_82_is_refused():
    item = {"index": 1, "ssidName": "lab", "dhcpOp82": CAPTURED, "portal": True}
    errors = validate_update(parse_config_body({"ssid_2G": {"radioId": 0, "ssid": [item]}}), _caps(True))
    assert "DHCP Option 82 on a portal SSID is not implemented" in errors


def test_relay_opens_again_and_reloads_after_the_interface_is_made_again(tmp_path):
    runner = FakeRunner("wireless.openomada_2g_1.openomada_opt82_circuit='4'\nwireless.openomada_2g_1.ssid='lab'")
    sys_net = _sys_net(tmp_path)
    (sys_net / "phy0-ap1" / "ifindex").write_text("11\n")
    opened = []
    relay = DhcpOption82Relay(
        ETHERNET, runner=runner, sys_net=sys_net, open_socket=lambda name: opened.append(name) or FakeSocket()
    )
    relay.sync()
    relay.sync()
    assert opened == ["phy0-ap1"]
    tables = [script for script in runner.scripts if "hook ingress" in script]
    assert len(tables) == 1

    (sys_net / "phy0-ap1" / "ifindex").write_text("15\n")  # wifi reload
    relay.sync()
    assert opened == ["phy0-ap1", "phy0-ap1"]
    assert len([script for script in runner.scripts if "hook ingress" in script]) == 2


def test_a_client_on_its_own_vlan_sends_that_vlan(tmp_path):
    sys_net = _sys_net(tmp_path)
    (sys_net / "br-ovlan20").mkdir()
    vlan = sys_net / "phy0-ap1.20"
    vlan.mkdir()
    (vlan / "address").write_text(RADIO + "\n")
    (vlan / "master").symlink_to(sys_net / "br-ovlan20")
    runner = FakeRunner("wireless.openomada_2g_1.openomada_opt82_circuit='1'\nwireless.openomada_2g_1.ssid='lab'")
    relay = DhcpOption82Relay(ETHERNET, runner=runner, sys_net=sys_net, open_socket=lambda name: FakeSocket())
    relay.sync()

    assert relay._taps["phy0-ap1"].option == b"\x52\x03\x01\x011"
    assert relay._taps["phy0-ap1.20"].option == b"\x52\x04\x01\x0220"
    assert relay._taps["phy0-ap1.20"].bridge == "br-ovlan20"
