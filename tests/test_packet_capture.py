import base64
import hashlib
import io
import socket
import struct
import tarfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.adapters.inbound.ecsp.protocol import (
    MessageType,
    build_message,
    recv_tcp_message,
    send_tcp_message,
)
from open_omada_device_agent.adapters.outbound.openwrt import packet_capture as capture_module
from open_omada_device_agent.adapters.outbound.openwrt.packet_capture import (
    KEEP_SECONDS,
    OpenWrtPacketCapture,
    ssid_interfaces,
    tcpdump_argv,
    trim_pcap,
)
from open_omada_device_agent.adoption_messages import _get_response_body
from open_omada_device_agent.application.commands import ApplyDeviceConfigurationCommand
from open_omada_device_agent.application.configuration import ApplyDeviceConfiguration
from open_omada_device_agent.application.contracts import PlatformCapabilities
from open_omada_device_agent.application.notifications import NOTIFY_SUBJECT_FILE_TRANSFER
from open_omada_device_agent.adapters.outbound.openwrt.command_runner import ReconciliationResult
from open_omada_device_agent.capabilities import ap_components_v2
from open_omada_device_agent.contexts.device.domain import PacketCaptureRequest, TransferChannelRequest
from open_omada_device_agent.file_transfer import FileTransferChannel, file_part, transfer_reply_body

MAC = "02-AA-BB-CC-DD-01"

IW_DEV = """phy#1
\tInterface phy1-ap1
\t\tssid OtherNet
\t\tchannel 36 (5180 MHz), width: 80 MHz, center1: 5210 MHz
\tInterface phy1-ap0
\t\tssid TestNet
\t\tchannel 36 (5180 MHz), width: 80 MHz, center1: 5210 MHz
phy#0
\tInterface phy0-ap0
\t\tssid TestNet
\t\tchannel 11 (2462 MHz), width: 20 MHz, center1: 2462 MHz
"""


def _command(**fields):
    return ApplyDeviceConfigurationCommand(sequence_id=1, config_version=None, config_version_inc=None, **fields)


def _caps(**overrides):
    values = {"platform": "openwrt", "supports_packet_capture": True}
    values.update(overrides)
    return PlatformCapabilities(**values)


def _pcap(*packet_sizes):
    data = struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1)
    for size in packet_sizes:
        data += struct.pack("<IIII", 0, 0, size, size) + b"\x00" * size
    return data


# Parsing (wire shapes Observed: lab EAP225 and Jio, Controller 6.3.0.112)


def test_mapper_reads_a_wireless_capture_start():
    update = parse_config_body(
        {
            "packageCapture": {
                "nid": "n1",
                "captureInfo": {
                    "duration": 10,
                    "totalSize": 1048576,
                    "packageSize": 1000,
                    "interface": "TestNet",
                    "channel": 1,
                },
                "operation": "start",
            }
        }
    )

    assert update.unhandled_keys == ()
    assert update.packet_capture == PacketCaptureRequest(
        operation="start",
        cmd_id="n1",
        duration=10,
        total_size=1048576,
        packet_size=1000,
        interface="TestNet",
        wired=False,
        radio_id=1,
    )


def test_mapper_marks_a_wired_capture_and_reads_stop():
    wired = parse_config_body(
        {"packageCapture": {"nid": "n", "captureInfo": {"interface": "LAN Port", "captureMode": 0}, "operation": "start"}}
    )
    stop = parse_config_body({"packageCapture": {"operation": "stop"}})

    assert wired.packet_capture.wired is True
    assert stop.packet_capture == PacketCaptureRequest(operation="stop")


def test_mapper_refuses_an_unknown_capture_operation():
    with pytest.raises(ValueError):
        parse_config_body({"packageCapture": {"operation": "get"}})


def test_mapper_reads_the_transfer_channel_and_hides_the_token():
    update = parse_config_body({"transferChannel": {"port": 29815, "token": "t0ken"}})

    assert update.unhandled_keys == ()
    assert update.transfer_channel == TransferChannelRequest(port=29815, token="t0ken")
    assert "t0ken" not in repr(update.transfer_channel)
    encrypted = parse_config_body({"transferChannel": {"port": 29815, "token": "t", "aesKey": "k", "iv": "i"}})
    assert encrypted.transfer_channel.encrypted is True
    with pytest.raises(ValueError):
        parse_config_body({"transferChannel": {"port": 0, "token": "t"}})


def test_capture_sets_reach_the_command_ports():
    seen = []

    class Port:
        def reconcile(self, update, capabilities):
            seen.append(update.packet_capture)
            return ReconciliationResult(applied=True, changed=False)

    use_case = ApplyDeviceConfiguration(
        capability_detector=_caps, platform_ports=(), command_ports=(Port(),)
    )
    request = PacketCaptureRequest(operation="stop")
    result = use_case.execute(_command(packet_capture=request))

    assert result.applied
    assert seen == [request]


# Interfaces, tcpdump and pcap size


def test_ssid_interfaces_filters_by_radio():
    assert ssid_interfaces(IW_DEV, "TestNet") == ["phy1-ap0", "phy0-ap0"]
    assert ssid_interfaces(IW_DEV, "TestNet", 1) == ["phy1-ap0"]
    assert ssid_interfaces(IW_DEV, "TestNet", 0) == ["phy0-ap0"]
    assert ssid_interfaces(IW_DEV, "Missing") == []


def test_ssid_interfaces_reads_iw_escapes():
    output = "\tInterface phy1-ap0\n\t\tssid Caf\\xc3\\xa9\\x20\n\t\tchannel 36 (5180 MHz)\n"

    assert ssid_interfaces(output, "Caf\u00e9 ") == ["phy1-ap0"]


def test_tcpdump_argv():
    assert tcpdump_argv("phy1-ap0", Path("/tmp/x.pcap"), 1000) == [
        "tcpdump", "-i", "phy1-ap0", "-s", "1000", "-U", "-Z", "root", "-w", "/tmp/x.pcap",
    ]


def test_trim_pcap_drops_whole_packets_only():
    data = _pcap(100, 100, 100)  # 24 + 3 * 116 = 372 bytes

    assert trim_pcap(data, 1000) == data
    assert trim_pcap(data, 300) == _pcap(100, 100)
    assert trim_pcap(data, 100) == _pcap()


# The capture itself


class FakeProcess:
    def __init__(self, argv, **_):
        self.path = Path(argv[argv.index("-w") + 1])
        self.path.write_bytes(_pcap(60, 60))
        self.returncode = None

    def poll(self):
        return self.returncode

    def terminate(self):
        self.returncode = 0

    def kill(self):
        self.returncode = -9

    def wait(self, timeout=None):
        return self.returncode


def _capture(tmp_path, notes, *, clock=None):
    started = []
    now = clock or [0.0]

    def tick(seconds):
        now[0] += seconds

    port = OpenWrtPacketCapture(
        lambda subject, content: notes.append((subject, content)),
        mac=MAC,
        capture_dir=tmp_path,
        popen=FakeProcess,
        run=lambda *a, **k: SimpleNamespace(stdout=IW_DEV),
        start_thread=started.append,
        clock=lambda: now[0],
        sleep=tick,
        now=lambda: time.struct_time((2026, 12, 12, 8, 24, 0, 5, 346, 0)),
    )
    return port, started, now


def _start(**info):
    return _command(
        packet_capture=PacketCaptureRequest(
            operation="start", cmd_id="n1", duration=2, interface="TestNet", radio_id=1, **info
        )
    )


def test_capture_runs_tcpdump_and_notifies_the_file(tmp_path):
    notes = []
    port, started, _ = _capture(tmp_path, notes)

    result = port.reconcile(_start(), _caps())
    assert result.applied
    assert port.status() == 1
    started[0]()

    assert port.status() == 0
    assert len(notes) == 1
    subject, content = notes[0]
    assert subject == NOTIFY_SUBJECT_FILE_TRANSFER
    info = content["fileInfos"]
    assert content["cmdId"] == "n1" and content["type"] == 1 and content["errCode"] == 0
    assert info["fileName"] == f"{MAC}_2026-12-12-08-24.tgz"
    data = port.file(info["fileName"])
    assert info["fileSize"] == len(data)
    assert info["md5"] == hashlib.md5(data).hexdigest()
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        assert archive.getnames() == [f"{MAC}_2026-12-12-08-24.pcap"]
    assert list(tmp_path.glob("*.pcap")) == []


def test_capture_file_expires_and_only_its_name_is_served(tmp_path):
    notes = []
    port, started, now = _capture(tmp_path, notes)
    port.reconcile(_start(), _caps())
    started[0]()
    name = notes[0][1]["fileInfos"]["fileName"]

    assert port.file("other.tgz") is None
    assert port.file(name) is not None
    now[0] += KEEP_SECONDS + 1
    assert port.file(name) is None


def test_capture_is_refused_when_off_wired_busy_or_unknown_ssid(tmp_path):
    port, started, _ = _capture(tmp_path, [])

    assert not port.reconcile(_start(), _caps(supports_packet_capture=False)).applied
    wired = _command(
        packet_capture=PacketCaptureRequest(operation="start", interface="LAN Port", wired=True)
    )
    assert "wired" in port.reconcile(wired, _caps()).error
    unknown = _command(
        packet_capture=PacketCaptureRequest(operation="start", interface="Missing")
    )
    assert not port.reconcile(unknown, _caps()).applied
    assert port.reconcile(_start(), _caps()).applied
    assert "already running" in port.reconcile(_start(), _caps()).error


def test_stop_ends_the_capture_early(tmp_path, monkeypatch):
    notes = []
    port, started, now = _capture(tmp_path, notes)
    port.reconcile(_start(), _caps())
    port.reconcile(_command(packet_capture=PacketCaptureRequest("stop")), _caps())
    started[0]()

    assert now[0] == 0.0  # no wait: stopped before the first poll
    assert notes[0][1]["errCode"] == 0


def test_failed_capture_notifies_an_error(tmp_path):
    notes = []
    port, started, _ = _capture(tmp_path, notes)

    def broken(*args, **kwargs):
        raise OSError("no tcpdump")

    port._popen = broken
    port.reconcile(_start(), _caps())
    started[0]()

    assert notes[0][1] == {"cmdId": "n1", "type": 1, "errCode": capture_module.CAPTURE_FAILED}
    assert port.status() == 0


# GET pktCapStatus (Observed: EAP225 answers {"status": 1} while capturing)


def test_get_with_a_handler_is_answered():
    request = {"body": {"sequenceId": 7, "pktCapStatus": {"getStatus": 1}}}

    body = _get_response_body(request, handlers={"pktCapStatus": lambda _req: {"status": 1}})

    assert body == {"sequenceId": 7, "errcode": 0, "pktCapStatus": {"status": 1}}
    assert _get_response_body(request)["unsupportedKeys"] == ["pktCapStatus"]


def test_components_follow_the_capability():
    assert "packageCapture" not in ap_components_v2(_caps(supports_packet_capture=False))
    components = ap_components_v2(_caps())
    assert components["packageCapture"] == "1.0"
    assert components["transferChannel"] == "1.0"


# File transfer


def test_file_part_ranges():
    data = b"0123456789"

    assert file_part(data, 0, 9) == data
    assert file_part(data, 8, 9) == b"89"
    assert file_part(data, 10, 9) == b""  # an empty last part
    assert file_part(data, 0, 10) is None
    assert file_part(data, -1, 3) is None
    assert file_part(None, 0, 1) is None


def test_transfer_reply_for_an_unknown_file_fails():
    body = transfer_reply_body(
        {"fileTransfer": {"fileName": "x.tgz", "startIndex": 0, "endIndex": 1, "partition": 0}},
        lambda name: None,
    )

    assert body["fileTransfer"]["errCode"] == -1
    assert body["fileTransfer"]["data"] == ""


def _channel(controller_sock, files, **overrides):
    values = dict(
        mac=MAC,
        version="2.3.0",
        ver_cap=2,
        controller=lambda: ("192.0.2.10", "cid"),
        files=files,
        connect=lambda *a, **k: controller_sock,
        start_thread=lambda target: threading.Thread(target=target, daemon=True).start(),
        idle_timeout=2.0,
    )
    values.update(overrides)
    return FileTransferChannel(**values)


def _set(token="t0ken", **extra):
    return _command(
        transfer_channel=TransferChannelRequest(port=29815, token=token, **extra)
    )


def test_transfer_connects_before_the_set_is_answered_and_sends_parts():
    agent_end, controller_end = socket.socketpair()
    controller_end.settimeout(5)
    data = bytes(range(256)) * 5
    received = {}

    def controller():
        message, _ = recv_tcp_message(controller_end)
        received["pre"] = message
        send_tcp_message(
            controller_end,
            build_message(mac=MAC, msg_type=MessageType.PRE_CONNECT_INFO_RESPONSE, body={"errCode": 0}),
        )

    thread = threading.Thread(target=controller)
    thread.start()
    result = _channel(agent_end, {"cap.tgz": data}.get).reconcile(_set(), _caps())
    thread.join()

    assert result.applied
    assert received["pre"]["header"]["type"] == int(MessageType.PRE_CONNECT_INFO)
    assert received["pre"]["body"] == {"token": "t0ken"}

    parts = []
    for partition, (start, end) in enumerate([(0, 1023), (1024, 1279)]):
        send_tcp_message(
            controller_end,
            build_message(
                mac=MAC,
                msg_type=MessageType.FILE_TRANSFER_REQUEST_V2,
                body={"fileTransfer": {"fileName": "cap.tgz", "filePath": "/tmp/x", "startIndex": start,
                                       "endIndex": end, "partition": partition}},
            ),
        )
        reply, _ = recv_tcp_message(controller_end)
        assert reply["header"]["type"] == int(MessageType.FILE_TRANSFER_RESPONSE_V2)
        info = reply["body"]["fileTransfer"]
        assert (info["partition"], info["errCode"], info["fileType"]) == (partition, 0, "tgz")
        parts.append(base64.b64decode(info["data"]))
    controller_end.close()

    assert b"".join(parts) == data


def test_transfer_refused_token_fails_the_set():
    agent_end, controller_end = socket.socketpair()
    controller_end.settimeout(5)

    def controller():
        recv_tcp_message(controller_end)
        send_tcp_message(
            controller_end,
            build_message(mac=MAC, msg_type=MessageType.PRE_CONNECT_INFO_RESPONSE, body={"errCode": -25001}),
        )

    thread = threading.Thread(target=controller)
    thread.start()
    result = _channel(agent_end, lambda name: None).reconcile(_set(), _caps())
    thread.join()

    assert not result.applied
    assert "t0ken" not in (result.error or "")


def test_transfer_is_refused_when_encrypted_off_or_without_a_controller():
    never = _channel(None, lambda name: None, connect=lambda *a, **k: pytest.fail("connected"))

    assert not never.reconcile(_set(encrypted=True), _caps()).applied
    assert not never.reconcile(_set(), _caps(supports_packet_capture=False)).applied
    assert not _channel(None, lambda n: None, controller=lambda: None).reconcile(_set(), _caps()).applied
