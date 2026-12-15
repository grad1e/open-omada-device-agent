"""RADIUS packets (RFC 2865, 2868 and 3579): only what local_radius.py needs."""
from __future__ import annotations

import hashlib
import hmac
from collections.abc import Iterable

ACCESS_REQUEST = 1
ACCESS_ACCEPT = 2

USER_NAME = 1
USER_PASSWORD = 2
NAS_IP_ADDRESS = 4
CALLING_STATION_ID = 31
TUNNEL_TYPE = 64
TUNNEL_MEDIUM_TYPE = 65
EAP_MESSAGE = 79
MESSAGE_AUTHENTICATOR = 80
TUNNEL_PRIVATE_GROUP_ID = 81
VLAN_ATTRIBUTES = (TUNNEL_TYPE, TUNNEL_MEDIUM_TYPE, TUNNEL_PRIVATE_GROUP_ID)

HEADER_BYTES = 20
MAX_PACKET_BYTES = 4096

Attributes = list[tuple[int, bytes]]


class InvalidRadiusPacket(ValueError):
    pass


def parse(packet: bytes) -> tuple[int, int, bytes, Attributes]:
    """``(code, id, authenticator, attributes)``. Bytes after the length are padding."""
    if len(packet) < HEADER_BYTES:
        raise InvalidRadiusPacket("too short")
    length = int.from_bytes(packet[2:4], "big")
    if not HEADER_BYTES <= length <= min(len(packet), MAX_PACKET_BYTES):
        raise InvalidRadiusPacket("wrong length")
    attributes: Attributes = []
    at = HEADER_BYTES
    while at < length:
        size = packet[at + 1] if at + 1 < length else 0
        if size < 2 or at + size > length:
            raise InvalidRadiusPacket("wrong attribute length")
        attributes.append((packet[at], packet[at + 2:at + size]))
        at += size
    return packet[0], packet[1], packet[4:HEADER_BYTES], attributes


def _build(code: int, identifier: int, authenticator: bytes, attributes: Attributes) -> bytes:
    body = b"".join(bytes((kind, len(value) + 2)) + value for kind, value in attributes)
    length = HEADER_BYTES + len(body)
    if length > MAX_PACKET_BYTES:
        raise InvalidRadiusPacket("too long")
    return bytes((code, identifier)) + length.to_bytes(2, "big") + authenticator + body


def _with_message_authenticator(
    code: int, identifier: int, authenticator: bytes, attributes: Attributes, secret: bytes
) -> Attributes:
    """The attributes with each Message-Authenticator calculated again, if there is one."""
    if not any(kind == MESSAGE_AUTHENTICATOR for kind, _ in attributes):
        return attributes
    zeroed = [(kind, bytes(16) if kind == MESSAGE_AUTHENTICATOR else value) for kind, value in attributes]
    digest = hmac.new(secret, _build(code, identifier, authenticator, zeroed), hashlib.md5).digest()
    return [(kind, digest if kind == MESSAGE_AUTHENTICATOR else value) for kind, value in attributes]


def build_request(identifier: int, authenticator: bytes, attributes: Attributes, secret: bytes) -> bytes:
    """An Access-Request. The authenticator stays the same, so encrypted attributes stay valid."""
    attributes = _with_message_authenticator(ACCESS_REQUEST, identifier, authenticator, attributes, secret)
    return _build(ACCESS_REQUEST, identifier, authenticator, attributes)


def encrypt_password(password: bytes, authenticator: bytes, secret: bytes) -> bytes:
    """User-Password (RFC 2865, 5.2). An empty password is one block of zeros."""
    padded = password + bytes(-len(password) % 16) or bytes(16)
    hidden, previous = b"", authenticator
    for at in range(0, len(padded), 16):
        mask = hashlib.md5(secret + previous).digest()
        previous = bytes(a ^ b for a, b in zip(padded[at:at + 16], mask, strict=True))
        hidden += previous
    return hidden


def build_reply(
    code: int, identifier: int, request_authenticator: bytes, attributes: Attributes, secret: bytes
) -> bytes:
    attributes = _with_message_authenticator(code, identifier, request_authenticator, attributes, secret)
    unsigned = _build(code, identifier, request_authenticator, attributes)
    return _build(code, identifier, hashlib.md5(unsigned + secret).digest(), attributes)


def reply_is_valid(packet: bytes, request_authenticator: bytes, secret: bytes) -> bool:
    """Whether the server that knows ``secret`` sent this reply to this request."""
    code, identifier, authenticator, attributes = parse(packet)
    unsigned = _build(code, identifier, request_authenticator, attributes)
    if not hmac.compare_digest(hashlib.md5(unsigned + secret).digest(), authenticator):
        return False
    expected = _with_message_authenticator(code, identifier, request_authenticator, attributes, secret)
    return all(hmac.compare_digest(value, want) for (_, value), (_, want) in zip(attributes, expected, strict=True))


def first(attributes: Iterable[tuple[int, bytes]], wanted: int) -> bytes | None:
    return next((value for kind, value in attributes if kind == wanted), None)


def vlan_attributes(vlan_id: int) -> Attributes:
    """The three attributes that name a client's VLAN (RFC 3580, 3.31), without a tag."""
    return [
        (TUNNEL_TYPE, (13).to_bytes(4, "big")),  # VLAN
        (TUNNEL_MEDIUM_TYPE, (6).to_bytes(4, "big")),  # IEEE 802
        (TUNNEL_PRIVATE_GROUP_ID, str(vlan_id).encode()),
    ]
