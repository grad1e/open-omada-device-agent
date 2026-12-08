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

Each finished join is also reported once in the INFORM key ``connRec``, as an
EAP does (Observed: EAP225-Outdoor INFORM read on the lab controller,
2026-12-08). One record per join lists its steps in ``errItems``. The top 4
bits of ``errCode`` name the step and the low bits the result, 1 for success:
``0x10000001`` authentication, ``0x20000001`` association and
``0x50000001`` the 4-way handshake. The EAP sent the handshake step for an
open SSID too, so the agent sends it for every SSID. ``t`` is the step's
start in epoch ms and ``dur`` its length in ms: authentication takes 0, the
association runs from the first ``auth`` to the first ``assoc``, and the
handshake from there to ``sta-authorized`` (Observed: EAP225, 0, 5 and 28 ms,
totalDur 33). The controller shows these as the client's association and
authentication time (Observed: ``assocTime`` 5 and ``authTime`` 28 in its
client health records).

A wrong Wi-Fi password is reported too, as the EAP does: the handshake step
then has result 0x72 (``0x50000072``; 114 is ``INCORRECT_PASSWORD`` in the
controller's code). hostapd sends ``key-mismatch`` for each handshake try
with a wrong key. The attempt ends at the next ``auth`` or ``assoc`` from the
client, a ``deauth``, ``disassoc`` or ``local-deauth``, or after
``PENDING_SECONDS``. Its handshake runs from ``assoc`` to the last
``key-mismatch``. The EAP's ran about 4 s, which includes its last retry
timeout, so the agent's is about 1 s shorter (Inferred). Other failures,
DHCP and a client leaving have their own records on an EAP; the agent does
not send those yet.

The same events fill the INFORM key ``radioAccess``: one entry per radio
with ``rid``, ``probeReqNum``, ``authNum`` and ``devNum``, counted since the
last INFORM (Observed: EAP225-Outdoor, counts start again each INFORM;
``devNum`` stayed 0 on a radio whose probes came only from its own client).
``probeReqNum`` counts hostapd ``probe`` events and ``authNum`` its ``auth``
events. ``devNum`` counts the MACs that sent a probe and are not connected to
the AP (Inferred: the controller reads it as the number of devices around
the AP). A broadcast probe reaches every SSID on a radio, so probes are
counted on one interface per radio only. The controller uses ``devNum`` and
``authNum`` in its anomaly analysis (Observed: controller 6.3.0.112 code).
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from ....util.mac_format import to_omada
from .bss_transition_watch import RESTART_SECONDS, _subscribe_lines
from .roam_records import RoamRecords

log = logging.getLogger("open_omada.openwrt.association")

_MAC = re.compile(r"^[0-9a-f]{2}(:[0-9a-f]{2}){5}$")
_START_EVENTS = ("auth", "assoc")
_DONE_EVENT = "sta-authorized"
_MISMATCH_EVENT = "key-mismatch"
_LEAVE_EVENTS = ("deauth", "disassoc", "local-deauth")
_PROBE_EVENT = "probe"
_ROAM_ANSWER_EVENT = "bss-transition-response"
_EVENTS = (
    *_START_EVENTS,
    _DONE_EVENT,
    _MISMATCH_EVENT,
    *_LEAVE_EVENTS,
    _PROBE_EVENT,
    _ROAM_ANSWER_EVENT,
)
# A probe line is long (capabilities); only its sender is read, without JSON.
_PROBE_ADDRESS = re.compile(r'"address"\s*:\s*"([0-9A-Fa-f:]{17})"')
# Probe senders kept per radio between INFORMs, so a busy place cannot grow
# the set without end.
MAX_PROBE_SENDERS = 1024
# A join attempt older than this is dropped: the client gave up, and its next
# attempt starts a new timer.
PENDING_SECONDS = 30.0
# Finished joins waiting for the next INFORM. A controller that is away for a
# long time gets only the latest ones.
MAX_JOINS = 64
# errCode step bits (top 4 bits); the low bits hold the result, 1 = success.
STEP_AUTH = 0x10000000
STEP_ASSOCIATION = 0x20000000
STEP_HANDSHAKE = 0x50000000
RESULT_SUCCESS = 1
# Handshake result for a wrong key (Observed: EAP225 ``0x50000072``).
RESULT_INCORRECT_PASSWORD = 0x72


@dataclass(frozen=True)
class InterfaceLabel:
    """What a join record says about the interface it happened on."""

    ssid: str
    radio_id: int


@dataclass(frozen=True)
class JoinRecord:
    """One finished join, with the time of each step."""

    mac: str
    ssid: str
    radio_id: int
    started_ms: int
    # False when hostapd sent no ``auth`` event before ``assoc``; the record
    # then has no authentication step.
    authenticated: bool
    association_ms: int
    handshake_ms: int
    # True when the handshake failed with a wrong key.
    wrong_key: bool = False

    @property
    def total_ms(self) -> int:
        return self.association_ms + self.handshake_ms

    def err_items(self) -> list[dict[str, int]]:
        items = []
        if self.authenticated:
            items.append(_err_item(STEP_AUTH, self.started_ms, 0))
        items.append(_err_item(STEP_ASSOCIATION, self.started_ms, self.association_ms))
        items.append(
            _err_item(
                STEP_HANDSHAKE,
                self.started_ms + self.association_ms,
                self.handshake_ms,
                RESULT_INCORRECT_PASSWORD if self.wrong_key else RESULT_SUCCESS,
            )
        )
        return items


def _err_item(
    step: int, start_ms: int, duration_ms: int, result: int = RESULT_SUCCESS
) -> dict[str, int]:
    # The EAP sends 0 for the server and RSSI fields of these steps.
    return {
        "errCode": step | result,
        "t": start_ms,
        "dur": duration_ms,
        "srvDelay": 0,
        "rssi": 0,
        "srvIp": 0,
    }


def connection_record_payload(joins: Iterable[JoinRecord]) -> dict[str, Any] | None:
    """The INFORM ``connRec`` for these joins, or None when there are none."""
    ssid_index: dict[str, int] = {}
    by_mac: dict[str, list[dict[str, Any]]] = {}
    for join in joins:
        index = ssid_index.setdefault(join.ssid, len(ssid_index))
        by_mac.setdefault(join.mac, []).append(
            {
                "ssidIndex": index,
                # The EAP sends an empty bssidTbl and index 0.
                "bssidIndex": 0,
                "rid": join.radio_id,
                "step": 1,
                "totalDur": join.total_ms,
                "errItems": join.err_items(),
            }
        )
    if not by_mac:
        return None
    return {
        "ssidTbl": [{"index": index, "ssid": ssid} for ssid, index in ssid_index.items()],
        "bssidTbl": [],
        "record": [{"mac": to_omada(mac), "items": items} for mac, items in by_mac.items()],
    }


@dataclass
class _Pending:
    started: float
    started_wall: float
    authenticated: bool
    associated: float | None = None
    # Time of the last ``key-mismatch``; None while no try failed.
    mismatch: float | None = None


@dataclass(frozen=True)
class HostapdEvent:
    name: str
    mac: str
    # Only for ``bss-transition-response``: whether the client accepted the
    # roam request, and the BSSID it named.
    accepted: bool | None = None
    target: str | None = None


def hostapd_event(message: Any) -> HostapdEvent | None:
    """The join event in one ``ubus subscribe`` message, or None."""
    if not isinstance(message, dict) or len(message) != 1:
        return None
    ((name, body),) = message.items()
    if name not in _EVENTS or not isinstance(body, dict):
        return None
    mac = body.get("address")
    if not isinstance(mac, str) or not _MAC.match(mac.lower()):
        return None
    if name == _ROAM_ANSWER_EVENT:
        # wpad 25.12 sends ``status-code`` as a boolean (false = accepted);
        # a number 0 means accepted too.
        status = body.get("status-code")
        if not isinstance(status, (bool, int)):
            return None
        target = body.get("target-bssid")
        if not isinstance(target, str) or not _MAC.match(target.lower()):
            target = None
        return HostapdEvent(
            name, mac.lower(), accepted=status == 0, target=None if target is None else target.lower()
        )
    return HostapdEvent(name, mac.lower())


def event_messages(lines: Iterable[str]) -> Iterator[Any]:
    """Join and probe events from ``ubus subscribe`` output.

    A probe is returned with its sender only; the rest of its line is not
    parsed.
    """
    for line in lines:
        head = line.lstrip()[:40]
        if f'"{_PROBE_EVENT}"' in head:
            match = _PROBE_ADDRESS.search(line)
            if match is not None:
                yield {_PROBE_EVENT: {"address": match.group(1)}}
            continue
        if not any(f'"{name}"' in head for name in _EVENTS):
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
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        self._lines = lines
        self._sleep = sleep
        self._clock = clock
        self._wall_clock = wall_clock
        self._lock = threading.Lock()
        self._pending: dict[tuple[str, str], _Pending] = {}
        self._times: dict[str, int] = {}
        self._joins: deque[JoinRecord] = deque(maxlen=MAX_JOINS)
        self._labels: dict[str, InterfaceLabel] = {}
        self._watchers: dict[str, threading.Event] = {}
        # radioAccess counts per radio id since the last INFORM.
        self._probe_ifaces: frozenset[str] = frozenset()
        self._probes: dict[int, int] = {}
        self._auths: dict[int, int] = {}
        self._probe_senders: dict[int, set[str]] = {}
        self._connected: frozenset[str] = frozenset()
        self._roams = RoamRecords()

    def watch(
        self, ifaces: Iterable[str], labels: Mapping[str, InterfaceLabel] | None = None
    ) -> None:
        """Watch exactly these interfaces: start new ones, stop the rest.

        ``labels`` gives the SSID and radio of each interface for the join
        records; a join on an interface without one gets no record.
        """
        wanted = set(ifaces)
        if labels is not None:
            first: dict[int, str] = {}
            for iface, label in sorted(labels.items()):
                first.setdefault(label.radio_id, iface)
            with self._lock:
                self._labels = dict(labels)
                self._probe_ifaces = frozenset(first.values())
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

    def take_joins(self) -> list[JoinRecord]:
        """Finished joins since the last call; each is returned once."""
        with self._lock:
            self._expire(self._clock())
            joins = list(self._joins)
            self._joins.clear()
        return joins

    def connection_records(self) -> dict[str, Any] | None:
        """The INFORM ``connRec`` for joins since the last call, or None."""
        return connection_record_payload(self.take_joins())

    def roam_records(self) -> list[dict[str, Any]] | None:
        """The INFORM ``roamRec`` since the last call, or None when there is none."""
        with self._lock:
            return self._roams.take()

    def radio_access(self) -> list[dict[str, int]] | None:
        """The INFORM ``radioAccess`` since the last call, or None before any watch.

        Every labelled radio gets an entry, with zeros when nothing was heard.
        """
        with self._lock:
            radios = sorted({label.radio_id for label in self._labels.values()})
            items = [
                {
                    "rid": rid,
                    "devNum": len(self._probe_senders.get(rid, set()) - self._connected),
                    "probeReqNum": self._probes.get(rid, 0),
                    "authNum": self._auths.get(rid, 0),
                }
                for rid in radios
            ]
            self._probes.clear()
            self._auths.clear()
            self._probe_senders.clear()
        return items or None

    def retain(self, macs: Iterable[str]) -> None:
        """Forget clients that are no longer connected."""
        keep = set(macs)
        with self._lock:
            self._connected = frozenset(keep)
            for mac in set(self._times) - keep:
                del self._times[mac]

    def handle(self, iface: str, event: HostapdEvent) -> None:
        now = self._clock()
        key = (iface, event.mac)
        ms: int | None = None
        with self._lock:
            if event.name == _PROBE_EVENT:
                self._count_probe(iface, event.mac)
                return
            if event.name == _ROAM_ANSWER_EVENT:
                label = self._labels.get(iface)
                if label is not None and event.accepted is not None:
                    self._roams.add(
                        event.mac,
                        accepted=event.accepted,
                        radio_id=label.radio_id,
                        target=event.target,
                        wall_ms=round(self._wall_clock() * 1000),
                    )
                return
            if event.name == "auth":
                label = self._labels.get(iface)
                if label is not None:
                    self._auths[label.radio_id] = self._auths.get(label.radio_id, 0) + 1
            self._expire(now)
            pending = self._pending.get(key)
            if event.name in _START_EVENTS:
                if pending is not None and pending.mismatch is not None:
                    # A new try after a wrong key: the failed one is over.
                    self._close_failed(key, pending)
                    pending = None
                if pending is None:
                    pending = _Pending(
                        started=now,
                        started_wall=self._wall_clock(),
                        authenticated=event.name == "auth",
                    )
                    self._pending[key] = pending
                if event.name == "assoc" and pending.associated is None:
                    pending.associated = now
                return
            if pending is None:
                return
            if event.name == _MISMATCH_EVENT:
                pending.mismatch = now
                return
            if event.name in _LEAVE_EVENTS:
                if pending.mismatch is not None:
                    self._close_failed(key, pending)
                else:
                    # Left before the end; no result code is known for that.
                    del self._pending[key]
                return
            del self._pending[key]
            ms = _ms(now - pending.started)
            self._times[event.mac] = ms
            self._record(key, pending, now, wrong_key=False)
        log.debug("Client %s joined %s in %d ms", event.mac, iface, ms)

    def _count_probe(self, iface: str, mac: str) -> None:
        label = self._labels.get(iface)
        if label is None or iface not in self._probe_ifaces:
            return
        rid = label.radio_id
        self._probes[rid] = self._probes.get(rid, 0) + 1
        senders = self._probe_senders.setdefault(rid, set())
        if len(senders) < MAX_PROBE_SENDERS:
            senders.add(mac)

    def _expire(self, now: float) -> None:
        # Close every attempt that never finished (wrong password, a phone
        # that gave up), so random MACs that never come back do not pile up.
        for key, pending in list(self._pending.items()):
            if now - pending.started > PENDING_SECONDS:
                if pending.mismatch is not None:
                    self._close_failed(key, pending)
                else:
                    del self._pending[key]

    def _close_failed(self, key: tuple[str, str], pending: _Pending) -> None:
        del self._pending[key]
        end = pending.mismatch if pending.mismatch is not None else pending.started
        self._record(key, pending, end, wrong_key=True)
        log.debug("Client %s failed to join %s: wrong key", key[1], key[0])

    def _record(
        self, key: tuple[str, str], pending: _Pending, end: float, *, wrong_key: bool
    ) -> None:
        iface, mac = key
        label = self._labels.get(iface)
        if label is None:
            return
        associated = pending.associated if pending.associated is not None else end
        self._joins.append(
            JoinRecord(
                mac=mac,
                ssid=label.ssid,
                radio_id=label.radio_id,
                started_ms=round(pending.started_wall * 1000),
                authenticated=pending.authenticated,
                association_ms=_ms(associated - pending.started),
                handshake_ms=_ms(end - associated),
                wrong_key=wrong_key,
            )
        )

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


def _ms(seconds: float) -> int:
    return max(0, round(seconds * 1000))
