"""Radio-wide retry and drop totals for INFORM ``radioTraffic_*``.

An EAP225 sends ``txRP`` and ``rxDP`` (and the other ``radioTraffic``
counters) as running totals per radio, which grow between INFORMs (Observed:
lab controller log, Controller 6.3.0.112, 2026-12-11). The kernel's interface
counters have no retries, and their drops stay 0 on mt76. ``iw station dump``
has per-client ``tx retries`` and ``rx drop misc``; this keeps a running sum
per radio that does not drop when a client leaves.

``tx failed`` is not used: on the lab Jio (mt76) it is almost the same as
``tx retries`` (991 against 984), while an EAP225's ``txEP`` is about a
twentieth of its ``txRP``, so it is not a count of failed frames (Inferred).
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping

# ``iw station dump`` line -> radioTraffic key.
STATION_COUNTERS = (("tx retries", "txRP"), ("rx drop misc", "rxDP"))

_STATION = re.compile(r"^Station\s+([0-9a-fA-F:]{17})")
_COUNTER = re.compile(r"^\s+([a-z ]+):\s+(\d+)\s*$")


def parse_station_counters(text: str) -> dict[str, dict[str, int]]:
    """Per-station counters from ``iw dev <if> station dump``, keyed by MAC."""
    names = dict(STATION_COUNTERS)
    stations: dict[str, dict[str, int]] = {}
    current: dict[str, int] | None = None
    for line in text.splitlines():
        station = _STATION.match(line)
        if station:
            current = stations.setdefault(station.group(1).lower(), {})
            continue
        counter = _COUNTER.match(line)
        if current is not None and counter and counter.group(1) in names:
            current[names[counter.group(1)]] = int(counter.group(2))
    return stations


class RadioCounterTotals:
    """Running totals per radio over clients that come and go."""

    def __init__(self) -> None:
        self._base: dict[str, dict[str, int]] = {}
        self._last: dict[str, dict[str, dict[str, int]]] = {}
        self._totals: dict[str, dict[str, int]] = {}

    def last(self, radio: str) -> dict[str, int]:
        """The totals sent last time, for a read that failed; a total must not drop."""
        return dict(self._totals.get(radio, {}))

    def update(self, radio: str, stations: Mapping[str, Mapping[str, int]]) -> dict[str, int]:
        keys = [key for _line, key in STATION_COUNTERS]
        base = self._base.setdefault(radio, dict.fromkeys(keys, 0))
        last = self._last.get(radio, {})
        for mac, old in last.items():
            new = stations.get(mac)
            for key in keys:
                # A client that left, or whose counters restarted (it joined
                # again): keep what it had counted.
                if new is None or new.get(key, 0) < old.get(key, 0):
                    base[key] += old.get(key, 0)
        self._last[radio] = {mac: dict(values) for mac, values in stations.items()}
        totals = {key: base[key] + sum(values.get(key, 0) for values in stations.values()) for key in keys}
        self._totals[radio] = totals
        return dict(totals)


def merge_station_dumps(dumps: Iterable[str]) -> dict[str, dict[str, int]]:
    """Stations of all a radio's AP interfaces together."""
    merged: dict[str, dict[str, int]] = {}
    for text in dumps:
        merged.update(parse_station_counters(text))
    return merged
