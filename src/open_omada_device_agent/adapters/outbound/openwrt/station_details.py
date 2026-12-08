"""Per-client details for the INFORM client list: Wi-Fi mode and activity.

The controller stores ``pm`` as the client's Wi-Fi mode and ``txT`` as its
activity (Observed: controller 6.3.0.112 client code read with ``javap``).
"""
from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import replace
from typing import Any

from ....contexts.clients.domain import ClientRadioBand, WirelessClientState

# The controller's Wi-Fi mode numbers (Observed: controller 6.3.0.112 enum).
WIFI_MODE_11A = 0
WIFI_MODE_11G = 2
WIFI_MODE_11NA = 3
WIFI_MODE_11NG = 4
WIFI_MODE_11AC = 5
WIFI_MODE_11AXA = 6
WIFI_MODE_11AXG = 7
WIFI_MODE_11BEG = 8
WIFI_MODE_11BEA = 9


def wifi_mode(raw_client: Mapping[str, Any], band: ClientRadioBand | None) -> int | None:
    """The controller's Wi-Fi mode from hostapd's ``get_clients`` flags.

    The flags say which standard the client and the AP agreed on. A 2.4 GHz
    client without HT is reported as 11g: hostapd does not tell 11b apart.
    """
    if band is None:
        return None

    def flag(name: str) -> bool:
        return raw_client.get(name) is True

    if band is ClientRadioBand.TWO_G:
        if flag("eht"):
            return WIFI_MODE_11BEG
        if flag("he"):
            return WIFI_MODE_11AXG
        if flag("ht"):
            return WIFI_MODE_11NG
        return WIFI_MODE_11G
    if flag("eht"):
        return WIFI_MODE_11BEA
    if flag("he"):
        return WIFI_MODE_11AXA
    if flag("vht"):
        return WIFI_MODE_11AC
    if flag("ht"):
        return WIFI_MODE_11NA
    return WIFI_MODE_11A


class ClientActivity:
    """Bytes per second sent to each client, between two reads.

    The EAP's ``txT`` looks like a short-term rate in bytes per second
    (Inferred: it does not follow the 30-second average of its own byte
    counters). The agent sends the average since its previous read. A client
    gets no ``txT`` on its first read, or when its counter went down.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._last: dict[str, tuple[int, float]] = {}

    def apply(
        self, clients: Iterable[WirelessClientState], *, complete: bool = True
    ) -> tuple[WirelessClientState, ...]:
        """Clients with ``activity`` set; forget the rest when ``complete``."""
        now = self._clock()
        result = []
        with self._lock:
            seen = set()
            for client in clients:
                seen.add(client.mac)
                sent = client.rx_bytes  # bytes to the client (Omada "down")
                previous = self._last.get(client.mac)
                self._last[client.mac] = (sent, now)
                if previous is not None:
                    before, then = previous
                    if now > then and sent >= before:
                        client = replace(client, activity=round((sent - before) / (now - then)))
                result.append(client)
            if complete:
                for mac in set(self._last) - seen:
                    del self._last[mac]
        return tuple(result)
