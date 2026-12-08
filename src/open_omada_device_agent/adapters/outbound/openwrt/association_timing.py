"""Measure how long each client took to join, for the controller's ``aTime``.

The controller scores a client's association time in ms (Observed:
controller 6.3.0.112 health code, 10 under 2000 ms, 1 at 11000 ms). An
EAP225 in the lab reported 10 to 90 ms (Observed: the lab controller's client
health records, 2026-12-05 to 2026-12-07). That fits the time from the first
authentication frame to the end of the WPA handshake, without DHCP
(Inferred).

hostapd sends ubus notifications to its subscribers: ``auth`` and ``assoc``
for each request, and ``sta-authorized`` when the client may pass traffic
(OpenWrt hostapd ``ubus.c``; ``sta-authorized`` is in the ``wpad`` 25.12
binary). The time from the first ``auth`` or ``assoc`` to ``sta-authorized``
is the association time.

There is one ``ubus subscribe`` process per hostapd interface, renewed every
minute like the roam watcher. A join that spans a renewal is not measured;
the client then has no ``aTime``, as before.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from typing import Any

from .bss_transition_watch import RESTART_SECONDS, _subscribe_lines

log = logging.getLogger("open_omada.openwrt.association")

_MAC = re.compile(r"^[0-9a-f]{2}(:[0-9a-f]{2}){5}$")
_START_EVENTS = ("auth", "assoc")
_DONE_EVENT = "sta-authorized"
# A join attempt older than this is dropped: the client gave up, and its next
# attempt starts a new timer.
PENDING_SECONDS = 30.0


@dataclass(frozen=True)
class HostapdEvent:
    name: str
    mac: str


def hostapd_event(message: Any) -> HostapdEvent | None:
    """The join event in one ``ubus subscribe`` message, or None."""
    if not isinstance(message, dict) or len(message) != 1:
        return None
    ((name, body),) = message.items()
    if name not in (*_START_EVENTS, _DONE_EVENT) or not isinstance(body, dict):
        return None
    mac = body.get("address")
    if not isinstance(mac, str) or not _MAC.match(mac.lower()):
        return None
    return HostapdEvent(name, mac.lower())


def event_messages(lines: Iterable[str]) -> Iterator[Any]:
    """Join events from ``ubus subscribe`` output; probe requests are skipped unparsed."""
    for line in lines:
        head = line.lstrip()[:20]
        if not any(f'"{name}"' in head for name in (*_START_EVENTS, _DONE_EVENT)):
            continue
        try:
            yield json.loads(line)
        except ValueError:
            continue


class AssociationTimes:
    """Association time in ms per client MAC, from hostapd join events."""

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
        self._pending: dict[tuple[str, str], float] = {}
        self._times: dict[str, int] = {}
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
                target=self._run, args=(iface, stop), name=f"assoc-time-{iface}", daemon=True
            ).start()

    def times(self) -> dict[str, int]:
        with self._lock:
            return dict(self._times)

    def retain(self, macs: Iterable[str]) -> None:
        """Forget clients that are no longer connected."""
        keep = set(macs)
        with self._lock:
            for mac in set(self._times) - keep:
                del self._times[mac]

    def handle(self, iface: str, event: HostapdEvent) -> None:
        now = self._clock()
        key = (iface, event.mac)
        with self._lock:
            # Drop every attempt that never finished (wrong password, a phone
            # that gave up), so random MACs that never come back do not pile up.
            for stale in [k for k, t in self._pending.items() if now - t > PENDING_SECONDS]:
                del self._pending[stale]
            started = self._pending.get(key)
            if event.name in _START_EVENTS:
                if started is None:
                    self._pending[key] = now
                return
            if started is None:
                return
            del self._pending[key]
            ms = max(0, round((now - started) * 1000))
            self._times[event.mac] = ms
        log.debug("Client %s joined %s in %d ms", event.mac, iface, ms)

    def _run(self, iface: str, stop: threading.Event) -> None:
        while not stop.is_set():
            started = self._clock()
            try:
                for message in event_messages(self._lines(iface, stop)):
                    event = hostapd_event(message)
                    if event is not None:
                        self.handle(iface, event)
            except Exception:  # noqa: BLE001 - keep watching
                log.exception("Watching hostapd.%s for join events failed", iface)
            if not stop.is_set() and self._clock() - started < RESTART_SECONDS:
                self._sleep(RESTART_SECONDS)
