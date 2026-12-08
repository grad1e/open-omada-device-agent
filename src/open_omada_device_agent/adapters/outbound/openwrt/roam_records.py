"""The INFORM key ``roamRec``: how clients answered this AP's roam requests.

An EAP225-Outdoor sent ``roamRec`` about every 2.5 minutes, nearly always as
an empty list. Three times it held one record for a phone that left it for
the lab Jio (Observed: lab controller message log, 2026-12-09)::

    [{"mac": "XX-..", "succCnt": 1, "failCnt": 0,
      "items": [{"tBSSID": "XX-..", "rid": 0, "t": <epoch ms>}]}]

and once ``succCnt`` 0, ``failCnt`` 1 with no items. The controller keeps
these as the client's roaming records (Observed: controller 6.3.0.112
client code; the DTO also has ``before_rssi`` and ``after_rssi`` per item).

The agent counts the answers to its own Non-Stick roam requests (802.11v
BSS Transition), from hostapd's ``bss-transition-response`` event: an
accepted request is a success, a rejected one a failure (Inferred: which
roams an EAP counts is Unknown). hostapd's ubus event gives ``status-code``
as true or false, not the number, so only accepted or rejected is known
(Observed: OpenWrt 25.12 ``wpad``; its system log line has the number).
An item is added for an accepted request that names its target BSSID.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ....util.mac_format import to_omada

# Records waiting for the next INFORM, so a long controller outage cannot
# grow them without end.
MAX_CLIENTS = 64
MAX_ITEMS = 16


@dataclass
class _ClientRoams:
    succeeded: int = 0
    failed: int = 0
    items: list[dict[str, Any]] = field(default_factory=list)


class RoamRecords:
    """Roam answers per client since the last INFORM. Not thread safe: the
    caller holds its own lock."""

    def __init__(self) -> None:
        self._clients: dict[str, _ClientRoams] = {}

    def add(
        self, mac: str, *, accepted: bool, radio_id: int, target: str | None, wall_ms: int
    ) -> None:
        roams = self._clients.get(mac)
        if roams is None:
            if len(self._clients) >= MAX_CLIENTS:
                return
            roams = self._clients[mac] = _ClientRoams()
        if not accepted:
            roams.failed += 1
            return
        roams.succeeded += 1
        if target is not None and len(roams.items) < MAX_ITEMS:
            roams.items.append({"tBSSID": to_omada(target), "rid": radio_id, "t": wall_ms})

    def take(self) -> list[dict[str, Any]] | None:
        """The ``roamRec`` list since the last call, or None when empty."""
        if not self._clients:
            return None
        records = [
            {
                "mac": to_omada(mac),
                "succCnt": roams.succeeded,
                "failCnt": roams.failed,
                "items": roams.items,
            }
            for mac, roams in sorted(self._clients.items())
        ]
        self._clients = {}
        return records
