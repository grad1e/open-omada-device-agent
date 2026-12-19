"""Non-Stick Roaming sent by the agent itself (SET key ``roaming``).

An EAP with Non-Stick on seems to send an 802.11v roam suggestion to a
client whose signal is weak and let the client choose where to go
(Inferred: TP-Link community posts, which put the level near -70 dBm on
2.4 GHz and -74 dBm on 5 GHz). The agent does the same through hostapd's
ubus ``bss_transition_request``:

- Every 5 s it reads each hostapd interface's clients (``get_clients``).
  Before that it turns on BSS Transition in the beacons with
  ``bss_mgmt_enable``, as usteer does: a client may ignore a request from an
  AP that does not announce it, and OpenWrt sets ``bss_transition`` only on
  SSIDs with Load Balance. The call changes nothing when it is already on
  and does not drop clients. It stays on until hostapd restarts.
- A client is asked to roam when its signal stayed below -72 dBm for three
  reads in a row (about 10 s). Clients get a minute after joining first, and
  at most one request a minute after that.
- Only clients that are authorized, not WDS, and announce BSS Transition
  support (extended capability bit 19) are asked.
- The request lists up to 4 other APs with the same SSID as candidates,
  strongest first, from a background neighbour scan
  (``non_stick_candidates.py``). Such a request also sets ``abridged``, so
  APs not in the list, this AP's other band too, count as not preferred.
  The client may still pick any AP of the SSID, a real EAP too. Without candidates a phone answered with status 7
  ("no suitable candidate") and stayed (Observed: lab).
- ``disassociation_timer`` stays 0: with a non-zero timer hostapd itself
  disconnects the client when it runs out (hostapd ``wnm_send_bss_tm_req``).
  Only Force Disassociation (``forceDisassoc``) sets it, to about 10 s. The
  6.3 web UI has no control for it (Observed: the site settings page keeps
  ``forceDisassociationEnable`` only in its data model). A client
  disconnected that way gets only soft requests for the next 5 minutes, so
  a client with no other AP in range is disconnected at most once every
  5 minutes.

A client that accepts a request (``bss-transition-response`` with status 0,
see ``bss_transition_watch.py``) and then sends nothing for one 5 s read is
removed from hostapd with ``del_client`` (reason 12, BSS Transition, no
ban). Without that, hostapd keeps it for 5 minutes, the agent reports it to
the controller on this AP, and Non-Stick asks it to roam again (Observed:
lab). A client that keeps sending is left alone and is checked for at most
a minute.

The level and timings are the agent's choice; the controller sends none.
Ping-Pong Suppression and AI Roaming are logged, not applied. The settings
are kept in a state file, because a plain reconnect does not send them
again. This needs hostapd with 802.11v (full ``wpad``), not usteer.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from ....application.commands import ApplyDeviceConfigurationCommand
from ....application.contracts import PlatformCapabilities
from ....contexts.wireless.domain import RadioBand
from .bss_transition_watch import BssTransitionWatch
from .command_runner import CommandRunner, ReconciliationResult, SubprocessRunner
from .non_stick_candidates import NonStickCandidates, describe_candidates
from .rogue_ap_scan import band_for_frequency

log = logging.getLogger("open_omada.openwrt.non_stick")

THRESHOLD_DBM = -72
POLL_SECONDS = 5.0
LOW_READS = 3  # reads in a row below the level, POLL_SECONDS apart
SETTLE_SECONDS = 60.0  # leave a client alone for its first minute
REQUEST_INTERVAL_SECONDS = 60.0
KICK_BACKOFF_SECONDS = 300.0
# A client still here after this many requests in a row is asked less often:
# 10 minutes, then 20 and 40, then at most once an hour, until it accepts a
# roam. Seen at home: a phone ignored every request for 20 minutes. What an
# EAP does here is Unknown; these values are a guess (Inferred).
UNANSWERED_REQUESTS = 3
UNANSWERED_BACKOFF_SECONDS = 600.0
UNANSWERED_BACKOFF_MAX_SECONDS = 3600.0
# Forget a client's count after this long without a request, or when it
# has been away from this AP for ROAMED_AWAY_SECONDS.
UNANSWERED_FORGET_SECONDS = 7200.0
# A client gone for less than this keeps its count. At home one phone refused
# every request and re-joined the same AP within seconds each time, so the
# old rule (forget on leaving) gave it 46 requests in a day (Observed: home
# Jios, 2026-12-11). A real EAP650 on the same site sent no roam request in
# three days, and an EAP225-Outdoor sent two (Observed: home controller,
# `roamRec`, 2026-12-12 to 2026-12-14).
ROAMED_AWAY_SECONDS = 600.0
# Both in beacon intervals (about 100 ms each), as usteer sends them.
VALIDITY_PERIOD = 100
DISASSOC_TIMER = 100
UBUS_CALL_TIMEOUT = "5"
LEAVE_CHECK_SECONDS = 60.0  # how long to watch a client that accepted a roam
REASON_BSS_TRANSITION = 12  # IEEE 802.11 reason: disassociated because of BSS Transition

_IFACE = re.compile(r"^[A-Za-z0-9_.-]+$")
_MAC = re.compile(r"^[0-9a-f]{2}(:[0-9a-f]{2}){5}$")


@dataclass(frozen=True)
class NonStickSettings:
    enabled: bool = False
    force_disassociation: bool = False


@dataclass(frozen=True)
class RoamRequest:
    iface: str
    mac: str
    signal: int
    disassociate: bool
    candidates: tuple[str, ...] = ()

    def payload(self) -> dict[str, Any]:
        body: dict[str, Any] = {
            "addr": self.mac,
            "disassociation_imminent": self.disassociate,
            "validity_period": VALIDITY_PERIOD,
        }
        if self.disassociate:
            body["disassociation_timer"] = DISASSOC_TIMER
        if self.candidates:
            body["neighbors"] = list(self.candidates)
            # Abridged: APs not in the list count as not preferred. Without
            # it a client that accepted went to the strongest BSS it saw,
            # often this AP's other band, and Band Steering sent it back
            # (Observed: lab Jio, 2026-12-08, accepted requests with the
            # EAP as the only candidates ended on the Jio's own 2.4 GHz).
            body["abridged"] = True
        return body


def supports_bss_transition(client: Mapping[str, Any]) -> bool:
    """Extended capability bit 19 (BSS Transition), from hostapd ``get_clients``."""
    caps = client.get("extended_capabilities")
    return isinstance(caps, list) and len(caps) > 2 and isinstance(caps[2], int) and bool(caps[2] & 0x08)


@dataclass
class _PendingLeave:
    accepted_at: float
    rx_packets: int | None = None


@dataclass
class _Client:
    first_seen: float
    low_reads: int = 0
    last_request: float | None = None


@dataclass
class _Unanswered:
    """Requests a client got in a row without roaming, by MAC across this AP's interfaces."""

    count: int = 0
    last_request: float = 0.0
    wait_until: float = 0.0
    left_at: float | None = None


@dataclass
class NonStickPolicy:
    """Decides which clients to ask to roam; no I/O, so tests can drive it."""

    threshold: int = THRESHOLD_DBM
    _clients: dict[tuple[str, str], _Client] = field(default_factory=dict)
    _kicked: dict[str, float] = field(default_factory=dict)
    _unanswered: dict[str, _Unanswered] = field(default_factory=dict)

    def step(
        self,
        now: float,
        clients_by_iface: Mapping[str, Mapping[str, Mapping[str, Any]]],
        *,
        force: bool,
    ) -> list[RoamRequest]:
        seen: set[tuple[str, str]] = set()
        requests: list[RoamRequest] = []
        self._kicked = {
            mac: at for mac, at in self._kicked.items() if now - at < KICK_BACKOFF_SECONDS
        }
        self._unanswered = {
            mac: entry
            for mac, entry in self._unanswered.items()
            if now - entry.last_request < UNANSWERED_FORGET_SECONDS
        }
        for iface, clients in clients_by_iface.items():
            for mac, info in clients.items():
                key = (iface, mac)
                seen.add(key)
                state = self._clients.setdefault(key, _Client(first_seen=now))
                signal = info.get("signal")
                if (
                    not info.get("authorized")
                    or info.get("wds")
                    or not supports_bss_transition(info)
                    or not isinstance(signal, int)
                    or signal >= 0  # 0: hostapd has no reading yet
                ):
                    state.low_reads = 0
                    continue
                state.low_reads = state.low_reads + 1 if signal < self.threshold else 0
                if (
                    state.low_reads < LOW_READS
                    or now - state.first_seen < SETTLE_SECONDS
                    or (state.last_request is not None and now - state.last_request < REQUEST_INTERVAL_SECONDS)
                    or now < self._unanswered.get(mac, _Unanswered()).wait_until
                ):
                    continue
                disassociate = force and mac not in self._kicked
                if disassociate:
                    self._kicked[mac] = now
                state.last_request = now
                self._count_request(mac, now)
                requests.append(RoamRequest(iface, mac, signal, disassociate))
        for key in set(self._clients) - seen:
            del self._clients[key]
        # A client away from this AP for ROAMED_AWAY_SECONDS did roam (each AP
        # runs its own agent), so it starts with a clean count if it comes
        # back. One that re-joins sooner keeps its count and its wait.
        here = {mac for _iface, mac in seen}
        for mac, entry in list(self._unanswered.items()):
            if mac not in here:
                if entry.left_at is None:
                    entry.left_at = now
            elif entry.left_at is not None:
                if now - entry.left_at >= ROAMED_AWAY_SECONDS:
                    del self._unanswered[mac]
                else:
                    entry.left_at = None
        return requests

    def forget_clients(self) -> None:
        """Start over: each client waits a minute and needs three weak reads again.

        The disconnect back-off is kept, so turning Non-Stick off and on
        does not allow a second kick sooner.
        """
        self._clients.clear()

    def failed(self, request: RoamRequest) -> None:
        """hostapd refused the request: nobody was told to leave, so no back-off."""
        if request.disassociate:
            self._kicked.pop(request.mac, None)
        entry = self._unanswered.get(request.mac)
        if entry is not None:
            entry.count = max(0, entry.count - 1)
            entry.wait_until = 0.0

    def accepted(self, mac: str) -> None:
        """The client accepted a roam request: ask it at the usual pace again."""
        self._unanswered.pop(mac, None)

    def _count_request(self, mac: str, now: float) -> None:
        entry = self._unanswered.setdefault(mac, _Unanswered())
        entry.count += 1
        entry.last_request = now
        if entry.count >= UNANSWERED_REQUESTS:
            wait = min(
                UNANSWERED_BACKOFF_SECONDS * 2 ** (entry.count - UNANSWERED_REQUESTS),
                UNANSWERED_BACKOFF_MAX_SECONDS,
            )
            entry.wait_until = now + wait
            log.info(
                "Non-Stick: %s did not roam after %d requests; next request in %d min",
                mac,
                entry.count,
                round(wait / 60),
            )


def _shown(value: bool | None) -> str:
    return "not sent" if value is None else str(value)


class OpenWrtSoftRoaming:
    """Command port for SET key ``roaming``; the polling thread starts with ``start``."""

    def __init__(
        self,
        state_file: Path | str,
        *,
        runner: CommandRunner | None = None,
        clock: Callable[[], float] = time.monotonic,
        policy: NonStickPolicy | None = None,
        candidates: NonStickCandidates | None = None,
        watch: BssTransitionWatch | None = None,
    ) -> None:
        self._state_file = Path(state_file)
        self._runner = runner or SubprocessRunner()
        self._clock = clock
        self._policy = policy or NonStickPolicy()
        self._candidates = candidates
        self._watch = watch
        self._leaving: dict[tuple[str, str], _PendingLeave] = {}
        self._settings = self._load()

    @property
    def settings(self) -> NonStickSettings:
        return self._settings

    def reconcile(
        self,
        update: ApplyDeviceConfigurationCommand,
        capabilities: PlatformCapabilities,
    ) -> ReconciliationResult:
        roaming = update.roaming
        if roaming is None:
            return ReconciliationResult(applied=True, changed=False)
        log.info(
            "Site roaming: Non-Stick=%s, Force Disassociation=%s, Ping-Pong Suppression=%s (not applied), "
            "AI Roaming=%s (not applied), Fast Roaming=%s (802.11r is set per SSID)",
            *(_shown(value) for value in (
                roaming.non_stick,
                roaming.force_disassociation,
                roaming.ping_pong_suppression,
                roaming.ai_roaming,
                roaming.fast_roaming,
            )),
        )
        # A switch the controller left out keeps its current value.
        current = self._settings
        non_stick = current.enabled if roaming.non_stick is None else roaming.non_stick
        force = (
            current.force_disassociation
            if roaming.force_disassociation is None
            else roaming.force_disassociation
        )
        wanted = NonStickSettings(
            enabled=non_stick and capabilities.supports_non_stick,
            force_disassociation=non_stick and force,
        )
        if non_stick and not capabilities.supports_non_stick:
            log.info("Non-Stick Roaming needs hostapd with 802.11v (full wpad); not applied")
        if wanted == self._settings:
            return ReconciliationResult(applied=True, changed=False)
        try:
            self._save(wanted)
        except OSError as exc:
            # Still applied for this run; only a restart would forget it.
            log.warning("Could not save Non-Stick settings to %s: %s", self._state_file, exc)
            self._settings = wanted
            return ReconciliationResult(applied=True, changed=True, error=f"Non-Stick settings not saved: {exc}")
        self._settings = wanted
        log.info(
            "Non-Stick Roaming %s%s",
            "on" if wanted.enabled else "off",
            " with Force Disassociation" if wanted.enabled and wanted.force_disassociation else "",
        )
        return ReconciliationResult(applied=True, changed=True)

    def start(self, interval: float = POLL_SECONDS) -> threading.Thread:
        def run() -> None:
            while True:
                try:
                    self.poll()
                except Exception:  # noqa: BLE001 - keep the thread alive
                    log.exception("Non-Stick check failed")
                time.sleep(interval)

        thread = threading.Thread(target=run, name="non-stick", daemon=True)
        thread.start()
        return thread

    def poll(self) -> list[RoamRequest]:
        settings = self._settings
        if not settings.enabled:
            # Counts from before must not carry over when Non-Stick comes back.
            self._policy.forget_clients()
            self._leaving.clear()
            if self._watch is not None:
                self._watch.watch(())
            return []
        interfaces = self._interfaces()
        if self._watch is not None:
            self._watch.watch(interfaces)
        snapshot: dict[str, dict[str, Mapping[str, Any]]] = {}
        for iface in interfaces:
            self._runner.run(
                [
                    "ubus", "-t", UBUS_CALL_TIMEOUT, "call", f"hostapd.{iface}",
                    "bss_mgmt_enable", '{"bss_transition": true}',
                ]
            )
            snapshot[iface] = self._clients(iface)
        self._remove_departed(snapshot)
        if self._candidates is not None and self._has_weak_client(snapshot):
            # Scan now, so the candidates are ready when the client is asked.
            self._candidates.prefetch()
        requests = self._with_candidates(
            self._policy.step(self._clock(), snapshot, force=settings.force_disassociation)
        )
        for request in requests:
            result = self._runner.run(
                [
                    "ubus", "-t", UBUS_CALL_TIMEOUT, "call", f"hostapd.{request.iface}",
                    "bss_transition_request", json.dumps(request.payload()),
                ]
            )
            if result.returncode != 0:
                log.warning(
                    "Non-Stick: roam request to %s on %s failed: %s",
                    request.mac,
                    request.iface,
                    (result.stderr or result.stdout or f"exit {result.returncode}").strip(),
                )
                self._policy.failed(request)
                continue
            log.info(
                "Non-Stick: asked %s on %s (%d dBm) to roam, %d candidate(s)%s%s",
                request.mac,
                request.iface,
                request.signal,
                len(request.candidates),
                f" ({describe_candidates(request.candidates)})" if request.candidates else "",
                ", disconnecting in about 10 s" if request.disassociate else "",
            )
        return requests

    def _remove_departed(self, snapshot: dict[str, dict[str, Mapping[str, Any]]]) -> None:
        """Remove clients that accepted a roam and then went quiet; drop them from ``snapshot``."""
        now = self._clock()
        if self._watch is not None:
            for roam in self._watch.take():
                self._leaving[(roam.iface, roam.mac)] = _PendingLeave(now)
                self._policy.accepted(roam.mac)
        for key, pending in list(self._leaving.items()):
            iface, mac = key
            info = snapshot.get(iface, {}).get(mac)
            rx = _rx_packets(info) if info is not None else None
            if rx is None or now - pending.accepted_at > LEAVE_CHECK_SECONDS:
                # Gone already, no counter to compare, or it stayed.
                del self._leaving[key]
                continue
            if pending.rx_packets is None or rx != pending.rx_packets:
                pending.rx_packets = rx
                continue
            del self._leaving[key]
            result = self._runner.run(
                [
                    "ubus", "-t", UBUS_CALL_TIMEOUT, "call", f"hostapd.{iface}", "del_client",
                    json.dumps(
                        {"addr": mac, "reason": REASON_BSS_TRANSITION, "deauth": False, "ban_time": 0}
                    ),
                ]
            )
            if result.returncode != 0:
                log.warning(
                    "Non-Stick: could not remove %s from %s after it roamed: %s",
                    mac,
                    iface,
                    (result.stderr or result.stdout or f"exit {result.returncode}").strip(),
                )
                continue
            snapshot[iface].pop(mac, None)
            log.info("Non-Stick: %s left %s after accepting a roam request; removed it", mac, iface)

    def _has_weak_client(self, snapshot: Mapping[str, Mapping[str, Mapping[str, Any]]]) -> bool:
        threshold = self._policy.threshold
        return any(
            isinstance(info.get("signal"), int)
            and info["signal"] < threshold
            and info.get("authorized")
            and not info.get("wds")
            and supports_bss_transition(info)
            for clients in snapshot.values()
            for info in clients.values()
        )

    def _with_candidates(self, requests: list[RoamRequest]) -> list[RoamRequest]:
        if not requests or self._candidates is None:
            return requests
        bss: dict[str, tuple[str, RadioBand | None]] = {}
        out = []
        for request in requests:
            if request.iface not in bss:
                bss[request.iface] = self._ssid_and_band(request.iface)
            ssid, band = bss[request.iface]
            out.append(replace(request, candidates=self._candidates.for_ssid(ssid, band)))
        return out

    def _ssid_and_band(self, iface: str) -> tuple[str, RadioBand | None]:
        result = self._runner.run(
            ["ubus", "-t", UBUS_CALL_TIMEOUT, "call", f"hostapd.{iface}", "get_status"]
        )
        if result.returncode != 0 or not result.stdout.strip():
            return "", None
        try:
            status = json.loads(result.stdout)
        except ValueError:
            return "", None
        if not isinstance(status, dict):
            return "", None
        ssid = status.get("ssid")
        freq = status.get("freq")
        band = band_for_frequency(float(freq)) if isinstance(freq, (int, float)) else None
        return (ssid if isinstance(ssid, str) else ""), band

    def _interfaces(self) -> list[str]:
        listed = self._runner.run(["ubus", "-t", UBUS_CALL_TIMEOUT, "list", "hostapd.*"])
        if listed.returncode != 0:
            return []
        names = (line.strip() for line in listed.stdout.splitlines())
        return [
            name[8:] for name in names if name.startswith("hostapd.") and _IFACE.match(name[8:])
        ]

    def _clients(self, iface: str) -> dict[str, Mapping[str, Any]]:
        result = self._runner.run(
            ["ubus", "-t", UBUS_CALL_TIMEOUT, "call", f"hostapd.{iface}", "get_clients"]
        )
        if result.returncode != 0 or not result.stdout.strip():
            return {}
        try:
            clients = json.loads(result.stdout).get("clients")
        except (ValueError, AttributeError):
            return {}
        if not isinstance(clients, dict):
            return {}
        return {
            mac.lower(): info
            for mac, info in clients.items()
            if isinstance(info, dict) and _MAC.match(mac.lower())
        }

    def _load(self) -> NonStickSettings:
        try:
            data = json.loads(self._state_file.read_text())
        except FileNotFoundError:
            return NonStickSettings()
        except (OSError, ValueError) as exc:
            log.warning("Ignoring unreadable Non-Stick state %s: %s", self._state_file, exc)
            return NonStickSettings()
        if not isinstance(data, dict):
            return NonStickSettings()
        return NonStickSettings(
            enabled=data.get("non_stick") is True,
            force_disassociation=data.get("force_disassociation") is True,
        )

    def _save(self, settings: NonStickSettings) -> None:
        tmp = self._state_file.with_name(self._state_file.name + ".tmp")
        tmp.write_text(
            json.dumps(
                {"non_stick": settings.enabled, "force_disassociation": settings.force_disassociation}
            )
        )
        tmp.replace(self._state_file)


def _rx_packets(info: Mapping[str, Any]) -> int | None:
    packets = info.get("packets")
    rx = packets.get("rx") if isinstance(packets, Mapping) else None
    return rx if isinstance(rx, int) and not isinstance(rx, bool) else None
