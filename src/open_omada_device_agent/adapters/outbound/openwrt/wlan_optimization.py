"""WLAN Optimization (RF planning): answer the controller's channel scans.

Optimize Now sends the SET key ``channelDeploy`` to each AP, one channel at a
time (Observed: lab, Controller 6.3.0.112):

- ``{"setChannel": {"radioId": 1, "channel": 40}}``, then about 10 s later
- ``{"scanChannel": {"cmdId": 8, "radioId": 1, "channel": 40, "type": 0}}``,
- and after the last channel of a radio a scan of channel 0.

An EAP moves the radio to the channel and scans there. This agent does not
move the radio: ``iw dev <ap> scan freq <f> ap-force`` scans one channel off
channel in well under a second (Observed: 0.46 s on the lab Jio), so clients
stay on the AP's own channel. ``setChannel`` is only acknowledged.

The result goes back as a SET_NOTIFY (``sub`` 2) whose content echoes the
``cmdId`` (Inferred: controller code matches ``<mac>-<cmdId>``)::

    {"cmdId": 8, "channelDeploy": {"scanResult": [{"radioId": 1, "chWidth": 5,
     "channels": [{"ch": 40, "cu": 12, "nf": -92,
                   "bss": [{"m": "AA-BB-CC-DD-EE-FF", "r": -70, "b": 5}]}]}]}}

``chWidth`` and ``b`` use the Omada channel width code (2 = 20 MHz, 3 = 40,
5 = 80, 7 = 160); ``cu`` is the busy share of the channel in percent and
``nf`` the noise floor in dBm. These match what the controller stores for an
EAP225's scan (Observed: ``globalrfscanresult``: ``ch_width`` 2 and 5,
``load_util`` 0-100, ``ns_floor`` in dBm). Channel 0 gets no result
(Inferred: it ends the radio's scan; the controller waits its fixed 40 s
either way).

An AP whose devCap has ``supportBackground`` 1 gets one
``{"scanChannel": {"cmdId": 1, "type": 1}}`` instead (Observed: lab,
6.3.0.112). It scans every channel of every radio and sends one SET_NOTIFY
with all of them. A real EAP225 answered after about 100 s with every channel
of both radios, ``cu`` and ``nf`` 0 and BSSes as ``{"m", "r"}`` (Observed).
The agent runs one full ``iw ... scan ap-force`` per radio, which takes the
radio off channel for a few seconds in short steps, and fills ``cu`` and
``nf`` from the survey where the driver reports them.

A radio that is off has no AP interface. An EAP650 with 2.4 GHz off still
answered for it, while a Jio that scanned only its 5 GHz radio got "Failed to
optimize the 2.4 GHz band of the device because of no scan result"
(Observed: home, 6.4.0.53). So for a radio with no AP interface the agent
adds a station interface ``<phy>-scan`` on that phy, brings it up, scans,
and deletes it again. Nothing is sent on the air but the scan's probes.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from ....application.commands import ApplyDeviceConfigurationCommand
from ....application.contracts import PlatformCapabilities
from ....application.notifications import NOTIFY_SUBJECT_SET_NOTIFY
from ....contexts.wireless.domain import ChannelDeployRequest, RadioBand
from ....util.mac_format import to_omada
from .command_runner import CommandRunner, ReconciliationResult, SubprocessRunner
from .device_profile import RADIO_ID_BY_BAND
from .iw_phy import parse_iw_list
from .rogue_ap_scan import ApInterface, parse_ap_interfaces, parse_scan

log = logging.getLogger("open_omada.wlan_optimization")

Notify = Callable[[int, dict[str, Any]], None]

BAND_BY_RADIO_ID = {radio_id: band for band, radio_id in RADIO_ID_BY_BAND.items()}
# Omada channel width code by MHz (see uci_radio.OMADA_CHANNEL_WIDTH_MHZ).
WIDTH_CODE_BY_MHZ = {20: 2, 40: 3, 80: 5, 160: 7}
SCAN_RETRY_SECONDS = 2.0
BACKGROUND_SCAN = 1


def frequency_for_channel(band: RadioBand, channel: int) -> int | None:
    if band == RadioBand.TWO_G:
        if channel == 14:
            return 2484
        return 2407 + 5 * channel if 1 <= channel <= 13 else None
    if band in (RadioBand.FIVE_G, RadioBand.FIVE_G2):
        return 5000 + 5 * channel if 32 <= channel <= 177 else None
    if band == RadioBand.SIX_G:
        if channel == 2:
            return 5935
        return 5950 + 5 * channel if 1 <= channel <= 233 else None
    return None


def channel_for_frequency(band: RadioBand, freq: int) -> int | None:
    """The channel number of ``freq`` on ``band``, or None if it is not on it."""
    if band == RadioBand.TWO_G:
        if freq == 2484:
            return 14
        channel = (freq - 2407) // 5
    elif band in (RadioBand.FIVE_G, RadioBand.FIVE_G2):
        channel = (freq - 5000) // 5
    else:
        return None
    return channel if frequency_for_channel(band, channel) == freq else None


@dataclass(frozen=True)
class SurveyEntry:
    frequency: int
    noise: int | None
    active_ms: int | None
    busy_ms: int | None


_SURVEY_FREQUENCY = re.compile(r"^\s*frequency:\s*(\d+)\s*MHz")
_SURVEY_NOISE = re.compile(r"^\s*noise:\s*(-?\d+)\s*dBm")
_SURVEY_ACTIVE = re.compile(r"^\s*channel active time:\s*(\d+)\s*ms")
_SURVEY_BUSY = re.compile(r"^\s*channel busy time:\s*(\d+)\s*ms")


def parse_survey(text: str) -> dict[int, SurveyEntry]:
    """Parse ``iw dev <if> survey dump`` into entries by frequency."""
    found: dict[int, dict[str, int]] = {}
    current: dict[str, int] | None = None
    for line in text.splitlines():
        if match := _SURVEY_FREQUENCY.match(line):
            current = found.setdefault(int(match.group(1)), {})
        elif current is None:
            continue
        elif match := _SURVEY_NOISE.match(line):
            current["noise"] = int(match.group(1))
        elif match := _SURVEY_ACTIVE.match(line):
            current["active"] = int(match.group(1))
        elif match := _SURVEY_BUSY.match(line):
            current["busy"] = int(match.group(1))
    return {
        freq: SurveyEntry(freq, values.get("noise"), values.get("active"), values.get("busy"))
        for freq, values in found.items()
    }


def channel_utilization(before: SurveyEntry | None, after: SurveyEntry | None) -> int | None:
    """Busy share in percent over the scan, or over all time when no delta exists.

    The in-use channel's counters run since boot, so the change across the
    scan is used when there is one.
    """
    if after is None or after.active_ms is None or after.busy_ms is None:
        return None
    active, busy = after.active_ms, after.busy_ms
    if before is not None and before.active_ms is not None and before.busy_ms is not None:
        if after.active_ms > before.active_ms:
            active = after.active_ms - before.active_ms
            busy = after.busy_ms - before.busy_ms
    if active <= 0:
        return None
    return max(0, min(100, round(100 * busy / active)))


_IW_INFO_WIDTH = re.compile(r"width:\s*(\d+)\s*MHz")


def interface_width_code(iw_info: str) -> int | None:
    match = _IW_INFO_WIDTH.search(iw_info)
    return WIDTH_CODE_BY_MHZ.get(int(match.group(1))) if match else None


_BSS_START = re.compile(r"^BSS\s+[0-9a-fA-F:]{17}")
_VHT_WIDTH = re.compile(r"\* channel width:\s*\d+\s*\((\d+)")
_HT_SECONDARY = re.compile(r"\* secondary channel offset:\s*(above|below)")


def bss_width_mhz(block: str) -> int:
    """Widest operating width a beacon announces (VHT, then HT); 20 by default."""
    if match := _VHT_WIDTH.search(block):
        mhz = int(match.group(1))
        if mhz in (80, 160):
            return mhz
    if _HT_SECONDARY.search(block):
        return 40
    return 20


def scan_blocks(output: str) -> list[str]:
    blocks: list[list[str]] = []
    for line in output.splitlines():
        if _BSS_START.match(line):
            blocks.append([line])
        elif blocks:
            blocks[-1].append(line)
    return ["\n".join(block) for block in blocks]


def scan_result_bss(
    output: str, band: RadioBand, channel: int, own: set[str]
) -> list[dict[str, Any]]:
    """BSSes whose primary channel is ``channel``, as ``{"m", "r", "b"}``."""
    seen: dict[str, dict[str, Any]] = {}
    for block in scan_blocks(output):
        for neighbour in parse_scan(block, band):
            if neighbour.channel != channel or neighbour.bssid in own:
                continue
            item: dict[str, Any] = {
                "m": to_omada(neighbour.bssid),
                "b": WIDTH_CODE_BY_MHZ[bss_width_mhz(block)],
            }
            if neighbour.signal is not None:
                item["r"] = neighbour.signal
            seen[neighbour.bssid] = item
    return list(seen.values())


class OpenWrtWlanOptimization:
    """Command port for SET ``channelDeploy``; scans run in a background thread."""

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
        # One scan at a time: the controller sends them one by one, and two
        # off-channel scans on one radio would only slow each other down.
        self._scan_lock = threading.Lock()

    def reconcile(
        self,
        update: ApplyDeviceConfigurationCommand,
        capabilities: PlatformCapabilities,
    ) -> ReconciliationResult:
        if not update.channel_deploy:
            return ReconciliationResult(applied=True, changed=False)
        if not capabilities.supports_wlan_optimization:
            return ReconciliationResult(
                applied=False, changed=False, error="WLAN Optimization is not supported on this AP"
            )
        for request in update.channel_deploy:
            if not request.scan:
                log.info(
                    "WLAN Optimization: setChannel radio %d channel %d acknowledged; "
                    "the radio stays on its channel and scans off channel",
                    request.radio_id,
                    request.channel,
                )
                continue
            if request.scan_type == BACKGROUND_SCAN:
                self._start_thread(lambda request=request: self._scan_all(request))
                continue
            if request.channel <= 0:
                log.info(
                    "WLAN Optimization: scan of radio %d finished (cmdId=%s)",
                    request.radio_id,
                    request.cmd_id,
                )
                continue
            self._start_thread(lambda request=request: self._scan(request))
        return ReconciliationResult(applied=True, changed=False)

    def _scan(self, request: ChannelDeployRequest) -> None:
        with self._scan_lock:
            try:
                content = self.scan_content(request)
            except Exception:  # noqa: BLE001 - a failed scan must not kill the agent
                log.exception("WLAN Optimization scan failed (cmdId=%s)", request.cmd_id)
                return
        if content is None:
            return
        self._notify(NOTIFY_SUBJECT_SET_NOTIFY, content)
        channels = content["channelDeploy"]["scanResult"][0]["channels"]
        log.info(
            "WLAN Optimization: scanned radio %d channel %d (cmdId=%s): %d BSS(es), cu=%s nf=%s",
            request.radio_id,
            request.channel,
            request.cmd_id,
            len(channels[0]["bss"]),
            channels[0].get("cu"),
            channels[0].get("nf"),
        )

    def _scan_all(self, request: ChannelDeployRequest) -> None:
        with self._scan_lock:
            try:
                content = self.background_content(request)
            except Exception:  # noqa: BLE001 - a failed scan must not kill the agent
                log.exception("WLAN Optimization background scan failed (cmdId=%s)", request.cmd_id)
                return
        if content is None:
            return
        self._notify(NOTIFY_SUBJECT_SET_NOTIFY, content)
        results = content["channelDeploy"]["scanResult"]
        log.info(
            "WLAN Optimization: background scan of %d radio(s) sent (cmdId=%s): %s",
            len(results),
            request.cmd_id,
            ", ".join(
                f"radio {item['radioId']} {len(item['channels'])} channels "
                f"{sum(len(channel['bss']) for channel in item['channels'])} BSS(es)"
                for item in results
            ),
        )

    def background_content(self, request: ChannelDeployRequest) -> dict[str, Any] | None:
        """Scan every channel of every radio; None if no radio could scan."""
        interfaces = parse_ap_interfaces(self._run(["iw", "dev"]) or "")
        own = {item.mac for item in interfaces if item.mac}
        phys: dict[RadioBand, str] | None = None
        results = []
        for band, radio_id in sorted(RADIO_ID_BY_BAND.items(), key=lambda item: item[1]):
            interface = _interface_for(interfaces, band)
            if interface is not None:
                result = self._scan_radio(band, radio_id, interface.ifname, own, ap=True)
            else:
                if phys is None:
                    phys = parse_phy_bands(self._run(["iw", "phy"]) or "")
                phy = phys.get(band)
                if phy is None:
                    continue
                result = self._scan_radio_that_is_off(band, radio_id, phy, own)
            if result is not None:
                results.append(result)
        if not results:
            # No result is better than an empty one: an empty list would tell
            # the controller every channel is free.
            return None
        content: dict[str, Any] = {"channelDeploy": {"scanResult": results}}
        if request.cmd_id is not None:
            content = {"cmdId": request.cmd_id, **content}
        return content

    def _scan_radio_that_is_off(
        self, band: RadioBand, radio_id: int, phy: str, own: set[str]
    ) -> dict[str, Any] | None:
        ifname = f"{phy}-scan"
        if self._run(["iw", "phy", phy, "interface", "add", ifname, "type", "managed"]) is None:
            log.warning("WLAN Optimization: radio %d is off and no scan interface could be added", radio_id)
            return None
        try:
            if self._run(["ip", "link", "set", ifname, "up"]) is None:
                return None
            log.info("WLAN Optimization: radio %d is off; scanning it with %s", radio_id, ifname)
            return self._scan_radio(band, radio_id, ifname, own, ap=False)
        finally:
            self._run(["iw", "dev", ifname, "del"])

    def _scan_radio(
        self, band: RadioBand, radio_id: int, ifname: str, own: set[str], *, ap: bool
    ) -> dict[str, Any] | None:
        survey_before = parse_survey(self._run(["iw", "dev", ifname, "survey", "dump"]) or "")
        scan_args = ["iw", "dev", ifname, "scan"] + (["ap-force"] if ap else [])
        scan = self._run(scan_args)
        if scan is None:
            self._sleep(SCAN_RETRY_SECONDS)
            scan = self._run(scan_args)
        if scan is None:
            log.warning("WLAN Optimization: background scan of radio %d failed", radio_id)
            return None
        survey_after = parse_survey(self._run(["iw", "dev", ifname, "survey", "dump"]) or "")
        channels = []
        for freq in sorted(survey_after):
            channel_number = channel_for_frequency(band, freq)
            if channel_number is None:
                continue
            channels.append({
                "ch": channel_number,
                "cu": channel_utilization(survey_before.get(freq), survey_after.get(freq)) or 0,
                "nf": survey_after[freq].noise or 0,
                "bss": scan_result_bss(scan, band, channel_number, own),
            })
        if not channels:
            return None
        result: dict[str, Any] = {"radioId": radio_id, "channels": channels}
        if ap:
            width = interface_width_code(self._run(["iw", "dev", ifname, "info"]) or "")
        else:
            # The scan interface listens at 20 MHz. Without chWidth the
            # controller still reported "no scan result" for the band
            # (Observed: home, 6.4.0.53), so it is always sent.
            width = WIDTH_CODE_BY_MHZ[20]
        if width is not None:
            result["chWidth"] = width
        return result

    def scan_content(self, request: ChannelDeployRequest) -> dict[str, Any] | None:
        """Scan one channel and build the SET_NOTIFY content, or None if it cannot."""
        band = BAND_BY_RADIO_ID.get(request.radio_id)
        freq = frequency_for_channel(band, request.channel) if band is not None else None
        if band is None or freq is None:
            log.warning(
                "WLAN Optimization: radio %d channel %d is not valid here",
                request.radio_id,
                request.channel,
            )
            return None
        interfaces = parse_ap_interfaces(self._run(["iw", "dev"]) or "")
        interface = _interface_for(interfaces, band)
        if interface is None:
            log.warning("WLAN Optimization: no AP interface on radio %d", request.radio_id)
            return None
        own = {item.mac for item in interfaces if item.mac}
        survey_before = parse_survey(self._run(["iw", "dev", interface.ifname, "survey", "dump"]) or "")
        scan_args = ["iw", "dev", interface.ifname, "scan", "freq", str(freq), "ap-force"]
        scan = self._run(scan_args)
        if scan is None:
            # Usually "Device or resource busy": another scan (Non-Stick's
            # neighbour scan) holds the radio. Try once more; the controller
            # waits 40 s for the result.
            self._sleep(SCAN_RETRY_SECONDS)
            survey_before = parse_survey(self._run(["iw", "dev", interface.ifname, "survey", "dump"]) or "")
            scan = self._run(scan_args)
        if scan is None:
            # No result is better than an empty one: an empty BSS list would
            # tell the controller the channel is free.
            log.warning(
                "WLAN Optimization: scan of radio %d channel %d failed; no result sent (cmdId=%s)",
                request.radio_id,
                request.channel,
                request.cmd_id,
            )
            return None
        survey_after = parse_survey(self._run(["iw", "dev", interface.ifname, "survey", "dump"]) or "")
        channel: dict[str, Any] = {
            "ch": request.channel,
            "bss": scan_result_bss(scan, band, request.channel, own),
        }
        utilization = channel_utilization(survey_before.get(freq), survey_after.get(freq))
        if utilization is not None:
            channel["cu"] = utilization
        noise = survey_after.get(freq)
        if noise is not None and noise.noise is not None:
            channel["nf"] = noise.noise
        result: dict[str, Any] = {"radioId": request.radio_id, "channels": [channel]}
        width = interface_width_code(self._run(["iw", "dev", interface.ifname, "info"]) or "")
        if width is not None:
            result["chWidth"] = width
        content: dict[str, Any] = {"channelDeploy": {"scanResult": [result]}}
        if request.cmd_id is not None:
            content = {"cmdId": request.cmd_id, **content}
        return content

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


def parse_phy_bands(iw_phy_output: str) -> dict[RadioBand, str]:
    """Map each band to its phy from ``iw phy``; the first phy wins."""
    found: dict[RadioBand, str] = {}
    for chunk in re.split(r"^(?=Wiphy )", iw_phy_output, flags=re.MULTILINE):
        match = re.match(r"Wiphy (\S+)", chunk)
        if match is None:
            continue
        for radio in parse_iw_list(chunk):
            found.setdefault(radio.band, match.group(1))
    return found


def _interface_for(interfaces: Sequence[ApInterface], band: RadioBand) -> ApInterface | None:
    for interface in interfaces:
        if interface.band == band:
            return interface
    return None


def _daemon_thread(target: Callable[[], None]) -> None:
    threading.Thread(target=target, name="wlan-optimization-scan", daemon=True).start()
