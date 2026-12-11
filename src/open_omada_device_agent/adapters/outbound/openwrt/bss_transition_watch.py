"""Watch hostapd for clients that accepted a roam request (802.11v BSS Transition).

A client that accepts a request moves to another AP without telling this
one. hostapd keeps it listed until its inactivity timer runs out, 5 minutes
by default (``ap_max_inactivity``). Until then the agent would report it to
the controller and Non-Stick would ask it to roam again (Observed: lab,
2026-12-06).

hostapd sends a ``bss-transition-response`` ubus notification for every
answer, with ``status-code`` 0 when the client accepts (Observed: the same
answer shows in the system log as ``BSS-TM-RESP ... status_code=0``; the
notification and field names are in the ``wpad`` 25.12 binary). The
notification names no interface, so there is one ``ubus subscribe`` process
per hostapd interface. Each runs for at most a minute (``ubus -t``) and then
subscribes again, so it never stays attached to a hostapd object that a wifi
reload replaced.
"""
from __future__ import annotations

import json
import logging
import re
import subprocess
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from typing import Any

from .non_stick_candidates import describe_report

log = logging.getLogger("open_omada.openwrt.non_stick")

_MAC = re.compile(r"^[0-9a-f]{2}(:[0-9a-f]{2}){5}$")
SUBSCRIBE_SECONDS = 60  # one ``ubus subscribe`` run, then subscribe again
RESTART_SECONDS = 5.0  # wait after a run that ended early (no hostapd object yet)
_NOTIFICATION = "bss-transition-response"


@dataclass(frozen=True)
class AcceptedRoam:
    iface: str
    mac: str
    target: str | None


def accepted_roam(iface: str, message: Any) -> AcceptedRoam | None:
    """The accepted roam in one ``ubus subscribe`` message, or None."""
    if not isinstance(message, dict):
        return None
    body = message.get("bss-transition-response")
    if not isinstance(body, dict) or body.get("status-code") != 0:
        return None
    mac = body.get("address", body.get("addr"))
    if not isinstance(mac, str) or not _MAC.match(mac.lower()):
        return None
    target = body.get("target-bssid")
    return AcceptedRoam(iface, mac.lower(), target.lower() if isinstance(target, str) else None)


# BSS Transition Management status codes (IEEE 802.11-2020 Table 9-428).
_STATUS = {
    1: "refused",
    2: "refused, too few beacons",
    3: "refused, too little capacity",
    4: "refused, BSS termination not wanted",
    5: "refused, BSS termination delay asked",
    6: "refused, has its own candidate list",
    7: "refused, no suitable candidate",
    8: "refused, leaving the ESS",
}
_NEIGHBOR_REPORT = 52


def client_candidates(hex_list: str) -> list[str]:
    """The client's own candidates: Neighbor Report elements in hex, as hostapd passes them."""
    try:
        data = bytes.fromhex(hex_list)
    except ValueError:
        return []
    found = []
    position = 0
    while position + 2 <= len(data):
        element_id, length = data[position], data[position + 1]
        body = data[position + 2 : position + 2 + length]
        position += 2 + length
        if element_id == _NEIGHBOR_REPORT and len(body) == length:
            text = describe_report(body)
            if text is not None:
                found.append(text)
    return found


def refused_roam(message: Any) -> str | None:
    """A log line for an answer that is not an accept, or None.

    hostapd adds ``candidate-list`` when the client sends its own list, as
    with status 6 (field name in the ``wpad`` 25.12 binary; Observed on home
    Jios: one phone answered 6 to most requests).
    """
    if not isinstance(message, dict):
        return None
    body = message.get("bss-transition-response")
    if not isinstance(body, dict):
        return None
    status = body.get("status-code")
    mac = body.get("address", body.get("addr"))
    if not isinstance(status, int) or status == 0 or not isinstance(mac, str):
        return None
    if isinstance(status, bool):
        # ``ubus subscribe`` prints hostapd's 8-bit fields as true or false,
        # so only "not 0" is known (Observed: lab Jio, 2026-12-11). The code
        # is in the system log line ``BSS-TM-RESP ... status_code=``.
        text = f"{mac.lower()} refused"
    else:
        text = f"{mac.lower()} {_STATUS.get(status, 'refused')} (status {status})"
    hex_list = body.get("candidate-list")
    candidates = client_candidates(hex_list) if isinstance(hex_list, str) else []
    if candidates:
        text += f"; its candidates: {', '.join(candidates)}"
    return text


def json_messages(lines: Iterable[str]) -> Iterator[Any]:
    """Roam answers from ``ubus subscribe`` output, which prints one JSON object per line.

    Other notifications are skipped without parsing them.
    """
    for line in lines:
        if _NOTIFICATION not in line:
            continue
        try:
            yield json.loads(line)
        except ValueError:
            log.debug("Ignoring unreadable hostapd notification: %.200s", line)


def _subscribe_lines(iface: str, stop: threading.Event) -> Iterator[str]:
    process = subprocess.Popen(
        ["ubus", "-t", str(SUBSCRIBE_SECONDS), "subscribe", f"hostapd.{iface}"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )

    def kill_on_stop() -> None:
        while process.poll() is None:
            if stop.wait(1.0):
                process.kill()
                return

    threading.Thread(target=kill_on_stop, name=f"bss-tm-stop-{iface}", daemon=True).start()
    try:
        assert process.stdout is not None
        yield from process.stdout
    finally:
        process.kill()
        process.wait()


class BssTransitionWatch:
    """Collects accepted roams from one subscriber thread per interface."""

    def __init__(
        self,
        lines: Callable[[str, threading.Event], Iterable[str]] = _subscribe_lines,
        *,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._lines = lines
        self._sleep = sleep
        self._clock = clock
        self._lock = threading.Lock()
        self._accepted: list[AcceptedRoam] = []
        self._watchers: dict[str, threading.Event] = {}

    def watch(self, ifaces: Iterable[str]) -> None:
        """Watch exactly these interfaces: start new ones, stop the rest."""
        wanted = set(ifaces)
        for iface in set(self._watchers) - wanted:
            self._watchers.pop(iface).set()
        for iface in wanted - set(self._watchers):
            stop = threading.Event()
            self._watchers[iface] = stop
            threading.Thread(
                target=self._run, args=(iface, stop), name=f"bss-tm-{iface}", daemon=True
            ).start()

    def take(self) -> list[AcceptedRoam]:
        with self._lock:
            accepted, self._accepted = self._accepted, []
        return accepted

    def add(self, roam: AcceptedRoam) -> None:
        with self._lock:
            self._accepted.append(roam)

    def _run(self, iface: str, stop: threading.Event) -> None:
        while not stop.is_set():
            started = self._clock()
            try:
                for message in json_messages(self._lines(iface, stop)):
                    refusal = refused_roam(message)
                    if refusal is not None:
                        log.info("Non-Stick: %s on %s", refusal, iface)
                    roam = accepted_roam(iface, message)
                    if roam is not None:
                        log.info(
                            "Non-Stick: %s on %s accepted the roam request%s",
                            roam.mac,
                            iface,
                            f" to {roam.target}" if roam.target else "",
                        )
                        self.add(roam)
            except Exception:  # noqa: BLE001 - keep watching
                log.exception("Watching hostapd.%s for roam answers failed", iface)
            if not stop.is_set() and self._clock() - started < RESTART_SECONDS:
                # No hostapd object (wifi down or reloading): wait before trying again.
                self._sleep(RESTART_SECONDS)
