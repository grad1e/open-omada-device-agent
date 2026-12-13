"""Discovery on the fallback address, with no default route."""
import errno

import pytest

from open_omada_device_agent.discovery import _send


class _Sock:
    def __init__(self, unreachable):
        self.unreachable = set(unreachable)
        self.sent = []

    def sendto(self, frame, target):
        if target[0] in self.unreachable:
            raise OSError(errno.ENETUNREACH, "Network is unreachable")
        self.sent.append(target)


def test_broadcast_falls_back_to_subnet_broadcasts():
    sock = _Sock({"255.255.255.255"})
    sent = _send(sock, b"x", ("255.255.255.255", 29810), broadcasts=lambda: ("192.0.2.255",))
    assert sent == ["192.0.2.255"]
    assert sock.sent == [("192.0.2.255", 29810)]


def test_broadcast_with_a_route_is_sent_as_is():
    sock = _Sock(())
    assert _send(sock, b"x", ("255.255.255.255", 29810), broadcasts=lambda: ("192.0.2.255",)) == ["255.255.255.255"]


def test_unicast_without_a_route_still_fails():
    sock = _Sock({"198.51.100.7"})
    with pytest.raises(OSError):
        _send(sock, b"x", ("198.51.100.7", 29810), broadcasts=lambda: ("192.0.2.255",))


def test_no_subnet_to_send_to_fails():
    sock = _Sock({"255.255.255.255"})
    with pytest.raises(OSError):
        _send(sock, b"x", ("255.255.255.255", 29810), broadcasts=lambda: ())
