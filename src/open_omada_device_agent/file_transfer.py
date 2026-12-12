"""Send a file to the controller over the transfer connection (packet capture Download).

Observed (lab EAP225, Controller 6.3.0.112, 2026-12-12):

1. The controller sends SET ``transferChannel`` ``{"port": 29815, "token"}``.
2. The AP opens a second TLS connection to that port and sends
   PRE_CONNECT_INFO ``{"token"}``. The controller answers ``{"errCode": 0}``.
   Only then does the AP answer the SET.
3. The controller sends type 0x160000 ``{"fileTransfer": {"fileName",
   "filePath", "startIndex", "endIndex", "partition"}}``; ``endIndex`` is the
   last byte, not one past it.
4. The AP answers type 0x170000 ``{"errcode": 0, "fileTransfer":
   {"fileName", "fileType": "tgz", "compression": "tar", "partition",
   "errCode": 0, "data"}}`` with the bytes base64-encoded in ``data``.
"""
from __future__ import annotations

import base64
import logging
import socket
import threading
import time
from typing import Any, Callable

from .adapters.inbound.ecsp.protocol import MessageType, build_message, recv_tcp_message, send_tcp_message
from .adapters.inbound.ecsp.tls import open_ecsp_tls
from .adapters.outbound.openwrt.command_runner import ReconciliationResult
from .application.commands import ApplyDeviceConfigurationCommand
from .application.contracts import PlatformCapabilities

log = logging.getLogger("open_omada.file_transfer")

CONNECT_TIMEOUT = 10.0
# Close the transfer connection when the controller asks for nothing more.
IDLE_TIMEOUT = 60.0
TRANSFER_FAILED = -1

Controller = Callable[[], "tuple[str, str] | None"]
Files = Callable[[str], "bytes | None"]


def file_part(data: bytes | None, start: Any, end: Any) -> bytes | None:
    """Bytes ``start``..``end`` (both included), or None for a bad range."""
    if data is None:
        return None
    try:
        first, last = int(start), int(end)
    except (TypeError, ValueError):
        return None
    if first < 0 or last < first - 1 or last >= len(data):
        return None
    return data[first:last + 1]


def transfer_reply_body(request: Any, files: Files) -> dict[str, Any]:
    info = request.get("fileTransfer") if isinstance(request, dict) else None
    info = info if isinstance(info, dict) else {}
    name = str(info.get("fileName") or "")
    part = file_part(files(name), info.get("startIndex"), info.get("endIndex"))
    err_code = 0 if part is not None else TRANSFER_FAILED
    return {
        "errcode": 0,
        "fileTransfer": {
            "fileName": name,
            "fileType": "tgz",
            "compression": "tar",
            "partition": info.get("partition", 0),
            "errCode": err_code,
            "data": base64.b64encode(part or b"").decode("ascii"),
        },
    }


class FileTransferChannel:
    """Command port for ``transferChannel``."""

    def __init__(
        self,
        *,
        mac: str,
        version: str,
        ver_cap: int,
        controller: Controller,
        files: Files,
        verify: bool = False,
        ca_file: str | None = None,
        connect: Callable[..., Any] = open_ecsp_tls,
        start_thread: Callable[[Callable[[], None]], None] | None = None,
        idle_timeout: float = IDLE_TIMEOUT,
    ) -> None:
        self._mac = mac
        self._version = version
        self._ver_cap = ver_cap
        self._controller = controller
        self._files = files
        self._verify = verify
        self._ca_file = ca_file
        self._connect = connect
        self._start_thread = start_thread or _daemon_thread
        self._idle_timeout = idle_timeout

    def reconcile(
        self,
        update: ApplyDeviceConfigurationCommand,
        capabilities: PlatformCapabilities,
    ) -> ReconciliationResult:
        request = update.transfer_channel
        if request is None:
            return ReconciliationResult(applied=True, changed=False)
        if not capabilities.supports_packet_capture:
            return ReconciliationResult(
                applied=False, changed=False, error="file transfer is not supported on this AP"
            )
        if request.encrypted:
            # Sent only to an EAP with an encrypted session, which the agent
            # does not have (Inferred).
            return ReconciliationResult(
                applied=False, changed=False, error="encrypted file transfer is not supported"
            )
        controller = self._controller()
        if controller is None:
            return ReconciliationResult(applied=False, changed=False, error="controller address unknown")
        host, controller_id = controller
        try:
            sock = self._open(host, request.port, request.token, controller_id)
        except (OSError, ValueError, EOFError) as exc:
            log.warning("File transfer connection to %s:%d failed: %s", host, request.port, exc)
            return ReconciliationResult(applied=False, changed=False, error="file transfer connection failed")
        log.info("File transfer connection open to %s:%d", host, request.port)
        self._start_thread(lambda: self._serve(sock, controller_id))
        return ReconciliationResult(applied=True, changed=False)

    def _open(self, host: str, port: int, token: str, controller_id: str) -> Any:
        sock = self._connect(host, port, timeout=CONNECT_TIMEOUT, verify=self._verify, ca_file=self._ca_file)
        try:
            send_tcp_message(sock, self._message(MessageType.PRE_CONNECT_INFO, {"token": token}, controller_id))
            deadline = time.monotonic() + CONNECT_TIMEOUT
            while time.monotonic() < deadline:
                reply, _ = recv_tcp_message(sock)
                header = reply.get("header") or {}
                if int(header.get("type", -1)) != int(MessageType.PRE_CONNECT_INFO_RESPONSE):
                    continue
                body = reply.get("body") or {}
                error = int(header.get("error", 0)) or int(body.get("errCode", 0))
                if error:
                    raise ValueError(f"controller refused the transfer token (error {error})")
                return sock
            raise ValueError("no answer to the transfer pre-connect")
        except BaseException:
            sock.close()
            raise

    def _serve(self, sock: Any, controller_id: str) -> None:
        sock.settimeout(self._idle_timeout)
        try:
            while True:
                message, _ = recv_tcp_message(sock)
                header = message.get("header") or {}
                if int(header.get("type", -1)) != int(MessageType.FILE_TRANSFER_REQUEST_V2):
                    continue
                body = transfer_reply_body(message.get("body"), self._files)
                info = body["fileTransfer"]
                log.info(
                    "File transfer part %s of %s: errCode=%d",
                    info["partition"],
                    info["fileName"],
                    info["errCode"],
                )
                send_tcp_message(sock, self._message(MessageType.FILE_TRANSFER_RESPONSE_V2, body, controller_id))
        except (socket.timeout, EOFError, ConnectionError, OSError, ValueError):
            pass
        finally:
            try:
                sock.close()
            except OSError:
                pass
            log.info("File transfer connection closed")

    def _message(self, msg_type: MessageType, body: dict[str, Any], controller_id: str) -> dict[str, Any]:
        return build_message(
            mac=self._mac,
            msg_type=msg_type,
            body=body,
            version=self._version,
            ver_cap=self._ver_cap,
            seq=None,
            dest=controller_id,
            timestamp=int(time.time() * 1000),
        )


def _daemon_thread(target: Callable[[], None]) -> None:
    threading.Thread(target=target, name="file-transfer", daemon=True).start()
