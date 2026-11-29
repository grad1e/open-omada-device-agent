"""A malformed DHCP frame must not raise in the snooper."""
import ipaddress
import struct

from open_omada_device_agent.adapters.outbound.openwrt.client_snoop import parse_frame


def test_dhcp_frame_with_an_empty_message_type_option_is_ignored():
    client = bytes.fromhex("02aabbccdd01")
    fixed = struct.pack("!BBBBIHH4s4s4s4s", 1, 1, 6, 0, 1, 0, 0x8000, *(b"\0" * 4,) * 4)
    body = fixed + client + b"\0" * 10 + b"\0" * 192 + b"\x63\x82\x53\x63" + bytes([53, 0]) + b"\xff"
    udp = struct.pack("!HHHH", 68, 67, 8 + len(body), 0) + body
    ip = struct.pack(
        "!BBHHHBBH4s4s", 0x45, 0, 20 + len(udp), 0, 0, 64, 17, 0,
        ipaddress.IPv4Address("0.0.0.0").packed, ipaddress.IPv4Address("255.255.255.255").packed,
    )
    frame = b"\xff" * 6 + client + struct.pack("!H", 0x0800) + ip + udp

    assert parse_frame(frame) == ()
