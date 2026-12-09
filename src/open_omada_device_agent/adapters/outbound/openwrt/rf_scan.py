"""RF scan (device Statistics -> Channel Scanning): scan every channel and
report how busy it is.

The controller sends SET ``rfScan`` with ``{"cmdId": 1, "startScan": 1}``
(Observed: lab, Controller 6.3.0.112 to an EAP225 on 5.3.2). With component
``rfScan`` 1.1 it may add ``radioIdList`` (Inferred from controller code).
The AP answers the SET, then sends the result as a SET_NOTIFY (``sub`` 2)
that echoes ``cmdId``. The EAP225 sent it about two minutes later::

    {"cmdId": 1, "rfScan": {
      "chanInfo": [{"rid": 0, "chw": 2}, {"rid": 1, "chw": 5}],
      "scanResult": [{"ch": 1, "chw": 20, "cu": 6,
                      "inter": [{"interf": -39, "interft": 3,
                                 "interfd": [0, 0, 0, 0, 0, 2, 0, ...]}]}]}}

What the fields hold (Observed on the EAP225, meaning Inferred):

- ``chanInfo``: each radio's current width as an Omada width code.
- ``scanResult``: one entry per 20 MHz channel, then per 40 MHz and 80 MHz
  block (``ch`` is the block's center channel, ``chw`` its width in MHz).
- ``cu``: busy share of the channel in percent.
- ``interfd``: 32 counters; counter ``i`` holds the networks heard at about
  ``-29 - 2*i`` dBm. The counts match the networks whose primary channel is
  in the block.
- ``interf``: the average signal of those networks in dBm, -95 when there
  are none. ``interft`` was 3 when there were networks and 0 when not.

The EAP225 left out ``rid`` in ``scanResult``. The controller's message has
the field, so the agent sends it: 6 GHz channel numbers overlap 2.4 GHz.

This agent runs one ``iw dev <ap> scan ap-force`` per radio. The radio
leaves its channel for a moment on each scanned channel, as in WLAN
Optimization, so clients stay connected.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from typing import Any

from ....application.commands import ApplyDeviceConfigurationCommand
from ....application.contracts import PlatformCapabilities
from ....application.notifications import NOTIFY_SUBJECT_SET_NOTIFY
from ....contexts.wireless.domain import RadioBand, RfScanRequest
from .command_runner import CommandRunner, ReconciliationResult, SubprocessRunner
from .rogue_ap_scan import ApInterface, NeighbourAp, parse_ap_interfaces, parse_scan
from .wlan_optimization import (
    BAND_BY_RADIO_ID,
    channel_utilization,
    interface_width_code,
    parse_survey,
)

log = logging.getLogger("open_omada.rf_scan")

Notify = Callable[[int, dict[str, Any]], None]

HISTOGRAM_BUCKETS = 32
SCAN_RETRY_SECONDS = 2.0
# Channel Scanning draws nothing usable at 5 GHz when the result has channel
# 169 or 173: every bar lands at one spot. Without them the chart is right
# (Observed: lab, Controller 6.3.0.112, Jio under country IN). The EAP225
# lists nothing above 165.
LAST_5G_CHANNEL = 165
NO_SIGNAL_DBM = -95
# ``interft`` as the EAP225 sent it: 3 with networks, 0 without (Unknown).
INTERFERENCE_TYPE_WIFI = 3
INTERFERENCE_TYPE_NONE = 0

# Center channels of the wider blocks, by band and width in MHz.
FIVE_G_BLOCKS = {
    40: (38, 46, 54, 62, 102, 110, 118, 126, 134, 142, 151, 159, 167, 175),
    80: (42, 58, 106, 122, 138, 155, 171),
    160: (50, 114, 163),
}
SIX_G_BLOCKS = {
    40: tuple(range(3, 234, 8)),
    80: tuple(range(7, 234, 16)),
    160: tuple(range(15, 234, 32)),
}


def histogram_bucket(signal: int) -> int:
    """Index in ``interfd`` for a signal in dBm (index i = -29 - 2*i dBm)."""
    return max(0, min(HISTOGRAM_BUCKETS - 1, (-29 - signal + 1) // 2))


def interference(signals: Iterable[int]) -> dict[str, Any]:
    values = list(signals)
    buckets = [0] * HISTOGRAM_BUCKETS
    for signal in values:
        buckets[histogram_bucket(signal)] += 1
    if not values:
        return {"interf": NO_SIGNAL_DBM, "interft": INTERFERENCE_TYPE_NONE, "interfd": buckets}
    return {
        "interf": round(sum(values) / len(values)),
        "interft": INTERFERENCE_TYPE_WIFI,
        "interfd": buckets,
    }


def blocks(band: RadioBand, channels: Sequence[int], max_width: int) -> list[tuple[int, int, tuple[int, ...]]]:
    """``(center, width, member channels)`` for each 20 MHz channel and each
    wider block whose 20 MHz channels are all available."""
    available = set(channels)
    if band in (RadioBand.FIVE_G, RadioBand.FIVE_G2):
        available = {channel for channel in available if channel <= LAST_5G_CHANNEL}
    result = [(channel, 20, (channel,)) for channel in sorted(available)]
    if band == RadioBand.TWO_G:
        if max_width >= 40:
            for center in range(3, 12):
                members = (center - 2, center + 2)
                if all(member in available for member in members):
                    result.append((center, 40, members))
        return result
    table = SIX_G_BLOCKS if band == RadioBand.SIX_G else FIVE_G_BLOCKS
    for width in (40, 80, 160):
        if width > max_width:
            break
        half = width // 10 - 2  # channel offset of the outer 20 MHz channels
        for center in table[width]:
            members = tuple(range(center - half, center + half + 1, 4))
            if all(member in available for member in members):
                result.append((center, width, members))
    return result


_WIPHY = re.compile(r"^\s*wiphy\s+(\d+)", re.MULTILINE)
_SUPPORTS_160 = re.compile(r"Supported Channel Width:.*160 MHz|HE .*160 MHz")


def max_width_mhz(band: RadioBand, phy_info: str) -> int:
    if band == RadioBand.TWO_G:
        return 40
    return 160 if _SUPPORTS_160.search(phy_info) else 80


def channel_for_frequency(band: RadioBand, frequency: int) -> int | None:
    if band == RadioBand.TWO_G:
        return 14 if frequency == 2484 else (frequency - 2407) // 5 if 2412 <= frequency <= 2472 else None
    if band in (RadioBand.FIVE_G, RadioBand.FIVE_G2):
        return (frequency - 5000) // 5 if 5160 <= frequency <= 5885 else None
    if band == RadioBand.SIX_G:
        return 2 if frequency == 5935 else (frequency - 5950) // 5 if 5955 <= frequency <= 7115 else None
    return None


def radio_result(
    radio_id: int,
    band: RadioBand,
    survey_before: str,
    survey_after: str,
    scan: str,
    own: set[str],
    max_width: int,
) -> list[dict[str, Any]]:
    """``scanResult`` entries for one radio."""
    before = parse_survey(survey_before)
    after = parse_survey(survey_after)
    utilization: dict[int, int] = {}
    for frequency in after:
        channel = channel_for_frequency(band, frequency)
        if channel is None:
            continue
        value = channel_utilization(before.get(frequency), after.get(frequency))
        utilization[channel] = value if value is not None else 0
    signals: dict[int, list[int]] = {}
    neighbours: dict[str, NeighbourAp] = {item.bssid: item for item in parse_scan(scan, band)}
    for neighbour in neighbours.values():
        if neighbour.bssid in own or neighbour.signal is None:
            continue
        signals.setdefault(neighbour.channel, []).append(neighbour.signal)
    entries = []
    for center, width, members in blocks(band, list(utilization), max_width):
        entries.append(
            {
                "rid": radio_id,
                "ch": center,
                "chw": width,
                "cu": round(sum(utilization[member] for member in members) / len(members)),
                "inter": [interference(signal for member in members for signal in signals.get(member, ()))],
            }
        )
    return entries


class OpenWrtRfScan:
    """Command port for SET ``rfScan``; the scan runs in a background thread."""

    def __init__(
        self,
        notify: Notify,
        runner: CommandRunner | None = None,
        *,
        start_thread: Callable[[Callable[[], None]], None] | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._notify = notify
        self._sleep = sleep
        self._runner = runner or SubprocessRunner()
        self._start_thread = start_thread or _daemon_thread
        self._busy = threading.Lock()

    def reconcile(
        self,
        update: ApplyDeviceConfigurationCommand,
        capabilities: PlatformCapabilities,
    ) -> ReconciliationResult:
        request = update.rf_scan
        if request is None:
            return ReconciliationResult(applied=True, changed=False)
        if not capabilities.supports_rf_scan:
            return ReconciliationResult(applied=False, changed=False, error="RF scan is not supported on this AP")
        if not request.start:
            return ReconciliationResult(applied=True, changed=False)
        self._start_thread(lambda: self._scan(request))
        return ReconciliationResult(applied=True, changed=False)

    def _scan(self, request: RfScanRequest) -> None:
        if not self._busy.acquire(blocking=False):
            log.info("RF scan already running; cmdId=%s ignored", request.cmd_id)
            return
        try:
            content = self.scan_content(request)
        except Exception:  # noqa: BLE001 - a failed scan must not stop the agent
            log.exception("RF scan failed (cmdId=%s)", request.cmd_id)
            return
        finally:
            self._busy.release()
        if content is None:
            return
        self._notify(NOTIFY_SUBJECT_SET_NOTIFY, content)
        result = content["rfScan"]
        log.info(
            "RF scan done (cmdId=%s): %d radio(s), %d entries",
            request.cmd_id,
            len(result["chanInfo"]),
            len(result["scanResult"]),
        )

    def scan_content(self, request: RfScanRequest) -> dict[str, Any] | None:
        """Scan the asked radios and build the SET_NOTIFY content."""
        interfaces = parse_ap_interfaces(self._run(["iw", "dev"]) or "")
        own = {item.mac for item in interfaces if item.mac}
        chan_info: list[dict[str, Any]] = []
        scan_result: list[dict[str, Any]] = []
        radio_ids = request.radio_ids if request.radio_ids is not None else sorted(BAND_BY_RADIO_ID)
        for radio_id in radio_ids:
            band = BAND_BY_RADIO_ID.get(radio_id)
            interface = _interface_for(interfaces, band) if band is not None else None
            if band is None or interface is None:
                if request.radio_ids is not None:
                    log.warning("RF scan: no AP interface on radio %d", radio_id)
                continue
            entries, width = self._scan_radio(radio_id, band, interface, own)
            if entries is None:
                continue
            chan_info.append({"rid": radio_id, "chw": width} if width is not None else {"rid": radio_id})
            scan_result.extend(entries)
        if not scan_result:
            # An empty result would tell the controller every channel is free.
            log.warning("RF scan: no radio could scan; no result sent (cmdId=%s)", request.cmd_id)
            return None
        content: dict[str, Any] = {"rfScan": {"chanInfo": chan_info, "scanResult": scan_result}}
        if request.cmd_id is not None:
            content = {"cmdId": request.cmd_id, **content}
        return content

    def _scan_radio(
        self, radio_id: int, band: RadioBand, interface: ApInterface, own: set[str]
    ) -> tuple[list[dict[str, Any]] | None, int | None]:
        info = self._run(["iw", "dev", interface.ifname, "info"]) or ""
        match = _WIPHY.search(info)
        phy_info = (self._run(["iw", "phy", f"phy{match.group(1)}", "info"]) or "") if match else ""
        before = self._run(["iw", "dev", interface.ifname, "survey", "dump"]) or ""
        scan = self._run(["iw", "dev", interface.ifname, "scan", "ap-force"])
        if scan is None:
            # Usually "Device or resource busy" while another scan (Non-Stick's
            # neighbour scan) holds the radio: try once more.
            self._sleep(SCAN_RETRY_SECONDS)
            before = self._run(["iw", "dev", interface.ifname, "survey", "dump"]) or ""
            scan = self._run(["iw", "dev", interface.ifname, "scan", "ap-force"])
        if scan is None:
            log.warning("RF scan: scan of radio %d failed", radio_id)
            return None, None
        after = self._run(["iw", "dev", interface.ifname, "survey", "dump"]) or ""
        entries = radio_result(radio_id, band, before, after, scan, own, max_width_mhz(band, phy_info))
        return entries, interface_width_code(info)

    def _run(self, args: Sequence[str]) -> str | None:
        try:
            result = self._runner.run(list(args))
        except OSError as exc:
            log.warning("%s failed: %s", " ".join(args), exc)
            return None
        if result.returncode != 0:
            log.warning("%s failed (%d): %s", " ".join(args), result.returncode, result.stderr.strip())
            return None
        return result.stdout


def _interface_for(interfaces: Sequence[ApInterface], band: RadioBand) -> ApInterface | None:
    for interface in interfaces:
        if interface.band == band:
            return interface
    return None


def _daemon_thread(target: Callable[[], None]) -> None:
    threading.Thread(target=target, name="rf-scan", daemon=True).start()

