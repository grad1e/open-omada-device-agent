"""TP-Link Omada ECSP length-prefixed JSON codec (6.2.14.11 family)."""
from __future__ import annotations

import json
import math
import socket
import struct
import time
from enum import IntEnum
from typing import Any, Mapping

from open_omada_device_agent.util.mac_format import to_omada

LENGTH_SIZE = 4
MAX_DISCOVERY_PAYLOAD = 2000
MAX_TCP_PAYLOAD = 8 * 1024 * 1024
# How long a frame may stay half-received before the session is dropped.
MID_FRAME_STALL = 30.0
# A whole frame must arrive in this time, however slowly its bytes come in.
FRAME_DEADLINE = 120.0


class MessageType(IntEnum):
    DISCOVERY = 1
    PRE_ADOPT_REQUEST = 2
    PRE_CONNECT_INFO = 3
    ADOPT_REQUEST = 16
    ADOPT_RESPONSE = 32
    INFORM_REQUEST = 256
    INFORM_RESPONSE = 512
    EVENT_PORTAL_QUERY = 64
    EVENT_PORTAL_AUTH = 128
    EVENT_PORTAL_AUTH_RESPONSE = 352
    NOTIFY_REQUEST = 80
    NOTIFY_REPLY = 144
    SET_REQUEST = 4096
    # A managed AP's reconnect: it asks to keep its session instead of a new
    # negotiation, and gets the full config back (Observed: EAP650, 6.3.0.112).
    REBUILD_REQUEST = 0x9000
    REBUILD_RESPONSE = 0xA000
    SET_RESPONSE = 8192
    FORGET_REQUEST = 16384
    FORGET_RESPONSE = 20480
    INIT_SYNC = 4352
    GET_REQUEST = 24576
    GET_RESPONSE = 28672
    FORGET_REQUEST_NO_RESET = 131072
    FORGET_RESPONSE_NO_RESET = 196608
    PRE_CONNECT_INFO_RESPONSE = 0x100000
    DEVICE_VERIFY_INFO = 0x100001
    DEVICE_VERIFY_RESPONSE = 0x100002
    SYSTEM_VERIFY_RESULT = 0x100003
    DEVICE_NEGOTIATION = 0x100004
    SYSTEM_NEGOTIATION = 0x100005
    INIT_SYNC_RESULT = 0x100006
    NOTIFY_REQUEST_V2 = 0x100007
    NOTIFY_REPLY_V2 = 0x100008
    VERIFY_RESULT_ACK = 0x100009
    INIT_SYNC_RESULT_ACK = 0x10000A
    REPORT = 0x150000
    # Packet capture Download, on the transfer connection (Observed: lab EAP225).
    FILE_TRANSFER_REQUEST_V2 = 0x160000
    FILE_TRANSFER_RESPONSE_V2 = 0x170000


class CipherType(IntEnum):
    SHA256 = 4
    MD5 = 5


def normalize_mac(mac: str) -> str:
    raw = mac.replace("-", "").replace(":", "").lower()
    if len(raw) != 12 or any(c not in "0123456789abcdef" for c in raw):
        raise ValueError(f"invalid MAC address: {mac!r}")
    return ":".join(raw[i : i + 2] for i in range(0, 12, 2))


def build_message(
    *,
    mac: str,
    msg_type: int | MessageType,
    body: Mapping[str, Any] | None = None,
    version: str = "2.3.0",
    ver_cap: int = 2,
    seq: int | None = 1,
    device: str = "ap",
    dest: str | None = None,
    timestamp: int | None = None,
    error: int = 0,
    include_body: bool = True,
) -> dict[str, Any]:
    header: dict[str, Any] = {}
    if seq is not None:
        header["seq"] = int(seq)
    header.update(
        {
            "version": str(version),
            "verCap": int(ver_cap),
            "device": device,
            "mac": to_omada(mac),
            "type": int(msg_type),
            "error": int(error),
        }
    )
    if dest:
        header["dest"] = dest
    if timestamp is not None:
        header["timestamp"] = int(timestamp)

    message: dict[str, Any] = {"header": header}
    if include_body:
        message["body"] = dict(body or {})
    return message


def encode_payload(message: Mapping[str, Any]) -> bytes:
    return json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def encode_frame(message: Mapping[str, Any]) -> bytes:
    payload = encode_payload(message)
    return struct.pack("!I", len(payload)) + payload


def _finite_float(text: str) -> float:
    """Refuse ``Infinity``, ``NaN`` and numbers like ``1e999``: ``int()`` fails on them."""
    value = float(text)
    if not math.isfinite(value):
        raise ValueError(f"ECSP JSON has a number that is not finite: {text}")
    return value


def decode_frame(frame: bytes) -> dict[str, Any]:
    if len(frame) < LENGTH_SIZE:
        raise ValueError("ECSP frame is shorter than its 4-byte length field")
    (declared_len,) = struct.unpack("!I", frame[:4])
    payload = frame[4:]
    if declared_len != len(payload):
        raise ValueError(
            f"ECSP payload length mismatch: declared={declared_len}, actual={len(payload)}"
        )
    obj = json.loads(payload.decode("utf-8"), parse_float=_finite_float, parse_constant=_finite_float)
    if not isinstance(obj, dict):
        raise ValueError("ECSP JSON root is not an object")
    return obj


def recv_exact(
    sock: socket.socket, size: int, *, mid_frame: bool = False, started: float | None = None
) -> bytes:
    """Read exactly ``size`` bytes.

    A timeout before the first byte means "no message yet" and is passed on.
    After that the bytes read so far belong to a frame, and dropping them
    would make the next read take payload bytes for a length. So a timeout
    in the middle of a frame (``mid_frame``, or any byte already read) keeps
    waiting, and gives up only after ``MID_FRAME_STALL`` seconds of silence
    or ``FRAME_DEADLINE`` seconds in total, counted from ``started`` when the
    frame began in an earlier call.
    """
    chunks: list[bytes] = []
    remaining = size
    stalled_since: float | None = None
    if mid_frame and started is None:
        started = time.monotonic()
    while remaining:
        if started is not None and time.monotonic() - started >= FRAME_DEADLINE:
            raise ConnectionError("ECSP TCP peer took too long to send a frame")
        try:
            chunk = sock.recv(remaining)
        except socket.timeout:
            if not chunks and not mid_frame:
                raise
            now = time.monotonic()
            if stalled_since is None:
                stalled_since = now
            elif now - stalled_since >= MID_FRAME_STALL:
                raise ConnectionError("ECSP TCP peer stalled in the middle of a frame") from None
            continue
        if not chunk:
            raise EOFError("ECSP TCP peer closed the connection")
        stalled_since = None
        if started is None:
            started = time.monotonic()
        chunks.append(chunk)
        remaining -= len(chunk)
    if started is not None and time.monotonic() - started >= FRAME_DEADLINE:
        raise ConnectionError("ECSP TCP peer took too long to send a frame")
    return b"".join(chunks)


def recv_tcp_message(sock: socket.socket) -> tuple[dict[str, Any], bytes]:
    prefix = recv_exact(sock, 1)
    started = time.monotonic()  # one deadline for the whole frame
    prefix += recv_exact(sock, LENGTH_SIZE - 1, mid_frame=True, started=started)
    (length,) = struct.unpack("!I", prefix)
    if length <= 0 or length > MAX_TCP_PAYLOAD:
        raise ValueError(f"invalid ECSP TCP payload length: {length}")
    payload = recv_exact(sock, length, mid_frame=True, started=started)
    frame = prefix + payload
    return decode_frame(frame), frame


def send_tcp_message(sock: socket.socket, message: Mapping[str, Any]) -> bytes:
    frame = encode_frame(message)
    sock.sendall(frame)
    return frame


def message_type_name(value: int) -> str:
    try:
        return MessageType(value).name
    except ValueError:
        return f"UNKNOWN({value})"
