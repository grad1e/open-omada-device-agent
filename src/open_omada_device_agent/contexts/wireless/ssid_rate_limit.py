"""SSID rate limits (SET ``limits_2G``, ``limits_5G``, ...).

Each key is a list for one band. An SSID has two entries in it
(Observed: lab, Controller 6.3.0.112):

- ``limitType`` 0: the Client Rate Limit, a limit for each client.
- ``limitType`` 1: the SSID Rate Limit, one limit for all its clients.

``downLimit`` and ``upLimit`` are in Kbps (the UI's Mbps is sent as
Kbps, Inferred: controller code multiplies by 1024). 0 is no limit in that
direction. A full sync lists every SSID. An SSID edit lists only that SSID.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from .domain import RadioBand

PER_CLIENT = 0
WHOLE_SSID = 1


@dataclass(frozen=True)
class SsidRateLimit:
    ssid_id: int
    limit_type: int
    enabled: bool
    down_kbps: int = 0
    up_kbps: int = 0

    @property
    def active(self) -> bool:
        return self.enabled and (self.down_kbps > 0 or self.up_kbps > 0)


@dataclass(frozen=True)
class SsidRateLimitChange:
    """The lists that came in one SET, per band.

    ``full`` is True on a full sync: the lists then replace every saved limit.
    Otherwise only the SSIDs named in a band's list are replaced.
    """

    bands: Mapping[RadioBand, tuple[SsidRateLimit, ...]] = field(default_factory=dict)
    full: bool = False


# (band, SSID id, limit type) -> (down, up) Kbps
SsidLimits = dict[tuple[str, int, int], tuple[int, int]]


def merge_ssid_limits(current: Mapping[tuple[str, int, int], tuple[int, int]], change: SsidRateLimitChange) -> SsidLimits:
    merged: SsidLimits = {} if change.full else dict(current)
    for band, items in change.bands.items():
        named = {item.ssid_id for item in items}
        for key in [key for key in merged if key[0] == band.value and key[1] in named]:
            del merged[key]
        for item in items:
            if item.active:
                merged[(band.value, item.ssid_id, item.limit_type)] = (
                    max(0, item.down_kbps),
                    max(0, item.up_kbps),
                )
    return merged
