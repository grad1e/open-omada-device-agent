"""Pass RADIUS CoA and Disconnect requests to hostapd's per-SSID listeners.

hostapd's CoA listener (``dae_*``) finds only the clients of its own SSID
section, and two sections listening on port 3799 crashed hostapd (Observed:
lab, OpenWrt 25.12.6, wpad-mbedtls 2025.08.26). So each section listens on
its own local port (uci.py), and this relay takes requests on port 3799 and
passes them on unchanged.

A request goes only to sections whose RADIUS server (``openomada_coa_client``)
sent it. The relay returns the first ACK. If no section knows the client, it
returns the last NAK. hostapd still checks the password: the relay does not
know it and does not change the packet, so the reply stays valid for the
sender.
"""
from __future__ import annotations

import logging
import socket
import threading
import time
from collections.abc import Callable, Mapping

from .command_runner import CommandRunner, SubprocessRunner
from .uci_security import COA_CLIENT_OPTION, COA_LOCAL_CLIENT, COA_PORT
from .uci_syntax import parse_uci_show

log = logging.getLogger("open_omada.openwrt.coa_relay")

DISCONNECT_REQUEST = 40
COA_REQUEST = 43
ACKS = {41, 44}
REQUESTS = {DISCONNECT_REQUEST, COA_REQUEST}
RADIUS_HEADER_BYTES = 20
MAX_PACKET_BYTES = 4096
ANSWER_TIMEOUT_SECONDS = 1.0
BIND_RETRY_SECONDS = 30.0

Targets = Mapping[str, tuple[int, ...]]


def coa_targets(sections: Mapping[str, Mapping[str, str]]) -> dict[str, tuple[int, ...]]:
    """{RADIUS server address: local CoA ports} from ``uci show wireless``."""
    targets: dict[str, list[int]] = {}
    for name in sorted(sections):
        options = sections[name]
        client = options.get(COA_CLIENT_OPTION, "")
        if options.get("openomada_managed") != "1" or options.get("dae_client") != COA_LOCAL_CLIENT or not client:
            continue
        if options.get("disabled") == "1":
            continue
        try:
            port = int(options.get("dae_port", ""))
        except ValueError:
            continue
        targets.setdefault(client, []).append(port)
    return {client: tuple(ports) for client, ports in targets.items()}


class UciCoaTargets:
    """Reads the CoA ports the agent wrote, for each request."""

    def __init__(self, runner: CommandRunner | None = None) -> None:
        self._runner = runner or SubprocessRunner()

    def __call__(self) -> Targets:
        result = self._runner.run(["uci", "-q", "show", "wireless"])
        if result.returncode != 0:
            return {}
        return coa_targets(parse_uci_show(result.stdout))


class CoaRelay:
    def __init__(
        self,
        targets: Callable[[], Targets] | None = None,
        *,
        port: int = COA_PORT,
        timeout: float = ANSWER_TIMEOUT_SECONDS,
        ask: Callable[[bytes, int, float], bytes | None] | None = None,
    ) -> None:
        self._targets = targets or UciCoaTargets()
        self._port = port
        self._timeout = timeout
        self._ask = ask or ask_local

    def start(self, sleep: Callable[[float], None] = time.sleep) -> threading.Thread:
        thread = threading.Thread(target=self._serve, args=(sleep,), name="coa-relay", daemon=True)
        thread.start()
        return thread

    def _serve(self, sleep: Callable[[float], None]) -> None:
        while True:
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as server:
                    server.bind(("0.0.0.0", self._port))
                    log.info("RADIUS CoA relay listening on UDP %s", self._port)
                    while True:
                        packet, (host, port) = server.recvfrom(MAX_PACKET_BYTES)
                        reply = self.handle(packet, host)
                        if reply is not None:
                            server.sendto(reply, (host, port))
            except OSError as error:
                # hostapd from before the upgrade may still hold the port
                # until the next Wi-Fi reload.
                log.warning("RADIUS CoA relay cannot use UDP %s (%s); retrying", self._port, error)
            except Exception:  # noqa: BLE001 - keep relaying after a bad packet
                log.exception("RADIUS CoA relay failed; restarting it")
            sleep(BIND_RETRY_SECONDS)

    def handle(self, packet: bytes, source: str) -> bytes | None:
        """The reply to send back to ``source``, or None to send nothing."""
        if len(packet) < RADIUS_HEADER_BYTES or packet[0] not in REQUESTS:
            return None
        ports = self._targets().get(source, ())
        if not ports:
            log.warning("RADIUS CoA request from %s dropped: no SSID takes CoA from it", source)
            return None
        reply = None
        for port in ports:
            answer = self._ask(packet, port, self._timeout)
            if answer is None or len(answer) < RADIUS_HEADER_BYTES or answer[1] != packet[1]:
                continue
            if answer[0] in ACKS:
                return answer
            reply = answer
        return reply


def ask_local(packet: bytes, port: int, timeout: float) -> bytes | None:
    """Send ``packet`` to hostapd on a local port and wait for its answer."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
        client.bind((COA_LOCAL_CLIENT, 0))
        client.settimeout(timeout)
        try:
            client.sendto(packet, (COA_LOCAL_CLIENT, port))
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                answer = client.recv(MAX_PACKET_BYTES)
                if len(answer) >= 2 and answer[1] == packet[1]:
                    return answer
        except OSError:
            return None
    return None
