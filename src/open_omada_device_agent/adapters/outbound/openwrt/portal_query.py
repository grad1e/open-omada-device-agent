"""Ask the controller about guests who join a portal SSID.

An EAP sends message type 64 with ``{"queryInfos": [{"mac", "ssid", "rid"}]}``
when a client joins a portal SSID. The controller answers with type 128
(``authedUsers``), and ``rst`` 1 means the guest already logged in, for
example on another AP (Observed: home EAP650s, Controller 6.3.0.112,
2026-12-12). The agent already applies that answer to openNDS. This module
finds the guests to ask about: clients openNDS holds at the portal.

It is also where the agent notices that openNDS is stuck, and restarts it.
"""
from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from typing import Any

from .command_runner import TIMED_OUT, CommandRunner, SubprocessRunner
from .opennds import OpenNdsPortalResult
from .packet_capture import _IW_FREQ, _IW_INTERFACE, _IW_SSID, iw_unescape, radio_id_for

log = logging.getLogger("open_omada.portal_query")

# How often to look for new guests at the portal. A phone that joins waits at
# most this long, plus the controller's answer, before the portal can drop.
CHECK_SECONDS = 2.0
COMMAND_SECONDS = 5.0
# How long to leave openNDS alone after it did not answer. Without this, the
# session loop would spend most of its time waiting for it.
STUCK_SECONDS = 60.0
# ndsctl's exit code for "ndsctl thread is busy". Another ndsctl call causes it
# for a moment; a stuck openNDS keeps giving it (Observed: openNDS 10.3.1).
# "not running" is 3 and does not count as stuck.
NDSCTL_BUSY = 4
# A restart can log guests out, so openNDS must fail every check for this long
# first, and at least this many of them.
RESTART_AFTER_SECONDS = 120.0
RESTART_AFTER_FAILURES = 3
# Shortest time between two restarts, for an openNDS that gets stuck again.
RESTART_INTERVAL_SECONDS = 600.0


def omada_mac(mac: str) -> str:
    """``aa:bb:cc:dd:ee:ff`` -> ``AA-BB-CC-DD-EE-FF``, as an EAP writes it."""
    return mac.strip().upper().replace(":", "-")


def waiting_clients(ndsctl_json: str) -> set[str]:
    """MACs (lower case) that openNDS holds at the portal."""
    try:
        data = json.loads(ndsctl_json)
    except ValueError:
        return set()
    clients = data.get("clients") if isinstance(data, dict) else None
    if not isinstance(clients, dict):
        return set()
    return {
        str(client["mac"]).lower()
        for client in clients.values()
        if isinstance(client, dict)
        and client.get("mac")
        and str(client.get("state", "")).lower() == "preauthenticated"
    }


def ap_interfaces(iw_dev_output: str) -> list[tuple[str, str, int]]:
    """(interface, ssid, radio id) for each AP interface in ``iw dev`` output."""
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
        (entry["name"], entry["ssid"], entry["radio"])
        for entry in entries
        if "ssid" in entry and "radio" in entry
    ]


def station_macs(station_dump: str) -> set[str]:
    """Client MACs (lower case) in ``iw dev <if> station dump`` output."""
    return {
        line.split()[1].lower()
        for line in station_dump.splitlines()
        if line.startswith("Station ") and len(line.split()) > 1
    }


class PortalJoinWatch:
    """Return the query entries for guests that newly wait at the portal.

    Each guest is asked about once while it waits. It is asked again only
    after it left the portal (logged in, or gone) and came back, or when a
    new controller session starts: the answer may have been lost with the old
    one.
    """

    def __init__(
        self,
        runner: CommandRunner | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
        interval: float = CHECK_SECONDS,
        restart: Callable[[], OpenNdsPortalResult] | None = None,
    ) -> None:
        # Runs in the session loop, so a stuck ndsctl or iw must not hold
        # back INFORMs for long.
        self._runner = runner or SubprocessRunner(timeout=COMMAND_SECONDS)
        self._clock = clock
        self._interval = interval
        self._next_check = 0.0
        self._asked: set[str] = set()
        self._restart = restart
        self._failures = 0
        self._failing_since = 0.0
        self._next_restart = 0.0

    def session_started(self) -> None:
        self._asked.clear()

    def __call__(self) -> list[dict[str, Any]]:
        now = self._clock()
        if now < self._next_check:
            return []
        self._next_check = now + self._interval
        try:
            return self._new_queries()
        except Exception:  # noqa: BLE001 - a failed check must not end the session
            log.exception("portal join check failed")
            return []

    def _new_queries(self) -> list[dict[str, Any]]:
        result = self._runner.run(["ndsctl", "json"])
        if result.returncode == TIMED_OUT:
            log.warning("openNDS does not answer; next portal check in %g s", STUCK_SECONDS)
            self._next_check = self._clock() + STUCK_SECONDS
        if result.returncode in (TIMED_OUT, NDSCTL_BUSY):
            self._restart_if_stuck()
            return []
        self._failures = 0
        waiting = waiting_clients(result.stdout) if result.returncode == 0 else set()
        self._asked &= waiting
        new = waiting - self._asked
        if not new:
            return []
        iw_dev = self._runner.run(["iw", "dev"])
        if iw_dev.returncode != 0:
            return []
        queries: list[dict[str, Any]] = []
        for interface, ssid, radio in ap_interfaces(iw_dev.stdout):
            dump = self._runner.run(["iw", "dev", interface, "station", "dump"])
            if dump.returncode != 0:
                continue
            for mac in sorted(new & station_macs(dump.stdout)):
                queries.append({"mac": omada_mac(mac), "ssid": ssid, "rid": radio})
                self._asked.add(mac)
        if queries:
            log.info(
                "Asking the controller about %d guest(s) at the portal: %s",
                len(queries),
                ", ".join(query["mac"] for query in queries),
            )
        return queries

    def _restart_if_stuck(self) -> None:
        now = self._clock()
        if self._failures == 0:
            self._failing_since = now
        self._failures += 1
        if (
            self._restart is None
            or self._failures < RESTART_AFTER_FAILURES
            or now - self._failing_since < RESTART_AFTER_SECONDS
            or now < self._next_restart
        ):
            return
        log.warning(
            "openNDS has not answered for %d s; restarting it", now - self._failing_since
        )
        self._failures = 0
        self._next_restart = now + RESTART_INTERVAL_SECONDS
        result = self._restart()
        if not result.applied:
            log.warning("openNDS not restarted: %s", result.error)
        elif not result.changed:
            log.info("openNDS answers again; not restarted")
        self._next_check = self._clock() + self._interval
