import hashlib
import struct
import unittest

from open_omada_device_agent.adapters.inbound.ecsp.crypto import calculate_md5_mode_auth
from open_omada_device_agent.adapters.inbound.ecsp.protocol import (
    MessageType,
    build_message,
    decode_frame,
    encode_frame,
)


class EcspCodecTests(unittest.TestCase):
    def test_length_prefixed_json_round_trip(self):
        msg = build_message(
            mac="02:11:22:33:44:55",
            msg_type=MessageType.DISCOVERY,
            body={"deviceInfo": {"isFactory": True}},
            version="2.3.0",
            ver_cap=2,
        )
        self.assertEqual(msg["header"]["mac"], "02-11-22-33-44-55")
        frame = encode_frame(msg)
        declared = struct.unpack("!I", frame[:4])[0]
        self.assertEqual(declared, len(frame) - 4)
        self.assertEqual(decode_frame(frame), msg)

    def test_message_types(self):
        self.assertEqual(int(MessageType.DISCOVERY), 1)
        self.assertEqual(int(MessageType.EVENT_PORTAL_QUERY), 64)
        self.assertEqual(int(MessageType.EVENT_PORTAL_AUTH), 128)
        self.assertEqual(int(MessageType.EVENT_PORTAL_AUTH_RESPONSE), 352)
        self.assertEqual(int(MessageType.INFORM_REQUEST), 256)
        self.assertEqual(int(MessageType.GET_REQUEST), 24576)
        self.assertEqual(int(MessageType.GET_RESPONSE), 28672)
        self.assertEqual(int(MessageType.PRE_CONNECT_INFO_RESPONSE), 0x100000)
        self.assertEqual(int(MessageType.DEVICE_VERIFY_INFO), 0x100001)
        self.assertEqual(int(MessageType.SYSTEM_VERIFY_RESULT), 0x100003)
        self.assertEqual(int(MessageType.REPORT), 0x150000)

    def test_legacy_auth_matches_java_algorithm_shape(self):
        user = "lab"
        password = "test-password"
        key = "12345678-1234-1234-1234-123456789abc"
        md5pwd = hashlib.md5(password.encode()).hexdigest().upper()
        first = hashlib.sha256((user + md5pwd).encode()).hexdigest().upper()
        expected = hashlib.sha256((first + key).encode()).hexdigest().upper()
        self.assertEqual(calculate_md5_mode_auth(user, password, key), expected)


if __name__ == "__main__":
    unittest.main()


def _socket_pair(timeout):
    import socket

    receiver, sender = socket.socketpair()
    receiver.settimeout(timeout)
    return receiver, sender


def test_timeout_before_a_frame_starts_means_no_message():
    import socket

    import pytest

    from open_omada_device_agent.adapters.inbound.ecsp.protocol import recv_tcp_message

    receiver, sender = _socket_pair(0.01)
    try:
        with pytest.raises(socket.timeout):
            recv_tcp_message(receiver)
    finally:
        receiver.close()
        sender.close()


def test_frame_that_arrives_in_pieces_across_timeouts_is_read_whole():
    import threading
    import time

    from open_omada_device_agent.adapters.inbound.ecsp.protocol import (
        encode_frame,
        recv_tcp_message,
    )

    message = {"header": {"type": 4096, "seq": 1}, "body": {"sequenceId": 2}}
    frame = encode_frame(message)
    receiver, sender = _socket_pair(0.02)

    def send_slowly():
        for part in (frame[:2], frame[2:10], frame[10:]):
            sender.sendall(part)
            time.sleep(0.08)  # longer than the read timeout

    thread = threading.Thread(target=send_slowly)
    thread.start()
    try:
        decoded, raw = recv_tcp_message(receiver)
    finally:
        thread.join()
        receiver.close()
        sender.close()

    assert decoded == message
    assert raw == frame


def test_frame_that_never_completes_ends_the_session(monkeypatch):
    import pytest

    from open_omada_device_agent.adapters.inbound.ecsp import protocol

    monkeypatch.setattr(protocol, "MID_FRAME_STALL", 0.05)
    receiver, sender = _socket_pair(0.01)
    sender.sendall(protocol.encode_frame({"header": {}})[:6])
    try:
        with pytest.raises(ConnectionError):
            protocol.recv_tcp_message(receiver)
    finally:
        receiver.close()
        sender.close()


def test_numbers_that_are_not_finite_are_refused():
    import struct

    import pytest

    from open_omada_device_agent.adapters.inbound.ecsp.protocol import decode_frame

    for number in (b"1e999", b"-1e999", b"Infinity", b"NaN"):
        payload = b'{"body": {"adoptPort": ' + number + b"}}"
        with pytest.raises(ValueError):
            decode_frame(struct.pack("!I", len(payload)) + payload)


def test_frame_sent_a_byte_at_a_time_ends_at_the_deadline(monkeypatch):
    import pytest

    from open_omada_device_agent.adapters.inbound.ecsp import protocol

    class Trickle:
        def recv(self, _size):
            clock[0] += 10
            return b"x"

    clock = [0.0]
    monkeypatch.setattr(protocol.time, "monotonic", lambda: clock[0])
    with pytest.raises(ConnectionError, match="too long"):
        protocol.recv_exact(Trickle(), 1000)
    assert clock[0] <= protocol.FRAME_DEADLINE + 10


def test_length_and_payload_share_one_deadline(monkeypatch):
    import pytest

    from open_omada_device_agent.adapters.inbound.ecsp import protocol

    class Slow:
        sent = 0

        def recv(self, size):
            clock[0] += 28
            self.sent += 1
            return struct.pack("!I", 1000)[self.sent - 1:self.sent] if self.sent <= 4 else b"x"

    clock = [0.0]
    monkeypatch.setattr(protocol.time, "monotonic", lambda: clock[0])
    with pytest.raises(ConnectionError, match="too long"):
        protocol.recv_tcp_message(Slow())
    assert clock[0] <= protocol.FRAME_DEADLINE + 2 * 28


def test_other_messages_do_not_hold_up_the_session_for_ever(monkeypatch):
    import pytest

    from open_omada_device_agent import adoption_handlers
    from open_omada_device_agent.adapters.inbound.ecsp.protocol import MessageType

    clock = [0.0]

    def other(_sock):
        clock[0] += 10
        return {"header": {"type": int(MessageType.INFORM_RESPONSE)}}, b""

    monkeypatch.setattr(adoption_handlers, "recv_tcp_message", other)
    monkeypatch.setattr(adoption_handlers.time, "monotonic", lambda: clock[0])
    with pytest.raises(TimeoutError):
        adoption_handlers._recv_until(None, MessageType.VERIFY_RESULT_ACK, dump_json=False)
    assert clock[0] == adoption_handlers.EXPECTED_MESSAGE_SECONDS


def test_a_frame_that_ends_after_its_deadline_is_not_used(monkeypatch):
    import pytest

    from open_omada_device_agent.adapters.inbound.ecsp import protocol

    class LateEnd:
        def recv(self, size):
            clock[0] += protocol.FRAME_DEADLINE + 1
            return b"x" * size

    clock = [0.0]
    monkeypatch.setattr(protocol.time, "monotonic", lambda: clock[0])
    with pytest.raises(ConnectionError, match="too long"):
        protocol.recv_exact(LateEnd(), 4, mid_frame=True)


def test_the_expected_message_is_not_used_when_it_is_late(monkeypatch):
    import pytest

    from open_omada_device_agent import adoption_handlers
    from open_omada_device_agent.adapters.inbound.ecsp.protocol import MessageType

    clock = [0.0]

    def late(_sock):
        clock[0] += adoption_handlers.EXPECTED_MESSAGE_SECONDS + 1
        return {"header": {"type": int(MessageType.VERIFY_RESULT_ACK)}}, b""

    monkeypatch.setattr(adoption_handlers, "recv_tcp_message", late)
    monkeypatch.setattr(adoption_handlers.time, "monotonic", lambda: clock[0])
    with pytest.raises(TimeoutError):
        adoption_handlers._recv_until(None, MessageType.VERIFY_RESULT_ACK, dump_json=False)
