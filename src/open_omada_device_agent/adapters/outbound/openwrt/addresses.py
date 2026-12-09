"""Checks for IP addresses the controller sends before they reach a command."""
from __future__ import annotations

import ipaddress


def is_plain_ip(value: str, version: int | None = None) -> bool:
    """True for a plain IPv4 or IPv6 address, without a ``%zone`` suffix.

    ``ipaddress`` takes any text after ``%`` as an IPv6 zone id, quotes and
    newlines included, so a scoped address could carry a second ``uci batch``
    line or shell text. The agent never needs a zone, so refuse it.
    """
    if "%" in value:
        return False
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return False
    return version is None or address.version == version
