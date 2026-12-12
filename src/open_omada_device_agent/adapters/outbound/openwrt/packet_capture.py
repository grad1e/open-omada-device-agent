"""Network Tools -> Packet Capture: run tcpdump on the AP and offer the file.

Flow seen on a lab EAP225 (Controller 6.3.0.112):

1. SET ``packageCapture`` with ``operation`` "start" starts the capture.
2. The controller sends GET ``pktCapStatus`` every 5 s: 1 while capturing,
   0 when done.
3. When done, the AP sends NOTIFY ``sub`` 6 with ``{"cmdId", "type": 1,
   "errCode", "fileInfos": {"fileName", "filePath", "fileSize", "md5"}}``.
4. On Download the controller asks for the file over a second connection
   (see ``file_transfer.py``).

The file is a ``.tgz`` holding the pcap, named ``<MAC>_<yyyy-mm-dd-hh-mm>``
like an EAP's. It is kept in memory for 10 minutes, as the controller UI
says.
"""
from __future__ import annotations

import hashlib
import io
import logging
from pathlib import Path
import re
import struct
import subprocess
import tarfile
import threading
import time
from typing import Any, Callable, Sequence

from ....application.commands import ApplyDeviceConfigurationCommand
from ....application.contracts import PlatformCapabilities
from ....application.notifications import NOTIFY_SUBJECT_FILE_TRANSFER
from ....contexts.device.domain import PacketCaptureRequest
from .command_runner import ReconciliationResult

log = logging.getLogger("open_omada.packet_capture")

CAPTURE_DIR = Path("/tmp/omada-capture")
KEEP_SECONDS = 600.0
MAX_DURATION = 300
DEFAULT_DURATION = 10
MAX_TOTAL_SIZE = 1024 * 1024
MIN_PACKET_SIZE, MAX_PACKET_SIZE, DEFAULT_PACKET_SIZE = 68, 1000, 1000
POLL_SECONDS = 0.5
# The notify ``type`` for a capture file (Observed: lab EAP225).
FILE_TYPE_CAPTURE = 1
CAPTURE_FAILED = -1

Notify = Callable[[int, dict[str, Any]], None]
Popen = Callable[..., Any]
Run = Callable[..., Any]

_IW_INTERFACE = re.compile(r"^\s*Interface\s+(\S+)\s*$")
_IW_SSID = re.compile(r"^\s*ssid\s(.*)$")
_IW_FREQ = re.compile(r"^\s*channel\s+\d+\s+\((\d+)\s*MHz\)")


def iw_unescape(text: str) -> str:
    """Undo ``iw``'s ``\\xNN`` escapes (non-printable bytes, a backslash, edge spaces)."""
    if "\\x" not in text:
        return text
    raw = re.sub(r"\\x([0-9a-fA-F]{2})", lambda m: chr(int(m.group(1), 16)), text)
    return raw.encode("latin-1", "replace").decode("utf-8", "replace")


def radio_id_for(frequency_mhz: int) -> int:
    """Omada radio id for a frequency: 0 = 2.4 GHz, 1 = 5 GHz, 3 = 6 GHz."""
    if frequency_mhz < 3000:
        return 0
    if frequency_mhz < 5925:
        return 1
    return 3


def ssid_interfaces(iw_dev_output: str, ssid: str, radio_id: int | None = None) -> list[str]:
    """AP interfaces broadcasting ``ssid`` (on ``radio_id``), from ``iw dev`` output."""
    entries: list[dict[str, Any]] = []
    for line in iw_dev_output.splitlines():
        match = _IW_INTERFACE.match(line)
        if match:
            entries.append({"name": match.group(1)})
            continue
        if not entries:
            continue
        match = _IW_SSID.match(line)
        if match:
            entries[-1]["ssid"] = iw_unescape(match.group(1))
            continue
        match = _IW_FREQ.match(line)
        if match:
            entries[-1]["radio"] = radio_id_for(int(match.group(1)))
    return [
        entry["name"]
        for entry in entries
        if entry.get("ssid") == ssid and (radio_id is None or entry.get("radio") == radio_id)
    ]


def tcpdump_argv(interface: str, path: Path, packet_size: int) -> list[str]:
    # -U writes each packet at once, so the size check sees it. -Z root keeps
    # tcpdump from switching to a user that cannot write the capture dir.
    return ["tcpdump", "-i", interface, "-s", str(packet_size), "-U", "-Z", "root", "-w", str(path)]


def file_info_content(cmd_id: str, *, err_code: int, file: "CaptureFile | None") -> dict[str, Any]:
    content: dict[str, Any] = {"cmdId": cmd_id, "type": FILE_TYPE_CAPTURE, "errCode": err_code}
    if file is not None:
        content["fileInfos"] = {
            "fileName": file.name,
            "filePath": str(file.path),
            "fileSize": len(file.data),
            "md5": hashlib.md5(file.data).hexdigest(),
        }
    return content


class CaptureFile:
    def __init__(self, name: str, path: Path, data: bytes, created: float) -> None:
        self.name = name
        self.path = path
        self.data = data
        self.created = created


class OpenWrtPacketCapture:
    """Command port for ``packageCapture``; also answers ``pktCapStatus``."""

    def __init__(
        self,
        notify: Notify,
        *,
        mac: str,
        capture_dir: Path = CAPTURE_DIR,
        popen: Popen = subprocess.Popen,
        run: Run = subprocess.run,
        start_thread: Callable[[Callable[[], None]], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        now: Callable[[], time.struct_time] = time.localtime,
    ) -> None:
        self._notify = notify
        self._mac = mac
        self._dir = capture_dir
        self._popen = popen
        self._run = run
        self._start_thread = start_thread or _daemon_thread
        self._clock = clock
        self._sleep = sleep
        self._now = now
        self._lock = threading.Lock()
        self._running = False
        self._stop = threading.Event()
        self._file: CaptureFile | None = None

    def reconcile(
        self,
        update: ApplyDeviceConfigurationCommand,
        capabilities: PlatformCapabilities,
    ) -> ReconciliationResult:
        request = update.packet_capture
        if request is None:
            return ReconciliationResult(applied=True, changed=False)
        if not capabilities.supports_packet_capture:
            return ReconciliationResult(
                applied=False, changed=False, error="Packet Capture is not supported on this AP"
            )
        if request.operation == "stop":
            self._stop.set()
            return ReconciliationResult(applied=True, changed=False)
        try:
            interfaces = self._interfaces(request)
        except (OSError, ValueError) as exc:
            return ReconciliationResult(applied=False, changed=False, error=str(exc))
        with self._lock:
            if self._running:
                return ReconciliationResult(
                    applied=False, changed=False, error="a packet capture is already running"
                )
            self._running = True
            self._stop.clear()
        log.info("Packet capture started on %s (cmdId=%s)", ",".join(interfaces), request.cmd_id)
        self._start_thread(lambda: self._capture(request, interfaces))
        return ReconciliationResult(applied=True, changed=False)

    def status(self) -> int:
        """1 while a capture runs, else 0 (GET ``pktCapStatus``)."""
        with self._lock:
            return 1 if self._running else 0

    def file(self, name: str) -> bytes | None:
        """The capture file named ``name``, while it is kept."""
        with self._lock:
            file = self._file
            if file is None or file.name != name:
                return None
            if self._clock() - file.created > KEEP_SECONDS:
                self._discard_locked()
                return None
            return file.data

    def _interfaces(self, request: PacketCaptureRequest) -> list[str]:
        if request.wired:
            raise ValueError("wired packet capture is not supported")
        if not request.interface:
            raise ValueError("packageCapture names no SSID")
        result = self._run(["iw", "dev"], capture_output=True, text=True, timeout=10, check=False)
        interfaces = ssid_interfaces(result.stdout or "", request.interface, request.radio_id)
        if not interfaces:
            raise ValueError(f"no AP interface broadcasts SSID {request.interface!r}")
        return interfaces

    def _capture(self, request: PacketCaptureRequest, interfaces: Sequence[str]) -> None:
        file: CaptureFile | None = None
        err_code = 0
        try:
            file = self._record(request, interfaces)
        except Exception as exc:  # noqa: BLE001 - report the failure to the controller
            log.warning("Packet capture failed: %s", exc)
            err_code = CAPTURE_FAILED
        with self._lock:
            if file is not None:
                self._discard_locked()
                self._file = file
            self._running = False
        log.info("Packet capture finished (cmdId=%s, errCode=%d)", request.cmd_id, err_code)
        self._notify(
            NOTIFY_SUBJECT_FILE_TRANSFER,
            file_info_content(request.cmd_id, err_code=err_code, file=file),
        )

    def _record(self, request: PacketCaptureRequest, interfaces: Sequence[str]) -> CaptureFile:
        duration = _clamp(request.duration, DEFAULT_DURATION, 1, MAX_DURATION)
        total_size = _clamp(request.total_size, MAX_TOTAL_SIZE, 1, MAX_TOTAL_SIZE)
        packet_size = _clamp(request.packet_size, DEFAULT_PACKET_SIZE, MIN_PACKET_SIZE, MAX_PACKET_SIZE)
        base = f"{self._mac}_{time.strftime('%Y-%m-%d-%H-%M', self._now())}"
        self._dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        for old in self._dir.glob("*.pcap"):
            old.unlink()
        pcaps = [
            self._dir / (f"{base}.pcap" if len(interfaces) == 1 else f"{base}_{interface}.pcap")
            for interface in interfaces
        ]
        processes = []
        try:
            for interface, pcap in zip(interfaces, pcaps):
                processes.append(
                    self._popen(
                        tcpdump_argv(interface, pcap, packet_size),
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                )
            deadline = self._clock() + duration
            while self._clock() < deadline and not self._stop.is_set():
                if all(process.poll() is not None for process in processes):
                    break  # tcpdump could not run (for example the interface went away)
                if sum(_size(pcap) for pcap in pcaps) >= total_size:
                    break
                self._sleep(POLL_SECONDS)
        finally:
            for process in processes:
                _end(process)
        present = [pcap for pcap in pcaps if pcap.exists()]
        if not present:
            raise RuntimeError("tcpdump wrote no capture file")
        # tcpdump keeps writing between two size checks; cut back to the limit.
        for pcap in present:
            pcap.write_bytes(trim_pcap(pcap.read_bytes(), total_size // len(present)))
        data = _tgz(present)
        for pcap in pcaps:
            pcap.unlink(missing_ok=True)
        # The file is kept in memory; the path is only reported, as an EAP does.
        path = self._dir / f"{base}.tgz"
        return CaptureFile(name=path.name, path=path, data=data, created=self._clock())

    def _discard_locked(self) -> None:
        self._file = None


_PCAP_MAGIC = {
    b"\xd4\xc3\xb2\xa1": "<",
    b"\x4d\x3c\xb2\xa1": "<",
    b"\xa1\xb2\xc3\xd4": ">",
    b"\xa1\xb2\x3c\x4d": ">",
}
_PCAP_HEADER = 24
_RECORD_HEADER = 16


def trim_pcap(data: bytes, limit: int) -> bytes:
    """Drop whole packets from the end until the pcap is at most ``limit`` bytes."""
    if len(data) <= limit:
        return data
    order = _PCAP_MAGIC.get(data[:4])
    if order is None or len(data) < _PCAP_HEADER:
        return data[:limit]
    end = _PCAP_HEADER
    while end + _RECORD_HEADER <= len(data):
        (captured,) = struct.unpack_from(order + "I", data, end + 8)
        record_end = end + _RECORD_HEADER + captured
        if record_end > limit or record_end > len(data):
            break
        end = record_end
    return data[:end]


def _tgz(paths: Sequence[Path]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for path in paths:
            archive.add(str(path), arcname=path.name)
    return buffer.getvalue()


def _size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _end(process: Any) -> None:
    if process.poll() is not None:
        return
    process.terminate()  # tcpdump writes out what it holds on SIGTERM
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def _clamp(value: int | None, default: int, low: int, high: int) -> int:
    if value is None or value <= 0:
        return default
    return max(low, min(high, value))


def _daemon_thread(target: Callable[[], None]) -> None:
    threading.Thread(target=target, name="packet-capture", daemon=True).start()
