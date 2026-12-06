"""Candidate APs sent with a Non-Stick roam request (802.11v BSS Transition).

hostapd's ubus ``bss_transition_request`` takes ``neighbors``: a list of
Neighbor Report element bodies in hex. hostapd adds the element ID and
length and marks the request as carrying a preferred candidate list
(hostapd ``ubus.c``, as usteer uses it). A client may still pick another AP.

The candidates are other APs with the same SSID, found by the scan the
Rogue AP view uses (``iw dev <if> scan ap-force``). They are ordered by the
signal this AP hears from them, strongest first. That is a guess at what is
near the client: the AP cannot see what the client hears (Inferred).

A scan takes a few seconds per radio and pauses the radio briefly, so it
runs in the background, only when a client reads weak, and at most once
every 10 minutes. A client is asked after three weak reads (about 10 s), so
the scan has usually finished by then. When it has not, the request goes
out with no candidates, as before.
"""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from ....contexts.wireless.domain import RadioBand
from .rogue_ap_scan import (
    PM_11A,
    PM_11AC,
    PM_11AXA,
    PM_11AXG,
    PM_11B,
    PM_11G,
    PM_11NA,
    PM_11NG,
    NeighbourAp,
)

log = logging.getLogger("open_omada.openwrt.non_stick")

MAX_CANDIDATES = 4
SCAN_MAX_AGE_SECONDS = 600.0

# Neighbor Report BSSID Information (IEEE 802.11-2020 9.4.2.36).
_REACHABLE = 0x3
_SECURITY = 1 << 2
_HT = 1 << 11
_VHT = 1 << 12
_HE = 1 << 14

# PHY types (IEEE 802.11-2020 Annex C, dot11PHYType), as hostapd defines them.
_PHY_OFDM = 4
_PHY_HRDSSS = 5
_PHY_ERP = 6
_PHY_HT = 7
_PHY_VHT = 9
_PHY_HE = 14

_PHY_TYPE = {
    PM_11A: _PHY_OFDM,
    PM_11B: _PHY_HRDSSS,
    PM_11G: _PHY_ERP,
    PM_11NA: _PHY_HT,
    PM_11NG: _PHY_HT,
    PM_11AC: _PHY_VHT,
    PM_11AXA: _PHY_HE,
    PM_11AXG: _PHY_HE,
}

_CAPABILITY_BITS = {_PHY_HT: _HT, _PHY_VHT: _HT | _VHT, _PHY_HE: _HT | _HE}

# Subelement 3: BSS Transition Candidate Preference, 1 to 255.
_CANDIDATE_PREFERENCE = 3


def _daemon_thread(target: Callable[[], None]) -> None:
    threading.Thread(target=target, name="non-stick-scan", daemon=True).start()


def operating_class(band: RadioBand, channel: int) -> int | None:
    """Global operating class for a 20 MHz channel (IEEE 802.11-2020 Table E-4)."""
    if band is RadioBand.TWO_G:
        if 1 <= channel <= 13:
            return 81
        return 82 if channel == 14 else None
    if band is RadioBand.SIX_G:
        return 131 if 1 <= channel <= 233 else None
    if 36 <= channel <= 48:
        return 115
    if 52 <= channel <= 64:
        return 118
    if 100 <= channel <= 144:
        return 121
    if 149 <= channel <= 161:
        return 124
    if 165 <= channel <= 177:
        return 125
    return None


def neighbor_report_hex(neighbour: NeighbourAp, preference: int) -> str | None:
    """Neighbor Report element body for hostapd, or None when it cannot be built."""
    op_class = operating_class(neighbour.band, neighbour.channel)
    octets = neighbour.bssid.split(":")
    if op_class is None or len(octets) != 6:
        return None
    try:
        bssid = bytes(int(octet, 16) for octet in octets)
    except ValueError:
        return None
    phy = _PHY_TYPE.get(neighbour.phy_mode, _PHY_OFDM)
    info = _REACHABLE | _SECURITY | _CAPABILITY_BITS.get(phy, 0)
    body = (
        bssid
        + info.to_bytes(4, "little")
        + bytes((op_class, neighbour.channel, phy))
        + bytes((_CANDIDATE_PREFERENCE, 1, max(1, min(255, preference))))
    )
    return body.hex()


def candidates_for_ssid(neighbours: Iterable[NeighbourAp], ssid: str) -> tuple[str, ...]:
    """Same-SSID APs, strongest first, with preference 255, 254, ..."""
    if not ssid:
        return ()
    matching = sorted(
        (n for n in neighbours if n.ssid == ssid and n.signal is not None),
        key=lambda n: n.signal,  # type: ignore[arg-type, return-value]
        reverse=True,
    )
    reports: list[str] = []
    for neighbour in matching:
        report = neighbor_report_hex(neighbour, 255 - len(reports))
        if report is not None:
            reports.append(report)
        if len(reports) == MAX_CANDIDATES:
            break
    return tuple(reports)


@dataclass
class NonStickCandidates:
    """Keeps the last scan; asking for candidates starts a new scan when it is old."""

    scan: Callable[[], Iterable[NeighbourAp]]
    clock: Callable[[], float] = time.monotonic
    start_thread: Callable[[Callable[[], None]], None] = _daemon_thread
    max_age: float = SCAN_MAX_AGE_SECONDS
    _results: tuple[NeighbourAp, ...] = ()
    _scanned_at: float | None = None
    _running: bool = False
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def prefetch(self) -> None:
        """Start a scan in the background when the last one is old."""
        with self._lock:
            stale = self._scanned_at is None or self.clock() - self._scanned_at >= self.max_age
            start = stale and not self._running
            if start:
                self._running = True
        if start:
            self.start_thread(self._refresh)

    def for_ssid(self, ssid: str) -> tuple[str, ...]:
        self.prefetch()
        with self._lock:
            results = self._results
        return candidates_for_ssid(results, ssid)

    def _refresh(self) -> None:
        results: tuple[NeighbourAp, ...] = ()
        try:
            results = tuple(self.scan())
        except Exception:  # noqa: BLE001 - a failed scan must not stop Non-Stick
            log.exception("Non-Stick: neighbour scan failed")
        with self._lock:
            # A failed scan also waits max_age, so a busy radio is not rescanned often.
            self._results = results
            self._scanned_at = self.clock()
            self._running = False
        log.info("Non-Stick: neighbour scan found %d AP(s)", len(results))
